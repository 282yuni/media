"""숏드라마 스튜디오 — 화면 프로그램 (브라우저에서 열림)."""
from __future__ import annotations

import traceback

import gradio as gr

import pipeline as pl

ROLE_SLOTS = 10
PRESETS = list(pl.VOICE_PRESETS.keys())
MODELS = {
    "Claude Opus 5.5 (품질 최고, 기본)": "claude-opus-5-5",
    "Claude Sonnet 5.5 (절반 가격)": "claude-sonnet-5-5",
    "Claude Haiku 5.5 (가장 저렴)": "claude-haiku-5-5",
}


def err(e: Exception) -> str:
    traceback.print_exc()
    return f"❌ {e}"


# ───────── 설정 ─────────
def save_settings(key, model_label):
    cfg = pl.load_config()
    if key and key.strip() and not key.startswith("••"):
        cfg["api_key"] = key.strip()
    cfg["model"] = MODELS[model_label]
    pl.save_config(cfg)
    return "✅ 저장했어요.", mask(cfg.get("api_key"))


def mask(k):
    return ("••••••••" + k[-4:]) if k else ""


# ───────── ① 가져오기 ─────────
def do_import(name, file, url, model_size, progress=gr.Progress()):
    try:
        if not name.strip():
            return "❌ 프로젝트 이름을 적어 주세요.", [], gr.update()
        progress(0.1, desc="영상 가져오는 중")
        pl.import_video(name, file, url.strip() or None)
        progress(0.3, desc="중국어 받아쓰는 중 (처음엔 AI 모델을 내려받느라 몇 분 걸려요)")
        segs = pl.transcribe(name, model_size)
        rows = [[s["i"], pl.fmt_time(s["start"]), pl.fmt_time(s["end"]), s["text"]] for s in segs]
        return f"✅ 대사 {len(segs)}줄을 찾았어요. ② 영상 분석으로 가세요.", rows, gr.update(choices=pl.list_projects(), value=name)
    except Exception as e:
        return err(e), [], gr.update()


def load_project(name):
    d = pl.project_dir(name)
    segs = pl.jload(d, "segments.json", [])
    rows = [[s["i"], pl.fmt_time(s["start"]), pl.fmt_time(s["end"]), s["text"]] for s in segs]
    analysis = pl.jload(d, "analysis.json")
    script = pl.jload(d, "script.json")
    return (name, rows, analysis_md(analysis) if analysis else "",
            *script_outputs(script), *voice_outputs(name))


# ───────── ② 분석 ─────────
def analysis_md(a):
    light = {"green": "🟢 초록불 — 바로 제작", "yellow": "🟡 노란불 — 각색 많이 필요", "red": "🔴 빨간불 — 비추천"}[a["verdict"]]
    out = [f"## {light}  ·  점수 {a['score']}/100", f"**장르:** {a['genre']}", "", f"**줄거리:** {a['summary']}", "",
           "**좋은 점**"] + [f"- {r}" for r in a["reasons"]] + ["", "**주의할 점**"] + [f"- {r}" for r in a["risks"]]
    out += ["", "**제목 아이디어**"] + [f"- {t}" for t in a["title_ideas"]]
    return "\n".join(out)


def do_analyze(name, progress=gr.Progress()):
    try:
        progress(0.3, desc="Claude가 영상을 분석하는 중")
        return analysis_md(pl.analyze(name))
    except Exception as e:
        return err(e)


# ───────── ③ 대본 ─────────
def script_outputs(s):
    if not s:
        return "", "", [], [], ""
    lines = [[ln["i"], ln["speaker"], ln.get("original", ""), ln["translation"], ln["adapted"]] for ln in s["lines"]]
    narrs = [[n["after_i"], n["text"]] for n in s["narrations"]]
    chars = ", ".join(f"{c['name']}({'남' if c['gender'] == 'male' else '여'}·{c['age']}·{c['role']})" for c in s["characters"])
    return s["title"], s["hook_narration"], lines, narrs, f"등장인물: {chars}"


def do_script(name, progress=gr.Progress()):
    try:
        progress(0.3, desc="Claude가 한국식으로 각색하는 중 (1~2분)")
        s = pl.generate_script(name)
        return ("✅ 대본이 나왔어요. 표에서 바로 고칠 수 있고, 고친 뒤 [수정 저장]을 누르세요.",
                *script_outputs(s), *voice_outputs(name))
    except Exception as e:
        return (err(e), *script_outputs(None), *voice_outputs(name))


