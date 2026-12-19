#!/usr/bin/env python3
"""sb get <ID> [<ID> ...] [--json] — 관측(기억) 본문을 읽는다. 읽기 전용.

자동 주입([세컨브레인 회수])의 ID 를 셸에서 바로 펼치기 위한 명령이다. get_observations(MCP)와 같은 내용이지만
지연 로드 도구를 불러오는 단계 없이 어느 에이전트(Claude Code·Codex·opencode)에서나 쓸 수 있다.
ID 는 '#123', '123,456' 꼴도 받는다. 한 번에 최대 MAX_IDS 개.
"""
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sb_config  # noqa: E402

MAX_IDS = 10
BODY_MAX = 4000


def parse_ids(args):
    ids = []
    for a in args:
        for part in re.split(r"[,\s]+", a.strip()):
            part = part.lstrip("#")
            if not part:
                continue
            if not part.isdigit():
                raise ValueError(part)
            if int(part) not in ids:
                ids.append(int(part))
    return ids[:MAX_IDS]


def _facts(raw):
    try:
        v = json.loads(raw) if raw else None
    except ValueError:
        return [raw] if raw else []
    return [str(x) for x in v] if isinstance(v, list) else ([str(v)] if v else [])


def fetch(ids):
    db = os.environ.get("SB_CLAUDE_MEM_DB") or sb_config.claude_mem_db()
    con = sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True, timeout=3)  # 경로의 #·?·% 도 안전하게
    try:
        rows = con.execute("SELECT id, created_at, project, type, title, subtitle, facts, narrative, text "
                           "FROM observations WHERE id IN (%s)" % ",".join("?" * len(ids)), ids).fetchall()
    finally:
        con.close()
    by_id = {}
    for oid, created, project, kind, title, subtitle, facts, narrative, text in rows:
        by_id[oid] = {"id": oid, "date": (created or "")[:10], "project": project or "", "type": kind or "",
                      "title": title or "", "subtitle": subtitle or "", "facts": _facts(facts),
                      "narrative": (narrative or text or "")[:BODY_MAX]}
    return [by_id.get(i) or {"id": i, "missing": True} for i in ids]


def render(rec):
    if rec.get("missing"):
        return "#%d — 없는 ID(지워졌거나 다른 기기 기록)" % rec["id"]
    lines = ["#%d %s %s [%s] %s" % (rec["id"], rec["date"], rec["project"], rec["type"], rec["title"])]
    if rec["subtitle"]:
        lines.append("  " + rec["subtitle"])
    lines += ["  - " + f for f in rec["facts"]]
    if rec["narrative"]:
        lines.append("  " + re.sub(r"\s+", " ", rec["narrative"]).strip())
    return "\n".join(lines)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):   # 윈도우 cp949 파이프에서도 한국어가 깨지지 않게(다른 sb 명령과 같은 방식)
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    argv = sys.argv[1:] if argv is None else argv
    as_json = "--json" in argv
    args = [a for a in argv if a != "--json"]
    try:
        ids = parse_ids(args)
    except ValueError as e:
        sys.stderr.write("sb get: ID 는 숫자여야 한다: %s\n" % e)
        return 2
    if not ids:
        sys.stderr.write("usage: sb get <ID> [<ID> ...] [--json]\n")
        return 2
    try:
        recs = fetch(ids)
    except sqlite3.Error as e:
        sys.stderr.write("sb get: 기록 DB 를 읽지 못했다: %s\n" % type(e).__name__)
        return 1
    print(json.dumps(recs, ensure_ascii=False) if as_json else "\n\n".join(render(r) for r in recs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
