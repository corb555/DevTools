"""Regression tests for deployment change-log details."""
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import tempfile
import unittest

from DevTools.chatgpt_update import Action, DeploymentEngine, Plan


class ChangeLogTests(unittest.TestCase):
    def test_timestamp_actions_and_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / 'Example'
            (repo / 'docs').mkdir(parents=True)
            log = repo / 'docs/CHANGE_LOG.md'
            legacy = '# Example Change Log\n\n## 2026-12-12\n\n### Earlier update\n\nOld description.\n'
            log.write_text(legacy, encoding='utf-8')
            plan = Plan(root / 'update.zip', repository='Example', archive_sha256='a' * 64)
            plan.manifest = {'repository': 'Example', 'title': 'Terrain shading',
                             'description': 'Remove fixed exponent.', 'files': {}}
            plan.actions = [Action('render/factor_library.py', 'replace', 'b' * 64, 'c' * 64),
                            Action('configuration/schema.py', 'replace', 'b' * 64, 'c' * 64),
                            Action('tests/test_terrain_shading.py', 'add', None, 'c' * 64),
                            Action('current.py', 'unchanged', None, 'c' * 64)]
            engine = DeploymentEngine(root)
            stamp = datetime(2026, 12, 12, 16, 42, tzinfo=timezone(timedelta(hours=-8)))
            # Supply a fixed receipt to avoid reliance on the test host timezone.
            receipt = engine.history_target(plan)
            receipt.parent.mkdir(parents=True)
            receipt.write_text(json.dumps({'deployment_id': plan.archive_sha256,
                'deployed_at': stamp.isoformat(), 'manifest': plan.manifest,
                'deployment_results': [{'path': a.path, 'action': a.action,
                                        'deployed_sha256': a.payload_sha256} for a in plan.actions]}))
            engine.record_deployment(plan)
            text = log.read_text()
            self.assertEqual(text.count('## 2026-12-12'), 1)
            self.assertIn('### 16:42 — Terrain shading', text)
            self.assertIn('2 modified files · 1 added file · 1 unchanged file', text)
            self.assertIn('` render/factor_library.py ` — Modified', text)
            self.assertIn('` tests/test_terrain_shading.py ` — Added', text)
            self.assertIn('` current.py ` — Unchanged', text)
            self.assertIn('### Earlier update\n\nOld description.', text)
            self.assertLess(text.index('16:42'), text.index('Earlier update'))
            plan.actions = [Action(a.path, 'unchanged', a.source_sha256, a.payload_sha256) for a in plan.actions]
            engine.record_deployment(plan)
            self.assertEqual(log.read_text(), text)

    def test_new_date_and_singular_count(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'Example').mkdir()
            plan = Plan(root / 'update.zip', repository='Example', archive_sha256='a' * 64)
            plan.manifest = {'repository': 'Example', 'title': 'New update',
                             'description': 'Add a file.', 'files': {}}
            plan.actions = [Action('new.py', 'add', None, 'c' * 64)]
            engine = DeploymentEngine(root)
            engine.record_deployment(plan)
            record = json.loads(Path(plan.history_path).read_text())
            stamp = datetime.fromisoformat(record['deployed_at'])
            text = Path(plan.changelog_path).read_text()
            self.assertIn(f'## {stamp:%Y-%m-%d}', text)
            self.assertIn(f'### {stamp:%H:%M} — New update', text)
            self.assertIn('1 added file\n', text)
            self.assertNotIn('0 modified', text)