def save_script(name, title, hook, lines, narrs):
    try:
        d = pl.project_dir(name)
        s = pl.jload(d, "script.json")
        by_i = {int(r[0]): r for r in lines if str(r[0]).strip() != ""}
        for ln in s["lines"]:
            r = by_i.get(ln["i"])
            if r:
                ln["speaker"], ln["adapted"] = str(r[1]).strip(), str(r[4]).strip()
        s["title"], s["hook_narration"] = title, hook
        s["narrations"] = [{"after_i": int(r[0]), "text": str(r[1]).strip()}
                           for r in narrs if str(r[0]).strip() != "" and str(r[1]).strip()]
        pl.jsave(d, "script.json", s)
        # 새로 생긴 화자는 해설 목소리로
        voices = pl.jload(d, "voices.json", {})
        for ln in s["lines"]:
            voices.setdefault(ln["speaker"], voices.get(pl.NARRATOR, PRESETS[0]))
        pl.jsave(d, "voices.json", voices)
        return "✅ 저장했어요. 음성을 다시 만들어야 반영돼요.", *voice_outputs(name)
    except Exception as e:
        return err(e), *voice_outputs(name)


# ───────── ④ 음성 ─────────
def voice_outputs(name):
    voices = pl.jload(pl.project_dir(name), "voices.json", {}) if name else {}
    roles = list(voices.items())[:ROLE_SLOTS]
    ups = []
    for k in range(ROLE_SLOTS):
        if k < len(roles):
            ups += [gr.update(value=roles[k][0], visible=True), gr.update(value=roles[k][1], visible=True)]
        else:
            ups += [gr.update(value="", visible=False), gr.update(visible=False)]
    for k in range(ROLE_SLOTS):
        ups.append(gr.update(visible=k < len(roles)))
    return ups


def do_voices(name, *vals, progress=gr.Progress()):
    try:
        d = pl.project_dir(name)
        voices = pl.jload(d, "voices.json", {})
        for k in range(ROLE_SLOTS):
            role, preset = vals[2 * k], vals[2 * k + 1]
            if role:
                voices[role] = preset
        pl.jsave(d, "voices.json", voices)
        n = pl.generate_voices(name, progress)
        return f"✅ 음성 {n}개를 만들었어요. ⑤ 영상 만들기로 가세요."
    except Exception as e:
        return err(e)


def do_preview(preset):
    try:
        return pl.preview_voice(preset)
    except Exception as e:
        gr.Warning(str(e))
        return None


# ───────── ⑤ 영상 ─────────
BGM = {"자동: 목소리만 빼고 배경음 살리기 (음성분리 설치 시)": "auto", "원본 소리를 작게 깔기": "low", "원본 소리 끄기": "mute"}


def do_render(name, bgm_label, vol, subs, title, speed, progress=gr.Progress()):
    try:
        r = pl.render_video(name, BGM[bgm_label], vol, subs, title, speed, progress)
        return f"✅ 완성! 길이 {r['duration']:.1f}초", r["video"], r["files"]
    except Exception as e:
        return err(e), None, None


# ───────── 화면 ─────────
CSS = """
.gradio-container {max-width: 1200px !important}
#brand h1 {color:#3ddc84; margin-bottom:0}
"""
FORCE_DARK = "() => { document.body.classList.add('dark'); }"

