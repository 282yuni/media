"""숏드라마 현지화 파이프라인.

중국 숏드라마 영상 → 받아쓰기 → 분석 → 한국식 각색 대본 → 역할별 AI 음성 → 자막 입힌 쇼츠 MP4.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import textwrap
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

BASE_DIR = Path(__file__).resolve().parent
PROJECTS_DIR = BASE_DIR / "projects"
CONFIG_PATH = BASE_DIR / "config.json"
SR = 44100  # 내부 오디오 샘플레이트
W, H = 1080, 1920  # 쇼츠 화면 크기

MOCK_CLAUDE = os.environ.get("SD_MOCK_CLAUDE") == "1"
MOCK_TTS = os.environ.get("SD_MOCK_TTS") == "1"
MOCK_ASR = os.environ.get("SD_MOCK_ASR") == "1"


# ───────────────────────────── 공통 도구 ─────────────────────────────

def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_config(cfg: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def ffmpeg_exe() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def run_ffmpeg(args: list[str]) -> subprocess.CompletedProcess:
    cmd = [ffmpeg_exe(), "-hide_banner", "-y", *args]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise RuntimeError("FFmpeg 오류:\n" + p.stderr[-3000:])
    return p


def media_info(path: Path) -> tuple[float, bool]:
    """(길이 초, 오디오 있음 여부)"""
    p = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(path)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", p.stderr)
    if not m:
        raise RuntimeError(f"영상 정보를 읽을 수 없습니다: {path}")
    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return dur, ("Audio:" in p.stderr)


def to_wav(src: Path, dst: Path, extra: list[str] | None = None) -> Path:
    run_ffmpeg(["-i", str(src), "-vn", *(extra or []), "-ac", "1", "-ar", str(SR), "-c:a", "pcm_s16le", str(dst)])
    return dst


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        data = w.readframes(w.getnframes())
    return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0


def write_wav(path: Path, audio: np.ndarray) -> None:
    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def fmt_time(t: float) -> str:
    return f"{int(t // 60):02d}:{t % 60:05.2f}"


def project_dir(name: str) -> Path:
    name = re.sub(r'[\\/:*?"<>|]+', "_", (name or "").strip()) or "새프로젝트"
    d = PROJECTS_DIR / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def list_projects() -> list[str]:
    if not PROJECTS_DIR.exists():
        return []
    return sorted([p.name for p in PROJECTS_DIR.iterdir() if (p / "source.mp4").exists()])


def jload(d: Path, name: str, default=None):
    p = d / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def jsave(d: Path, name: str, data) -> None:
    (d / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


# ───────────────────────────── ① 가져오기 + 받아쓰기 ─────────────────────────────

def import_video(name: str, file_path: str | None, url: str | None) -> Path:
    d = project_dir(name)
    dst = d / "source.mp4"
    if file_path:
        src = Path(file_path)
        if src.suffix.lower() == ".mp4":
            shutil.copy(src, dst)
        else:
            run_ffmpeg(["-i", str(src), "-c:v", "libx264", "-c:a", "aac", str(dst)])
    elif url:
        import yt_dlp

        opts = {"outtmpl": str(d / "download.%(ext)s"), "format": "mp4/bestvideo+bestaudio/best",
                "merge_output_format": "mp4", "quiet": True}
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([url])
        got = next(d.glob("download.*"))
        got.replace(dst)
    else:
        raise ValueError("영상 파일을 올리거나 링크를 넣어 주세요.")
    return d


def transcribe(name: str, model_size: str = "small") -> list[dict]:
    d = project_dir(name)
    audio = to_wav(d / "source.mp4", d / "source_audio.wav")
    if MOCK_ASR:
        dur = len(read_wav(audio)) / SR
        n = max(3, int(dur // 3))
        segs = [{"i": i, "start": round(i * dur / n, 2), "end": round((i + 1) * dur / n - 0.3, 2),
                 "text": f"测试台词{i + 1}"} for i in range(n)]
    else:
        from faster_whisper import WhisperModel

        model = WhisperModel(model_size, device="auto", compute_type="int8")
        result, _info = model.transcribe(str(audio), language="zh", vad_filter=True,
                                         initial_prompt="以下是普通话短剧的对白。")
        segs = []
        for s in result:
            text = s.text.strip()
            if text:
                segs.append({"i": len(segs), "start": round(s.start, 2), "end": round(s.end, 2), "text": text})
    if not segs:
        raise RuntimeError("대사를 찾지 못했습니다. 대사가 있는 영상인지 확인해 주세요.")
    jsave(d, "segments.json", segs)
    return segs


# ───────────────────────────── Claude 호출 ─────────────────────────────

def ask_claude(system: str, user: str, schema: dict, mock: dict | None = None) -> dict:
    if MOCK_CLAUDE:
        return mock or {}
    import anthropic

    cfg = load_config()
    key = cfg.get("api_key") or os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise RuntimeError("설정 탭에 Claude API 키를 먼저 넣어 주세요.")
    model = cfg.get("model") or "claude-opus-5-5"
    client = anthropic.Anthropic(api_key=key)
    kwargs = dict(
        model=model,
        max_tokens=32000,
        system=system,
        messages=[{"role": "user", "content": user}],
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema}},
    )
    try:
        if model.startswith("claude-haiku"):
            with client.messages.stream(**kwargs) as s:
                resp = s.get_final_message()
        else:
            # 정책상 거절되면 서버가 다른 모델로 자동 재시도
            with client.beta.messages.stream(betas=["server-side-fallback-2026-07-01"],
                                             fallbacks="default", **kwargs) as s:
                resp = s.get_final_message()
    except anthropic.AuthenticationError:
        raise RuntimeError("API 키가 올바르지 않습니다. 설정 탭에서 다시 확인해 주세요.")
    except anthropic.RateLimitError:
        raise RuntimeError("요청이 너무 많습니다. 잠시 후 다시 시도해 주세요.")
    except anthropic.APIStatusError as e:
        raise RuntimeError(f"Claude API 오류 ({e.status_code}): {e.message}")
    except anthropic.APIConnectionError:
        raise RuntimeError("Claude API에 연결할 수 없습니다. 인터넷 연결을 확인해 주세요.")
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude가 이 내용의 처리를 거절했습니다. 다른 영상으로 시도해 주세요.")
    if resp.stop_reason == "max_tokens":
        raise RuntimeError("영상이 너무 길어 대본이 잘렸습니다. 더 짧은 영상으로 나눠서 해 주세요.")
    text = next(b.text for b in resp.content if b.type == "text")
    return json.loads(text)


def _segments_text(segs: list[dict]) -> str:
    return "\n".join(f"[{s['i']}] {fmt_time(s['start'])}-{fmt_time(s['end'])} {s['text']}" for s in segs)


# ───────────────────────────── ② 영상 분석 ─────────────────────────────

ANALYSIS_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "description": "한국어 줄거리 요약 3~5문장"},
        "genre": {"type": "string"},
        "verdict": {"type": "string", "enum": ["green", "yellow", "red"]},
        "score": {"type": "integer", "description": "0~100 한국 유튜브 쇼츠 흥행 가능성"},
        "reasons": {"type": "array", "items": {"type": "string"}},
        "risks": {"type": "array", "items": {"type": "string"}},
        "title_ideas": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "genre", "verdict", "score", "reasons", "risks", "title_ideas"],
    "additionalProperties": False,
}

ANALYSIS_SYSTEM = """당신은 한국 유튜브 쇼츠 숏드라마 채널 기획자입니다.
중국 숏드라마 대사 받아쓰기를 보고, 한국어로 각색해 쇼츠로 올렸을 때 반응이 좋을지 판단합니다.
판단 기준: 첫 3초 훅, 갈등의 선명함(악역/참교육/반전/복수/신분 반전), 감정 몰입, 시리즈로 이어갈 만한지,
한국 정서와 맞는지, 중국색(지명·문화)을 지우기 쉬운지.
verdict: green=바로 제작, yellow=각색을 많이 손봐야 함, red=비추천.
risks에는 폭력·선정성 등 유튜브 정책상 주의할 점과 원작 권리 확인 필요 여부를 적으세요.
받아쓰기는 음성 인식 결과라 오타가 있을 수 있으니 문맥으로 이해하세요."""


def analyze(name: str) -> dict:
    d = project_dir(name)
    segs = jload(d, "segments.json")
    if not segs:
        raise RuntimeError("먼저 ① 탭에서 영상을 가져와 받아쓰기를 해 주세요.")
    mock = {"summary": "(테스트) 아들 부부를 내쫓는 엄마와 반전 이야기.", "genre": "가족 갈등",
            "verdict": "green", "score": 82, "reasons": ["갈등이 선명함", "반전이 있음"],
            "risks": ["원작 권리 확인 필요"], "title_ideas": ["아들 집에서 아들을 내쫓은 엄마의 최후"]}
    result = ask_claude(ANALYSIS_SYSTEM, "대사 받아쓰기:\n" + _segments_text(segs), ANALYSIS_SCHEMA, mock)
    jsave(d, "analysis.json", result)
    return result


# ───────────────────────────── ③ 대본 생성 ─────────────────────────────

SCRIPT_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "화면 위에 띄울 자극적인 한국어 제목 (25자 이내)"},
        "hook_narration": {"type": "string", "description": "영상 맨 앞 해설 한두 문장 (첫 3초 훅)"},
        "characters": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "한국식 역할 이름 (예: 엄마, 아들, 지훈)"},
                    "gender": {"type": "string", "enum": ["male", "female"]},
                    "age": {"type": "string", "enum": ["child", "young", "middle", "old"]},
                    "role": {"type": "string", "enum": ["hero", "villain", "neutral"]},
                },
                "required": ["name", "gender", "age", "role"],
                "additionalProperties": False,
            },
        },
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "i": {"type": "integer"},
                    "speaker": {"type": "string", "description": "characters의 name 중 하나"},
                    "translation": {"type": "string", "description": "원문을 그대로 옮긴 한국어 번역"},
                    "adapted": {"type": "string", "description": "한국식으로 각색한 대사"},
                },
                "required": ["i", "speaker", "translation", "adapted"],
                "additionalProperties": False,
            },
        },
        "narrations": {
            "type": "array",
            "description": "중간 해설. after_i 대사가 끝난 직후 화면을 멈추고 읽음",
            "items": {
                "type": "object",
                "properties": {"after_i": {"type": "integer"}, "text": {"type": "string"}},
                "required": ["after_i", "text"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["title", "hook_narration", "characters", "lines", "narrations"],
    "additionalProperties": False,
}

SCRIPT_SYSTEM = """당신은 한국 숏드라마 쇼츠 전문 각색 작가입니다. 중국 숏드라마 대사를 한국 시청자용으로 각색합니다.

