# -*- coding: utf-8 -*-
"""떡상 레이더: 쇼츠·릴스·스레드·틱톡에서 조회수 터진 영상을 모아 보는 프로그램.

내 컴퓨터에서 돌아가는 작은 웹 서버입니다. 실행하면 브라우저가 열립니다.
파이썬 표준 기능만 씁니다 (영상 받기만 yt-dlp 사용).
"""
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
DB_PATH = os.path.join(DATA, "radar.db")
SETTINGS_PATH = os.path.join(DATA, "settings.json")
STATIC = os.path.join(BASE, "static")
PORT = int(os.environ.get("RADAR_PORT", "8765"))
KST = timezone(timedelta(hours=9))

PLATFORMS = ["youtube", "instagram", "threads", "tiktok"]

DEFAULT_SETTINGS = {
    "youtube_api_key": "",
    "days": 60,                 # 최근 며칠 안 영상
    "min_views": 1000000,       # 쇼츠레이더: 조회수 기준
    "small_channel_subs": 100000,  # 이 구독자 수 미만이면 '작은 채널'
    "auto_collect": True,
    "collect_time": "07:00",
    "foreign_regions": ["US", "JP", "VN"],
    "top10_days": 3,            # 떡상 TOP10: 며칠 안
    "top10_min_views": 100000,  # 떡상 TOP10: 몇 회 넘은 것
    "genres": {
        "예능·유머": "웃긴 shorts",
        "정보·꿀팁": "꿀팁 shorts",
        "먹방·요리": "먹방 shorts",
        "뷰티·패션": "뷰티 shorts",
        "동물": "강아지 고양이 shorts",
        "게임": "게임 shorts",
        "스포츠": "스포츠 shorts",
        "연예·드라마": "드라마 shorts",
        "경제·재테크": "재테크 shorts",
        "일상·브이로그": "브이로그 shorts",
        "음악·댄스": "챌린지 shorts",
        "사연·썰": "썰 shorts",
    },
    "last_collect": {},         # 플랫폼별 마지막 자동 수집 날짜
}

_lock = threading.Lock()
_status = {p: {"running": False, "message": "", "finished_at": None} for p in PLATFORMS}


# ---------------------------------------------------------------- 설정
def load_settings():
    os.makedirs(DATA, exist_ok=True)
    s = json.loads(json.dumps(DEFAULT_SETTINGS))
    if os.path.exists(SETTINGS_PATH):
        try:
            with open(SETTINGS_PATH, encoding="utf-8") as f:
                s.update(json.load(f))
        except Exception:
            pass
    return s


def save_settings(s):
    os.makedirs(DATA, exist_ok=True)
    tmp = SETTINGS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SETTINGS_PATH)