cfg = pl.load_config()
with gr.Blocks(title="숏드라마 스튜디오") as demo:
    gr.Markdown("# 🎬 숏드라마 스튜디오\n중국 숏드라마 → 한국어 각색 · AI 더빙 · 자막 쇼츠 자동 제작", elem_id="brand")
    project = gr.State("")
    with gr.Row():
        proj_pick = gr.Dropdown(pl.list_projects(), value=None, label="작업 중인 프로젝트 불러오기", scale=3)
        refresh = gr.Button("목록 새로고침", scale=1)

    with gr.Tabs():
        # ① 가져오기
        with gr.Tab("① 영상 가져오기"):
            with gr.Row():
                with gr.Column():
                    name_in = gr.Textbox(label="프로젝트 이름", placeholder="예: 아들내쫓는엄마_1화")
                    file_in = gr.File(label="영상 파일 올리기 (mp4 등)", type="filepath")
                    url_in = gr.Textbox(label="또는 영상 링크", placeholder="다운로드가 허용된 영상 링크")
                    asr = gr.Dropdown(["small", "medium", "large-v3"], value="small",
                                      label="받아쓰기 정확도 (클수록 정확하지만 느림)")
                    imp_btn = gr.Button("가져오기 + 중국어 받아쓰기", variant="primary")
                    imp_msg = gr.Markdown()
                with gr.Column():
                    seg_table = gr.Dataframe(headers=["번호", "시작", "끝", "중국어 대사"], interactive=False,
                                             label="받아쓴 대사", wrap=True, max_height=520)

        # ② 분석
        with gr.Tab("② 영상 분석"):
            gr.Markdown("Claude가 줄거리를 요약하고, 한국 쇼츠로 올렸을 때 반응이 좋을지 **초록불/빨간불**로 판정해요.")
            ana_btn = gr.Button("분석하기", variant="primary")
            ana_md = gr.Markdown()

        # ③ 대본
        with gr.Tab("③ 대본 생성"):
            scr_btn = gr.Button("한국식 각색 대본 만들기", variant="primary")
            scr_msg = gr.Markdown()
            chars_md = gr.Markdown()
            with gr.Row():
                title_in = gr.Textbox(label="화면 위 제목")
                hook_in = gr.Textbox(label="첫 3초 해설 (훅)")
            lines_df = gr.Dataframe(headers=["번호", "화자", "원문", "번역", "각색본"], interactive=True,
                                    label="원본 ↔ 각색본 (화자·각색본 칸을 고칠 수 있어요)", wrap=True,
                                    max_height=600, column_widths=["6%", "10%", "24%", "28%", "32%"])
            narr_df = gr.Dataframe(headers=["몇 번 대사 뒤", "중간 해설"], interactive=True,
                                   label="중간 해설 (화면을 멈추고 읽어요)", row_count=(1, "dynamic"))
            save_btn = gr.Button("수정 저장")

        # ④ 음성
        with gr.Tab("④ 음성 생성"):
            gr.Markdown("**역할별 보이스 배정** — 역할 성격에 맞춰 성우가 자동 배정되었어요. 드롭다운에서 바꿀 수 있어요.")
            role_boxes, voice_dds, prev_btns = [], [], []
            for k in range(ROLE_SLOTS):
                with gr.Row():
                    rb = gr.Textbox(show_label=False, interactive=False, visible=False, scale=2)
                    vdd = gr.Dropdown(PRESETS, show_label=False, visible=False, scale=4)
                    pb = gr.Button("▶ 미리듣기", scale=1, size="sm", visible=False)
                role_boxes.append(rb)
                voice_dds.append(vdd)
                prev_btns.append(pb)
            preview_audio = gr.Audio(label="미리듣기", type="filepath", autoplay=True)
            for vdd, pb in zip(voice_dds, prev_btns):
                pb.click(do_preview, vdd, preview_audio)
            voice_btn = gr.Button("음성 만들기", variant="primary")
            voice_msg = gr.Markdown()

        # ⑤ 영상
        with gr.Tab("⑤ 영상 만들기 · 다운로드"):
            with gr.Row():
                with gr.Column():
                    bgm = gr.Radio(list(BGM.keys()), value=list(BGM.keys())[0], label="배경음")
                    vol = gr.Slider(0, 1, 0.35, step=0.05, label="배경음 크기")
                    speed = gr.Slider(1.0, 2.0, 1.5, step=0.1, label="대사가 길 때 최대 빨리 읽기 배속")
                    subs = gr.Checkbox(True, label="자막 넣기")
                    title_chk = gr.Checkbox(True, label="위쪽에 제목 넣기")
                    render_btn = gr.Button("영상 만들기", variant="primary")
                    render_msg = gr.Markdown()
                with gr.Column():
                    video_out = gr.Video(label="완성 영상")
                    files_out = gr.File(label="파일 다운로드 (영상 MP4 · 음성 MP3 · 자막 SRT · 대본 DOCX)", file_count="multiple")

        # 설정
        with gr.Tab("⚙ 설정"):
            key_in = gr.Textbox(label="Claude API 키", type="password", value=mask(cfg.get("api_key")),
                                placeholder="sk-ant-...")
            cur = next((k for k, v in MODELS.items() if v == cfg.get("model")), list(MODELS)[0])
            model_in = gr.Radio(list(MODELS.keys()), value=cur, label="사용할 Claude 모델")
            set_btn = gr.Button("저장", variant="primary")
            set_msg = gr.Markdown()

    gr.Markdown("⚠️ 원작자의 허락 없이 남의 드라마를 올리면 저작권 신고·수익 정지 위험이 있어요. 권리를 확인한 영상만 쓰세요.")

    # ── 연결 ──
    voice_widgets = [w for pair in zip(role_boxes, voice_dds) for w in pair]
    voice_out = voice_widgets + prev_btns
    script_widgets = [title_in, hook_in, lines_df, narr_df, chars_md]

    set_btn.click(save_settings, [key_in, model_in], [set_msg, key_in])
    refresh.click(lambda: gr.update(choices=pl.list_projects()), None, proj_pick)

    imp_btn.click(do_import, [name_in, file_in, url_in, asr], [imp_msg, seg_table, proj_pick]) \
        .then(lambda n: n, name_in, project)
    proj_pick.input(load_project, proj_pick, [project, seg_table, ana_md, *script_widgets, *voice_out]) \
        .then(lambda n: n, proj_pick, name_in)

    ana_btn.click(do_analyze, project, ana_md)
    scr_btn.click(do_script, project, [scr_msg, *script_widgets, *voice_out])
    save_btn.click(save_script, [project, title_in, hook_in, lines_df, narr_df], [scr_msg, *voice_out])
    voice_btn.click(do_voices, [project, *voice_widgets], voice_msg)
    render_btn.click(do_render, [project, bgm, vol, subs, title_chk, speed], [render_msg, video_out, files_out])

if __name__ == "__main__":
    demo.queue().launch(inbrowser=True, theme=gr.themes.Soft(primary_hue="green"), css=CSS, js=FORCE_DARK,
                        allowed_paths=[str(pl.PROJECTS_DIR)])
