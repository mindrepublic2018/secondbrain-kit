"""2026-12-19 회수 주입 열람률 개선 — 실측 7일: 주입 ID 168건 중 열람 4건(2.4%), 열람은 전부 세션 첫 프롬프트.
  1) 세션 중간 프롬프트는 과거를 찾는 말이 있을 때만 관측을 주입한다(SB_RECALL_MIDSESSION=all 로 예전 동작)
  2) 자동 스냅샷('컴팩트 직전 스냅샷')은 자동 주입에서 뺀다(sb recall 에는 그대로)
  3) 주입 문구에 바로 실행할 `sb get <ID…>` 를 넣는다(get_observations 는 지연 로드 MCP 도구라 한 단계가 더 든다)
  4) sb get — 관측 본문 읽기(읽기 전용)"""

import io
import json
import os
import sqlite3
import subprocess
import re
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bin'))
sys.path.insert(0, str(ROOT / 'hooks'))
import sb_recall  # noqa: E402
import sb_get  # noqa: E402


# 이 파일이 다루는 동작은 기본 꺼짐이다(환경변수로 켠다). 시험은 켠 상태를 본다.
_FLAGS = {'RESUME': True, 'MIDSESSION': 'signal', 'GET_HINT': True, 'RECALLD_WAIT': 10.0,
          'SKIP_TITLE': re.compile('컴팩트 직전 스냅샷')}
_patches = []


def setUpModule():
    for name, value in _FLAGS.items():
        p = mock.patch.object(sb_recall, name, value)
        p.start()
        _patches.append(p)


def tearDownModule():
    while _patches:
        _patches.pop().stop()


def item(i, title='라우터 관리자 화면 접속 문제', project='demo'):
    return {'id': i, 'date': '12-10', 'kind': '', 'title': title, 'project': project, '_d': '2026-12-10'}


class RunHook:
    """_main_locked 를 외부 의존 없이 돌린다 — 검색·DB·위키·로그를 가짜로 바꾼다."""

    def __init__(self, tc):
        self.tc = tc
        self.tmp = tempfile.TemporaryDirectory()
        tc.addCleanup(self.tmp.cleanup)
        self.state = os.path.join(self.tmp.name, 'sid.json')
        self.logs, self.out, self.searches = [], [], 0

    def run(self, prompt, items=None):
        items = [item(1), item(2)] if items is None else items

        def fake_search(*_a, **_k):
            self.searches += 1
            return list(items)
        patches = [
            mock.patch.object(sb_recall, 'BACKEND', 'recalld'),
            mock.patch.object(sb_recall, 'recalld_search', fake_search),
            mock.patch.object(sb_recall, 'enrich', lambda its, sid: its),
            mock.patch.object(sb_recall, 'superseded_ids', lambda: set()),
            mock.patch.object(sb_recall, 'wiki_search', lambda p: []),
            mock.patch.object(sb_recall, '_bodies', lambda ids: {}),
            mock.patch.object(sb_recall, 'recall_log', self.logs.append),
            mock.patch.object(sb_recall, 'emit', self.out.append),
        ]
        for p in patches:
            p.start()
        try:
            sb_recall._main_locked({'cwd': '/x/demo'}, prompt, 'sid', 'demo', self.state, '')
        finally:
            for p in patches:
                p.stop()
        return self.out[-1] if self.out else ''


