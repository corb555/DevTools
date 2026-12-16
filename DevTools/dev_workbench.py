#!/usr/bin/env python3
"""Deploy updates, generate documentation, and publish Git changes from one workspace."""
from __future__ import annotations

import argparse
from pathlib import Path
import queue
import threading
from collections.abc import Iterable

from DevTools.chatgpt_update import create_deploy_panel, HISTORY_DIR, Plan
from DevTools.git_publish import (
    CONFIG, POLL_SECONDS, PublishContext, PublishError, create_publish_panel,
    discover_projects, git, decode, load_configuration, run_background_operation,
    execute_steps, run_jobs,
)

APP_NAME = 'DevWorkbench'
SETTINGS_ORGANIZATION = 'DevTools'
PROJECT_SETTING = 'project'
WINDOW_SETTING = 'geometry'
DEFAULT_ZIPDIR = 'deploy'
CONSOLE_LINES = 10000
EVENT_BATCH = 500


def workspace_projects(root: Path) -> list[Path]:
    """Discover direct Git or Python project directories, excluding symlinks."""
    projects = set(discover_projects(root))
    projects.update(path for path in root.iterdir()
                    if path.is_dir() and not path.is_symlink()
                    and (path / CONFIG).is_file())
    return sorted(projects, key=lambda path: path.name.casefold())


def run_documentation(context: PublishContext, names: Iterable[str],
                      expected_hash: str) -> None:
    """Run selected project jobs in declaration order after rechecking configuration.

    Args:
        context: Selected project and worker diagnostics.
        names: Approved job names from the displayed configuration.
        expected_hash: Configuration hash captured when the jobs were displayed.

    Raises:
        PublishError: If configuration changed, selection is invalid, or a job fails.
    """
    selected = set(names)
    execute_steps(context, load_configuration)
    if context.config_hash != expected_hash:
        raise PublishError('PLAN_CHANGED', 'Documentation configuration changed; refresh and review jobs again.')
    if not selected or not selected <= context.jobs.keys():
        raise PublishError('INVALID_SELECTION', 'Select configured documentation jobs.')
    context.jobs = {name: command for name, command in context.jobs.items() if name in selected}
    execute_steps(context, run_jobs)


