# 노션 업무 지식 데이터베이스

노션 자료를 실제 업무에서 검색·인용하기 위한 저장소. 지식 1개 = `items/` 안의 마크다운 파일 1개.

## 폴더
- `items/` 지식 항목 (`TEMPLATE.md` 형식, 분류 1~10, 키워드, 원본 위치 필수)
- `raw/<시각>/` 노션 원본을 받은 그대로 보관. 지우거나 덮어쓰지 않는다
- `sources/COLLECTION_LOG.md` 무엇을 읽었고 무엇을 못 읽었는지
- `sources/inventory-*.json`, `sources/CHANGES.md` 수집할 때마다 페이지·첨부 목록과 변경 내역
- `tools/kb.py` 검색·목록·점검·수집

## 분류
1 업무 기본 지식 · 2 전문 용어 및 개념 · 3 업무 진행 절차 · 4 실전 활용 방법 · 5 고객 응대 및 상담 방법 · 6 스크립트와 예시 문장 · 7 성공 사례와 실패 사례 · 8 주의사항 및 금지사항 · 9 실무 팁과 노하우 · 10 참고 자료와 출처

## 쓰는 법
```
python3 knowledge/tools/kb.py search 가격 문의
python3 knowledge/tools/kb.py list --cat 6
python3 knowledge/tools/kb.py check
python3 knowledge/tools/kb.py ingest 노션내보내기.zip
```

## 업데이트 규칙
1. 새 노션 내보내기를 `ingest` 하면 원본이 새 시각 폴더에 따로 보관되고, 이전 대비 추가·수정·삭제 목록이 `sources/CHANGES.md`에 쌓인다.
2. 수정된 페이지에 연결된 지식만 다시 읽고 고친다. 고칠 때 `version`을 올리고 `## 수정 내역`에 한 줄 남긴다. 이전 내용은 수정 내역이나 `raw/`의 이전 스냅샷으로 남는다.
3. 자료끼리 내용이 다르면 하나를 고르지 않고 `conflicts`에 둘 다 적는다.
