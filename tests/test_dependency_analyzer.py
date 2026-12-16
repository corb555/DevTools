"""Regression tests for shared import analysis and catalog definitions."""
from pathlib import Path
import tempfile
import unittest

from DevTools.dependency_analyzer import DependencyCatalog, DependencyContract, discover_imports
from DevTools.chatgpt_update import Plan, audit_imports


def catalog(**entries):
    return DependencyCatalog.from_config({'tool': {'dependencies': {'catalog': entries}}})


class CatalogTests(unittest.TestCase):
    def test_policy(self):
        result = catalog(numpy={'version': '~=2.2.6', 'group': 'core'},
                         PyYAML={'version': '~=6.0.2', 'group': 'core', 'imports': ['yaml']},
                         PySide6={'version': '>=6.8.0', 'group': 'full'},
                         **{'ruamel.yaml': {'version': '', 'group': 'core'}})
        self.assertEqual(result.resolve('numpy.linalg').requirement, 'numpy~=2.2.6')
        self.assertEqual(result.resolve('yaml').distribution, 'PyYAML')
        self.assertEqual(result.resolve('PySide6.QtCore').group, 'full')
        self.assertEqual(result.resolve('ruamel.yaml.comments').requirement, 'ruamel.yaml')
        self.assertIsNone(result.resolve('ruamel'))
        self.assertIsNone(result.resolve('numpy_extra'))
        self.assertIsNone(result.resolve('requests'))
        self.assertIsNone(result.resolve('pyyaml'))

    def test_longest_prefix(self):
        result = catalog(a={'version': '', 'group': 'core', 'imports': ['ns']},
                         b={'version': '', 'group': 'full', 'imports': ['ns.sub']})
        self.assertEqual(result.resolve('ns.sub.module').distribution, 'b')
        self.assertEqual(result.resolve('ns.other').distribution, 'a')

    def test_invalid_definitions(self):
        invalid = [{}, {'version': '', 'group': 'core', 'extra': True},
                   {'version': 'latest', 'group': 'core'}, {'version': '', 'group': 'Core'},
                   {'version': '', 'group': 'core', 'imports': []},
                   {'version': '', 'group': 'core', 'imports': ['bad-name']},
                   {'version': '', 'group': 'core', 'imports': ['x', 'x']}]
        for definition in invalid:
            with self.subTest(definition=definition), self.assertRaises(ValueError):
                catalog(package=definition)

    def test_ambiguous_import(self):
        with self.assertRaisesRegex(ValueError, 'Ambiguous import'):
            catalog(a={'version': '', 'group': 'core', 'imports': ['x']},
                    b={'version': '', 'group': 'full', 'imports': ['x']})

    def test_normalized_duplicate(self):
        with self.assertRaisesRegex(ValueError, 'Duplicate normalized'):
            catalog(**{'foo-bar': {'version': '', 'group': 'core', 'imports': ['foo']},
                       'foo_bar': {'version': '', 'group': 'full'}})

    def test_missing_catalog(self):
        with self.assertRaises(ValueError):
            DependencyCatalog.from_config({})

    def test_toml_load(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'pyproject.toml'
            path.write_text('[tool.dependencies.catalog]\n"ruamel.yaml" = {version="", group="core"}\n', encoding='utf-8')
            self.assertEqual(DependencyCatalog.load(path).resolve('ruamel.yaml').distribution, 'ruamel.yaml')


class ExtractionTests(unittest.TestCase):
    def test_discovery(self):
        data = b'import numpy.linalg as n, yaml\nfrom ruamel.yaml import YAML\nfrom . import local\ndef f():\n    import scipy.stats\n'
        self.assertEqual(discover_imports(data, 'test.py'), [(1, 'numpy.linalg'), (1, 'yaml'), (2, 'ruamel.yaml'), (5, 'scipy.stats')])

    def test_deployment_diagnostics(self):
        contract = DependencyContract(frozenset({'pyyaml'}), {'yaml': 'PyYAML'}, frozenset({'local'}))
        plan = Plan(Path('archive.zip'))
        audit_imports(b'import sys, local, yaml\nimport scipy.stats, scipy.linalg\nfrom . import x\n', 'a.py', contract, plan)
        self.assertEqual(len(plan.diagnostics), 1)
        diagnostic = plan.diagnostics[0]
        self.assertEqual((diagnostic.code, diagnostic.path, diagnostic.details['line'], diagnostic.details['distribution']), ('UNDECLARED_DEPENDENCY', 'a.py', 2, 'scipy'))
        self.assertTrue(plan.valid)

    def test_parse_failure(self):
        plan = Plan(Path('archive.zip'))
        audit_imports(b'import !', 'a.py', DependencyContract(frozenset(), {}, frozenset()), plan)
        self.assertEqual(plan.diagnostics[0].code, 'IMPORT_AUDIT_FAILED')

    def test_existing_contract(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'pyproject.toml'
            path.write_text('[project]\ndependencies=["PyYAML~=6.0.2"]\n[project.optional-dependencies]\nfull=["PySide6>=6.8.0"]\n[tool.chatgpt_update.import_names]\nyaml="PyYAML"\n', encoding='utf-8')
            contract = DependencyContract.load(path, ['local/__init__.py'])
            for module in ['yaml', 'PySide6', 'local', 'sys']:
                self.assertTrue(contract.permits(module))
            self.assertFalse(contract.permits('scipy'))


if __name__ == '__main__':
    unittest.main()
