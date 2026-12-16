"""Read-only Qt6 presentation of the shared dependency audit."""
from __future__ import annotations

from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from typing import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit,
    QPushButton, QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from DevTools.dependency_analyzer import (
    DependencyAudit, DependencyFinding, audit_repository, format_audit, generate_toml,
)

from DevTools.stylesheet import set_job_status, set_primary_action

POLL_INTERVAL_MS = 100
COLUMN_LABELS = ('Distribution / import', 'Version', 'Group', 'References', 'Status')
FINDING_ROLE = Qt.ItemDataRole.UserRole
REFERENCE_COLUMN = 3
STATUS_COLUMN = 4
MIN_PROPOSAL_HEIGHT = 160
INITIAL_SPLITTER_SIZES = (300, 140, 260)


class FindingItem(QTreeWidgetItem):
    """Sort reference counts numerically and status ties by distribution name."""

    def __lt__(self, other: QTreeWidgetItem) -> bool:
        tree = self.treeWidget()
        if tree is not None and tree.sortColumn() == REFERENCE_COLUMN:
            return int(self.text(REFERENCE_COLUMN)) < int(other.text(REFERENCE_COLUMN))
        if tree is not None and tree.sortColumn() == STATUS_COLUMN:
            return (self.text(STATUS_COLUMN).casefold(), self.text(0).casefold()) < (
                other.text(STATUS_COLUMN).casefold(), other.text(0).casefold())
        return super().__lt__(other)