class MidSessionTests(unittest.TestCase):
    def test_first_prompt_injects_with_sb_get_command(self):
        h = RunHook(self)
        ctx = h.run('라우터 관리자 화면 접속이 안 되는 문제 확인해줘')
        self.assertIn('#1', ctx)
        self.assertIn('`sb get 1 2`', ctx)
        self.assertEqual(h.logs[-1]['ids'], [1, 2])

    def test_followup_without_signal_skips_observation_search(self):
        h = RunHook(self)
        h.run('라우터 관리자 화면 접속이 안 되는 문제 확인해줘')
        ctx = h.run('웅 그렇게 진행하고 배포까지 해줘', items=[item(3)])
        self.assertEqual(h.searches, 1)  # 두 번째는 검색하지 않는다
        self.assertNotIn('#3', ctx)
        self.assertEqual(h.logs[-1].get('skip'), 'midsession')
        self.assertNotIn('ids', h.logs[-1])

    def test_followup_with_recall_signal_still_injects(self):
        h = RunHook(self)
        h.run('라우터 관리자 화면 접속이 안 되는 문제 확인해줘')
        ctx = h.run('저번에 라우터 사용량 모니터 어디까지 했더라?', items=[item(3)])
        self.assertIn('#3', ctx)

    def test_midsession_all_restores_old_behavior(self):
        h = RunHook(self)
        with mock.patch.object(sb_recall, 'MIDSESSION', 'all'):
            h.run('라우터 관리자 화면 접속이 안 되는 문제 확인해줘')
            ctx = h.run('웅 그렇게 진행하고 배포까지 해줘', items=[item(3)])
        self.assertIn('#3', ctx)

    def test_existing_state_without_counter_counts_as_midsession(self):
        h = RunHook(self)
        with open(h.state, 'w', encoding='utf-8') as fh:
            json.dump({'ids': [9], 'last_prompt_sha': 'x'}, fh)  # 바꾸기 전에 만들어진 세션 상태
        h.run('웅 그렇게 진행하고 배포까지 해줘')
        self.assertEqual(h.searches, 0)

    def test_counter_advances_even_when_nothing_injected(self):
        h = RunHook(self)
        h.run('라우터 관리자 화면 접속이 안 되는 문제 확인해줘', items=[])
        h.run('웅 그렇게 진행하고 배포까지 해줘')
        self.assertEqual(h.searches, 1)

    def test_signal_words(self):
        for p in ('저번에 정한 거 기억나?', '남은 작업 뭐였지', '그때 결정한 이유가 뭐였더라', '이전에 만든 스크립트 다시 써줘'):
            self.assertTrue(sb_recall.wants_recall_midsession(p), p)
        for p in ('웅 1,2,3 다 진행해', '공지글 바꿔줘. 대표 하나 삭제하면 될 것 같아', '배포해주고 공지 올려줘',
                  '이어서 진행해줘', '이거 기억해줘'):
            self.assertFalse(sb_recall.wants_recall_midsession(p), p)


class FailureRetryTests(unittest.TestCase):
    def test_failed_first_prompt_can_be_retried_and_stays_first(self):
        h = RunHook(self)

        def boom(*_a, **_k):
            raise RuntimeError('down')
        with mock.patch.object(sb_recall, 'BACKEND', 'worker'), mock.patch.object(sb_recall, 'search', boom), \
                mock.patch.object(sb_recall, 'recall_log', h.logs.append), mock.patch.object(sb_recall, 'emit', h.out.append):
            sb_recall._main_locked({'cwd': '/x/demo'}, '라우터 관리자 화면 접속 문제 확인해줘', 'sid', 'demo', h.state, '')
        self.assertIn('failed', h.logs[-1])
        ctx = h.run('라우터 관리자 화면 접속 문제 확인해줘')  # 서버 복구 뒤 같은 프롬프트 재전송
        self.assertIn('#1', ctx)


class SnapshotTests(unittest.TestCase):
    def test_auto_snapshots_are_not_injected(self):
        items = [item(1, '[2026-12-04·사실] 컴팩트 직전 스냅샷 — app-int (자동)'), item(2)]
        out = sb_recall.refine(items, '라우터 관리자 화면', 'demo')
        self.assertEqual([it['id'] for it in out], [2])

    @unittest.skipIf('SB_RECALL_MAX' in os.environ, 'SB_RECALL_MAX 로 바꾼 환경')
    def test_default_max_items_is_three(self):
        self.assertEqual(sb_recall.MAX_ITEMS, 3)


