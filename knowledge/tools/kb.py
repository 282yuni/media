#!/usr/bin/env python3
"""노션 지식 데이터베이스 도구 (표준 라이브러리만 사용).

  python3 knowledge/tools/kb.py search 검색어 [검색어...]   관련 지식 찾기
  python3 knowledge/tools/kb.py list [--cat 분류번호]        지식 목록
  python3 knowledge/tools/kb.py check                        지식 파일 필수 항목 점검
  python3 knowledge/tools/kb.py ingest <노션 내보내기 폴더 또는 zip>
        원본을 raw/<시각>/ 에 그대로 보관하고, 페이지·첨부 목록과
        이전 버전 대비 추가·수정·삭제 내역을 sources/ 에 기록한다.
        기존 버전은 지우지 않는다.
"""
import sys, os, re, json, hashlib, shutil, zipfile, datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ITEMS, RAW, SRC = (os.path.join(ROOT, d) for d in ("items", "raw", "sources"))
CATS = {1:"업무 기본 지식",2:"전문 용어 및 개념",3:"업무 진행 절차",4:"실전 활용 방법",5:"고객 응대 및 상담 방법",
        6:"스크립트와 예시 문장",7:"성공 사례와 실패 사례",8:"주의사항 및 금지사항",9:"실무 팁과 노하우",10:"참고 자료와 출처"}
REQUIRED = ["id","title","category","keywords","source_page","source_location","version","updated"]

def parse(path):
    t = open(path, encoding="utf-8").read()
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", t, re.S)
    meta, body = {}, t
    if m:
        body = m.group(2)
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1); v = v.strip()
                if v.startswith("[") and v.endswith("]"):
                    v = [x.strip().strip("'\"") for x in v[1:-1].split(",") if x.strip()]
                meta[k.strip()] = v
    return meta, body

def items():
    for f in sorted(os.listdir(ITEMS)):
        if f.endswith(".md"):
            m, b = parse(os.path.join(ITEMS, f)); m["_file"] = f; yield m, b

def search(terms):
    terms = [t.lower() for t in terms]; hits = []
    for m, b in items():
        kw = " ".join(m.get("keywords") or []).lower(); title = str(m.get("title","")).lower(); body = b.lower()
        score = sum(5*(t in title) + 3*(t in kw) + body.count(t) for t in terms)
        if score and all(t in title+kw+body for t in terms): hits.append((score, m, b))
    if not hits: print("관련 지식 없음. (노션에 없는 내용일 수 있어요)"); return
    for s, m, b in sorted(hits, key=lambda x: -x[0])[:10]:
        core = re.search(r"## 핵심 내용\n+(.+)", b)
        print(f"[{s}] {m.get('title')}  ({CATS.get(int(m.get('category',0) or 0),'?')})")
        print(f"     핵심: {core.group(1).strip() if core else '-'}")
        print(f"     출처: {m.get('source_page')} / {m.get('source_location')}  파일: items/{m['_file']}\n")

def lst(cat=None):
    n = 0
    for m, _ in items():
        if cat and str(m.get("category")) != str(cat): continue
        n += 1; print(f"{m.get('id')}\t{CATS.get(int(m.get('category',0) or 0),'?')}\t{m.get('title')}")
    print(f"총 {n}개")

def check():
    bad = 0
    for m, b in items():
        miss = [k for k in REQUIRED if not m.get(k)]
        miss += [s for s in ("## 핵심 내용","## 상세 설명","## 실제 적용 방법","## 활용할 상황","## 관련 예시") if s not in b]
        if miss: bad += 1; print(f"{m['_file']}: 빠진 항목 {miss}")
    print("이상 없음" if not bad else f"{bad}개 파일 보완 필요")

def sha(p):
    h = hashlib.sha256(); h.update(open(p,"rb").read()); return h.hexdigest()[:16]

def ingest(src):
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S"); dest = os.path.join(RAW, stamp)
    if zipfile.is_zipfile(src):
        with zipfile.ZipFile(src) as z: z.extractall(dest)
    else: shutil.copytree(src, dest)
    inv = {}
    for d, _, fs in os.walk(dest):
        for f in fs:
            p = os.path.join(d, f); rel = os.path.relpath(p, dest)
            kind = "page" if f.endswith(".md") else "database" if f.endswith(".csv") else "attachment"
            inv[rel] = {"kind": kind, "sha": sha(p), "bytes": os.path.getsize(p)}
    os.makedirs(SRC, exist_ok=True)
    prev = sorted(x for x in os.listdir(SRC) if x.startswith("inventory-"))
    old = json.load(open(os.path.join(SRC, prev[-1]), encoding="utf-8"))["files"] if prev else {}
    json.dump({"snapshot": stamp, "files": inv}, open(os.path.join(SRC, f"inventory-{stamp}.json"),"w",encoding="utf-8"), ensure_ascii=False, indent=1)
    added = [k for k in inv if k not in old]; removed = [k for k in old if k not in inv]
    changed = [k for k in inv if k in old and inv[k]["sha"] != old[k]["sha"]]
    with open(os.path.join(SRC, "CHANGES.md"), "a", encoding="utf-8") as f:
        f.write(f"\n## {stamp} 수집\n- 페이지 {sum(v['kind']=='page' for v in inv.values())}, 데이터베이스 {sum(v['kind']=='database' for v in inv.values())}, 첨부 {sum(v['kind']=='attachment' for v in inv.values())}\n")
        for t, L in (("추가", added), ("수정", changed), ("삭제", removed)):
            f.write(f"- {t} {len(L)}건" + "".join(f"\n  - {x}" for x in L[:200]) + "\n")
    print(f"보관: raw/{stamp}/  추가 {len(added)} · 수정 {len(changed)} · 삭제 {len(removed)}  (sources/CHANGES.md)")

if __name__ == "__main__":
    a = sys.argv[1:]
    if not a: print(__doc__); sys.exit()
    if a[0] == "search" and a[1:]: search(a[1:])
    elif a[0] == "list": lst(a[a.index("--cat")+1] if "--cat" in a else None)
    elif a[0] == "check": check()
    elif a[0] == "ingest" and a[1:]: ingest(a[1])
    else: print(__doc__)
