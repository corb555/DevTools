"""Regression tests for initial Git publication and ordinary follow-up commits."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from DevTools.git_publish import (
    PublishContext, PublishError, commit, create_release, prepare_publish, prepare_release,
    push, push_destination, push_release, review_diff, validate_project,
)


def git(repo, *args):
    """Run Git in a disposable test repository."""
    return subprocess.run(
        ['git', *args], cwd=repo, check=True, capture_output=True, text=True,
    ).stdout.strip()


class InitialPublishTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.repo = self.root / 'project'
        self.repo.mkdir()
        git(self.repo, 'init', '-b', 'main')
        git(self.repo, 'config', 'user.name', 'Test')
        git(self.repo, 'config', 'user.email', 'test@example.invalid')
        (self.repo / '.gitignore').write_text('*.pyc\n')
        self.context = PublishContext(self.repo, self.root / 'history', log=lambda _: None)

    def write(self, name, contents):
        (self.repo / name).write_text(contents)

    def prepare(self):
        prepare_publish(self.context)
        return {change.path for change in self.context.changes}

    def initial_commit(self):
        paths = self.prepare()
        commit(self.context, paths, self.context.message)

    def remote(self, name='origin'):
        path = self.root / (name + '.git')
        git(self.root, 'init', '--bare', str(path))
        git(self.repo, 'remote', 'add', name, str(path))
        return path

    def assert_error(self, code, function, *args, **kwargs):
        with self.assertRaises(PublishError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)

    def test_initial_unstaged_files_and_follow_up_commit(self):
        self.write('start.py', 'print("first")\n')
        self.write('cache.pyc', 'ignored')
        paths = self.prepare()
        self.assertEqual(paths, {'.gitignore', 'start.py'})
        self.assertEqual(self.context.head, '')
        self.assertEqual(self.context.message, 'Initial project snapshot')
        self.assertTrue(all(c.head_sha256 is None for c in self.context.changes))
        self.assertIn('+print("first")', review_diff(self.context, ['start.py']))
        self.assertFalse((self.repo / '.git/index').exists())
        commit(self.context, paths, 'First')
        self.assertEqual(git(self.repo, 'rev-list', '--count', 'HEAD'), '1')
        self.assertEqual(git(self.repo, 'ls-tree', '--name-only', 'HEAD'), '.gitignore\nstart.py')
        self.assertEqual(git(self.repo, 'status', '--porcelain'), '')
        self.write('start.py', 'print("second")\n')
        self.assertEqual(self.prepare(), {'start.py'})
        self.assertEqual(self.context.message.splitlines()[0], 'Update project')
        commit(self.context, {'start.py'}, 'Second')
        self.assertEqual(git(self.repo, 'rev-list', '--count', 'HEAD'), '2')

    def test_initial_staged_and_unselected_content_preserved(self):
        self.write('reviewed.py', 'old\n')
        self.write('unselected.py', 'staged\n')
        self.write('cache.pyc', 'ignored\n')
        git(self.repo, 'add', '-f', 'cache.pyc', 'reviewed.py', 'unselected.py')
        self.write('reviewed.py', 'new\n')
        self.write('unselected.py', 'working\n')
        self.assertEqual(self.prepare(), {'.gitignore', 'reviewed.py', 'unselected.py'})
        self.assertIn('+new', review_diff(self.context, ['reviewed.py']))
        commit(self.context, {'.gitignore', 'reviewed.py'}, 'Selected snapshot')
        self.assertEqual(git(self.repo, 'show', 'HEAD:reviewed.py'), 'new')
        self.assertEqual(git(self.repo, 'show', ':unselected.py'), 'staged')
        self.assertEqual((self.repo / 'unselected.py').read_text(), 'working\n')
        self.assertEqual(git(self.repo, 'show', ':cache.pyc'), 'ignored')
        self.assertNotIn('cache.pyc', git(self.repo, 'ls-tree', '--name-only', 'HEAD'))

    def test_deleted_staged_addition_not_reviewed(self):
        self.write('gone.py', 'staged')
        git(self.repo, 'add', 'gone.py')
        (self.repo / 'gone.py').unlink()
        self.assertEqual(self.prepare(), {'.gitignore'})

    def test_stale_initial_review_rejected(self):
        self.write('start.py', 'reviewed')
        paths = self.prepare()
        self.write('start.py', 'changed')
        self.assert_error('PLAN_CHANGED', commit, self.context, paths, 'First')
        self.assertEqual(git(self.repo, 'branch', '--list'), '')

    def test_intervening_commit_rejected(self):
        paths = self.prepare()
        git(self.repo, 'add', '.gitignore')
        git(self.repo, 'commit', '-m', 'Other initial commit')
        self.assert_error('PLAN_CHANGED', commit, self.context, paths, 'First')

    def test_first_push_and_normal_push(self):
        remote = self.remote()
        validate_project(self.context)
        initial_target = push_destination(self.context)
        self.assertEqual(initial_target, ('origin', 'refs/heads/main', True))
        self.initial_commit()
        push(self.context, expected_commit=self.context.committed,
             expected_branch='main', expected_destination=initial_target)
        self.assertEqual(git(self.repo, 'rev-parse', '--abbrev-ref', '@{upstream}'), 'origin/main')
        self.assertEqual(git(remote, 'rev-parse', 'refs/heads/main'), self.context.committed)
        self.write('next.py', 'next')
        self.initial_commit()
        push(self.context)
        self.assertEqual(git(remote, 'rev-parse', 'refs/heads/main'), self.context.committed)

    def test_missing_remote_and_unborn_push(self):
        self.assert_error('NO_COMMITS', push, self.context)
        self.initial_commit()
        self.assert_error('MISSING_REMOTE', push, self.context)
        self.assertTrue(git(self.repo, 'rev-parse', 'HEAD'))

    def test_ambiguous_remote_rejected(self):
        self.initial_commit()
        self.remote()
        self.remote('other')
        self.assert_error('INVALID_UPSTREAM', push, self.context)

    def test_changed_push_destination_rejected(self):
        self.remote()
        validate_project(self.context)
        target = push_destination(self.context)
        self.initial_commit()
        git(self.repo, 'remote', 'rename', 'origin', 'other')
        self.assert_error('PLAN_CHANGED', push, self.context, expected_destination=target)

    def test_no_release_before_initial_commit(self):
        self.write('pyproject.toml', '[project]\nversion = "0.3"\n')
        self.assert_error('NO_COMMITS', prepare_release, self.context, 'Patch')
        self.assertEqual((self.repo / 'pyproject.toml').read_text(), '[project]\nversion = "0.3"\n')

    def test_release_after_initial_push(self):
        remote = self.remote()
        self.write('pyproject.toml', '[project]\nversion = "0.3"\n')
        self.initial_commit()
        self.assertEqual(git(self.repo, 'tag', '--list'), '')
        push(self.context)
        plan = prepare_release(self.context, 'Patch')
        receipt = create_release(self.context, plan)
        push_release(self.context, receipt)
        self.assertEqual(git(remote, 'rev-parse', 'refs/tags/v0.3.1'), receipt.tag_object)
        self.assertEqual(git(remote, 'rev-parse', 'refs/heads/main'), receipt.commit)

    def test_first_push_rejects_divergent_remote(self):
        remote = self.remote()
        other = self.root / 'other'
        other.mkdir()
        git(other, 'init', '-b', 'main')
        git(other, 'config', 'user.name', 'Test')
        git(other, 'config', 'user.email', 'test@example.invalid')
        (other / 'other.txt').write_text('different')
        git(other, 'add', '.')
        git(other, 'commit', '-m', 'Remote history')
        git(other, 'push', str(remote), 'main')
        self.initial_commit()
        before = git(remote, 'rev-parse', 'refs/heads/main')
        self.assert_error('GIT_FAILED', push, self.context)
        self.assertEqual(git(remote, 'rev-parse', 'refs/heads/main'), before)
        self.assertTrue(git(self.repo, 'rev-parse', 'HEAD'))

    def test_missing_repository_and_gitignore(self):
        directory = self.root / 'not-repo'
        directory.mkdir()
        self.assert_error('MISSING_REPOSITORY', prepare_publish,
                          PublishContext(directory, self.root))
        (self.repo / '.gitignore').unlink()
        self.assert_error('MISSING_GITIGNORE', prepare_publish, self.context)

    def test_empty_review(self):
        self.write('.gitignore', '*\n')
        self.assertEqual(self.prepare(), set())
        self.assert_error('NOTHING_TO_COMMIT', commit, self.context, set(), 'First')


if __name__ == '__main__':
    unittest.main()
