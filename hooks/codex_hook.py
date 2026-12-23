#!/usr/bin/env python3
"""Codex → claude-mem 캡처 중계 훅 (자동화 세션 제외).

claude-mem Codex 플러그인의 훅은 명령을 바꿀 수 없어 `codex exec` 자동화 세션까지 전부 캡처한다
(실측: 14일간 Codex 세션 623개 중 515개가 exec). 그래서 플러그인 훅은 끄고, 이 스크립트가
같은 claude-mem 명령(`hook codex <event>`)을 대신 부르되 자동화 세션은 건너뛴다.

  codex_hook.py context|session-init|file-context|observation|summarize

자동화 판정(하나라도 참이면 건너뜀):
  1) 환경변수 CLAUDE_MEM_INTERNAL=1 또는 SB_CODEX_SKIP=1
  2) transcript_path 가 없음(ephemeral/원격 세션)
  3) transcript 첫 줄 session_meta.payload.originator == "codex_exec"
SB_CODEX_CAPTURE_EXEC=1 이면 exec 도 캡처한다(브리핑·회수 주입까지 — 시험용).
<SB_HOME>/config/codex.json 의 {"capture_exec": true} 는 기록만 켠다: exec 세션의 프롬프트·도구 사용·요약은
claude-mem 에 남기고, 세션 브리핑·claude-mem 컨텍스트·회수 주입은 지금처럼 넣지 않는다.
판정은 session_id 별로 캐시한다.
항상 exit 0 (중계 대상의 실패도 세션을 막지 않는다).
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

EVENTS = ('context', 'session-init', 'file-context', 'observation', 'summarize')
CACHE = Path(tempfile.gettempdir()) / 'sb-codex-hook'
# 기록 이벤트. 'context'(세션 브리핑)와 'file-context'(파일 읽기 전 맥락)는 주입이라 자동화 세션에는 돌리지 않는다.
CAPTURE_EVENTS = ('session-init', 'observation', 'summarize')


def _config_path() -> Path:
    return Path(os.environ.get('SB_HOME') or '~/.secondbrain').expanduser() / 'config' / 'codex.json'


def capture_exec_configured() -> bool:
    """설정 파일로 exec 자동화 세션 기록을 켰는가(읽기 실패는 꺼짐)."""
    try:
        return json.loads(_config_path().read_text(encoding='utf-8')).get('capture_exec') is True
    except (OSError, ValueError, AttributeError):
        return False


def is_automation(payload: dict, capture: bool = False) -> bool:
    """자동화(건너뛸) 세션인가. capture=True 는 기록 이벤트 — 설정으로 exec 기록을 켰으면 자동화도 받는다."""
    if os.environ.get('SB_CODEX_CAPTURE_EXEC') == '1':
        return False
    if capture and os.environ.get('CLAUDE_MEM_INTERNAL') != '1' and os.environ.get('SB_CODEX_SKIP') != '1' \
            and capture_exec_configured():
        return False
    if os.environ.get('CLAUDE_MEM_INTERNAL') == '1' or os.environ.get('SB_CODEX_SKIP') == '1':
        return True
    return classify(payload) == 'automation'


def classify(payload: dict) -> str:
    """세션 로그로 본 세션 종류 — 'automation'(codex exec) | 'interactive' | 'unknown'(로그가 아직 없거나 첫 줄이 덜 쓰였다).
    확정된 판정만 session_id 별로 캐시한다. 세션 로그 경로가 아예 없는 실행은 자동화로 본다(캐시하지 않음)."""
    sid = re.sub(r'[^\w-]', '_', str(payload.get('session_id') or ''))
    cached = CACHE / (sid + '.json') if sid else None
    if cached and cached.exists():
        try:
            return 'automation' if json.loads(cached.read_text(encoding='utf-8'))['automation'] else 'interactive'
        except (OSError, ValueError, KeyError):
            pass
    tp = payload.get('transcript_path')
    if not tp:
        return 'automation'
    try:
        with open(tp, encoding='utf-8') as fh:
            first = json.loads(fh.readline() or '{}')
        originator = str((first.get('payload') or {}).get('originator') or '')
    except (OSError, ValueError, AttributeError):
        originator = ''
    if not originator:
        return 'unknown'   # is_automation 은 대화형으로 간주한다 — 캐시하지 않고 다음 이벤트에서 다시 판정
    automation = originator == 'codex_exec'
    if cached:
        try:
            CACHE.mkdir(parents=True, exist_ok=True)
            cached.write_text(json.dumps({'automation': automation}), encoding='utf-8')
        except OSError:
            pass
    return 'automation' if automation else 'interactive'


def _ver(p: Path):
    parts = re.findall(r'\d+', p.name)
    return tuple(int(x) for x in parts[:3]) if parts else (0,)


def plugin_root():
    """claude-mem 스크립트 위치: Codex 플러그인 캐시 → Claude 플러그인 캐시 → 마켓 클론."""
    home = Path.home()
    cands = []
    for base in (home / '.codex/plugins/cache/claude-mem-local/claude-mem',
                 home / '.claude/plugins/cache/thedotmack/claude-mem'):
        if base.is_dir():
            cands += sorted((d for d in base.iterdir() if d.is_dir() and d.name[:1].isdigit()
                             and not (d / '.orphaned_at').exists()), key=_ver, reverse=True)
    cands += [home / '.claude/plugins/marketplaces/thedotmack/plugin']
    for c in cands:
        root = c / 'plugin' if (c / 'plugin' / 'scripts').is_dir() else c
        if (root / 'scripts' / 'bun-runner.js').exists() and (root / 'scripts' / 'worker-service.cjs').exists():
            return root
    return None


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in EVENTS:
        return
    event = sys.argv[1]
    raw = sys.stdin.buffer.read()
    try:
        payload = json.loads(raw.decode('utf-8') or '{}')
    except ValueError:
        payload = {}
    capture = event in CAPTURE_EVENTS
    if is_automation(payload, capture=capture):
        if event == 'context':  # Codex 는 SessionStart 에 빈 additionalContext 를 기대한다
            sys.stdout.write(json.dumps({'hookSpecificOutput': {'hookEventName': 'SessionStart',
                                                                'additionalContext': ''}}))
        return
    root = plugin_root()
    if not root:
        return
    env = dict(os.environ, CLAUDE_MEM_CODEX_HOOK='1')
    try:
        res = subprocess.run(['node', str(root / 'scripts' / 'bun-runner.js'),
                              str(root / 'scripts' / 'worker-service.cjs'), 'hook', 'codex', event],
                             input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
                             timeout=110)
        # 설정(capture_exec)으로 자동화 세션 기록을 켠 PC 에서는, 기록 이벤트의 중계 출력(주입될 수 있는 맥락)을
        # 대화형으로 확인된 세션에만 돌려준다. 자동화 세션과 아직 판정하지 못한 세션(로그 첫 줄이 덜 쓰임)은 기록만 한다.
        record_only = (capture and os.environ.get('SB_CODEX_CAPTURE_EXEC') != '1' and capture_exec_configured()
                       and classify(payload) != 'interactive')
        if not record_only:
            sys.stdout.buffer.write(res.stdout)
    except (OSError, subprocess.SubprocessError):
        pass


if __name__ == '__main__':
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
