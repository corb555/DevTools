"""Repository hygiene regression tests using isolated real Git repositories."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from DevTools import git_publish as publish


class PublishSafetyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / 'Project'
        self.project.mkdir()
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        self.write('.gitignore', '__pycache__/\n*.pyc\n.DS_Store\n')
        self.write('pyproject.toml', '[tool.publish.jobs]\n')
        self.write('a.py', 'old\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'initial')
        self.logs = []
        self.context = publish.PublishContext(self.project, self.root / 'history', log=self.logs.append)

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.project)

    def write(self, name, content):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def reject(self, code, operation):
        with self.assertRaises(publish.PublishError) as error:
            operation()
        self.assertEqual(error.exception.code, code)

    def prepare(self):
        publish.prepare_publish(self.context)

    def test_missing_ignore_stops_jobs(self):
        (self.project / '.gitignore').unlink()
        self.write('pyproject.toml', '[tool.publish.jobs]\nJob="touch ran"\n')
        self.reject('MISSING_GITIGNORE', self.prepare)
        self.assertFalse((self.project / 'ran').exists())
        self.assertFalse(self.context.prepared)

    def test_symlink_ignore_rejected(self):
        (self.project / '.gitignore').unlink()
        (self.project / '.gitignore').symlink_to('a.py')
        self.reject('MISSING_GITIGNORE', self.prepare)

    def test_ignored_untracked_artifacts_allowed(self):
        self.write('__pycache__/a.pyc', 'cache')
        self.write('.DS_Store', 'cache')
        self.write('docs/API.md', '# API')
        self.prepare()
        self.assertEqual([c.path for c in self.context.changes], ['docs/API.md'])

    def test_tracked_ignored_does_not_block_jobs_or_commit(self):
        self.write('a.pyc', 'cache')
        self.git('add', '-f', 'a.pyc')
        self.git('commit', '-qm', 'legacy debris')
        self.write('pyproject.toml', '[tool.publish.jobs]\nJob="touch ran"\n')
        self.write('a.py', 'new')
        self.prepare()
        self.assertTrue((self.project / 'ran').exists())
        publish.commit(self.context, {'a.py'}, 'actual message')
        self.assertEqual(self.git('log', '-1', '--format=%B').strip(), b'actual message')

    def test_ignored_index_only_removal_remains_staged(self):
        self.write('a.pyc', 'cache')
        self.git('add', '-f', 'a.pyc')
        self.git('commit', '-qm', 'legacy debris')
        self.git('rm', '--cached', 'a.pyc')
        self.write('a.py', 'new')
        self.prepare()
        self.assertNotIn('a.pyc', self.context.message)
        publish.commit(self.context, {'a.py'}, 'update')
        self.assertTrue((self.project / 'a.pyc').exists())
        self.assertIn(b'a.pyc', self.git('ls-tree', '--name-only', 'HEAD'))
        self.assertIn(b'a.pyc', self.git('diff', '--cached', '--name-only'))

    def test_tracked_ignored_modifications_and_deletions_excluded(self):
        for name in ('.DS_Store', 'a.pyc', 'gone.pyc', ':odd.pyc'):
            self.write(name, 'old')
        self.git('--literal-pathspecs', 'add', '-f', '--', '.DS_Store', 'a.pyc', 'gone.pyc', ':odd.pyc')
        self.git('commit', '-qm', 'legacy')
        self.write('.DS_Store', 'new')
        self.write('a.pyc', 'new')
        self.write(':odd.pyc', 'new')
        (self.project / 'gone.pyc').unlink()
        self.git('add', 'a.pyc')
        self.write('a.py', 'new')
        self.prepare()
        self.assertEqual([c.path for c in self.context.changes], ['a.py'])
        self.assertNotIn('pyc', self.context.message)
        self.reject('INVALID_SELECTION', lambda: publish.commit(self.context, {'a.pyc'}, 'bad'))
        publish.commit(self.context, {'a.py'}, self.context.message)
        self.assertEqual(self.git('diff-tree', '--no-commit-id', '--name-only', '-r', 'HEAD').strip(), b'a.py')
        self.assertEqual(self.git('diff', '--cached', '--name-only').strip(), b'a.pyc')

    def test_nested_ignore_and_negation(self):
        self.write('nested/.gitignore', '*.txt\n!keep.txt\n')
        self.write('nested/skip.txt', 'skip')
        self.write('nested/keep.txt', 'keep')
        self.git('add', '-f', 'nested/skip.txt', 'nested/keep.txt', 'nested/.gitignore')
        self.git('commit', '-qm', 'nested')
        self.write('nested/skip.txt', 'new')
        self.write('nested/keep.txt', 'new')
        self.prepare()
        self.assertEqual([c.path for c in self.context.changes], ['nested/keep.txt'])

    def test_index_only_removal_with_excluded_staged_path(self):
        self.git('rm', '--cached', 'a.py')
        self.write('b.py', 'new')
        self.git('add', 'b.py')
        self.prepare()
        self.reject('INDEX_SELECTION_CONFLICT', lambda: publish.commit(self.context, {'a.py'}, 'cleanup'))
        publish.commit(self.context, {'a.py', 'b.py'}, 'cleanup')
        self.assertTrue((self.project / 'a.py').exists())
        self.assertNotIn(b'a.py', self.git('ls-tree', '--name-only', 'HEAD'))

    def test_visible_artifacts_allowed(self):
        self.write('Project.egg-info/PKG-INFO', 'metadata')
        self.write('archive.zip', 'archive')
        self.prepare()
        publish.commit(self.context, {'archive.zip'}, 'archive')
        self.assertIn(b'archive.zip', self.git('ls-tree', '--name-only', 'HEAD'))

    def test_jobs_can_generate_visible_artifacts(self):
        self.write('pyproject.toml', '[tool.publish.jobs]\nJob="touch archive.zip"\n')
        self.prepare()
        self.assertTrue((self.project / 'archive.zip').exists())

    def test_jobs_can_change_ignore(self):
        self.write('pyproject.toml', '[tool.publish.jobs]\nJob="echo extra >> .gitignore"\n')
        self.prepare()
        self.assertTrue(self.context.prepared)

    def test_commit_rejects_stale_review(self):
        self.write('a.py', 'new')
        self.prepare()
        self.write('archive.zip', 'archive')
        before = self.git('rev-parse', 'HEAD')
        self.reject('PLAN_CHANGED', lambda: publish.commit(self.context, {'a.py'}, 'update'))
        self.assertEqual(self.git('rev-parse', 'HEAD'), before)

    def test_uncommitted_ignore_allowed(self):
        self.git('rm', '--cached', '.gitignore')
        self.git('commit', '-qm', 'remove ignore')
        self.write('a.py', 'new')
        self.prepare()
        publish.commit(self.context, {'a.py'}, 'update')
        self.assertNotIn(b'.gitignore', self.git('ls-tree', '--name-only', 'HEAD'))

    def test_push_allows_committed_artifacts_and_uncommitted_ignore(self):
        self.git('rm', '--cached', '.gitignore')
        self.write('archive.zip', 'archive')
        self.git('add', 'archive.zip')
        self.git('commit', '-qm', 'debris')
        remote = self.root / 'remote.git'
        subprocess.check_call(['git', 'init', '--bare', '-q', str(remote)])
        self.git('remote', 'add', 'origin', str(remote))
        self.git('push', '-u', 'origin', 'main')
        self.write('a.py', 'new')
        self.prepare()
        publish.commit(self.context, {'a.py'}, self.context.message)
        publish.push(self.context)
        self.assertEqual(self.git('rev-parse', 'HEAD'),
                         subprocess.check_output(['git', '-C', str(remote), 'rev-parse', 'main']))

    def test_missing_history_is_warning(self):
        self.write('a.py', 'new')
        self.prepare()
        self.assertTrue(self.context.prepared)
        self.assertTrue(any(d['code'] == 'NO_DEPLOYMENT_ATTRIBUTION' for d in self.context.diagnostics))
        self.assertTrue(any('0 matched, 1 unmatched' in line for line in self.logs))


if __name__ == '__main__':
    unittest.main()