# ---------------------------------------------------------------- 저장소
def db():
    os.makedirs(DATA, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with db() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS items (
              platform TEXT NOT NULL,
              id TEXT NOT NULL,
              url TEXT,
              title TEXT,
              text TEXT,
              channel TEXT,
              channel_id TEXT,
              subs INTEGER,
              views INTEGER,
              likes INTEGER,
              comments INTEGER,
              published TEXT,
              duration INTEGER,
              thumb TEXT,
              genre TEXT,
              form TEXT,
              region TEXT,
              tags TEXT,
              first_seen TEXT,
              updated TEXT,
              saved INTEGER DEFAULT 0,
              trashed INTEGER DEFAULT 0,
              manual INTEGER DEFAULT 0,
              note TEXT,
              PRIMARY KEY (platform, id)
            );
            CREATE TABLE IF NOT EXISTS snaps (
              platform TEXT, id TEXT, ts TEXT, views INTEGER
            );
            CREATE INDEX IF NOT EXISTS snaps_idx ON snaps(platform, id, ts);
            """
        )


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def upsert(con, it):
    """한 항목 저장. 처음 본 날짜와 참고함 표시는 유지합니다."""
    ts = now_iso()
    row = con.execute(
        "SELECT first_seen FROM items WHERE platform=? AND id=?", (it["platform"], it["id"])
    ).fetchone()
    fields = ["url", "title", "text", "channel", "channel_id", "subs", "views", "likes",
              "comments", "published", "duration", "thumb", "genre", "form", "region", "tags"]
    if row:
        sets = ", ".join(f"{k}=COALESCE(?, {k})" for k in fields)
        con.execute(
            f"UPDATE items SET {sets}, updated=? WHERE platform=? AND id=?",
            [it.get(k) for k in fields] + [ts, it["platform"], it["id"]],
        )
    else:
        cols = ["platform", "id"] + fields + ["first_seen", "updated", "manual", "note"]
        vals = [it["platform"], it["id"]] + [it.get(k) for k in fields] + [
            ts, ts, it.get("manual", 0), it.get("note")]
        con.execute(
            f"INSERT INTO items ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", vals
        )
    if it.get("views") is not None:
        con.execute("INSERT INTO snaps VALUES (?,?,?,?)", (it["platform"], it["id"], ts, it["views"]))


# ---------------------------------------------------------------- 유튜브 수집 (공식 데이터 API)
YT = "https://www.googleapis.com/youtube/v3/"


def yt_get(endpoint, params, key):
    params = dict(params, key=key)
    url = YT + endpoint + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "radar/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            reason = json.loads(body)["error"]["errors"][0]["reason"]
        except Exception:
            reason = body[:200]
        if reason == "quotaExceeded":
            raise RuntimeError("오늘 유튜브 조회 한도를 다 썼습니다. 내일 다시 수집됩니다.")
        if reason in ("keyInvalid", "badRequest") and "key" in body.lower():
            raise RuntimeError("유튜브 데이터 열쇠가 맞지 않습니다. 설정에서 다시 넣어 주세요.")
        raise RuntimeError(f"유튜브 응답 오류: {reason}")


def parse_duration(iso):
    m = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return None
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def collect_youtube(settings, report):
    key = (settings.get("youtube_api_key") or "").strip()
    if not key:
        raise RuntimeError("설정에서 유튜브 데이터 열쇠를 먼저 넣어 주세요.")
    after = (datetime.now(timezone.utc) - timedelta(days=int(settings["days"]))).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    found = {}  # id -> (genre, region, kind)

    def search(q, region, lang, duration, genre, kind):
        params = {"part": "id", "type": "video", "order": "viewCount", "maxResults": 50,
                  "publishedAfter": after, "regionCode": region, "videoDuration": duration}
        if q:
            params["q"] = q
        if lang:
            params["relevanceLanguage"] = lang
        res = yt_get("search", params, key)
        for x in res.get("items", []):
            vid = x["id"].get("videoId")
            if vid and vid not in found:
                found[vid] = (genre, region, kind)

    genres = settings["genres"]
    for i, (genre, q) in enumerate(genres.items(), 1):
        report(f"쇼츠 찾는 중 ({i}/{len(genres)}) {genre}")
        search(q, "KR", "ko", "short", genre, "shorts")
    report("롱폼 찾는 중")
    search("", "KR", "ko", "medium", "전체", "long")
    search("", "KR", "ko", "long", "전체", "long")
    for c in settings.get("foreign_regions", []):
        report(f"해외 쇼츠 찾는 중 ({c})")
        search("shorts", c, None, "short", "해외", "foreign")

    # 인기 급상승(무료에 가까운 조회)도 함께
    try:
        res = yt_get("videos", {"part": "id", "chart": "mostPopular", "regionCode": "KR",
                                "maxResults": 50}, key)
        for x in res.get("items", []):
            found.setdefault(x["id"], ("전체", "KR", None))
    except RuntimeError:
        pass

    report(f"영상 {len(found)}개 조회수 확인 중")
    ids = list(found)
    videos = []
    for i in range(0, len(ids), 50):
        res = yt_get("videos", {"part": "snippet,statistics,contentDetails",
                                "id": ",".join(ids[i:i + 50])}, key)
        videos.extend(res.get("items", []))

    chan_ids = list({v["snippet"]["channelId"] for v in videos})
    subs = {}
    for i in range(0, len(chan_ids), 50):
        res = yt_get("channels", {"part": "statistics", "id": ",".join(chan_ids[i:i + 50])}, key)
        for c in res.get("items", []):
            st = c.get("statistics", {})
            subs[c["id"]] = None if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount", 0))

    min_views = int(settings["min_views"])
    kept = 0
    with db() as con:
        for v in videos:
            sn, st = v["snippet"], v.get("statistics", {})
            views = int(st.get("viewCount", 0))
            if views < min_views:
                continue
            dur = parse_duration(v.get("contentDetails", {}).get("duration"))
            genre, region, kind = found.get(v["id"], ("전체", "KR", None))
            if kind == "foreign":
                form = "foreign"
            elif dur is not None and dur <= 180:
                form = "shorts"
            else:
                form = "long"
            th = sn.get("thumbnails", {})
            thumb = (th.get("high") or th.get("medium") or th.get("default") or {}).get("url")
            upsert(con, {
                "platform": "youtube", "id": v["id"],
                "url": f"https://www.youtube.com/watch?v={v['id']}",
                "title": sn.get("title"), "text": sn.get("description", "")[:500],
                "channel": sn.get("channelTitle"), "channel_id": sn.get("channelId"),
                "subs": subs.get(sn.get("channelId")), "views": views,
                "likes": int(st["likeCount"]) if "likeCount" in st else None,
                "comments": int(st["commentCount"]) if "commentCount" in st else None,
                "published": sn.get("publishedAt"), "duration": dur, "thumb": thumb,
                "genre": genre, "form": form, "region": "KR" if form != "foreign" else region,
                "tags": json.dumps(sn.get("tags", [])[:15], ensure_ascii=False),
            })
            kept += 1
    return f"조회수 {min_views:,} 이상 영상 {kept}개를 모았습니다."


def collect_platform(platform):
    settings = load_settings()
    st = _status[platform]
    with _lock:
        if st["running"]:
            return False
        st.update(running=True, message="수집 시작")

    def report(msg):
        st["message"] = msg

    def run():
        try:
            if platform == "youtube":
                msg = collect_youtube(settings, report)
            else:
                msg = ("이 레이더는 자동 수집 연결 전입니다. "
                       "'직접 발견한 것 추가'로 넣은 항목만 보입니다.")
            st["message"] = msg
            s = load_settings()
            s.setdefault("last_collect", {})[platform] = datetime.now(KST).strftime("%Y-%m-%d")
            save_settings(s)
        except Exception as e:  # noqa: BLE001
            st["message"] = f"수집 실패: {e}"
            traceback.print_exc()
        finally:
            st["running"] = False
            st["finished_at"] = now_iso()

    threading.Thread(target=run, daemon=True).start()
    return True


# ---------------------------------------------------------------- 자동 수집 (매일 정해진 시각, 놓치면 켤 때)
def scheduler():
    while True:
        try:
            s = load_settings()
            if s.get("auto_collect") and s.get("youtube_api_key"):
                now = datetime.now(KST)
                hh, mm = (int(x) for x in s.get("collect_time", "07:00").split(":"))
                due = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
                today = now.strftime("%Y-%m-%d")
                if now >= due and s.get("last_collect", {}).get("youtube") != today:
                    collect_platform("youtube")
        except Exception:
            traceback.print_exc()
        time.sleep(60)


# ---------------------------------------------------------------- 조회
def to_dt(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def enrich(row, settings, rising=None):
    d = dict(row)
    now = datetime.now(timezone.utc)
    pub = to_dt(d.get("published"))
    hours = max((now - pub).total_seconds() / 3600, 1) if pub else None
    d["hours"] = round(hours, 1) if hours else None
    d["per_hour"] = int(d["views"] / hours) if hours and d.get("views") else None
    d["multiple"] = round(d["views"] / d["subs"], 1) if d.get("subs") and d.get("views") else None
    d["small"] = bool(d.get("subs") is not None and d["subs"] < int(settings["small_channel_subs"]))
    d["tags"] = json.loads(d["tags"]) if d.get("tags") else []
    d["rising"] = (rising or {}).get(d["id"])
    return d


def rising_map(con, platform):
    """최근 두 번 수집 사이에 조회수가 얼마나 늘었는지."""
    out = {}
    rows = con.execute(
        "SELECT id, ts, views FROM snaps WHERE platform=? ORDER BY id, ts DESC", (platform,)
    ).fetchall()
    last = {}
    for r in rows:
        if r["id"] not in last:
            last[r["id"]] = [r["views"]]
        elif len(last[r["id"]]) == 1:
            last[r["id"]].append(r["views"])
    for k, v in last.items():
        if len(v) == 2 and v[0] > v[1]:
            out[k] = v[0] - v[1]
    return out


def today_start_utc():
    n = datetime.now(KST)
    return n.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat(
        timespec="seconds")


SORTS = {
    "views": lambda d: d.get("views") or 0,
    "multiple": lambda d: d.get("multiple") or 0,
    "per_hour": lambda d: d.get("per_hour") or 0,
    "recent": lambda d: d.get("published") or "",
    "comments": lambda d: d.get("comments") or 0,
    "likes": lambda d: d.get("likes") or 0,
    "rising": lambda d: d.get("rising") or 0,
}


def query_items(q):
    s = load_settings()
    platform = q.get("platform", "youtube")
    tab = q.get("tab", "today")
    with db() as con:
        rising = rising_map(con, platform)
        where, args = ["platform=?"], [platform]
        if tab == "trash":
            where.append("trashed=1")
        else:
            where.append("trashed=0")
        if tab == "saved":
            where.append("saved=1")
        if tab == "today" or q.get("view") == "new":
            where.append("first_seen>=?")
            args.append(today_start_utc())
        form = q.get("form", "all")
        if form != "all":
            where.append("form=?")
            args.append(form)
        region = q.get("region", "all")
        if region == "KR":
            where.append("region='KR'")
        elif region == "foreign":
            where.append("region<>'KR'")
        genre = q.get("genre", "전체")
        if genre and genre != "전체":
            where.append("genre=?")
            args.append(genre)
        if q.get("channel"):
            where.append("channel_id=?")
            args.append(q["channel"])
        if q.get("q"):
            where.append("(title LIKE ? OR text LIKE ? OR channel LIKE ?)")
            args += [f"%{q['q']}%"] * 3
        rows = con.execute(f"SELECT * FROM items WHERE {' AND '.join(where)}", args).fetchall()
    items = [enrich(r, s, rising) for r in rows]
    if q.get("small") == "1":
        items = [d for d in items if d["small"]]
    items.sort(key=SORTS.get(q.get("sort", "views"), SORTS["views"]), reverse=True)
    return items[: int(q.get("limit", 600))]


def stats(platform):
    s = load_settings()
    with db() as con:
        total = con.execute("SELECT COUNT(*) FROM items WHERE platform=? AND trashed=0",
                            (platform,)).fetchone()[0]
        new = con.execute("SELECT COUNT(*) FROM items WHERE platform=? AND trashed=0 AND first_seen>=?",
                          (platform, today_start_utc())).fetchone()[0]
        chans = con.execute(
            "SELECT COUNT(DISTINCT COALESCE(channel_id, channel)) FROM items WHERE platform=? AND trashed=0",
            (platform,)).fetchone()[0]
        small = con.execute(
            "SELECT COUNT(*) FROM items WHERE platform=? AND trashed=0 AND subs IS NOT NULL AND subs<?",
            (platform, int(s["small_channel_subs"]))).fetchone()[0]
        last = con.execute("SELECT MAX(updated) FROM items WHERE platform=?", (platform,)).fetchone()[0]
        rising = rising_map(con, platform)
        top = None
        if rising:
            rid = max(rising, key=rising.get)
            r = con.execute("SELECT title FROM items WHERE platform=? AND id=?", (platform, rid)).fetchone()
            if r:
                top = {"id": rid, "title": r["title"], "gain": rising[rid]}
    return {"total": total, "new": new, "channels": chans, "small": small,
            "small_pct": round(small * 100 / total) if total else 0, "updated": last,
            "rising_top": top, "status": _status[platform], "settings": {
                "days": s["days"], "min_views": s["min_views"], "collect_time": s["collect_time"],
                "auto_collect": s["auto_collect"], "has_key": bool(s.get("youtube_api_key")),
                "top10_days": s["top10_days"], "top10_min_views": s["top10_min_views"],
                "genres": list(s["genres"].keys())}}


def top10(platform):
    s = load_settings()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=int(s["top10_days"]))).isoformat()
    with db() as con:
        rows = con.execute(
            "SELECT * FROM items WHERE platform=? AND trashed=0 AND published>=? AND views>=?",
            (platform, cutoff, int(s["top10_min_views"]))).fetchall()
        rising = rising_map(con, platform)
    items = [enrich(r, s, rising) for r in rows]
    # 반응 점수: 시간당 조회수 × (작은 채널일수록 가산)
    for d in items:
        mult = min(d.get("multiple") or 1, 50)
        d["score"] = (d.get("per_hour") or 0) * (1 + mult / 10)
    items.sort(key=lambda d: d["score"], reverse=True)
    return items[:10]


STOP = set("""shorts short 쇼츠 그리고 하는 있는 없는 이런 저런 그냥 진짜 너무 정말 오늘 이거 저거 그거
            에서 으로 하고 해서 the a an of to in and for on with is are you my your 영상 유튜브""".split())


def report(platform):
    s = load_settings()
    with db() as con:
        rows = con.execute("SELECT * FROM items WHERE platform=? AND trashed=0 AND first_seen>=?",
                           (platform, today_start_utc())).fetchall()
        basis = "오늘 새로 들어온"
        if len(rows) < 5:
            rows = con.execute("SELECT * FROM items WHERE platform=? AND trashed=0", (platform,)).fetchall()
            basis = "기간 안 전체"
    items = [enrich(r, s) for r in rows]
    n = len(items)
    if not n:
        return {"basis": basis, "count": 0, "points": ["아직 모인 영상이 없습니다. '지금 수집'을 눌러 주세요."]}

    words = Counter()
    for d in items:
        for w in re.findall(r"[가-힣A-Za-z0-9]{2,}", (d.get("title") or "") + " " + " ".join(d["tags"])):
            w = w.lower()
            if w not in STOP and not w.isdigit():
                words[w] += 1
    pat = {
        "숫자가 들어간 제목": sum(bool(re.search(r"\d", d.get("title") or "")) for d in items),
        "질문형 제목(?)": sum("?" in (d.get("title") or "") for d in items),
        "느낌표(!)": sum("!" in (d.get("title") or "") for d in items),
        "괄호·따옴표 강조": sum(bool(re.search(r"[\[\]【】'\"“”‘’]", d.get("title") or "")) for d in items),
        "이모지 사용": sum(bool(re.search(r"[\U0001F300-\U0001FAFF]", d.get("title") or "")) for d in items),
    }
    durs = [d["duration"] for d in items if d.get("duration")]
    hours = Counter()
    for d in items:
        p = to_dt(d.get("published"))
        if p:
            hours[p.astimezone(KST).hour] += 1
    by_genre = defaultdict(list)
    for d in items:
        by_genre[d.get("genre") or "기타"].append(d)
    genre_rows = []
    for g, lst in by_genre.items():
        mults = [x["multiple"] for x in lst if x.get("multiple")]
        genre_rows.append({"genre": g, "count": len(lst),
                           "avg_views": int(sum(x.get("views") or 0 for x in lst) / len(lst)),
                           "avg_multiple": round(sum(mults) / len(mults), 1) if mults else None})
    genre_rows.sort(key=lambda r: r["count"], reverse=True)
    small = [d for d in items if d["small"]]
    chans = Counter(d.get("channel") for d in items if d.get("channel"))

    points = []
    if genre_rows:
        g = genre_rows[0]
        points.append(f"가장 많이 터진 분야는 '{g['genre']}' ({g['count']}개, 평균 조회수 {g['avg_views']:,}회)입니다.")
    if durs:
        avg = sum(durs) / len(durs)
        short_share = round(sum(1 for x in durs if x <= 30) * 100 / len(durs))
        points.append(f"평균 길이는 {avg:.0f}초이고, 30초 이하 영상이 {short_share}%입니다.")
    top_pat = max(pat.items(), key=lambda kv: kv[1])
    if top_pat[1]:
        points.append(f"제목 패턴은 '{top_pat[0]}'이 {round(top_pat[1] * 100 / n)}%로 가장 많습니다.")
    if words:
        points.append("자주 나온 단어: " + ", ".join(w for w, _ in words.most_common(8)))
    if small:
        points.append(f"작은 채널 영상이 {len(small)}개({round(len(small) * 100 / n)}%)입니다. "
                      "채널 힘이 아니라 영상 힘으로 터진 것들이라 따라 하기 좋습니다.")
    if hours:
        h = hours.most_common(1)[0][0]
        points.append(f"올린 시각은 {h}시대가 가장 많습니다.")
    rep = [c for c, k in chans.most_common(3) if k >= 2]
    if rep:
        points.append("여러 개가 함께 터진 채널: " + ", ".join(rep))

    return {"basis": basis, "count": n, "points": points, "genres": genre_rows,
            "patterns": [{"name": k, "count": v, "pct": round(v * 100 / n)} for k, v in pat.items()],
            "words": [{"word": w, "count": c} for w, c in words.most_common(20)],
            "hours": [{"hour": h, "count": hours.get(h, 0)} for h in range(24)],
            "avg_duration": round(sum(durs) / len(durs)) if durs else None,
            "small_count": len(small)}


def channels(platform):
    s = load_settings()
    with db() as con:
        rows = con.execute(
            """SELECT COALESCE(channel_id, channel) AS cid, channel, MAX(subs) AS subs, COUNT(*) AS n,
                      SUM(views) AS total, MAX(views) AS best
               FROM items WHERE platform=? AND trashed=0 GROUP BY cid ORDER BY n DESC, total DESC""",
            (platform,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["small"] = d["subs"] is not None and d["subs"] < int(s["small_channel_subs"])
        out.append(d)
    return out


# ---------------------------------------------------------------- 직접 추가 (릴스·스레드·틱톡 포함)
def detect_platform(url):
    u = url.lower()
    if "youtube.com" in u or "youtu.be" in u:
        return "youtube"
    if "instagram.com" in u:
        return "instagram"
    if "threads.net" in u or "threads.com" in u:
        return "threads"
    if "tiktok.com" in u:
        return "tiktok"
    return None


def id_from_url(platform, url):
    pats = {
        "youtube": r"(?:v=|youtu\.be/|shorts/)([\w-]{11})",
        "instagram": r"/(?:reel|reels|p)/([\w-]+)",
        "threads": r"/post/([\w-]+)",
        "tiktok": r"/video/(\d+)",
    }
    m = re.search(pats[platform], url)
    return m.group(1) if m else re.sub(r"\W+", "_", url)[-40:]


def num(v):
    if v in (None, ""):
        return None
    v = str(v).replace(",", "").strip()
    mult = 1
    for suf, m in (("만", 10000), ("천", 1000), ("k", 1000), ("m", 1000000)):
        if v.lower().endswith(suf):
            v, mult = v[: -len(suf)], m
    try:
        return int(float(v) * mult)
    except ValueError:
        return None


def add_manual(body):
    url = (body.get("url") or "").strip()
    platform = body.get("platform") or detect_platform(url)
    if platform not in PLATFORMS:
        raise ValueError("유튜브, 인스타그램, 스레드, 틱톡 주소만 넣을 수 있습니다.")
    it = {
        "platform": platform, "id": id_from_url(platform, url), "url": url,
        "title": body.get("title") or body.get("text", "")[:60] or url,
        "text": body.get("text"), "channel": body.get("channel"),
        "subs": num(body.get("subs")), "views": num(body.get("views")),
        "likes": num(body.get("likes")), "comments": num(body.get("comments")),
        "published": body.get("published") or now_iso(), "genre": body.get("genre") or "직접 추가",
        "form": "shorts", "region": body.get("region") or "KR", "manual": 1, "note": body.get("note"),
    }
    with db() as con:
        upsert(con, it)
    return it


def set_flag(platform, item_id, field, value):
    if field not in ("saved", "trashed"):
        raise ValueError("bad field")
    with db() as con:
        con.execute(f"UPDATE items SET {field}=? WHERE platform=? AND id=?", (int(value), platform, item_id))


def download(platform, item_id):
    with db() as con:
        r = con.execute("SELECT url FROM items WHERE platform=? AND id=?", (platform, item_id)).fetchone()
    if not r:
        raise ValueError("영상을 찾을 수 없습니다.")
    dest = os.path.join(os.path.expanduser("~"), "Downloads", "떡상레이더")
    os.makedirs(dest, exist_ok=True)
    exe = [sys.executable, "-m", "yt_dlp"]
    cmd = exe + ["-o", os.path.join(dest, "%(uploader)s_%(id)s.%(ext)s"),
                 "-f", "mp4/best", "--no-playlist", r["url"]]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise RuntimeError("받기에 실패했습니다: " + (p.stderr.strip().splitlines() or ["알 수 없는 오류"])[-1])
    return dest


# ---------------------------------------------------------------- 웹 서버
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        p = q.get("platform", "youtube")
        try:
            if u.path in ("/", "/index.html"):
                with open(os.path.join(STATIC, "index.html"), "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            elif u.path == "/api/items":
                self.send_json(query_items(q))
            elif u.path == "/api/stats":
                self.send_json(stats(p))
            elif u.path == "/api/top10":
                self.send_json(top10(p))
            elif u.path == "/api/report":
                self.send_json(report(p))
            elif u.path == "/api/channels":
                self.send_json(channels(p))
            elif u.path == "/api/settings":
                s = load_settings()
                s["youtube_api_key"] = "●●●●" + s["youtube_api_key"][-4:] if s.get("youtube_api_key") else ""
                self.send_json(s)
            else:
                self.send_json({"error": "없는 주소"}, 404)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self.send_json({"error": str(e)}, 500)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        try:
            b = self.body()
            if u.path == "/api/collect":
                started = collect_platform(b.get("platform", "youtube"))
                self.send_json({"started": started})
            elif u.path == "/api/flag":
                set_flag(b["platform"], b["id"], b["field"], b["value"])
                self.send_json({"ok": True})
            elif u.path == "/api/add":
                self.send_json(add_manual(b))
            elif u.path == "/api/download":
                self.send_json({"folder": download(b["platform"], b["id"])})
            elif u.path == "/api/settings":
                s = load_settings()
                for k, v in b.items():
                    if k == "youtube_api_key" and (not v or v.startswith("●")):
                        continue
                    if k in DEFAULT_SETTINGS:
                        s[k] = v
                save_settings(s)
                self.send_json({"ok": True})
            else:
                self.send_json({"error": "없는 주소"}, 404)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self.send_json({"error": str(e)}, 400)


def main():
    init_db()
    threading.Thread(target=scheduler, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://127.0.0.1:{PORT}/"
    print(f"떡상 레이더가 켜졌습니다: {url}")
    print("이 창을 닫으면 프로그램이 꺼집니다.")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    srv.serve_forever()


if __name__ == "__main__":
    main()
