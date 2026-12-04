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

    def test_tracked_ignored_stops_before_jobs(self):
        self.write('a.pyc', 'cache')
        self.git('add', '-f', 'a.pyc')
        self.git('commit', '-qm', 'legacy debris')
        self.write('pyproject.toml', '[tool.publish.jobs]\nJob="touch ran"\n')
        self.reject('REPOSITORY_HYGIENE_FAILED', self.prepare)
        self.assertFalse((self.project / 'ran').exists())
        self.assertTrue(any(d['code'] == 'TRACKED_IGNORED_FILES' for d in self.context.diagnostics))

    def test_index_only_cleanup_requires_explicit_commit(self):
        self.write('a.pyc', 'cache')
        self.git('add', '-f', 'a.pyc')
        self.git('commit', '-qm', 'legacy debris')
        self.git('rm', '--cached', 'a.pyc')
        self.reject('REPOSITORY_HYGIENE_FAILED', self.prepare)
        self.assertTrue(any(d['code'] == 'INDEX_ONLY_REMOVALS' for d in self.context.diagnostics))
        self.git('commit', '-qm', 'cleanup')
        self.prepare()
        self.assertTrue((self.project / 'a.pyc').exists())
        self.assertTrue(self.context.prepared)

    def test_visible_artifact_blocks(self):
        self.write('Project.egg-info/PKG-INFO', 'metadata')
        self.write('archive.zip', 'archive')
        self.reject('REPOSITORY_HYGIENE_FAILED', self.prepare)
        self.assertFalse(self.context.prepared)

    def test_jobs_cannot_generate_visible_artifacts(self):
        self.write('pyproject.toml', '[tool.publish.jobs]\nJob="touch archive.zip"\n')
        self.reject('REPOSITORY_HYGIENE_FAILED', self.prepare)
        self.assertTrue((self.project / 'archive.zip').exists())

    def test_jobs_cannot_change_ignore(self):
        self.write('pyproject.toml', '[tool.publish.jobs]\nJob="echo extra >> .gitignore"\n')
        self.reject('PREPARATION_CHANGED', self.prepare)

    def test_commit_revalidates_hygiene(self):
        self.write('a.py', 'new')
        self.prepare()
        self.write('archive.zip', 'archive')
        before = self.git('rev-parse', 'HEAD')
        self.reject('REPOSITORY_HYGIENE_FAILED', lambda: publish.commit(self.context, {'a.py'}, 'update'))
        self.assertEqual(self.git('rev-parse', 'HEAD'), before)
        self.assertFalse(self.context.prepared)

    def test_first_commit_must_include_ignore(self):
        self.git('rm', '--cached', '.gitignore')
        self.git('commit', '-qm', 'remove ignore')
        self.write('a.py', 'new')
        self.prepare()
        self.reject('UNCOMMITTED_GITIGNORE', lambda: publish.commit(self.context, {'a.py'}, 'update'))
        publish.commit(self.context, {'a.py', '.gitignore'}, 'update')
        self.assertIn(b'.gitignore', self.git('ls-tree', '--name-only', 'HEAD'))

    def test_push_blocks_debris_in_head_even_if_removed_from_index(self):
        self.write('archive.zip', 'archive')
        self.git('add', 'archive.zip')
        self.git('commit', '-qm', 'debris')
        self.git('rm', 'archive.zip')
        self.reject('COMMITTED_DEVELOPMENT_ARTIFACTS', lambda: publish.push(self.context))

    def test_push_requires_committed_ignore(self):
        self.git('rm', '--cached', '.gitignore')
        self.git('commit', '-qm', 'remove ignore')
        self.reject('UNCOMMITTED_GITIGNORE', lambda: publish.push(self.context))

    def test_missing_history_is_warning(self):
        self.write('a.py', 'new')
        self.prepare()
        self.assertTrue(self.context.prepared)
        self.assertTrue(any(d['code'] == 'NO_DEPLOYMENT_ATTRIBUTION' for d in self.context.diagnostics))
        self.assertTrue(any('0 matched, 1 unmatched' in line for line in self.logs))


if __name__ == '__main__':
    unittest.main()
