"""Release-version calculations and real Git publication regression tests."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from DevTools.git_publish import (PublishContext, PublishError, create_release,
                                  current_release, prepare_release, push_release,
                                  read_release_version, release_versions,
                                  update_version_bytes)

CONFIG_BYTES = (b'# preserve CRLF and comments\r\n[project]\r\nname = "sample"\r\n'
                b'dependencies = [\r\n    "numpy",\r\n]\r\n'
                b"version  =  '1.5' # package version\r\n"
                b'[tool.example]\r\nversion = "unchanged"\r\n')


class VersionTests(unittest.TestCase):
    def test_increment(self):
        self.assertEqual(release_versions('1.5'), {'Patch': '1.5.1', 'Minor': '1.6.0', 'Major': '2.0.0'})
        self.assertEqual(release_versions('1.5.9'), {'Patch': '1.5.10', 'Minor': '1.6.0', 'Major': '2.0.0'})

    def test_invalid_versions(self):
        for value in ('1', '1.02', '1.5.0rc1', '1.5.0+build', 'v1.5.0', None):
            with self.subTest(value=value), self.assertRaises(PublishError):
                release_versions(value)

    def test_preserve_exact_bytes(self):
        self.assertEqual(update_version_bytes(CONFIG_BYTES, '1.5', '1.5.1'),
                         CONFIG_BYTES.replace(b"'1.5'", b"'1.5.1'"))


class GitReleaseTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.project = self.root / 'project'
        self.remote = self.root / 'remote.git'
        self.git(self.root, 'init', '--bare', str(self.remote))
        self.git(self.root, 'init', '-b', 'main', str(self.project))
        self.git(self.project, 'config', 'user.name', 'Release Test')
        self.git(self.project, 'config', 'user.email', 'release@example.invalid')
        self.git(self.project, 'config', 'commit.gpgsign', 'false')
        self.git(self.project, 'config', 'tag.gpgSign', 'false')
        (self.project / 'pyproject.toml').write_bytes(CONFIG_BYTES)
        (self.project / '.gitignore').write_text('__pycache__/\n')
        self.git(self.project, 'add', '.')
        self.git(self.project, 'commit', '-m', 'Initial commit')
        self.git(self.project, 'remote', 'add', 'origin', str(self.remote))
        self.git(self.project, 'push', '-u', 'origin', 'main')
        self.context = PublishContext(self.project, self.root / '.history', log=lambda _: None)
        self.initial_head = self.git(self.project, 'rev-parse', 'HEAD')

    @staticmethod
    def git(cwd, *args):
        return subprocess.run(['git', *args], cwd=cwd, check=True,
                              capture_output=True, text=True).stdout.strip()

    def assert_unmodified(self):
        self.assertEqual(self.git(self.project, 'rev-parse', 'HEAD'), self.initial_head)
        self.assertEqual((self.project / 'pyproject.toml').read_bytes(), CONFIG_BYTES)

    def test_create_atomic_release(self):
        plan = prepare_release(self.context, 'Minor')
        receipt = create_release(self.context, plan)
        self.assertEqual(self.git(self.project, 'log', '-1', '--format=%s'), 'Release 1.6.0')
        self.assertEqual(self.git(self.project, 'diff-tree', '--no-commit-id', '--name-only', '-r', 'HEAD'),
                         'pyproject.toml')
        self.assertEqual((self.project / 'pyproject.toml').read_bytes(), CONFIG_BYTES.replace(b"'1.5'", b"'1.6.0'"))
        self.assertEqual(self.git(self.project, 'cat-file', '-t', 'v1.6.0'), 'tag')
        self.assertEqual(self.git(self.project, 'status', '--porcelain'), '')
        push_release(self.context, receipt)
        self.assertEqual(self.git(self.remote, 'rev-parse', 'refs/heads/main'), receipt.commit)
        self.assertEqual(self.git(self.remote, 'rev-parse', 'refs/tags/v1.6.0'), receipt.tag_object)
        retry = current_release(self.context)
        push_release(self.context, retry)
        self.assertEqual(self.git(self.project, 'rev-parse', 'HEAD'), receipt.commit)

    def test_dirty_and_staged_block(self):
        (self.project / 'new.txt').write_text('not part of release')
        for staged in (False, True):
            if staged:
                self.git(self.project, 'add', 'new.txt')
            with self.assertRaisesRegex(PublishError, 'working tree and index'):
                prepare_release(self.context, 'Patch')
            self.assert_unmodified()

    def test_stale_plan(self):
        plan = prepare_release(self.context, 'Patch')
        self.git(self.project, 'commit', '--allow-empty', '-m', 'New HEAD')
        with self.assertRaisesRegex(PublishError, 'changed'):
            create_release(self.context, plan)
        self.assertEqual(read_release_version(self.project)[0], '1.5')

    def test_local_duplicate(self):
        self.git(self.project, 'tag', 'v1.5.1')
        with self.assertRaisesRegex(PublishError, 'Local tag'):
            prepare_release(self.context, 'Patch')
        self.assert_unmodified()

    def test_remote_duplicate(self):
        plan = prepare_release(self.context, 'Patch')
        self.git(self.project, 'push', 'origin', 'HEAD:refs/tags/v1.5.1')
        with self.assertRaisesRegex(PublishError, 'Remote tag'):
            create_release(self.context, plan)
        self.assert_unmodified()

    def test_remote_advanced(self):
        plan = prepare_release(self.context, 'Patch')
        self.git(self.project, 'commit', '--allow-empty', '-m', 'Incoming')
        self.git(self.project, 'push', 'origin', 'main')
        self.git(self.project, 'reset', '--hard', self.initial_head)
        with self.assertRaisesRegex(PublishError, 'incoming or divergent'):
            create_release(self.context, plan)
        self.assert_unmodified()

    def test_non_atomic_explicit_retry(self):
        self.git(self.remote, 'config', 'receive.advertiseAtomic', 'false')
        receipt = create_release(self.context, prepare_release(self.context, 'Major'))
        with self.assertRaises(PublishError) as caught:
            push_release(self.context, receipt)
        self.assertEqual(caught.exception.code, 'ATOMIC_PUSH_UNSUPPORTED')
        self.assertEqual(self.git(self.remote, 'rev-parse', 'refs/heads/main'), self.initial_head)
        self.assertEqual(self.git(self.remote, 'tag'), '')
        retry = current_release(self.context)
        push_release(self.context, retry, allow_non_atomic=True)
        self.assertEqual(self.git(self.remote, 'rev-parse', 'refs/heads/main'), receipt.commit)
        self.assertEqual(self.git(self.remote, 'rev-parse', 'refs/tags/v2.0.0'), receipt.tag_object)
        self.assertEqual(self.git(self.project, 'rev-parse', 'HEAD'), receipt.commit)

    def test_missing_upstream(self):
        self.git(self.project, 'branch', '--unset-upstream')
        with self.assertRaisesRegex(PublishError, 'upstream'):
            prepare_release(self.context, 'Patch')
        self.assert_unmodified()


if __name__ == '__main__':
    unittest.main()
