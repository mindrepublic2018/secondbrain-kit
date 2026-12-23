"""2026-12-20 회수 서버가 꺼져 있거나 막 뜨는 중일 때 — 바로 워커로 내려가 3초 만에 실패하던 것을,
서버를 띄우고 기다렸다가 다시 묻게 했다(세션 첫 프롬프트 회수 실패 방지)."""

import io
import json
import re
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bin'))
sys.path.insert(0, str(ROOT / 'hooks'))
import sb_recall  # noqa: E402
import sb_recalld  # noqa: E402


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


def reply(items, passed=True):
    body = json.dumps({'gate': {'pass': passed}, 'items': items}).encode('utf-8')
    resp = mock.MagicMock()
    resp.__enter__.return_value = io.BytesIO(body)
    resp.__exit__.return_value = False
    return resp


class Clock:
    """가짜 시계 — sleep 하면 시간이 흐른다(바쁜 대기 없이 대기 한도를 시험)."""

    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    def sleep(self, s):
        self.now += s


class RecalldWaitBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock()
        self.timeouts = []
        for p in (mock.patch.object(sb_recall, 'STATE_DIR', self.tmp.name),
                  mock.patch.object(sb_recalld, 'base_url', return_value='http://127.0.0.1:1'),
                  mock.patch.object(sb_recalld, 'recall_params', return_value={'q': 'x'}),
                  mock.patch.object(sb_recall.time, 'time', self.clock.time),
                  mock.patch.object(sb_recall.time, 'sleep', self.clock.sleep)):
            p.start()
            self.addCleanup(p.stop)

    def opener(self, results):
        """results 를 차례로 돌려준다. 예외면 던진다. 끝나면 연결 거부."""
        def fake_open(url, timeout):
            self.timeouts.append(timeout)
            r = results.pop(0) if results else ConnectionRefusedError()
            if isinstance(r, BaseException):
                raise r
            return r
        return mock.patch.object(sb_recall.urllib.request, 'urlopen', fake_open)


class RecalldWaitTest(RecalldWaitBase):
    def test_server_down_then_up_is_started_and_queried_again(self):
        with self.opener([ConnectionRefusedError(), ConnectionRefusedError(), reply([{'id': 7, 'title': 't'}])]), \
             mock.patch.object(sb_recalld, 'ensure_running', return_value=False) as ens:
            got = sb_recall.recalld_search('라우터 관리자 화면', 'demo', wait=5)
        self.assertEqual([it['id'] for it in got], [7])
        self.assertEqual(ens.call_count, 1)   # 띄우기는 한 번만

    def test_never_up_gives_up_at_wait_limit(self):
        with self.opener([]), mock.patch.object(sb_recalld, 'ensure_running', return_value=False):
            self.assertIsNone(sb_recall.recalld_search('라우터 관리자 화면', 'demo', wait=5))
        self.assertLessEqual(self.clock.now - 1000.0, 5.0)
        self.assertLessEqual(max(self.timeouts), 5.0)   # 마지막 요청도 한도를 넘지 않는다

    def test_http_error_returns_at_once_without_marking(self):
        err = urllib.error.HTTPError('http://x', 500, 'err', {}, None)
        with self.opener([err]), mock.patch.object(sb_recalld, 'ensure_running') as ens:
            self.assertIsNone(sb_recall.recalld_search('라우터 관리자 화면', 'demo', wait=5))
        self.assertEqual(len(self.timeouts), 1)
        ens.assert_not_called()
        self.assertFalse(sb_recall._recent_wait_failure())

    def test_gate_miss_is_empty_not_none(self):
        with self.opener([reply([{'id': 1}], passed=False)]):
            self.assertEqual(sb_recall.recalld_search('라우터 관리자 화면', 'demo', wait=1), [])


