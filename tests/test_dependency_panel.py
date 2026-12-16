"""Qt6 regression tests for the read-only dependency panel."""
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    from PySide6.QtWidgets import QApplication
    from DevTools.dependency_panel import DependencyPanel
except ModuleNotFoundError as exc:
    if exc.name != 'PySide6':
        raise
    QApplication = None


@unittest.skipIf(QApplication is None, 'PySide6 is not installed')
class DependencyPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        subprocess.run(['git', 'init', '-q'], cwd=self.root, check=True)
        self.config = self.root / 'pyproject.toml'
        self.config.write_text('[project]\nname="example"\ndependencies=[]\n'
                               '[tool.dependencies.catalog]\n'
                               'numpy={version="~=2.2.6", group="core"}\n')
        (self.root / 'example.py').write_text('import numpy\nimport unknown_package\n')
        self.busy = []
        self.panel = DependencyPanel(self.busy.append)
        self.addCleanup(self.panel.deleteLater)
        self.panel.set_project(self.root)

    def scan(self):
        self.panel.start_scan()
        deadline = time.monotonic() + 10
        while self.panel.worker is not None and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertIsNone(self.panel.worker)

    def test_partial_proposal_and_references(self):
        original = self.config.read_bytes()
        self.scan()
        self.assertEqual(self.busy, [True, False])
        self.assertEqual(self.panel.table.topLevelItemCount(), 2)
        self.assertIn('# WARNING:', self.panel.toml.toPlainText())
        self.assertIn('numpy~=2.2.6', self.panel.toml.toPlainText())
        self.assertTrue(self.panel.copy_toml.isEnabled())
        self.panel.copy_toml.click()
        self.assertEqual(self.app.clipboard().text(), self.panel.toml.toPlainText())
        self.panel.copy_diagnostics.click()
        self.assertIn('unknown_package', self.app.clipboard().text())
        self.assertIn('example.py', self.panel.details.toPlainText())
        self.assertEqual(original, self.config.read_bytes())

    def test_default_status_then_name_sort(self):
        (self.root / 'example.py').write_text('import numpy\nimport zebra\nimport alpha\n')
        self.scan()
        rows = [self.panel.table.topLevelItem(i)
                for i in range(self.panel.table.topLevelItemCount())]
        self.assertEqual([(row.text(4), row.text(0)) for row in rows],
                         [('Missing', 'numpy'), ('Not in catalog', 'alpha'),
                          ('Not in catalog', 'zebra')])

    def test_proposal_pane_cannot_collapse(self):
        self.scan()
        splitter = self.panel.toml.parentWidget().parentWidget()
        self.assertFalse(splitter.isCollapsible(2))
        self.assertGreater(self.panel.toml.minimumHeight(), 0)
        self.assertTrue(self.panel.toml.toPlainText().strip())

    def test_refresh_clears_previous_results(self):
        self.scan()
        self.panel.set_project(self.root)
        self.assertEqual(self.panel.table.topLevelItemCount(), 0)
        self.assertFalse(self.panel.copy_toml.isEnabled())
        self.assertFalse(self.panel.copy_diagnostics.isEnabled())
        self.assertEqual(self.panel.toml.toPlainText(), '')

    def test_invalid_catalog_clears_proposal(self):
        self.scan()
        self.config.write_text('[project]\nname="example"\n')
        self.scan()
        self.assertFalse(self.panel.copy_toml.isEnabled())
        self.assertTrue(self.panel.copy_diagnostics.isEnabled())
        self.assertIn('ERROR:', self.panel.details.toPlainText())
        self.assertEqual(self.busy, [True, False, True, False])
