"""Regression tests for read-only Git working-tree source discovery."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from DevTools.dependency_analyzer import ImportReference, scan_repository


class RepositoryScanTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name) / 'repo'
        self.root.mkdir()
        self.git('init', '-q')
        self.git('config', 'core.excludesFile', os.devnull)

    def git(self, *args):
        subprocess.run(['git', *args], cwd=self.root, check=True, capture_output=True)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def test_working_tree_and_untracked(self):
        self.write('pkg/main.py', 'import old\n')
        self.git('add', 'pkg/main.py')
        self.write('pkg/main.py', 'import numpy.linalg\nfrom . import local\n')
        self.write('tests/test main.py', 'def f():\n    import pytest\n')
        self.write('empty.py', '# no imports\n')
        self.write('notes.txt', 'import irrelevant\n')
        result = scan_repository(self.root)
        self.assertTrue(result.complete, result.errors)
        self.assertEqual(result.files, ('empty.py', 'pkg/main.py', 'tests/test main.py'))
        self.assertEqual(result.references, (ImportReference('pkg/main.py', 1, 'numpy.linalg'),
                                             ImportReference('tests/test main.py', 2, 'pytest')))
        self.assertEqual(result, scan_repository(self.root))

    def test_exclusions(self):
        self.write('.gitignore', 'ignored/\ntracked.py\n')
        self.write('tracked.py', 'import ignored\n')
        self.git('add', '-f', 'tracked.py')
        for name in ('ignored/a.py', '.venv/a.py', 'venv/a.py', '__pycache__/a.py',
                     '.history/a.py', 'custom_env/a.py', 'nested/skip/a.py'):
            self.write(name, 'import ignored\n')
        self.write('custom_env/pyvenv.cfg', '')
        self.write('nested/.gitignore', 'skip/\n')
        self.write('good.py', 'import sys\n')
        self.write('deleted.py', 'import gone\n')
        self.git('add', 'deleted.py')
        (self.root / 'deleted.py').unlink()
        result = scan_repository(self.root)
        self.assertTrue(result.complete, result.errors)
        self.assertEqual(result.files, ('good.py',))
        self.assertEqual(result.references, (ImportReference('good.py', 1, 'sys'),))

    def test_symlinks(self):
        outside = self.root.parent / 'outside.py'
        outside.write_text('import outside\n')
        (self.root / 'link.py').symlink_to(outside)
        (self.root / 'linked_dir').symlink_to(self.root.parent, target_is_directory=True)
        self.write('pkg/old.py', 'import old\n')
        self.git('add', 'pkg/old.py')
        (self.root / 'pkg/old.py').unlink()
        (self.root / 'pkg').rmdir()
        (self.root / 'pkg').symlink_to(self.root.parent, target_is_directory=True)
        result = scan_repository(self.root)
        self.assertTrue(result.complete, result.errors)
        self.assertEqual(result.files, ())

    def test_parse_error_keeps_valid_results(self):
        self.write('bad.py', 'import !\n')
        self.write('good.py', 'import yaml\n')
        result = scan_repository(self.root)
        self.assertFalse(result.complete)
        self.assertEqual(result.files, ('good.py',))
        self.assertEqual(result.errors[0].path, 'bad.py')

    def test_read_error(self):
        self.write('bad.py', 'import yaml\n')
        with patch.object(Path, 'read_bytes', side_effect=PermissionError('Denied')):
            result = scan_repository(self.root)
        self.assertFalse(result.complete)
        self.assertEqual(result.errors[0].path, 'bad.py')

    def test_invalid_root(self):
        sub = self.root / 'pkg'
        sub.mkdir()
        self.assertFalse(scan_repository(sub).complete)
        self.assertFalse(scan_repository(self.root.parent).complete)

    def test_no_source_execution(self):
        self.write('danger.py', 'raise RuntimeError("Do not execute")\nimport scipy\n')
        result = scan_repository(self.root)
        self.assertTrue(result.complete, result.errors)
        self.assertEqual(result.references, (ImportReference('danger.py', 2, 'scipy'),))

    def test_filename_and_source_encoding(self):
        path = self.write('line\nbreak.py', '')
        path.write_bytes(b'# coding: latin-1\n# caf\xe9\nimport numpy\n')
        result = scan_repository(self.root)
        self.assertTrue(result.complete, result.errors)
        self.assertEqual(result.references, (ImportReference('line\nbreak.py', 3, 'numpy'),))

    def test_scan_does_not_write(self):
        self.write('pyproject.toml', '[project]\nname="example"\n')
        self.write('main.py', 'import numpy\n')
        self.git('add', 'main.py')
        def snapshot():
            return {path.relative_to(self.root).as_posix(): path.read_bytes()
                    for path in self.root.rglob('*') if path.is_file()}
        before = snapshot()
        self.assertTrue(scan_repository(self.root).complete)
        self.assertEqual(snapshot(), before)

    def test_empty_repository(self):
        result = scan_repository(self.root)
        self.assertTrue(result.complete, result.errors)
        self.assertEqual(result.files, ())


if __name__ == '__main__':
    unittest.main()