class WaitLengthTest(RecalldWaitBase):
    """기다리는 시간 — 자동 기동이 꺼졌거나 직전에 기다려도 못 떴으면 짧게."""

    def test_autostart_off_waits_short(self):
        with self.opener([]), mock.patch.object(sb_recalld, 'ensure_running', return_value=False), \
             mock.patch.object(sb_recalld, 'autostart_allowed', return_value=False):
            self.assertIsNone(sb_recall.recalld_search('라우터 관리자 화면', 'demo'))
        self.assertLessEqual(self.clock.now - 1000.0, 1.5)
        self.assertFalse(sb_recall._recent_wait_failure())   # 짧은 대기 실패는 고장 표시를 남기지 않는다

    @staticmethod
    def fake_mtime(path):
        """표시 파일에 적힌 (가짜 시계) 시각을 수정 시각으로 쓴다."""
        with open(path, encoding='utf-8') as fh:
            return float(fh.read())

    def test_failed_long_wait_marks_then_short_then_success_clears(self):
        with mock.patch.object(sb_recalld, 'ensure_running', return_value=False), \
             mock.patch.object(sb_recalld, 'autostart_allowed', return_value=True), \
             mock.patch.object(sb_recall.os.path, 'getmtime', self.fake_mtime):
            with self.opener([]):
                self.assertIsNone(sb_recall.recalld_search('라우터 관리자 화면', 'demo'))
            self.assertGreater(self.clock.now - 1000.0, 5.0)   # 처음에는 길게 기다렸다
            self.assertTrue(sb_recall._recent_wait_failure())
            t = self.clock.now
            with self.opener([]):
                self.assertIsNone(sb_recall.recalld_search('라우터 관리자 화면', 'demo'))
            self.assertLessEqual(self.clock.now - t, 1.5)
            with self.opener([reply([{'id': 3, 'title': 't'}])]):
                self.assertEqual(len(sb_recall.recalld_search('라우터 관리자 화면', 'demo')), 1)
        self.assertFalse(sb_recall._recent_wait_failure())   # 성공하면 고장 표시를 지운다


class LateTest(unittest.TestCase):
    """대기로 시간을 많이 쓴 뒤 — 워커 폴백·위키·본문을 건너뛰어 훅 제한(15초)을 지킨다."""

    def run_hook(self, search_result, spent):
        logs, out, clock = [], [], Clock()

        def slow_search(*_a, **_k):
            clock.now += spent
            return search_result
        wiki, bodies, worker = mock.Mock(return_value=[]), mock.Mock(return_value={}), mock.Mock()
        with mock.patch.object(sb_recall, 'BACKEND', 'recalld'), \
             mock.patch.object(sb_recall, 'recalld_search', slow_search), \
             mock.patch.object(sb_recall, 'search', worker), \
             mock.patch.object(sb_recall, 'enrich', lambda its, sid: its), \
             mock.patch.object(sb_recall, 'superseded_ids', lambda: set()), \
             mock.patch.object(sb_recall, 'wiki_search', wiki), \
             mock.patch.object(sb_recall, '_bodies', bodies), \
             mock.patch.object(sb_recall, 'recall_log', logs.append), \
             mock.patch.object(sb_recall, 'emit', out.append), \
             mock.patch.object(sb_recall, '_write_state', lambda *a: None), \
             mock.patch.object(sb_recall.time, 'time', clock.time):
            sb_recall._main_locked({'cwd': '/x/demo'}, '라우터 관리자 화면 접속 문제 확인해줘', 'sid', 'demo',
                                   '/nonexistent/sid.json', '')
        return logs, out, wiki, bodies, worker

    def test_worker_fallback_skipped_when_wait_used_budget(self):
        logs, out, _w, _b, worker = self.run_hook(None, sb_recall.SEARCH_BUDGET)
        worker.assert_not_called()
        self.assertEqual(logs[0].get('failed'), 'TimeoutError')
        self.assertIn('회수 실패', out[0])

    def test_late_success_skips_wiki_and_bodies(self):
        items = [{'id': 5, 'date': '12-10', 'kind': '', 'title': '라우터 관리자 화면 접속 문제', 'project': 'demo'}]
        logs, out, wiki, bodies, _ = self.run_hook(items, sb_recall.LATE_EXTRAS + 0.5)
        wiki.assert_not_called()
        bodies.assert_not_called()
        self.assertIn('sb get 5', out[0])

    def test_fast_success_keeps_wiki_and_bodies(self):
        items = [{'id': 5, 'date': '12-10', 'kind': '', 'title': '라우터 관리자 화면 접속 문제', 'project': 'demo'}]
        _l, _o, wiki, bodies, _ = self.run_hook(items, 0.5)
        wiki.assert_called_once()
        bodies.assert_called_once()


if __name__ == '__main__':
    unittest.main()
