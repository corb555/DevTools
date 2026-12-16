"""Regression coverage for the read-only audit, generator and CLI."""
import contextlib
import io
import os
import sys
from pathlib import Path
import subprocess
import tempfile
import tomllib
import unittest

from DevTools.dependency_analyzer import audit_repository, generate_toml, main

CATALOG = '''
[tool.dependencies.catalog]
numpy = {version="~=2.2.6", group="core"}
PyYAML = {version="~=6.0.2", group="core", imports=["yaml"]}
"ruamel.yaml" = {version="", group="core"}
pytest = {version="", group="test"}
unused = {version="", group="core"}
PySide6 = {version=">=6.8.0", group="core"}
Pillow = {version="", group="extra.group", imports=["PIL"]}
'''


class AuditTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        subprocess.run(['git', 'init', '-q'], cwd=self.root, check=True)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def config(self, declarations='dependencies=[]', extra=''):
        self.write('pyproject.toml', '[project]\nname="sample"\n' + declarations + '\n' + CATALOG + extra)

    def test_audit_and_generation(self):
        self.config('dependencies=["numpy~=2.2.6", "PyYAML==5", "unused", "other"]\n'
                    '[project.optional-dependencies]\nfull=["PySide6>=6.8.0"]')
        self.write('main.py', 'import numpy.linalg\nimport numpy\nimport sys\nimport yaml\n'
                   'from ruamel import yaml\nfrom PySide6.QtCore import QObject\n')
        self.write('tests/test_main.py', 'import pytest\n')
        result = audit_repository(self.root)
        self.assertTrue(result.complete)
        findings = {f.name: f for f in result.findings}
        self.assertEqual(findings['numpy'].statuses, ('Match',))
        self.assertEqual(len(findings['numpy'].references), 2)
        self.assertEqual(findings['PyYAML'].statuses, ('Version mismatch',))
        self.assertEqual(findings['PySide6'].statuses, ('Group mismatch',))
        self.assertEqual(findings['pytest'].statuses, ('Missing',))
        self.assertEqual(findings['unused'].statuses, ('Possibly unused',))
        self.assertIn('Declared outside catalog', findings['other'].statuses)
        parsed = tomllib.loads(generate_toml(result))['project']
        self.assertEqual(parsed['dependencies'], ['numpy~=2.2.6', 'PySide6>=6.8.0', 'PyYAML~=6.0.2', 'ruamel.yaml'])
        self.assertEqual(parsed['optional-dependencies'], {'test': ['pytest']})
        self.assertEqual(generate_toml(result), generate_toml(audit_repository(self.root)))

    def test_unknown_namespace_member(self):
        self.config()
        self.write('main.py', 'from ruamel import yaml, unknown\n')
        result = audit_repository(self.root)
        self.assertFalse(result.complete)
        self.assertEqual({f.name for f in result.findings}, {'ruamel.yaml', 'ruamel'})
        snippet = generate_toml(result)
        self.assertIn("# WARNING: Incomplete", snippet)
        self.assertEqual(tomllib.loads(snippet)["project"]["dependencies"], ["ruamel.yaml"])

    def test_local_and_standard_library(self):
        self.config(extra='\n[tool.setuptools.packages.find]\nwhere=["src"]\n')
        self.write('src/local/main.py', 'import os.path\nimport local.main\nfrom . import sibling\n')
        self.assertEqual(audit_repository(self.root).findings, ())

    def test_ignored_module_not_local(self):
        self.config()
        self.write('.gitignore', 'hidden.py\n')
        self.write('hidden.py', '')
        self.write('main.py', 'import hidden\n')
        self.assertFalse(audit_repository(self.root).complete)

    def test_multiple_declarations_and_markers(self):
        self.config('dependencies=["numpy~=2.2.6; python_version >= \'3.11\'"]\n'
                    '[project.optional-dependencies]\nfull=["numpy[extra]~=2.2.6"]')
        self.write('main.py', 'import numpy\n')
        finding = audit_repository(self.root).findings[0]
        self.assertEqual(finding.statuses, ('Group mismatch', 'Requirement mismatch', 'Multiple declarations'))
        self.assertEqual(len(finding.declarations), 2)

    def test_quoted_optional_group(self):
        self.config()
        self.write('main.py', 'from PIL import Image\n')
        parsed = tomllib.loads(generate_toml(audit_repository(self.root)))
        self.assertEqual(parsed['project']['optional-dependencies'], {'extra.group': ['Pillow']})

    def test_scan_failure_generates_partial_proposal(self):
        self.config()
        self.write('bad.py', 'import !\n')
        self.write('good.py', 'import numpy\n')
        result = audit_repository(self.root)
        self.assertFalse(result.complete)
        snippet = generate_toml(result)
        self.assertIn("# WARNING: Incomplete", snippet)
        self.assertEqual(tomllib.loads(snippet)["project"]["dependencies"], ["numpy~=2.2.6"])
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(main([str(self.root)]), 2)
        self.assertIn("SCAN ERROR", stdout.getvalue())
        self.assertIn("# WARNING: Incomplete", stdout.getvalue())
        self.assertIn("incomplete", stderr.getvalue())

    def test_cli_read_only(self):
        self.config()
        self.write('main.py', 'import numpy\n')
        original = (self.root / 'pyproject.toml').read_bytes()
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(main([str(self.root)]), 0)
        self.assertIn('numpy~=2.2.6', stdout.getvalue())
        self.assertIn('Proposed TOML', stdout.getvalue())
        self.assertEqual(stderr.getvalue(), '')
        self.assertEqual((self.root / 'pyproject.toml').read_bytes(), original)
        self.write('main.py', 'import unexpected\n')
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(main([str(self.root)]), 2)
        self.assertIn('Proposed TOML', stdout.getvalue())
        self.assertIn('dependencies = []', stdout.getvalue())
        self.assertIn('# WARNING: Incomplete', stdout.getvalue())
        self.assertEqual((self.root / 'pyproject.toml').read_bytes(), original)
        self.assertIn('incomplete', stderr.getvalue())

    def test_consolidated_unknown_and_verbose_output(self):
        self.config()
        self.write('main.py', 'from LiteBuild.status_message import BuildStart, BuildFinish\n'
                   'from LiteBuild.schema import Validator\nimport numpy.linalg\n')
        result = audit_repository(self.root)
        unknown = [f for f in result.findings if 'Not in catalog' in f.statuses]
        self.assertEqual(len(unknown), 1)
        self.assertEqual(unknown[0].name, 'LiteBuild')
        self.assertEqual(len(unknown[0].references), 2)
        for verbose in (False, True):
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                self.assertEqual(main([str(self.root)] + (['--verbose'] if verbose else [])), 2)
            output = stdout.getvalue()
            self.assertIn('Unknown import roots: 1', output)
            self.assertIn('LiteBuild: Not in catalog', output)
            self.assertEqual('BuildStart' in output, verbose)
            self.assertEqual('numpy.linalg' in output, verbose)
            self.assertIn('incomplete', stderr.getvalue())
            self.assertIn('# WARNING: Incomplete', output)
            self.assertIn('\"numpy~=2.2.6\"', output)

    def test_package_cli_outside_source_tree(self):
        self.config()
        self.write('main.py', 'import numpy\n')
        package_root = Path(__file__).resolve().parents[1]
        # Expose only the package parent, as an installed package would be.
        env = dict(os.environ, PYTHONPATH=str(package_root))
        result = subprocess.run(
            [sys.executable, '-c',
             'from DevTools import chatgpt_update, dev_workbench, git_publish; '
             'from DevTools.dependency_analyzer import main; raise SystemExit(main())',
             str(self.root), '--verbose'],
            cwd=self.root, env=env, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Proposed TOML', result.stdout)
        self.assertIn('main.py', result.stdout)

    def test_missing_catalog(self):
        self.write('pyproject.toml', '[project]\nname="sample"\n')
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(main([str(self.root)]), 2)
        self.assertNotIn('Proposed TOML', stdout.getvalue())
        self.assertIn('CONFIGURATION ERROR', stderr.getvalue())


if __name__ == '__main__':
    unittest.main()
