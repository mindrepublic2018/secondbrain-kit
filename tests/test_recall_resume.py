"""2026-12-22 이어 하기 주입 — 30일 실측: 세션 187개 중 27개(14%)가 '남은 작업 알려줘' 류 첫 프롬프트였고,
주제 단어가 없어 관측 주입은 대부분 0건이었다(8자 안팎이라 길이 문턱에서 걸러지기도 했다).
  1) 세션 첫 프롬프트가 이어 하기를 뜻하면 그 프로젝트(형제 묶음 포함)의 최근 '남은 일'·결론 기록을 따로 넣는다
  2) 짧은 프롬프트('남은건?')도 첫 프롬프트면 통과시킨다 — 세션 중간의 짧은 프롬프트는 예전처럼 건너뛴다
  3) 자동 스냅샷·자동 메모리·이미 보여 준 기록은 빼고, 제목이 같은 기록은 하나만
  4) 끄기 SB_RECALL_RESUME=0"""

import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bin'))
sys.path.insert(0, str(ROOT / 'hooks'))
import sb_recall  # noqa: E402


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


def row(i, title, project='demo'):
    return {'id': i, 'date': '12-10', 'kind': '', 'title': title, 'project': project, '_d': '2026-12-10'}


OPEN1 = row(11, '다음 세션 작업 목록 (2026-12-11 기준)')
OPEN2 = row(12, '남은 작업: 브라우저 검증·운영 배포 확인')
DONE1 = row(13, '[2026-12-11·완료] 시트 경로 발행 추가 반영')
DONE2 = row(14, '[2026-12-10·결정] 승인번호 형식 수정')


