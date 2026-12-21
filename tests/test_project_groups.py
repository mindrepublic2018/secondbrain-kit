"""형제 프로젝트 묶음(config/project_groups.json) — 같은 묶음의 기록은 범위 안으로 본다."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bin'))
sys.path.insert(0, str(ROOT / 'hooks'))
sys.path.insert(0, str(ROOT / 'tests'))
import sb_filter  # noqa: E402
import sb_recall  # noqa: E402
import sb_recalld  # noqa: E402
from test_sb_filter import FilterCase  # noqa: E402


class GroupsFile(unittest.TestCase):
    def setUp(self):
        self.saved = os.environ.get('SB_PROJECT_GROUPS')
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'project_groups.json'
        os.environ['SB_PROJECT_GROUPS'] = str(self.path)

    def tearDown(self):
        if self.saved is None:
            os.environ.pop('SB_PROJECT_GROUPS', None)
        else:
            os.environ['SB_PROJECT_GROUPS'] = self.saved
        self.tmp.cleanup()

    def write(self, data):
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    def test_siblings_include_self_and_ignore_case(self):
        self.write({'groups': [['Alpha', 'beta'], ['x', 'y']]})
        self.assertEqual(sb_filter.siblings('alpha'), ['alpha', 'Alpha', 'beta'])
        self.assertEqual(sb_filter.siblings('y'), ['y', 'x'])
        self.assertEqual(sb_filter.siblings('solo'), ['solo'])
        self.assertEqual(sb_filter.siblings(''), [])

    def test_missing_or_broken_file_means_no_groups(self):
        self.assertEqual(sb_filter.siblings('alpha'), ['alpha'])
        self.path.write_text('{not json', encoding='utf-8')
        self.assertEqual(sb_filter.siblings('alpha'), ['alpha'])
        self.write({'groups': 'alpha'})
        self.assertEqual(sb_filter.siblings('alpha'), ['alpha'])
        self.write({'groups': [['alpha', 5, None], 'beta']})
        self.assertEqual(sb_filter.siblings('alpha'), ['alpha'])

    def test_hook_refine_treats_sibling_as_same_project(self):
        items = [{'id': 1, 'title': '전혀 다른 제목', 'project': 'beta', '_d': '2026-12-01'},
                 {'id': 2, 'title': '전혀 다른 제목', 'project': 'other', '_d': '2026-12-02'}]
        self.assertEqual([it['id'] for it in sb_recall.refine(list(items), '라우터 관리자 화면', 'alpha')], [])
        self.write({'groups': [['alpha', 'beta']]})
        self.assertEqual([it['id'] for it in sb_recall.refine(list(items), '라우터 관리자 화면', 'alpha')], [1])

    def test_daemon_keyword_search_covers_siblings(self):
        self.write({'groups': [['alpha', 'beta']]})
        db = sqlite3.connect(':memory:')
        db.execute('CREATE VIRTUAL TABLE ko_fts USING fts5(body, obs_id UNINDEXED, project UNINDEXED)')
        db.executemany('INSERT INTO ko_fts(body, obs_id, project) VALUES (?,?,?)',
                       [('사과 배', 1, 'alpha'), ('사과 감', 2, 'beta'), ('사과 귤', 3, 'other')])
        e = sb_recalld.Engine.__new__(sb_recalld.Engine)
        self.assertEqual(sorted(r[0] for r in e._search(db, '"사과"', 'alpha', 10)), [1, 2])
        self.assertEqual(sorted(r[0] for r in e._search(db, '"사과"', 'other', 10)), [3])
        self.assertEqual(sorted(r[0] for r in e._search(db, '"사과"', None, 10)), [1, 2, 3])


class GroupedFilter(FilterCase):
    ENV = FilterCase.ENV + ('SB_PROJECT_GROUPS',)

    def test_sibling_project_is_not_demoted(self):
        self.assertEqual(self.apply([5, 6, 3]).kept, [6, 3, 5])   # 묶음이 없으면 beta 는 뒤로
        groups = self.home / 'config' / 'project_groups.json'
        groups.write_text(json.dumps({'groups': [['alpha', 'beta']]}), encoding='utf-8')
        r = self.apply([5, 6, 3])
        self.assertEqual(r.kept, [5, 6, 3])
        self.assertNotIn(5, r.notes)


if __name__ == '__main__':
    unittest.main()