class SbGetTests(unittest.TestCase):
    def setUp(self):
        fd, self.db = tempfile.mkstemp(suffix='.db')
        os.close(fd)
        self.addCleanup(os.unlink, self.db)
        con = sqlite3.connect(self.db)
        con.execute('CREATE TABLE observations (id INTEGER, created_at TEXT, project TEXT, type TEXT, title TEXT, '
                    'subtitle TEXT, facts TEXT, narrative TEXT, text TEXT)')
        con.executemany('INSERT INTO observations VALUES (?,?,?,?,?,?,?,?,?)', [
            (7, '2026-12-10T01:00:00Z', 'demo', 'discovery', '라우터 리다이렉트 루프', '', json.dumps(['/admin 과 / 순환']),
             '관리자 화면이 계속 돌아간다', ''),
            (8, '2026-12-11T01:00:00Z', 'demo', 'change', '사용량 모니터', '', '', '', '본문만 있는 기록')])
        con.commit()
        con.close()

    def run_get(self, *argv):
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {'SB_CLAUDE_MEM_DB': self.db}), redirect_stdout(buf):
            code = sb_get.main(list(argv))
        return code, buf.getvalue()

    def test_reads_bodies_in_requested_order(self):
        code, out = self.run_get('#8,7', '99')
        self.assertEqual(code, 0)
        self.assertLess(out.index('#8'), out.index('#7'))
        self.assertIn('/admin 과 / 순환', out)
        self.assertIn('본문만 있는 기록', out)
        self.assertIn('#99', out)  # 없는 ID 는 없다고 알린다

    def test_scope_restricted_session_reads_only_records_the_filter_keeps(self):
        import sb_filter
        import sb_recalld
        seen = []

        def fake_apply(ids, meta, ctx, *a):
            seen.append((list(ids), ctx.allowed_scopes))
            return types.SimpleNamespace(kept=[7])
        with mock.patch.dict(os.environ, {'SB_ALLOWED_SCOPES': '/x/demo'}), \
                mock.patch.object(sb_recalld, 'recall_params', lambda *a: {'scope': '/x/demo'}), \
                mock.patch.object(sb_recalld.Engine, '_meta', staticmethod(lambda ids: {i: {'project': 'demo'} for i in ids})), \
                mock.patch.object(sb_filter, 'apply', fake_apply):
            code, out = self.run_get('7', '8')
        self.assertEqual(code, 0)
        self.assertEqual(seen, [([7, 8], ['/x/demo'])])
        self.assertIn('/admin 과 / 순환', out)
        self.assertNotIn('본문만 있는 기록', out)     # 범위 밖 기록의 본문·제목은 내지 않는다
        self.assertNotIn('사용량 모니터', out)
        self.assertIn('조회 범위 밖', out)

    def test_scope_restricted_session_reads_nothing_when_filter_fails(self):
        import sb_filter

        def boom(*a, **k):
            raise RuntimeError('filter down')
        with mock.patch.dict(os.environ, {'SB_ALLOWED_SCOPES': '/x/demo'}), mock.patch.object(sb_filter, 'apply', boom):
            code, out = self.run_get('7', '--json')
        self.assertEqual(json.loads(out), [{'id': 7, 'denied': True}])

    def test_json_and_bad_input(self):
        code, out = self.run_get('7', '--json')
        self.assertEqual(json.loads(out)[0]['id'], 7)
        code, _ = self.run_get('abc')
        self.assertEqual(code, 2)

    def test_cli_route(self):
        env = {**os.environ, 'SB_CLAUDE_MEM_DB': self.db}
        r = subprocess.run([sys.executable, str(ROOT / 'bin' / 'sb.py'), 'get', '7'], capture_output=True, text=True,
                           env=env, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('라우터 리다이렉트 루프', r.stdout)


if __name__ == '__main__':
    unittest.main()