class RunHook:
    def __init__(self, tc):
        self.tmp = tempfile.TemporaryDirectory()
        tc.addCleanup(self.tmp.cleanup)
        self.state = os.path.join(self.tmp.name, 'sid.json')
        self.logs, self.out, self.searches, self.resume_calls = [], [], 0, 0
        self.filter = None

    def run(self, prompt, items=None, resume=None, full=None):
        items = [] if items is None else items
        resume = [OPEN1, DONE1] if resume is None else resume

        def fake_search(*_a, **_k):
            self.searches += 1
            return None if getattr(self, 'none_from_recalld', False) else list(items)

        def fake_rows(_project):
            self.resume_calls += 1
            return list(resume)
        patches = [
            mock.patch.object(sb_recall, 'BACKEND', 'recalld'),
            mock.patch.object(sb_recall, 'recalld_search', fake_search),
            mock.patch.object(sb_recall, 'resume_rows', fake_rows),
            mock.patch.object(sb_recall, 'resume_filter', self.filter or (lambda its, project, cwd: its)),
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
            full = sb_recall.gate(prompt) if full is None else full
            sb_recall._main_locked({'cwd': '/x/demo'}, prompt, 'sid', 'demo', self.state, '', full)
        finally:
            for p in patches:
                p.stop()
        return self.out[-1] if self.out else ''


class WantsResumeTests(unittest.TestCase):
    def test_resume_prompts(self):
        for p in ('남은 작업 알려줘', '남은건?', '남은작업 먼지 체크해서 알려줘', '나머지 작업이어서 진행하자',
                  '작업 이어서 진행하자. 전 새션에서 못했던거', 'prd 체크해서 남은 개발 알려줘', '어디까지 했지?',
                  '이전에 작업 하던것중에 남은거 확인해줘', '나머지 개발 진행하자.'):
            self.assertTrue(sb_recall.wants_resume(p), p)

    def test_ordinary_prompts(self):
        for p in ('라우터 관리자 화면 접속이 안 되는 문제 확인해줘',
                  '개선요청을 받고 수정하면 이어서 가이드 수정 후 슬랙 채널에 게시하는 절차를 만들어줘',
                  '테스트 주석에 남은 구 발신자명 참조를 찾아줘', '계속', '',
                  '남은 일정 알려줘', '남은 건수 확인해줘', '남은 거래처 정리해줘', '나머지 거래 내역 보여줘'):
            self.assertFalse(sb_recall.wants_resume(p), p)

    def test_long_prompt_is_not_resume(self):
        self.assertFalse(sb_recall.wants_resume('남은 작업 알려줘 ' + '그리고 이것도 봐줘 ' * 30))

    def test_pasted_text_is_ignored(self):
        self.assertFalse(sb_recall.wants_resume('이 로그 봐줘 <pasted_content id="a">남은 작업 알려줘</pasted_content>'))

    def test_short_resume_prompt_enters_hook_but_plain_short_prompt_does_not(self):
        self.assertFalse(sb_recall.gate('남은건?'))
        self.assertTrue(sb_recall.should_enter('남은건?'))
        self.assertFalse(sb_recall.should_enter('고마워'))
        self.assertFalse(sb_recall.should_enter('/남은 작업 알려줘'))
        with mock.patch.dict(os.environ, {'SB_RECALL': '0'}):
            self.assertFalse(sb_recall.should_enter('남은 작업 알려줘'))


class ResumePickTests(unittest.TestCase):
    def setUp(self):   # 운영 기록층의 대체 목록(실제 ID)에 시험이 흔들리지 않게
        p = mock.patch.object(sb_recall, 'superseded_ids', lambda: set())
        p.start()
        self.addCleanup(p.stop)

    def test_title_filter(self):
        ok = sb_recall.resume_title_ok
        self.assertEqual(ok(OPEN1['title']), 'open')
        self.assertEqual(ok(OPEN2['title']), 'open')
        self.assertEqual(ok(DONE1['title']), 'done')
        self.assertEqual(ok('[2026-12-22·미결] 지급 확인 일정'), 'done')
        self.assertFalse(ok('[2026-12-22·사실] 컴팩트 직전 스냅샷 — demo (자동)'))
        self.assertFalse(ok('[automemory] work-demo · "계속 진행해"는 승인이 아님 — 남은 작업 주의'))
        self.assertFalse(ok('운영 DB 스키마 확인'))
        self.assertFalse(ok('테스트·코드 주석에 남은 구 발신자명 참조 6건 발견'))

    def test_pick_limits_and_keeps_recency_order(self):
        rows = [OPEN1, DONE1, OPEN2, DONE2, row(15, '후속 작업 병합 기록'), row(16, '[2026-12-09·완료] 옛 작업')]
        got = [it['id'] for it in sb_recall.resume_pick(rows, 'demo', set())]
        self.assertEqual(got, [11, 13, 12, 14])   # 남은 일 2건 + 결론 2건, 들어온 순서(최신순) 유지

    def test_pick_fills_with_one_kind_when_other_is_missing(self):
        rows = [DONE1, DONE2, row(16, '[2026-12-09·완료] 옛 작업'), row(17, '[2026-12-08·완료] 더 옛 작업'),
                row(18, '[2026-12-07·완료] 훨씬 옛 작업')]
        self.assertEqual([it['id'] for it in sb_recall.resume_pick(rows, 'demo', set())], [13, 14, 16, 17])

    def test_pick_skips_seen_superseded_and_duplicate_titles(self):
        rows = [OPEN1, row(21, OPEN1['title']), DONE1, DONE2]
        with mock.patch.object(sb_recall, 'superseded_ids', lambda: {14}):
            got = [it['id'] for it in sb_recall.resume_pick(rows, 'demo', {13})]
        self.assertEqual(got, [11])

    def test_pick_drops_records_much_older_than_the_newest(self):
        old = dict(row(41, '[2026-11-20·완료] 한참 전 작업'), _d='2026-11-20')
        near = dict(row(42, '[2026-12-04·완료] 엿새 전 작업'), _d='2026-12-04')
        undated = dict(row(43, '다음 단계 정리'), _d='')
        got = [it['id'] for it in sb_recall.resume_pick([OPEN1, near, old, undated], 'demo', set())]
        self.assertEqual(got, [11, 42, 43])
        self.assertEqual([it['id'] for it in sb_recall.resume_pick([old], 'demo', set())], [41])   # 그것뿐이면 넣는다

    def test_pick_prefers_own_project_over_sibling(self):
        rows = [row(31, '[2026-12-12·완료] 형제 작업', 'sib'), DONE1, DONE2, row(32, '다음 단계 정리', 'sib'), OPEN1]
        got = [it['id'] for it in sb_recall.resume_pick(rows, 'demo', set())]
        self.assertEqual(got[:3], [13, 14, 11])
        self.assertEqual(len(got), 4)


class ResumeFlowTests(unittest.TestCase):
    def test_short_first_prompt_injects_resume_block_without_search(self):
        h = RunHook(self)
        ctx = h.run('남은 작업 알려줘')
        self.assertIn('[세컨브레인 회수·이어 하기]', ctx)
        self.assertIn('#11', ctx)
        self.assertIn('`sb get 11 13`', ctx)
        self.assertEqual(h.searches, 0)   # 주제 단어가 없는 짧은 프롬프트 — 일반 검색은 하지 않는다
        self.assertEqual(h.logs[-1]['ids'], [11, 13])
        self.assertEqual(h.logs[-1]['resume'], [11, 13])
        self.assertEqual(sorted(json.loads(Path(h.state).read_text(encoding='utf-8'))['ids']), [11, 13])

    def test_long_first_prompt_gets_both_blocks_without_duplicates(self):
        h = RunHook(self)
        ctx = h.run('토큰 사용량 모니터 개발 남은 작업 알려줘', items=[row(1, '토큰 사용량 모니터 설계'), DONE1])
        self.assertEqual(h.searches, 1)
        self.assertIn('[세컨브레인 회수]', ctx)
        self.assertIn('[세컨브레인 회수·이어 하기]', ctx)
        self.assertEqual(ctx.count('#13'), 1)
        self.assertEqual(h.logs[-1]['resume'], [11])
        self.assertEqual(h.logs[-1]['ids'], [1, 13, 11])

    def test_midsession_short_resume_prompt_is_left_alone(self):
        h = RunHook(self)
        h.run('라우터 관리자 화면 접속이 안 되는 문제 확인해줘')
        before = json.loads(Path(h.state).read_text(encoding='utf-8'))
        n_out, n_logs = len(h.out), len(h.logs)
        ctx = h.run('남은건?')
        self.assertEqual(ctx, '')
        self.assertEqual(len(h.out), n_out + 1)
        # 집계에 넣지 않는다 — 남는 것은 건너뛴 사유만 적힌 줄(ids 없음)뿐이다
        self.assertTrue(all(ev.get('skip') and 'ids' not in ev for ev in h.logs[n_logs:]))
        self.assertEqual(json.loads(Path(h.state).read_text(encoding='utf-8'))['n'], before['n'])
        self.assertEqual(h.resume_calls, 0)

    def test_midsession_long_resume_prompt_uses_ordinary_recall_only(self):
        h = RunHook(self)
        h.run('라우터 관리자 화면 접속이 안 되는 문제 확인해줘')
        ctx = h.run('라우터 사용량 모니터 남은 작업 알려줘', items=[row(3, '라우터 사용량 모니터')])
        self.assertIn('#3', ctx)
        self.assertNotIn('이어 하기', ctx)
        self.assertNotIn('resume', h.logs[-1])

    def test_ordinary_first_prompt_has_no_resume_block(self):
        h = RunHook(self)
        ctx = h.run('라우터 관리자 화면 접속이 안 되는 문제 확인해줘', items=[row(1, '라우터 관리자 화면 접속 문제')])
        self.assertNotIn('이어 하기', ctx)
        self.assertNotIn('resume', h.logs[-1])
        self.assertEqual(h.resume_calls, 0)

    def test_no_candidates_logs_empty_resume_and_emits_nothing(self):
        h = RunHook(self)
        ctx = h.run('남은 작업 알려줘', resume=[])
        self.assertEqual(ctx, '')
        self.assertEqual(h.logs[-1]['resume'], [])
        self.assertEqual(h.logs[-1]['skip'], 'resume-empty')   # 검색하지 않았다 — 빈 결과 집계에 넣지 않는다
        self.assertNotIn('ids', h.logs[-1])

    def test_short_history_like_resume_prompt_gets_no_time_hint(self):
        h = RunHook(self)
        ctx = h.run('어디까지 했지?')
        self.assertIn('이어 하기', ctx)
        self.assertNotIn('기간/이력 질문', ctx)
        self.assertFalse(h.logs[-1]['hint'])

    def test_late_search_skips_resume(self):
        h = RunHook(self)
        with mock.patch.object(sb_recall, 'LATE_EXTRAS', -1):
            ctx = h.run('토큰 사용량 모니터 개발 남은 작업 알려줘', items=[row(1, '토큰 사용량 모니터 설계')])
        self.assertIn('#1', ctx)
        self.assertNotIn('이어 하기', ctx)
        self.assertEqual(h.logs[-1]['resume'], [])

    def test_main_passes_short_resume_prompt_through(self):
        import io
        calls = []
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for prompt in ('남은건?', '고마워'):
            with mock.patch.object(sb_recall, 'STATE_DIR', tmp.name), \
                    mock.patch.object(sb_recall, 'correction_note', lambda *a: ''), \
                    mock.patch.object(sb_recall, 'emit', lambda c: None), \
                    mock.patch.object(sb_recall, '_main_locked', lambda *a: calls.append(a)), \
                    mock.patch.object(sys, 'stdin', io.StringIO(json.dumps(
                        {'prompt': prompt, 'session_id': 's1', 'cwd': '/x/demo'}))):
                sb_recall.main()
        self.assertEqual(len(calls), 1)
        self.assertEqual((calls[0][1], calls[0][3], calls[0][6]), ('남은건?', 'demo', False))

    def test_state_filter_is_applied_to_resume_candidates(self):
        h = RunHook(self)
        seen = []

        def only_done(items, project, cwd):
            seen.append((project, cwd))
            return [dict(it, note='이후 대체됨: 새 결정') for it in items if it['id'] == 13]
        h.filter = only_done
        ctx = h.run('남은 작업 알려줘')
        self.assertEqual(seen, [('demo', '/x/demo')])
        self.assertNotIn('#11', ctx)
        self.assertIn('#13', ctx)
        self.assertIn('⚑이후 대체됨: 새 결정', ctx)
        self.assertEqual(h.logs[-1]['resume'], [13])

    def test_resume_filter_uses_sb_filter_and_fails_closed(self):
        import sb_filter
        import sb_recalld
        rows = [OPEN1, DONE1, DONE2]
        got = {}

        def fake_apply(ids, meta, ctx, *a, **k):
            got.update(ids=list(ids), purpose=ctx.purpose, project=ctx.project, allowed=ctx.allowed_scopes, scope=ctx.scope_id)
            return sb_filter.Result(kept=[14, 11], notes={14: {'note': '이후 확정: x'}}, dropped=[(13, 'out_of_range')])
        with mock.patch.object(sb_recalld, 'recall_params', lambda *a: {'scope': '/x/demo', 'allowed': '/x/demo,/y'}), \
                mock.patch.object(sb_recalld.Engine, '_meta', staticmethod(lambda ids: {i: {'project': 'demo'} for i in ids})), \
                mock.patch.object(sb_filter, 'apply', fake_apply):
            out = sb_recall.resume_filter(rows, 'demo', '/x/demo')
        self.assertEqual([it['id'] for it in out], [14, 11])   # 필터가 정한 순서, 범위 밖(13)은 빠진다
        self.assertEqual((out[0]['note'], out[1]['note']), ('이후 확정: x', ''))
        self.assertEqual(got, {'ids': [11, 13, 14], 'purpose': 'inject', 'project': 'demo',
                               'allowed': ['/x/demo', '/y'], 'scope': '/x/demo'})

        def boom(*a, **k):
            raise RuntimeError('filter down')
        with mock.patch.object(sb_recalld, 'recall_params', lambda *a: {}), \
                mock.patch.object(sb_recalld.Engine, '_meta', staticmethod(lambda ids: {})), \
                mock.patch.object(sb_filter, 'apply', boom):
            self.assertEqual(sb_recall.resume_filter(rows, 'demo', '/x/demo'), [])   # 필터를 못 쓰면 넣지 않는다
        self.assertEqual(sb_recall.resume_filter([], 'demo', '/x/demo'), [])

    def test_worker_fallback_is_filtered_when_scope_is_restricted(self):
        for restricted, expect in ((True, False), (False, True)):
            h = RunHook(self)
            h.filter = lambda its, project, cwd: [it for it in its if it['id'] != 5]
            with mock.patch.object(sb_recall, 'search', lambda p, proj: [row(5, '라우터 관리자 화면 접속 문제')]), \
                    mock.patch.object(sb_recall, 'scope_restricted', lambda: restricted):
                h.none_from_recalld = True
                ctx = h.run('라우터 관리자 화면 접속이 안 되는 문제 확인해줘')
            self.assertEqual('#5' in ctx, expect, restricted)

    def test_switch_off(self):
        h = RunHook(self)
        with mock.patch.object(sb_recall, 'RESUME', False):
            self.assertFalse(sb_recall.should_enter('남은건?'))
            ctx = h.run('prd 체크해서 남은 개발 알려줘')
        self.assertNotIn('이어 하기', ctx)
        self.assertEqual(h.resume_calls, 0)

    def test_resume_rows_reads_family_projects_newest_first(self):
        import sqlite3
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = os.path.join(tmp.name, 'm.db')
        con = sqlite3.connect(db)
        con.execute('CREATE TABLE observations (id INTEGER PRIMARY KEY, title TEXT, project TEXT, created_at_epoch INTEGER)')
        con.executemany('INSERT INTO observations VALUES (?,?,?,?)', [
            (1, '남은 작업: 옛 목록', 'demo', 100), (2, '운영 DB 스키마 확인', 'demo', 200),
            (3, '[2026-12-11·완료] 형제 작업', 'sib', 300), (4, '다음 세션 할 일', 'other', 400),
            (5, '[2026-12-12·사실] 컴팩트 직전 스냅샷 — demo (자동)', 'demo', 500), (6, '남은 작업: 새 목록', 'demo', 600)])
        con.commit()
        con.close()
        with mock.patch.dict(os.environ, {'SB_CLAUDE_MEM_DB': db}), \
                mock.patch.object(sb_recall, 'project_family', lambda p: {'demo', 'sib'}):
            got = sb_recall.resume_rows('demo')
        self.assertEqual([it['id'] for it in got], [6, 3, 1])
        self.assertEqual(got[1]['project'], 'sib')
        self.assertEqual(sb_recall.resume_rows(''), [])


if __name__ == '__main__':
    unittest.main()