규칙:
1. lines에는 입력된 모든 대사 번호(i)를 빠짐없이, 순서대로 하나씩 넣습니다.
2. 중국색을 지웁니다: 인물 이름은 한국 이름(민준, 지훈, 서연 등)이나 호칭(엄마, 사장님)으로, 위안→원, 중국 지명·문화 표현은 한국식으로.
3. adapted는 짧고 직설적이고 감정이 확 꽂히게 씁니다. 예) "짐은 다 챙겨놨으니까 얼른 나가거라" → "당장 집 밖으로 꺼져!"
4. 각 대사에는 [최대 글자수]가 적혀 있습니다. 원래 대사 시간 안에 읽혀야 하니 그 글자수를 넘기지 마세요.
5. 누가 말하는지 문맥으로 판단해 speaker를 정하고, characters에 등장인물(성별·나이대·선역/악역)을 정리합니다.
   "해설"은 characters에 넣지 마세요.
6. hook_narration: 영상 맨 앞에서 해설이 읽는 첫 3초 훅. 예) "아들 집에서 아들을 내쫓는 엄마."
7. narrations: 상황 설명이나 반전 강조가 필요한 곳에만 1~3개. 한 문장, 25자 이내.
8. title: 화면 위에 고정할 제목. 예) "고물차 노인을 깔보던 영업이사의 최후"
9. 받아쓰기는 음성 인식이라 오타가 있을 수 있으니 문맥으로 바로잡으세요."""


def generate_script(name: str) -> dict:
    d = project_dir(name)
    segs = jload(d, "segments.json")
    if not segs:
        raise RuntimeError("먼저 ① 탭에서 영상을 가져와 받아쓰기를 해 주세요.")
    dur, _ = media_info(d / "source.mp4")
    rows = []
    for k, s in enumerate(segs):
        nxt = segs[k + 1]["start"] if k + 1 < len(segs) else dur
        slot = max(0.6, nxt - s["start"])
        max_chars = max(4, int(slot * 6.5))
        rows.append(f"[{s['i']}] [최대 {max_chars}자] {s['text']}")
    analysis = jload(d, "analysis.json") or {}
    user = ("줄거리 참고: " + analysis.get("summary", "(없음)") + "\n\n대사 목록:\n" + "\n".join(rows))
    mock = {
        "title": "아들 집에서 아들을 내쫓은 엄마",
        "hook_narration": "아들 집에서 아들을 내쫓는 엄마.",
        "characters": [{"name": "엄마", "gender": "female", "age": "middle", "role": "villain"},
                       {"name": "아들", "gender": "male", "age": "young", "role": "hero"}],
        "lines": [{"i": s["i"], "speaker": "엄마" if s["i"] % 2 == 0 else "아들",
                   "translation": f"번역 {s['i']}", "adapted": f"테스트 대사 {s['i'] + 1}번이야!"} for s in segs],
        "narrations": [{"after_i": 0, "text": "그런데 아들의 반응이 이상합니다."}],
    }
    result = ask_claude(SCRIPT_SYSTEM, user, SCRIPT_SCHEMA, mock)

    # 빠진 줄 보정
    by_i = {ln["i"]: ln for ln in result["lines"]}
    lines = []
    for s in segs:
        ln = by_i.get(s["i"]) or {"i": s["i"], "speaker": "해설", "translation": s["text"], "adapted": ""}
        ln["original"] = s["text"]
        lines.append(ln)
    result["lines"] = lines
    valid = {s["i"] for s in segs}
    seen: set[int] = set()
    narrs = []
    for n in result["narrations"]:  # 같은 자리에 해설은 하나만
        if n["after_i"] in valid and n["text"].strip() and n["after_i"] not in seen:
            seen.add(n["after_i"])
            narrs.append(n)
    result["narrations"] = narrs
    jsave(d, "script.json", result)
    voices = auto_assign_voices(result["characters"])
    jsave(d, "voices.json", voices)
    return result


# ───────────────────────────── ④ 음성 ─────────────────────────────

# 이름: (Edge TTS 목소리, 말 빠르기, 음높이)
VOICE_PRESETS: dict[str, tuple[str, str, str]] = {
    "현우 · 남 · 해설": ("ko-KR-HyunsuMultilingualNeural", "+5%", "+0Hz"),
    "인준 · 남 · 청년": ("ko-KR-InJoonNeural", "+5%", "+0Hz"),
    "인준 · 남 · 중년": ("ko-KR-InJoonNeural", "-3%", "-8Hz"),
    "인준 · 남 · 노인": ("ko-KR-InJoonNeural", "-12%", "-16Hz"),
    "현우 · 남 · 악역(낮은 톤)": ("ko-KR-HyunsuMultilingualNeural", "+0%", "-12Hz"),
    "현우 · 남 · 청년": ("ko-KR-HyunsuMultilingualNeural", "+8%", "+4Hz"),
    "선희 · 여 · 청년": ("ko-KR-SunHiNeural", "+5%", "+0Hz"),
    "선희 · 여 · 중년": ("ko-KR-SunHiNeural", "-3%", "-7Hz"),
    "선희 · 여 · 노인": ("ko-KR-SunHiNeural", "-12%", "-14Hz"),
    "선희 · 여 · 악역(날카로움)": ("ko-KR-SunHiNeural", "+10%", "+6Hz"),
    "선희 · 아이": ("ko-KR-SunHiNeural", "+10%", "+28Hz"),
}
NARRATOR = "해설"


def auto_assign_voices(characters: list[dict]) -> dict:
    """역할 성격(성별·나이·선/악역)에 맞춰 성우 자동 배정."""
    voices = {NARRATOR: "현우 · 남 · 해설"}
    used: set[str] = set()
    for c in characters:
        g, age, role = c["gender"], c["age"], c["role"]
        if age == "child":
            prefs = ["선희 · 아이"]
        elif g == "male":
            prefs = {"old": ["인준 · 남 · 노인"], "middle": ["인준 · 남 · 중년", "현우 · 남 · 악역(낮은 톤)"]}.get(
                age, ["인준 · 남 · 청년", "현우 · 남 · 청년"])
            if role == "villain":
                prefs = ["현우 · 남 · 악역(낮은 톤)"] + prefs
            prefs += ["인준 · 남 · 청년", "현우 · 남 · 청년", "인준 · 남 · 중년"]
        else:
            prefs = {"old": ["선희 · 여 · 노인"], "middle": ["선희 · 여 · 중년"]}.get(age, ["선희 · 여 · 청년"])
            if role == "villain":
                prefs = ["선희 · 여 · 악역(날카로움)"] + prefs
            prefs += ["선희 · 여 · 청년", "선희 · 여 · 중년"]
        pick = next((p for p in prefs if p not in used), prefs[0])
        used.add(pick)
        voices[c["name"]] = pick
    return voices


async def _edge_tts(text: str, preset: str, out_mp3: Path) -> None:
    import edge_tts

    voice, rate, pitch = VOICE_PRESETS.get(preset, VOICE_PRESETS["현우 · 남 · 해설"])
    await edge_tts.Communicate(text, voice, rate=rate, pitch=pitch).save(str(out_mp3))


def tts_to_wav(text: str, preset: str, out_wav: Path) -> Path:
    if MOCK_TTS:
        secs = max(0.6, len(text) / 6.0)
        run_ffmpeg(["-f", "lavfi", "-i", f"sine=frequency=440:duration={secs:.2f}",
                    "-ac", "1", "-ar", str(SR), str(out_wav)])
        return out_wav
    mp3 = out_wav.with_suffix(".mp3")
    for attempt in range(3):
        try:
            asyncio.run(_edge_tts(text, preset, mp3))
            break
        except Exception:
            if attempt == 2:
                raise RuntimeError("음성 생성 실패: 인터넷 연결을 확인해 주세요 (Edge TTS).")
    to_wav(mp3, out_wav)
    mp3.unlink(missing_ok=True)
    return out_wav


def preview_voice(preset: str, text: str = "안녕하세요. 이 목소리로 읽어 드릴게요.") -> str:
    out = PROJECTS_DIR / "_preview"
    out.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"\W+", "_", preset)
    return str(tts_to_wav(text, preset, out / f"{safe}.wav"))


def generate_voices(name: str, progress=None) -> int:
    d = project_dir(name)
    script = jload(d, "script.json")
    voices = jload(d, "voices.json", {})
    if not script:
        raise RuntimeError("먼저 ③ 탭에서 대본을 만들어 주세요.")
    vd = d / "voice"
    if vd.exists():
        shutil.rmtree(vd)
    vd.mkdir()
    jobs = []
    if script.get("hook_narration", "").strip():
        jobs.append((script["hook_narration"], voices.get(NARRATOR), vd / "hook.wav"))
    for ln in script["lines"]:
        if ln["adapted"].strip():
            jobs.append((ln["adapted"], voices.get(ln["speaker"], voices.get(NARRATOR)), vd / f"line_{ln['i']}.wav"))
    for k, n in enumerate(script["narrations"]):
        jobs.append((n["text"], voices.get(NARRATOR), vd / f"narr_{k}.wav"))
    for k, (text, preset, path) in enumerate(jobs):
        if progress:
            progress((k + 1) / len(jobs), desc=f"음성 만드는 중 {k + 1}/{len(jobs)}")
        tts_to_wav(text, preset or "현우 · 남 · 해설", path)
    return len(jobs)


# ───────────────────────────── ⑤ 영상 만들기 ─────────────────────────────

def find_font() -> str | None:
    cands = [
        r"C:\Windows\Fonts\malgunbd.ttf", r"C:\Windows\Fonts\malgun.ttf",
        "/System/Library/Fonts/AppleSDGothicNeo.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    ]
    for c in cands:
        if Path(c).exists():
            return c
    for root in ["/usr/share/fonts", str(Path.home() / ".fonts")]:
        for p in Path(root).rglob("*") if Path(root).exists() else []:
            if p.suffix.lower() in (".ttf", ".ttc", ".otf") and re.search(r"(CJK|Nanum|Gothic|Malgun)", p.name, re.I):
                return str(p)
    return None


def render_text_png(text: str, out: Path, y_center: int, size: int, color: str, width_chars: int = 15) -> Path:
    from PIL import Image, ImageDraw, ImageFont

    font_path = find_font()
    font = ImageFont.truetype(font_path, size) if font_path else ImageFont.load_default()
    lines = []
    for para in text.split("\n"):
        lines += textwrap.wrap(para, width_chars) or [""]
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dr = ImageDraw.Draw(img)
    lh = int(size * 1.3)
    y = y_center - lh * len(lines) // 2
    for ln in lines:
        tw = dr.textlength(ln, font=font)
        dr.text(((W - tw) / 2, y), ln, font=font, fill=color, stroke_width=max(4, size // 10), stroke_fill="black")
        y += lh
    img.save(out)
    return out


def srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def separate_bgm(d: Path) -> Path | None:
    """Demucs가 설치돼 있으면 원본에서 목소리를 빼고 배경음만 남김."""
    if importlib.util.find_spec("demucs") is None:
        return None
    out = d / "demucs"
    target = out / "htdemucs" / "source_audio" / "no_vocals.wav"
    if not target.exists():
        subprocess.run([sys.executable, "-m", "demucs", "--two-stems=vocals", "-n", "htdemucs",
                        "-o", str(out), str(d / "source_audio.wav")], check=True)
    return target if target.exists() else None


@dataclass
class Placed:
    kind: str  # hook / line / narr
    text: str
    start: float
    end: float


def render_video(name: str, bgm_mode: str = "auto", bgm_volume: float = 0.35,
                 burn_subs: bool = True, show_title: bool = True, max_speed: float = 1.5,
                 progress=None) -> dict:
    d = project_dir(name)
    script = jload(d, "script.json")
    segs = jload(d, "segments.json")
    vd = d / "voice"
    if not script or not vd.exists():
        raise RuntimeError("먼저 ④ 탭에서 음성을 만들어 주세요.")
    out_dir = d / "output"
    tmp = d / "tmp"
    for p in (out_dir, tmp):
        if p.exists():
            shutil.rmtree(p)
        p.mkdir()

    def step(frac, msg):
        if progress:
            progress(frac, desc=msg)

    step(0.05, "영상 정보 확인")
    src = d / "source.mp4"
    vdur, has_audio = media_info(src)
    seg_by_i = {s["i"]: s for s in segs}

    def clip(path: Path) -> np.ndarray | None:
        return read_wav(path) if path.exists() else None

    hook = clip(vd / "hook.wav")
    hook_dur = (len(hook) / SR + 0.4) if hook is not None else 0.0

    # 해설을 넣을 자리에서 화면을 멈춤 (freeze)
    freezes: list[tuple[float, float, int]] = []  # (원본 시각, 멈춤 길이, 해설 번호)
    for k, n in enumerate(script["narrations"]):
        a = clip(vd / f"narr_{k}.wav")
        if a is not None and n["after_i"] in seg_by_i:
            at = min(vdur - 0.1, seg_by_i[n["after_i"]]["end"] + 0.1)
            freezes.append((at, len(a) / SR + 0.3, k))
    freezes.sort()

    def out_t(t: float) -> float:
        return t + hook_dur + sum(f[1] for f in freezes if f[0] <= t + 1e-6)

    total = hook_dur + vdur + sum(f[1] for f in freezes)

    # ── 배경음 ──
    step(0.15, "배경음 준비")
    bgm = np.zeros(int(vdur * SR) + SR, dtype=np.float32)
    if has_audio and bgm_mode != "mute":
        src_audio = d / "source_audio.wav"
        if not src_audio.exists():
            to_wav(src, src_audio)
        sep = None
        if bgm_mode == "auto":
            try:
                sep = separate_bgm(d)
            except Exception:
                sep = None
        if sep is not None:
            raw = read_wav(to_wav(sep, tmp / "bgm.wav"))
            vol = bgm_volume * 2.0  # 목소리가 빠졌으니 더 크게
        else:
            raw = read_wav(src_audio)
            vol = bgm_volume * 0.35  # 중국어 목소리가 들리지 않게 작게
        bgm[: min(len(bgm), len(raw))] = raw[: len(bgm)] * vol

    out_len = int(total * SR) + SR
    mix = np.zeros(out_len, dtype=np.float32)
    # 원본 구간을 멈춤 사이사이에 배치
    cuts = [0.0] + [f[0] for f in freezes] + [vdur]
    for a, b in zip(cuts[:-1], cuts[1:]):
        piece = bgm[int(a * SR): int(b * SR)]
        o = int(out_t(a) * SR)
        mix[o: o + len(piece)] += piece[: max(0, out_len - o)]

    # ── 대사·해설 배치 ──
    step(0.3, "대사 배치")
    placed: list[Placed] = []
    dub = np.zeros(out_len, dtype=np.float32)

    def put(audio: np.ndarray, t: float):
        o = int(t * SR)
        n = min(len(audio), out_len - o)
        if n > 0:
            dub[o: o + n] += audio[:n]

    if hook is not None:
        put(hook, 0.15)
        placed.append(Placed("hook", script["hook_narration"], 0.15, 0.15 + len(hook) / SR))

    lines = sorted(script["lines"], key=lambda x: seg_by_i[x["i"]]["start"])
    prev_end = hook_dur
    for k, ln in enumerate(lines):
        p = vd / f"line_{ln['i']}.wav"
        if not p.exists():
            continue
        seg = seg_by_i[ln["i"]]
        start = max(out_t(seg["start"]), prev_end + 0.05)
        # 다음 대사(또는 멈춤) 전까지 남은 시간
        nxt_src = seg_by_i[lines[k + 1]["i"]]["start"] if k + 1 < len(lines) else vdur
        limit = out_t(nxt_src) if k + 1 < len(lines) else total
        for f in freezes:
            if seg["start"] < f[0] <= nxt_src:
                limit = min(limit, out_t(f[0] - 1e-3))
        audio = read_wav(p)
        room = limit - start - 0.05
        dur = len(audio) / SR
        if room > 0.3 and dur > room:
            speed = min(max_speed, dur / room)
            sped = tmp / f"fast_{ln['i']}.wav"
            run_ffmpeg(["-i", str(p), "-filter:a", f"atempo={speed:.3f}", "-ar", str(SR), "-ac", "1", str(sped)])
            audio = read_wav(sped)
            dur = len(audio) / SR
        put(audio, start)
        placed.append(Placed("line", ln["adapted"], start, start + dur))
        prev_end = start + dur

    for at, fdur, k in freezes:
        a = read_wav(vd / f"narr_{k}.wav")
        t0 = out_t(at - 1e-3) + 0.15
        put(a, t0)
        placed.append(Placed("narr", script["narrations"][k]["text"], t0, t0 + len(a) / SR))

    # 대사가 해설과 겹치면 해설 쪽을 살리고 배경음 줄이기(덕킹)
    env = np.ones(out_len, dtype=np.float32)
    for pl in placed:
        env[int(pl.start * SR): int(pl.end * SR)] = 0.6
    final_audio = mix * env + dub
    peak = float(np.max(np.abs(final_audio))) or 1.0
    if peak > 0.98:
        final_audio *= 0.98 / peak
    final_audio = final_audio[: int(total * SR)]
    write_wav(tmp / "final_audio.wav", final_audio)
    write_wav(tmp / "dub.wav", dub[: int(total * SR)])

    # ── 자막 ──
    step(0.45, "자막 만들기")
    placed.sort(key=lambda p: p.start)
    srt = []
    for n, pl in enumerate(placed, 1):
        end = max(pl.end, pl.start + 1.0)
        srt.append(f"{n}\n{srt_time(pl.start)} --> {srt_time(end)}\n{pl.text}\n")
    (out_dir / "자막.srt").write_text("\n".join(srt), encoding="utf-8")

    overlays: list[tuple[Path, float, float]] = []
    if show_title and script.get("title"):
        overlays.append((render_text_png(script["title"], tmp / "title.png", 260, 84, "#FFE14D", 13), 0, total))
    if burn_subs:
        for n, pl in enumerate(placed):
            color = "#FFE14D" if pl.kind != "line" else "white"
            end = max(pl.end, pl.start + 1.0)
            if n + 1 < len(placed):
                end = min(end, placed[n + 1].start)
            overlays.append((render_text_png(pl.text, tmp / f"sub_{n}.png", 1460, 66, color), pl.start, end))

    # ── 영상 합치기 ──
    step(0.55, "영상 합치는 중 (조금 걸려요)")
    pieces = []
    for a, b in zip(cuts[:-1], cuts[1:]):
        stop = next((f[1] for f in freezes if abs(f[0] - b) < 1e-6), 0.0)
        pieces.append((a, b, stop))
    fc = [f"[0:v]scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black,"
          f"setsar=1,fps=30,split={len(pieces)}" + "".join(f"[s{k}]" for k in range(len(pieces)))]
    for k, (a, b, stop) in enumerate(pieces):
        f = f"[s{k}]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS"
        if k == 0 and hook_dur > 0:
            f += f",tpad=start_duration={hook_dur:.3f}:start_mode=clone"
        if stop > 0:
            f += f",tpad=stop_duration={stop:.3f}:stop_mode=clone"
        fc.append(f + f"[p{k}]")
    fc.append("".join(f"[p{k}]" for k in range(len(pieces))) + f"concat=n={len(pieces)}:v=1:a=0[base]")
    last = "base"
    inputs = ["-i", str(src), "-i", str(tmp / "final_audio.wav")]
    for k, (png, a, b) in enumerate(overlays):
        inputs += ["-i", str(png)]
        fc.append(f"[{last}][{k + 2}:v]overlay=0:0:enable='between(t,{a:.3f},{b:.3f})'[o{k}]")
        last = f"o{k}"
    script_path = tmp / "filter.txt"
    script_path.write_text(";\n".join(fc), encoding="utf-8")
    final = out_dir / "완성영상.mp4"
    run_ffmpeg([*inputs, "-filter_complex_script", str(script_path), "-map", f"[{last}]", "-map", "1:a",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.3f}", "-movflags", "+faststart", str(final)])

    step(0.9, "파일 정리")
    run_ffmpeg(["-i", str(tmp / "dub.wav"), "-b:a", "192k", str(out_dir / "음성.mp3")])
    write_docx(script, out_dir)
    shutil.rmtree(tmp, ignore_errors=True)
    step(1.0, "완성!")
    return {"video": str(final), "files": sorted(str(p) for p in out_dir.iterdir()), "duration": total}


def write_docx(script: dict, out_dir: Path) -> None:
    from docx import Document

    for kind, fname in (("adapted", "각색대본.docx"), ("original", "원본대본.docx")):
        doc = Document()
        doc.add_heading(script.get("title", "숏드라마 대본") + (" (각색)" if kind == "adapted" else " (원본)"), 1)
        if kind == "adapted" and script.get("hook_narration"):
            doc.add_paragraph(f"[해설] {script['hook_narration']}")
        narr = {}
        for n in script["narrations"]:
            narr.setdefault(n["after_i"], []).append(n["text"])
        table = doc.add_table(rows=1, cols=3)
        table.style = "Table Grid"
        hdr = table.rows[0].cells
        hdr[0].text, hdr[1].text, hdr[2].text = "번호", "화자", "대사" if kind == "adapted" else "원문 / 번역"
        for ln in script["lines"]:
            r = table.add_row().cells
            r[0].text, r[1].text = str(ln["i"]), ln["speaker"]
            r[2].text = ln["adapted"] if kind == "adapted" else f"{ln.get('original', '')}\n{ln['translation']}"
            if kind == "adapted":
                for t in narr.get(ln["i"], []):
                    r2 = table.add_row().cells
                    r2[0].text, r2[1].text, r2[2].text = "", "해설", t
        doc.save(out_dir / fname)
