"""Regression tests for the standalone publishing engine."""
import hashlib
import json
import queue
import threading
from pathlib import Path
import subprocess
import tempfile
import unittest

from DevTools import git_publish


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / 'Project'
        self.project.mkdir()
        self.run_git('init', '-q', '-b', 'main')
        self.run_git('config', 'user.name', 'Test')
        self.run_git('config', 'user.email', 'test@example.invalid')
        self.write('pyproject.toml', '[tool.publish.jobs]\n')
        self.write('a.py', 'old\n')
        self.write('b.py', 'old\n')
        self.run_git('add', '.')
        self.run_git('commit', '-qm', 'initial')
        self.context = publish.PublishContext(self.project, self.root / 'history', log=lambda _: None)

    def run_git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.project).decode().strip()

    def write(self, name, content):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def prepare(self):
        publish.prepare_publish(self.context)

    def test_order_and_generated_files(self):
        self.write('pyproject.toml', '[tool.publish.jobs]\nFirst="printf one > generated"\nSecond="printf two >> generated"\n')
        self.prepare()
        self.assertEqual((self.project / 'generated').read_text(), 'onetwo')
        self.assertIn('generated', {c.path for c in self.context.changes})

    def test_failed_job_stops(self):
        self.write('pyproject.toml', '[tool.publish.jobs]\nFirst="exit 7"\nSecond="touch should_not_exist"\n')
        with self.assertRaises(publish.PublishError) as exc:
            self.prepare()
        self.assertEqual(exc.exception.code, 'JOB_FAILED')
        self.assertFalse((self.project / 'should_not_exist').exists())
        self.assertFalse(self.context.prepared)

    def test_missing_configuration(self):
        self.write('pyproject.toml', '[project]\nname="example"\n')
        with self.assertRaises(publish.PublishError) as exc:
            self.prepare()
        self.assertEqual(exc.exception.code, 'INVALID_CONFIGURATION')

    def test_selected_commit_preserves_excluded_staged(self):
        self.write('a.py', 'new a\n')
        self.write('b.py', 'new b\n')
        self.run_git('add', 'b.py')
        self.write('new.py', 'new\n')
        self.prepare()
        publish.commit(self.context, {'a.py', 'new.py'}, 'selected')
        self.assertEqual(self.run_git('show', 'HEAD:a.py'), 'new a')
        self.assertEqual(self.run_git('show', 'HEAD:new.py'), 'new')
        self.assertEqual(self.run_git('show', 'HEAD:b.py'), 'old')
        self.assertEqual(self.run_git('diff', '--cached', '--name-only'), 'b.py')

    def test_delete(self):
        (self.project / 'a.py').unlink()
        self.prepare()
        publish.commit(self.context, {'a.py'}, 'delete')
        self.assertNotIn('a.py', self.run_git('ls-tree', '--name-only', 'HEAD').splitlines())

    def test_stale_content(self):
        self.write('a.py', 'new\n')
        self.prepare()
        self.write('a.py', 'different\n')
        with self.assertRaises(publish.PublishError) as exc:
            publish.commit(self.context, {'a.py'}, 'stale')
        self.assertEqual(exc.exception.code, 'PLAN_CHANGED')

    def test_stale_index(self):
        self.write('a.py', 'new\n')
        self.prepare()
        self.run_git('add', 'a.py')
        with self.assertRaises(publish.PublishError):
            publish.commit(self.context, {'a.py'}, 'stale')

    def test_receipt_hash_chain(self):
        def sha(value):
            return hashlib.sha256(value.encode()).hexdigest()
        folder = self.context.history_dir / self.project.name
        folder.mkdir(parents=True)
        for number, before, after in [(1, 'old\n', 'middle\n'), (2, 'middle\n', 'new\n')]:
            identity = str(number) * 64
            record = {'deployment_id': identity, 'deployed_at': f'2026-12-03T10:0{number}:00-08:00',
                      'archive_name': 'example.zip', 'manifest': {'repository': self.project.name,
                      'title': f'Tick {number}', 'description': f'Change {number}',
                      'files': {'a.py': {'action': 'replace', 'source_sha256': sha(before)}}},
                      'deployment_results': [{'path': 'a.py', 'action': 'replace', 'deployed_sha256': sha(after)}]}
            (folder / f'{identity}.json').write_text(json.dumps(record))
        self.write('a.py', 'new\n')
        self.prepare()
        self.assertEqual(len(self.context.attribution['a.py']), 2)
        self.assertIn('Tick 1', self.context.message)
        self.assertIn('Tick 2', self.context.message)
        self.run_git('add', 'a.py')
        self.run_git('commit', '-qm', 'already committed')
        self.write('a.py', 'manual\n')
        self.prepare()
        self.assertNotIn('Tick 1', self.context.message)
        self.assertIn('Update a.py', self.context.message)

    def test_push_to_local_remote(self):
        remote = self.root / 'remote.git'
        subprocess.check_call(['git', 'init', '--bare', '-q', str(remote)])
        self.run_git('remote', 'add', 'origin', str(remote))
        self.run_git('push', '-u', 'origin', 'main')
        self.write('a.py', 'new\n')
        self.prepare()
        publish.commit(self.context, {'a.py'}, 'new')
        publish.push(self.context)
        remote_head = subprocess.check_output(['git', '--git-dir', str(remote), 'rev-parse', 'refs/heads/main']).decode().strip()
        self.assertEqual(remote_head, self.run_git('rev-parse', 'HEAD'))

    def test_background_commit_push_queue(self):
        remote = self.root / 'remote.git'
        subprocess.check_call(['git', 'init', '--bare', '-q', str(remote)])
        self.run_git('remote', 'add', 'origin', str(remote))
        self.run_git('push', '-u', 'origin', 'main')
        self.write('a.py', 'new\n')
        self.prepare()
        events = queue.Queue()

        def operation():
            publish.commit(self.context, {'a.py'}, 'new')
            publish.push(self.context, expected_commit=self.context.committed,
                         expected_branch=self.context.branch)

        worker = threading.Thread(target=publish.run_background_operation,
                                  args=(self.context, operation, events))
        worker.start()
        worker.join(timeout=10)
        self.assertFalse(worker.is_alive())
        records = []
        while not events.empty():
            records.append(events.get_nowait())
        self.assertEqual(records[-1], ('finished', True))
        self.assertTrue(any(kind == 'output' and 'main -> main' in value
                            for kind, value in records))
        self.assertIs(self.context.log, print)
        remote_head = subprocess.check_output(['git', '--git-dir', str(remote),
                                               'rev-parse', 'refs/heads/main']).decode().strip()
        self.assertEqual(remote_head, self.run_git('rev-parse', 'HEAD'))

    def test_background_failure_queue(self):
        events = queue.Queue()

        def operation():
            raise publish.PublishError('TEST_FAILURE', 'Expected failure')

        worker = threading.Thread(target=publish.run_background_operation,
                                  args=(self.context, operation, events))
        worker.start()
        worker.join(timeout=10)
        self.assertFalse(worker.is_alive())
        self.assertIn('TEST_FAILURE', events.get_nowait()[1])
        self.assertEqual(events.get_nowait(), ('finished', False))
        self.assertEqual(self.context.diagnostics[-1]['code'], 'TEST_FAILURE')

    def test_mixed_staged_changes_blocked(self):
        self.write('a.py', 'staged\n')
        self.run_git('add', 'a.py')
        self.write('a.py', 'working\n')
        self.prepare()
        with self.assertRaises(publish.PublishError) as exc:
            publish.commit(self.context, {'a.py'}, 'mixed')
        self.assertEqual(exc.exception.code, 'MIXED_STAGED_CHANGE')
        self.assertEqual(self.run_git('show', ':a.py'), 'staged')

    def test_failed_push_keeps_commit(self):
        self.write('a.py', 'new\n')
        self.prepare()
        publish.commit(self.context, {'a.py'}, 'local')
        committed = self.run_git('rev-parse', 'HEAD')
        with self.assertRaises(publish.PublishError):
            publish.push(self.context)
        self.assertEqual(self.run_git('rev-parse', 'HEAD'), committed)

    def test_invalid_receipt_diagnostic(self):
        folder = self.context.history_dir / self.project.name
        folder.mkdir(parents=True)
        (folder / 'bad.json').write_text('{}')
        self.write('a.py', 'new\n')
        self.prepare()
        self.assertIn('INVALID_RECEIPT', {d['code'] for d in self.context.diagnostics})
        self.assertIn('Update a.py', self.context.message)

    def test_literal_pathspec(self):
        self.write('[a].py', 'literal\n')
        self.write('a.py', 'unselected\n')
        self.prepare()
        publish.commit(self.context, {'[a].py'}, 'literal')
        self.assertEqual(self.run_git('show', 'HEAD:a.py'), 'old')
        self.assertEqual(self.run_git('show', 'HEAD:[a].py'), 'literal')


if __name__ == '__main__':
    unittest.main()