class DependencyPanel(QWidget):
    """Display dependency findings and copyable proposals for one project.

    Args:
        on_busy: Workbench operation interlock callback.
        parent: Optional parent widget.
    """

    def __init__(self, on_busy: Callable[[bool], None], parent: QWidget | None = None):
        super().__init__(parent)
        self.on_busy = on_busy
        self.project: Path | None = None
        self.audit: DependencyAudit | None = None
        self.worker: Thread | None = None
        self.results: Queue = Queue()
        self.diagnostics = ''
        self.timer = QTimer(self)
        self.timer.setInterval(POLL_INTERVAL_MS)
        self.timer.timeout.connect(self._finish_scan)

        layout = QVBoxLayout(self)
        self.heading = QLabel('Dependency')
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.heading)
        self.job_status = QLabel()
        self.job_status.setWordWrap(True)
        self.job_status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.job_status)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.summary)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        self.table = QTreeWidget()
        self.table.setHeaderLabels(list(COLUMN_LABELS))
        self.table.setRootIsDecorated(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        self.table.sortItems(STATUS_COLUMN, Qt.SortOrder.AscendingOrder)
        header = self.table.header()
        for column in range(len(COLUMN_LABELS) - 1):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        self.table.currentItemChanged.connect(self._show_finding)
        splitter.addWidget(self.table)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setPlaceholderText('Select a dependency to inspect source references and declarations.')
        splitter.addWidget(self.details)
        proposal = QWidget()
        proposal_layout = QVBoxLayout(proposal)
        proposal_layout.setContentsMargins(0, 0, 0, 0)
        self.notice = QLabel('Proposed TOML — replace only dependency sections.')
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        proposal_layout.addWidget(self.notice)
        self.toml = QPlainTextEdit()
        self.toml.setReadOnly(True)
        self.toml.setMinimumHeight(MIN_PROPOSAL_HEIGHT)
        self.toml.setPlaceholderText('Scan the project to generate dependency declarations.')
        proposal_layout.addWidget(self.toml)
        splitter.addWidget(proposal)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setStretchFactor(2, 3)
        splitter.setSizes(list(INITIAL_SPLITTER_SIZES))
        layout.addWidget(splitter, 1)
        buttons = QHBoxLayout()
        self.copy_diagnostics = QPushButton('Copy Diagnostics')
        self.copy_diagnostics.clicked.connect(self._copy_diagnostics)
        self.copy_toml = QPushButton('Copy TOML')
        self.copy_toml.clicked.connect(self._copy_toml)
        self.scan_button = QPushButton('Scan Project')
        self.primary_action = self.scan_button
        set_primary_action(self.scan_button)
        self.scan_button.clicked.connect(self.start_scan)
        buttons.addWidget(self.copy_diagnostics)
        buttons.addWidget(self.copy_toml)
        buttons.addStretch()
        buttons.addWidget(self.scan_button)
        layout.addLayout(buttons)
        self.set_project(None)

    def set_project(self, path: Path | None) -> None:
        """Invalidate all results, including when refreshing the same project."""
        if self.worker is not None:
            raise RuntimeError('Cannot change project during dependency scan')
        self.project = path
        self.heading.setText(f'Dependency — {path.name}' if path else 'Dependency')
        self._clear_results()
        self.summary.clear()
        set_job_status(self.job_status, 'ready', 'Scan the selected project.' if path else 'Select a project.')
        self._update_buttons()

    def _clear_results(self) -> None:
        self.audit = None
        self.diagnostics = ''
        self.table.clear()
        self.details.clear()
        self.toml.clear()
        self.notice.setText('Proposed TOML — replace only dependency sections.')

    def _update_buttons(self) -> None:
        idle = self.worker is None
        self.scan_button.setEnabled(idle and self.project is not None)
        self.copy_diagnostics.setEnabled(idle and bool(self.diagnostics))
        self.copy_toml.setEnabled(idle and self.audit is not None and bool(self.toml.toPlainText()))

    def start_scan(self) -> None:
        """Run the existing analyzer on a worker thread without touching Qt there."""
        if self.project is None or self.worker is not None:
            return
        self._clear_results()
        self.summary.clear()
        set_job_status(self.job_status, 'running', 'Scanning project…')
        self.results = Queue()
        self.worker = Thread(target=self._scan, args=(self.project, self.results), name='dependency-scan')
        self.on_busy(True)
        self._update_buttons()
        try:
            self.worker.start()
        except RuntimeError as exc:
            self.worker = None
            self._show_error(str(exc))
            self._update_buttons()
            self.on_busy(False)
            return
        self.timer.start()

    @staticmethod
    def _scan(project: Path, results: Queue) -> None:
        """Return plain data; all presentation stays on the GUI thread."""
        try:
            audit = audit_repository(project)
            results.put((audit, format_audit(audit, verbose=True), generate_toml(audit)))
        except Exception as exc:
            results.put((None, f'{type(exc).__name__}: {exc}', ''))

    def _finish_scan(self) -> None:
        try:
            audit, diagnostics, proposal = self.results.get_nowait()
        except Empty:
            return
        self.timer.stop()
        if self.worker is not None:
            self.worker.join()
        self.worker = None
        try:
            if audit is None:
                self._show_error(diagnostics)
            else:
                self._show_audit(audit, diagnostics, proposal)
        finally:
            self._update_buttons()
            self.on_busy(False)

    def _show_error(self, message: str) -> None:
        set_job_status(self.job_status, 'failed', 'Dependency analysis failed — review diagnostics.')
        self.diagnostics = f'Project: {self.project}\nERROR: {message}'
        self.details.setPlainText(self.diagnostics)
        self.notice.setText('No TOML generated.')

    def _show_audit(self, audit: DependencyAudit, diagnostics: str, proposal: str) -> None:
        self.audit = audit
        set_job_status(self.job_status,
                       'success' if audit.complete and proposal.strip() else 'warning',
                       'Dependency scan completed — review findings.' if audit.complete and proposal.strip()
                       else 'Dependency scan finished with an incomplete proposal — review diagnostics.')
        self.diagnostics = f'Project: {self.project}\n{diagnostics}'
        findings = audit.findings
        count = lambda status: sum(status in f.statuses for f in findings)
        self.summary.setText(
            f'Python files: {len(audit.scan.files)}  |  '
            f'Distributions: {sum(bool(f.entry and f.references) for f in findings)}  |  '
            f'Match: {count("Match")}  |  Missing: {count("Missing")}  |  '
            f'Version mismatch: {count("Version mismatch")}  |  Group mismatch: {count("Group mismatch")}\n'
            f'Possibly unused: {count("Possibly unused")}  |  Unknown roots: {count("Not in catalog")}  |  '
            f'Scan errors: {len(audit.scan.errors)}'
        )
        self.table.setSortingEnabled(False)
        for index, finding in enumerate(findings):
            entry = finding.entry
            row = FindingItem([finding.name, entry.version if entry else '—',
                               entry.group if entry else '—', str(len(finding.references)),
                               ', '.join(finding.statuses)])
            row.setData(0, FINDING_ROLE, index)
            self.table.addTopLevelItem(row)
        self.table.setSortingEnabled(True)
        self.table.sortItems(STATUS_COLUMN, Qt.SortOrder.AscendingOrder)
        self.toml.setPlainText(proposal)
        self.toml.moveCursor(QTextCursor.MoveOperation.Start)
        if not proposal.strip():
            self.notice.setText('No TOML returned by the dependency analyzer. Review diagnostics.')
            self.diagnostics += '\nERROR: Dependency analyzer returned an empty TOML proposal.'
        else:
            self.notice.setText('WARNING: Incomplete proposal. Review unresolved imports and scan errors before copying.'
                                if not audit.complete else
                                'Proposed TOML — review omissions and changes; replace only dependency sections.')
        if audit.scan.errors:
            self.details.setPlainText('\n'.join(f'SCAN ERROR {e.path!r}: {e.message}' for e in audit.scan.errors))
        elif self.table.topLevelItemCount():
            self.table.setCurrentItem(self.table.topLevelItem(0))

    def _show_finding(self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None) -> None:
        if current is None or self.audit is None:
            return
        finding: DependencyFinding = self.audit.findings[current.data(0, FINDING_ROLE)]
        lines = [f'{finding.name}: {", ".join(finding.statuses)}']
        if finding.entry is not None:
            lines.append(f'Catalog [{finding.entry.group}]: {finding.entry.requirement}')
        lines.extend(f'Existing [{d.group}]: {d.requirement}' for d in finding.declarations)
        lines.extend(['', f'Source references: {len(finding.references)}'])
        for ref in finding.references:
            members = f' (from-import members: {", ".join(ref.members)})' if ref.members else ''
            lines.append(f'{ref.path}:{ref.line}: {ref.module}{members}')
        if self.audit.scan.errors:
            lines.extend(['', 'Scan errors:'])
            lines.extend(f'{e.path!r}: {e.message}' for e in self.audit.scan.errors)
        self.details.setPlainText('\n'.join(lines))

    def _copy_diagnostics(self) -> None:
        QApplication.clipboard().setText(self.diagnostics)

    def _copy_toml(self) -> None:
        QApplication.clipboard().setText(self.toml.toPlainText())