def run_gui(root: Path, zipdir: Path) -> int:
    """Launch the integrated Qt6 workbench with one shared project context."""
    from PySide6.QtCore import QObject, QSettings, QTimer, Qt, Signal
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import (
        QApplication, QComboBox, QHBoxLayout, QLabel, QMainWindow, QPlainTextEdit,
        QPushButton, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
    )
    from DevTools.stylesheet import APP_STYLE, STYLE_COLORS, set_job_status, set_primary_action
    from DevTools.dependency_panel import DependencyPanel

    class ProjectContext(QObject):
        """Broadcast the explicit application-wide project selection."""
        changed = Signal(object)

        def __init__(self, parent=None):
            super().__init__(parent)
            self.path: Path | None = None

        def select(self, path: Path | None, *, refresh=False):
            if refresh or self.path != path:
                self.path = path
                self.changed.emit(path)

    class DocumentationPanel(QWidget):
        """Run explicitly selected documentation jobs without invoking Git publication."""

        def __init__(self, history_dir, on_busy, on_complete):
            super().__init__()
            self.history_dir = history_dir
            self.on_busy = on_busy
            self.on_complete = on_complete
            self.context = None
            self.worker = None
            self.events = queue.Queue()
            self.timer = QTimer(self)
            self.timer.setInterval(round(POLL_SECONDS * 1000))
            self.timer.timeout.connect(self.drain)
            layout = QVBoxLayout(self)
            self.heading = QLabel('Documentation')
            self.heading.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(self.heading)
            hint = QLabel('Select the documentation jobs configured in [tool.publish.jobs]. '
                          'Jobs run in declaration order; a failure stops the remaining jobs.')
            hint.setWordWrap(True)
            layout.addWidget(hint)
            self.jobs = QTreeWidget()
            self.jobs.setHeaderLabels(['Documentation job', 'Status'])
            self.jobs.setRootIsDecorated(False)
            self.jobs.setColumnWidth(0, 420)
            self.result = QLabel()
            self.result.setWordWrap(True)
            self.result.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(self.result)
            layout.addWidget(self.jobs, 1)
            self.console = QPlainTextEdit()
            self.console.setReadOnly(True)
            self.console.setMaximumBlockCount(CONSOLE_LINES)
            layout.addWidget(self.console, 2)
            buttons = QHBoxLayout()
            self.refresh_button = QPushButton('Refresh')
            self.refresh_button.clicked.connect(self.reload)
            self.copy_button = QPushButton('Copy Diagnostics')
            self.copy_button.clicked.connect(lambda: QApplication.clipboard().setText(self.console.toPlainText()))
            self.cancel_button = QPushButton('Cancel')
            self.cancel_button.clicked.connect(self.cancel)
            self.run_button = QPushButton('Generate')
            self.primary_action = self.run_button
            set_primary_action(self.run_button)
            self.run_button.clicked.connect(self.start)
            for button in (self.refresh_button, self.copy_button):
                buttons.addWidget(button)
            buttons.addStretch()
            buttons.addWidget(self.cancel_button)
            buttons.addWidget(self.run_button)
            layout.addLayout(buttons)
            self.jobs.itemChanged.connect(self.update_buttons)
            self.items = {}
            self.project = None
            self.update_buttons()

        def set_project(self, path):
            self.project = path
            self.reload()

        def reload(self):
            if self.worker is not None:
                return
            self.context = None
            self.items.clear()
            self.jobs.clear()
            self.console.clear()
            self.heading.setText(f'Documentation — {self.project.name}' if self.project else 'Documentation')
            if self.project is None:
                set_job_status(self.result, 'ready', 'Select a project.')
                self.update_buttons()
                return
            context = PublishContext(self.project, self.history_dir)
            try:
                load_configuration(context)
            except PublishError as exc:
                set_job_status(self.result, 'failed', f'Configuration error: {exc}')
                self.console.appendPlainText(f'ERROR [{exc.code}] {exc}')
            else:
                self.context = context
                for name, command in context.jobs.items():
                    item = QTreeWidgetItem([name, 'Pending'])
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setCheckState(0, Qt.CheckState.Checked)
                    item.setToolTip(0, command)
                    self.items[name] = item
                    self.jobs.addTopLevelItem(item)
                set_job_status(self.result, 'ready', 'Select documentation jobs.' if self.items else 'No documentation jobs configured.')
            self.update_buttons()

        def selected(self):
            return [name for name, item in self.items.items()
                    if item.checkState(0) == Qt.CheckState.Checked]

        def update_buttons(self, *_):
            busy = self.worker is not None
            self.refresh_button.setEnabled(self.project is not None and not busy)
            self.jobs.setEnabled(not busy)
            self.cancel_button.setEnabled(busy)
            self.run_button.setEnabled(not busy and self.context is not None and bool(self.selected()))

        def start(self):
            if self.worker is not None or self.context is None:
                return
            names = self.selected()
            if not names:
                return
            # Keep the displayed configuration identity immutable for this run.
            context = PublishContext(self.context.project, self.history_dir)
            expected = self.context.config_hash
            self.active_context = context
            self.events = queue.Queue()
            self.console.clear()
            for name, item in self.items.items():
                item.setText(1, 'Pending' if name in names else 'Skipped')
            set_job_status(self.result, 'running', 'Generating documentation…')
            self.worker = threading.Thread(target=run_background_operation,
                args=(context, lambda: run_documentation(context, names, expected), self.events),
                name='documentation')
            self.on_busy(True)
            self.worker.start()
            self.timer.start()
            self.update_buttons()

        def cancel(self):
            if self.worker is not None:
                self.active_context.cancel.set()
                self.cancel_button.setEnabled(False)
                set_job_status(self.result, 'running', 'Cancelling documentation…')

        def drain(self):
            for _ in range(EVENT_BATCH):
                try:
                    kind, payload = self.events.get_nowait()
                except queue.Empty:
                    return
                if kind == 'output':
                    self.console.appendPlainText(payload)
                elif kind == 'status':
                    name, status = payload
                    self.items[name].setText(1, status)
                elif kind == 'finished':
                    self.timer.stop()
                    self.worker.join()
                    self.worker = None
                    cancelled = any(d['code'] == 'CANCELLED' for d in self.active_context.diagnostics)
                    for item in self.items.values():
                        if item.text(1) == 'Pending':
                            item.setText(1, 'Not run')
                    set_job_status(self.result, 'success' if payload else 'cancelled' if cancelled else 'failed',
                                   'Documentation generated' if payload else 'Documentation cancelled' if cancelled else
                                   'Documentation failed — review diagnostics.')
                    try:
                        self.on_complete()
                    finally:
                        self.update_buttons()
                        self.on_busy(False)
                    return

    class Window(QMainWindow):
        """Own the project toolbar, four independent tabs and operation interlock."""

        def __init__(self):
            super().__init__()
            self.setWindowTitle(APP_NAME)
            self.resize(1150, 850)
            self.settings = QSettings(SETTINGS_ORGANIZATION, APP_NAME)
            geometry = self.settings.value(WINDOW_SETTING)
            if geometry is not None:
                self.restoreGeometry(geometry)
            self.busy = False
            self.project = ProjectContext(self)
            self.extra_projects = set()
            central = QWidget()
            layout = QVBoxLayout(central)
            toolbar = QHBoxLayout()
            toolbar.addWidget(QLabel('Project:'))
            self.projects = QComboBox()
            self.projects.setMinimumContentsLength(20)
            toolbar.addWidget(self.projects)
            self.refresh_button = QPushButton('Refresh')
            self.refresh_button.clicked.connect(self.refresh_projects)
            toolbar.addWidget(self.refresh_button)
            self.path_label = QLabel()
            self.path_label.setTextFormat(Qt.TextFormat.PlainText)
            self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            toolbar.addWidget(self.path_label, 1)
            self.branch = QLabel()
            self.branch.setTextFormat(Qt.TextFormat.PlainText)
            toolbar.addWidget(self.branch)
            layout.addLayout(toolbar)
            self.tabs = QTabWidget()
            history_dir = zipdir / HISTORY_DIR
            self.deploy = create_deploy_panel(root, zipdir, on_busy=self.set_busy,
                                               on_result=self.deployment_finished)
            self.docs = DocumentationPanel(history_dir, self.set_busy, self.docs_finished)
            self.publish = create_publish_panel(root, history_dir, on_busy=self.set_busy, embedded=True)
            self.tabs.addTab(self.deploy, 'Deploy')
            self.tabs.addTab(self.docs, 'Generate Docs')
            self.dependency = DependencyPanel(self.set_busy)
            self.tabs.addTab(self.dependency, 'Dependency')
            self.tabs.addTab(self.publish, 'Commit/Push')
            layout.addWidget(self.tabs, 1)
            self.setCentralWidget(central)
            self.tabs.currentChanged.connect(self.focus_primary_action)
            self.project.changed.connect(self.project_changed)
            self.projects.currentIndexChanged.connect(self.selection_changed)
            self.rebuild_projects(self.settings.value(PROJECT_SETTING, '', type=str))
            QTimer.singleShot(0, self.focus_primary_action)

        def focus_primary_action(self, *_):
            """Focus the enabled primary action in the visible workspace."""
            button = getattr(self.tabs.currentWidget(), 'primary_action', None)
            if button is not None and button.isEnabled() and button.isVisible():
                button.setFocus(Qt.FocusReason.OtherFocusReason)

        def rebuild_projects(self, preferred=''):
            paths = set(workspace_projects(root))
            paths.update(p for p in self.extra_projects if p.is_dir() and not p.is_symlink())
            # Preserve a previously deployed non-Git project on restart.
            if preferred and Path(preferred).name == preferred and preferred not in ('.', '..'):
                candidate = root / preferred
                if candidate.is_dir() and not candidate.is_symlink():
                    paths.add(candidate)
                    self.extra_projects.add(candidate)
            self.projects.blockSignals(True)
            try:
                self.projects.clear()
                for path in sorted(paths, key=lambda p: p.name.casefold()):
                    self.projects.addItem(path.name, str(path))
                index = self.projects.findText(preferred)
                self.projects.setCurrentIndex(index if index >= 0 else (0 if paths else -1))
            finally:
                self.projects.blockSignals(False)
            self.selection_changed(refresh=True)

        def refresh_projects(self):
            if not self.busy:
                self.rebuild_projects(self.project.path.name if self.project.path else '')

        def selection_changed(self, *_args, refresh=False):
            path = self.projects.currentData()
            self.project.select(Path(path) if path else None, refresh=refresh)

        def project_changed(self, path):
            self.path_label.setText(str(path) if path else '')
            self.path_label.setToolTip(str(path) if path else '')
            self.settings.setValue(PROJECT_SETTING, path.name if path else '')
            self.docs.set_project(path)
            self.dependency.set_project(path)
            self.publish.set_project(path)
            self.refresh_branch()

        def refresh_branch(self):
            path = self.project.path
            branch = '—'
            if path is not None:
                try:
                    context = PublishContext(path, zipdir / HISTORY_DIR, log=lambda _: None)
                    git_root = Path(decode(git(context, 'rev-parse', '--show-toplevel')).rstrip('\n')).resolve()
                    if git_root == path.resolve():
                        branch = decode(git(context, 'symbolic-ref', '--short', 'HEAD', allowed=(0, 1))).strip() or 'Detached HEAD'
                except (PublishError, OSError, ValueError):
                    pass
            self.branch.setText(f'Branch: {branch}')

        def deployment_finished(self, result: Plan | None):
            if result is not None and result.valid:
                path = root / result.repository
                self.extra_projects.add(path)
                self.rebuild_projects(result.repository)
            elif result is not None and result.written and self.project.path == root / result.repository:
                # Partial writes invalidate any existing review but do not select another project.
                self.project.select(self.project.path, refresh=True)

        def docs_finished(self):
            # Generated files invalidate a previous review, even after a failed job.
            self.publish.set_project(self.project.path)
            self.dependency.set_project(self.project.path)

        def set_busy(self, busy):
            self.busy = busy
            self.projects.setEnabled(not busy)
            self.refresh_button.setEnabled(not busy)
            # Disable inactive tabs, including keyboard navigation, during an operation.
            for index in range(self.tabs.count()):
                if index != self.tabs.currentIndex():
                    self.tabs.setTabEnabled(index, not busy)
            if not busy:
                if self.tabs.currentWidget() is self.publish:
                    self.dependency.set_project(self.project.path)
                self.refresh_branch()
                self.focus_primary_action()

        def closeEvent(self, event):
            if self.busy:
                self.statusBar().showMessage('Finish or cancel the current operation before closing.')
                event.ignore()
                return
            self.settings.setValue(WINDOW_SETTING, self.saveGeometry())
            super().closeEvent(event)

    app = QApplication([])
    app.setApplicationName(APP_NAME)
    app.setStyle('Fusion')
    palette = app.palette()
    for role, color in (
        (QPalette.ColorRole.Window, 'bg'), (QPalette.ColorRole.Base, 'control_bg'),
        (QPalette.ColorRole.AlternateBase, 'panel_bg'), (QPalette.ColorRole.WindowText, 'text'),
        (QPalette.ColorRole.Text, 'text'), (QPalette.ColorRole.Button, 'button_bg'),
        (QPalette.ColorRole.ButtonText, 'text'), (QPalette.ColorRole.Highlight, 'accent'),
        (QPalette.ColorRole.HighlightedText, 'accent_text'),
    ):
        palette.setColor(role, QColor(STYLE_COLORS[color]))
    app.setPalette(palette)
    app.setStyleSheet(APP_STYLE)
    window = Window()
    window.show()
    return app.exec()


def main() -> int:
    """Run from the directory containing the projects and deployment ZIP directory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--zipdir', type=Path, default=Path(DEFAULT_ZIPDIR))
    args = parser.parse_args()
    root = Path.cwd().resolve()
    zipdir = (root / args.zipdir).resolve()
    if not zipdir.is_dir():
        parser.error(f'ZIP directory does not exist: {zipdir}')
    try:
        return run_gui(root, zipdir)
    except ImportError as exc:
        parser.exit(1, f'Cannot load workbench dependencies: {exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
