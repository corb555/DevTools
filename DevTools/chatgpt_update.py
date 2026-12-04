#!/usr/bin/env python3
"""Preview and deploy canonical ChatGPT ZIP archives into local repositories."""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime
import difflib
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import tempfile
import zipfile

MANIFEST = 'deployment.json'
CHANGE_LOG = 'docs/CHANGE_LOG.md'
HISTORY_DIR = 'history'
WARNING_LIMIT = 6
SCAN_EXCLUDED_DIRS = frozenset({'.git', '.hg', '.svn', '__pycache__', '.venv', 'venv', '.tox', '.nox', '.pytest_cache', '.mypy_cache', '.ruff_cache'})
COMMON_MODULE_NAMES = frozenset({'__init__.py', '__main__.py'})
SHA_PATTERN = re.compile(r'[0-9a-f]{64}')


@dataclass(frozen=True)
class Diagnostic:
    severity: str
    code: str
    message: str
    path: str = ''
    details: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Action:
    path: str
    action: str
    source_sha256: str | None
    payload_sha256: str


@dataclass
class Plan:
    archive: Path
    repository: str = ''
    archive_sha256: str = ''
    actions: list[Action] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    written: list[str] = field(default_factory=list)
    manifest: dict = field(default_factory=dict)
    comparisons: list[str] = field(default_factory=list)
    history_path: str = ''
    changelog_path: str = ''

    @property
    def valid(self) -> bool:
        return not any(d.severity == 'error' for d in self.diagnostics)

    def report(self) -> str:
        """Return human-readable and structured diagnostic output."""
        lines = [f'Archive: {self.archive.name}', f'Repository: {self.repository or "unknown"}']
        if self.manifest:
            lines.extend([self.manifest['title'], self.manifest['description']])
        lines.extend(f'{a.action.upper():10} {a.path}' for a in self.actions)
        for d in self.diagnostics:
            lines.append(f'{d.severity.upper()} [{d.code}] {d.path}: {d.message}')
            for match in d.details.get('matches', []):
                lines.append(f'    {match}')
            for item in d.details.get('copies', []):
                lines.append(f"    {item['path']}: {item['size']} bytes, {item['modified_at']}, SHA-256 {item['sha256']}")
            if 'identical_contents' in d.details:
                lines.append(f"    Identical existing copies: {d.details['identical_contents']}; newest: {d.details['newest_paths']}")
        if self.history_path:
            lines.append(f'History: {self.history_path}')
        if self.changelog_path:
            lines.append(f'Change log: {self.changelog_path}')
        lines.append(f'Files written: {len(self.written)}')
        if self.written:
            lines.extend(f'WRITTEN    {path}' for path in self.written)
        lines.append(json.dumps({'archive': self.archive.name, 'repository': self.repository,
                                 'diagnostics': [asdict(d) for d in self.diagnostics],
                                 'files_written': len(self.written), 'written_paths': self.written, 'history_path': self.history_path, 'changelog_path': self.changelog_path}, indent=2))
        return '\n'.join(lines)

    def error(self, code: str, message: str, path: str = '', **details) -> None:
        self.diagnostics.append(Diagnostic('error', code, message, path, details))

    def warn(self, code: str, message: str, path: str = '', **details) -> None:
        self.diagnostics.append(Diagnostic('warning', code, message, path, details))


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'Duplicate JSON key: {key}')
        result[key] = value
    return result


def safe_parts(name: str) -> tuple[str, ...]:
    if not isinstance(name, str) or not name or '\\' in name or '\x00' in name:
        raise ValueError('Invalid path spelling')
    parts = tuple(name.split('/'))
    if any(not p or p in ('.', '..') or ':' in p or p.casefold() == '.git' for p in parts):
        raise ValueError('Unsafe or noncanonical path')
    return parts


def artifact(name: str) -> bool:
    parts = PurePosixPath(name).parts
    return bool(parts) and (parts[0] == '__MACOSX' or parts[-1] == '.DS_Store')


class DeploymentEngine:
    """Validate archives and write only explicitly declared repository files.

    Args:
        root: Directory containing destination projects.
    """

    def __init__(self, root: Path):
        self.root = root.resolve(strict=True)

    def target(self, repository: str, relative: str) -> Path:
        parts = safe_parts(relative)
        current = self.root
        for index, part in enumerate((repository, *parts)):
            current = current / part
            if current.is_symlink():
                raise ValueError(f'Symbolic link in destination: {current}')
            if current.exists():
                if index < len(parts) and not current.is_dir():
                    raise ValueError(f'Parent is not a directory: {current}')
                if index == len(parts) and not current.is_file():
                    raise ValueError(f'Target is not a regular file: {current}')
                if index == len(parts) and not stat.S_ISREG(current.stat().st_mode):
                    raise ValueError(f'Target is not a regular file: {current}')
        return current

    @staticmethod
    def scan_project(repository: Path) -> set[str]:
        """Scan actual project files without version-control dependencies.

        Args:
            repository: Project root to scan.

        Returns:
            Relative POSIX paths of regular files outside excluded caches and
            virtual environments. Symbolic links are not followed.

        Raises:
            OSError: A directory cannot be scanned.
        """
        def fail(error: OSError) -> None:
            raise error

        paths = set()
        for directory, dirs, files in os.walk(repository, onerror=fail, followlinks=False):
            parent = Path(directory)
            dirs[:] = sorted(name for name in dirs
                             if name not in SCAN_EXCLUDED_DIRS
                             and not (parent / name).is_symlink()
                             and not (parent / name / 'pyvenv.cfg').is_file())
            for name in files:
                path = parent / name
                if not path.is_symlink() and stat.S_ISREG(path.lstat().st_mode):
                    paths.add(path.relative_to(repository).as_posix())
        return paths

    @staticmethod
    def compare_copies(repository: Path, paths: list[str]) -> tuple[list[dict], list[str]]:
        """Describe existing copies and generate unified text comparisons."""
        copies, contents, comparisons = [], [], []
        for relative in paths:
            path = repository / relative
            info = path.stat()
            data = path.read_bytes()
            copies.append({'path': relative, 'size': len(data), 'mtime_ns': info.st_mtime_ns,
                           'modified_at': datetime.fromtimestamp(info.st_mtime).astimezone().isoformat(),
                           'sha256': digest(data)})
            contents.append(data)
        for index in range(1, len(paths)):
            if contents[0] == contents[index]:
                comparisons.append(f'{paths[0]} == {paths[index]} (byte-identical)')
                continue
            try:
                left, right = (contents[i].decode('utf-8').splitlines(keepends=True) for i in (0, index))
                comparisons.append(''.join(difflib.unified_diff(left, right, paths[0], paths[index]))
                                   or f'{paths[0]} differs from {paths[index]} in bytes only')
            except UnicodeError:
                comparisons.append(f'{paths[0]} != {paths[index]} (non-UTF-8 contents)')
        return copies, comparisons

    @staticmethod
    def atomic_write(path: Path, data: bytes) -> None:
        """Write metadata atomically, preserving existing permissions."""
        path.parent.mkdir(parents=True, exist_ok=True)
        mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
        fd, name = tempfile.mkstemp(dir=path.parent, prefix='.deploy-')
        temporary = Path(name)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.chmod(mode)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def history_target(self, plan: Plan) -> Path:
        """Resolve an archive-specific receipt without following symlinks."""
        directory = plan.archive.parent / HISTORY_DIR
        for path in (directory, directory / plan.repository):
            if path.is_symlink() or (path.exists() and not path.is_dir()):
                raise ValueError(f'Invalid history directory: {path}')
        result = directory / plan.repository / f'{plan.archive_sha256}.json'
        if result.is_symlink() or (result.exists() and not result.is_file()):
            raise ValueError(f'Invalid history record: {result}')
        return result

    def record_deployment(self, plan: Plan) -> None:
        """Persist a retry-safe receipt and prepend its change-log entry."""
        receipt = self.history_target(plan)
        if receipt.exists():
            record = json.loads(receipt.read_text(encoding='utf-8'))
            if (record.get('deployment_id') != plan.archive_sha256 or
                    record.get('manifest') != plan.manifest or
                    {r['path']: r['deployed_sha256'] for r in record['deployment_results']} !=
                    {a.path: a.payload_sha256 for a in plan.actions}):
                raise ValueError(f'Inconsistent existing receipt: {receipt}')
        else:
            record = {'deployment_id': plan.archive_sha256,
                      'deployed_at': datetime.now().astimezone().isoformat(),
                      'archive_name': plan.archive.name, 'manifest': plan.manifest,
                      'deployment_results': [{'path': a.path, 'action': a.action,
                                              'deployed_sha256': a.payload_sha256} for a in plan.actions]}
            self.atomic_write(receipt, (json.dumps(record, indent=2, ensure_ascii=False) + '\n').encode('utf-8'))
        plan.history_path = str(receipt)
        changelog = self.target(plan.repository, CHANGE_LOG)
        text = changelog.read_text(encoding='utf-8') if changelog.exists() else f'# {plan.repository} Change Log\n'
        marker = f'<!-- deployment:{plan.archive_sha256} -->'
        if marker not in text.splitlines():
            date = datetime.fromisoformat(record['deployed_at']).date().isoformat()
            title = plan.manifest['title'].strip()
            description = plan.manifest['description'].strip()
            entry = f'{marker}\n### {title}\n\n{description}\n\n'
            heading = f'## {date}\n'
            lines = text.splitlines(keepends=True)
            if heading in lines:
                index = lines.index(heading) + 1
                lines.insert(index, '\n' + entry)
                updated = ''.join(lines)
            else:
                index = 1 if lines and lines[0].startswith('# ') else 0
                lines.insert(index, '\n' + heading + '\n' + entry)
                updated = ''.join(lines)
            self.atomic_write(changelog, updated.encode('utf-8'))
        plan.changelog_path = str(changelog)

    def preview(self, archive: Path) -> Plan:
        """Validate the complete archive without modifying repository files."""
        plan = Plan(archive)
        try:
            plan.archive_sha256 = file_digest(archive)
            with zipfile.ZipFile(archive) as z:
                self._inspect(z, plan)
        except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError) as exc:
            plan.error('ARCHIVE_CORRUPT', str(exc))
        return plan

    def _inspect(self, z: zipfile.ZipFile, plan: Plan) -> None:
        members = {}
        folded = set()
        for info in z.infolist():
            name = info.filename.rstrip('/') if info.is_dir() else info.filename
            try:
                safe_parts(name)
                mode = stat.S_IFMT(info.external_attr >> 16)
                if mode not in (0, stat.S_IFREG, stat.S_IFDIR) or (mode == stat.S_IFDIR and not info.is_dir()):
                    raise ValueError('Nonregular archive member')
                if artifact(name):
                    continue
                if name.casefold() in folded:
                    raise ValueError('Duplicate or case-conflicting archive path')
                folded.add(name.casefold())
                if not info.is_dir():
                    members[name] = info
            except ValueError as exc:
                plan.error('INVALID_DESTINATION_PATH', str(exc), name)
        if MANIFEST not in members:
            plan.error('MISSING_MANIFEST', 'Required root deployment.json is missing. Regenerate the archive.')
            return
        if not plan.valid:
            return
        try:
            manifest = json.loads(z.read(members[MANIFEST]), object_pairs_hook=unique_object)
            if not isinstance(manifest, dict) or set(manifest) != {'repository', 'title', 'description', 'files'}:
                raise ValueError('Expected repository, title, description and files fields only')
            for key in ('title', 'description'):
                value = manifest[key]
                if not isinstance(value, str) or not value.strip() or '\x00' in value:
                    raise ValueError(f'{key} must be nonempty text')
            if len(manifest['title'].splitlines()) != 1:
                raise ValueError('title must be one line')
            plan.manifest = manifest
            repo, files = manifest['repository'], manifest['files']
            if len(safe_parts(repo)) != 1 or not isinstance(files, dict) or not files:
                raise ValueError('Expected one repository and a nonempty files mapping')
            plan.repository = repo
            expected = {MANIFEST}
            seen = set()
            for path, spec in files.items():
                safe_parts(path)
                if artifact(path) or path.casefold() in seen or path.casefold() == CHANGE_LOG.casefold():
                    raise ValueError(f'Duplicate or reserved path: {path}')
                seen.add(path.casefold())
                if not isinstance(spec, dict):
                    raise ValueError(f'Invalid declaration: {path}')
                action = spec.get('action')
                if action == 'add' and set(spec) == {'action'}:
                    pass
                elif action == 'replace' and set(spec) == {'action', 'source_sha256'} and isinstance(spec['source_sha256'], str) and SHA_PATTERN.fullmatch(spec['source_sha256']):
                    pass
                else:
                    raise ValueError(f'Invalid action or source hash: {path}')
                expected.add(f'{repo}/{path}')
            for path in files:
                parts = safe_parts(path)
                if any('/'.join(parts[:i]).casefold() in seen for i in range(1, len(parts))):
                    raise ValueError(f'File/directory conflict: {path}')
            if expected != set(members):
                raise ValueError(f'Archive/manifest mismatch: missing={sorted(expected-set(members))}, extra={sorted(set(members)-expected)}')
            for info in z.infolist():
                if info.is_dir() and not artifact(info.filename) and not (info.filename == repo+'/' or any(p.startswith(info.filename) for p in expected)):
                    raise ValueError(f'Unexpected directory: {info.filename}')
        except (ValueError, TypeError, UnicodeError) as exc:
            plan.error('INVALID_MANIFEST', str(exc))
            return
        repository = self.root / repo
        if not repository.is_dir() or repository.is_symlink():
            plan.error('REPOSITORY_NOT_FOUND', 'Expected an existing real repository directory', repo)
            return
        try:
            existing = self.scan_project(repository)
        except OSError as exc:
            plan.error('REPOSITORY_SCAN_FAILED', str(exc), repo)
            return
        # Include incoming paths so that new duplicates within the archive are
        # detected as well as copies already present on disk.
        names = defaultdict(set)
        for path in existing | set(files):
            names[PurePosixPath(path).name.casefold()].add(path)
        for basename, paths in sorted(names.items()):
            if len(paths) < 2:
                continue
            affected = sorted(paths & set(files))
            # Package entry points commonly repeat legitimately. Still report
            # duplicate names for any other Python module, even if untouched.
            if basename in COMMON_MODULE_NAMES:
                continue
            if affected or basename.endswith('.py'):
                try:
                    copies, comparisons = self.compare_copies(repository, sorted(paths & existing))
                except OSError as exc:
                    plan.error('REPOSITORY_SCAN_FAILED', str(exc), basename)
                    continue
                plan.comparisons.extend(comparisons)
                newest = max((c['mtime_ns'] for c in copies), default=0)
                plan.warn('DUPLICATE_BASENAME',
                          'Same filename occurs at multiple project paths; verify the intended location.',
                          affected[0] if affected else basename,
                          matches=sorted(paths), affected_paths=affected,
                          existing_paths=sorted(paths & existing), copies=copies,
                          identical_contents=len({c['sha256'] for c in copies}) == 1 if len(copies) > 1 else None,
                          newest_paths=[c['path'] for c in copies if c['mtime_ns'] == newest])
        for path, spec in files.items():
            try:
                target = self.target(repo, path)
                # Reject case mismatches, including on case-insensitive macOS filesystems.
                current = repository
                for part in safe_parts(path):
                    if current.is_dir():
                        variants = [p.name for p in current.iterdir() if p.name.casefold() == part.casefold()]
                        if any(v != part for v in variants):
                            raise ValueError(f'Case-conflicting destination component: {part}: {variants}')
                    current /= part
                payload_hash = digest(z.read(members[f'{repo}/{path}']))
                actual = file_digest(target) if target.exists() else None
                expected_hash = spec.get('source_sha256')
                intended = spec['action']
                if actual == payload_hash:
                    action = 'unchanged'
                elif intended == 'replace' and actual is None:
                    plan.error('REPLACE_TARGET_MISSING', 'Replacement target does not exist. Supply the correct current source/path.', path)
                    continue
                elif intended == 'replace' and actual != expected_hash:
                    plan.error('SOURCE_HASH_MISMATCH', 'Current local source differs from the source used to prepare the archive. Upload the current file and regenerate.', path, expected_sha256=expected_hash, actual_sha256=actual)
                    continue
                elif intended == 'add' and actual is not None:
                    plan.error('ADD_TARGET_EXISTS', 'Declared new file already exists with different contents.', path, actual_sha256=actual)
                    continue
                else:
                    action = intended
                plan.actions.append(Action(path, action, expected_hash, payload_hash))
            except (OSError, ValueError) as exc:
                plan.error('INVALID_DESTINATION_PATH', str(exc), path)
        try:
            self.history_target(plan)
            changelog = self.target(repo, CHANGE_LOG)
            if changelog.exists():
                changelog.read_text(encoding='utf-8')
        except (OSError, ValueError) as exc:
            plan.error('DEPLOYMENT_RECORD_FAILED', str(exc))
        if len(files) > WARNING_LIMIT:
            plan.warn('FILE_COUNT_EXCEEDED', f'{len(files)} files exceeds warning threshold of {WARNING_LIMIT}.')

    def deploy(self, approved: Plan) -> Plan:
        """Revalidate the approved plan, stage payloads, and deploy atomically per file."""
        fresh = self.preview(approved.archive)
        if not fresh.valid:
            return fresh
        if not approved.valid or (fresh.archive_sha256, fresh.actions, fresh.diagnostics) != (approved.archive_sha256, approved.actions, approved.diagnostics):
            fresh.error('PLAN_CHANGED', 'Archive or destination changed after preview. Review a new plan.')
            return fresh
        try:
            with tempfile.TemporaryDirectory(prefix='chatgpt-deploy-') as directory:
                staged = Path(directory)
                with zipfile.ZipFile(fresh.archive) as z:
                    for index, action in enumerate(fresh.actions):
                        data = z.read(f'{fresh.repository}/{action.path}')
                        if digest(data) != action.payload_sha256:
                            raise ValueError(f'Payload changed: {action.path}')
                        (staged / str(index)).write_bytes(data)
                if file_digest(fresh.archive) != fresh.archive_sha256:
                    raise ValueError('Archive changed during staging')
                # Recheck every target before the first write.
                for action in fresh.actions:
                    target = self.target(fresh.repository, action.path)
                    actual = file_digest(target) if target.exists() else None
                    expected = {'add': None, 'replace': action.source_sha256, 'unchanged': action.payload_sha256}[action.action]
                    if actual != expected:
                        raise ValueError(f'Destination changed: {action.path}')
                for index, action in enumerate(fresh.actions):
                    if action.action == 'unchanged':
                        continue
                    target = self.target(fresh.repository, action.path)
                    actual = file_digest(target) if target.exists() else None
                    if actual != action.source_sha256:
                        raise ValueError(f'Destination changed: {action.path}')
                    target.parent.mkdir(parents=True, exist_ok=True)
                    mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o644
                    fd, name = tempfile.mkstemp(dir=target.parent, prefix='.deploy-')
                    temporary = Path(name)
                    try:
                        with os.fdopen(fd, 'wb') as stream:
                            stream.write((staged / str(index)).read_bytes())
                            stream.flush()
                            os.fsync(stream.fileno())
                        temporary.chmod(mode)
                        os.replace(temporary, target)
                        fresh.written.append(action.path)
                    finally:
                        temporary.unlink(missing_ok=True)
        except (OSError, ValueError, zipfile.BadZipFile, RuntimeError) as exc:
            fresh.error('WRITE_FAILED', str(exc) + '. Archive retained; inspect written paths before retrying.')
            return fresh
        try:
            self.record_deployment(fresh)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            fresh.error('DEPLOYMENT_RECORD_FAILED', f'Payload deployed; archive retained. Retry after correcting metadata failure: {exc}')
            return fresh
        try:
            if file_digest(fresh.archive) != fresh.archive_sha256:
                raise ValueError('Archive changed; refusing to delete it')
            fresh.archive.unlink()
        except (OSError, ValueError) as exc:
            fresh.error('ARCHIVE_DELETE_FAILED', f'Files deployed, but archive retained: {exc}')
        return fresh


def format_warning(diagnostic: Diagnostic) -> str:
    """Format a deployment warning for human review without raw metadata.

    Args:
        diagnostic: Structured warning produced by the deployment engine.

    Returns:
        Plain text with grouped paths and readable file metadata.
    """
    if diagnostic.code != 'DUPLICATE_BASENAME':
        return '\n'.join(part for part in (diagnostic.code, diagnostic.message,
                                             diagnostic.path) if part)
    details = diagnostic.details
    matches = details['matches']
    affected = set(details['affected_paths'])
    copies = {item['path']: item for item in details['copies']}
    basename = PurePosixPath(matches[0]).name
    lines = [basename, '─' * len(basename)]
    for path in matches:
        item = copies.get(path)
        lines.append(f'  {path}' + ('  [deployment target]' if path in affected else ''))
        if item is None:
            lines.append('      New incoming file')
        else:
            modified = datetime.fromisoformat(item['modified_at'])
            lines.append(f"      {item['size']:,} bytes  |  {modified:%Y-%m-%d %H:%M:%S %Z}")
    identical = details['identical_contents']
    comparison = ('Existing copies are byte-identical.' if identical is True else
                  'Existing copies have different contents.' if identical is False else
                  'Not enough existing copies to compare.')
    lines.extend(['', comparison,
                  'Deployment affects this group.' if affected else
                  'Pre-existing duplicates; no paths affected by this deployment.'])
    return '\n'.join(lines)


def run_gui(root: Path, zipdir: Path, ignore_warnings: bool) -> int:
    """Run the Qt deployment preview and console."""
    from PySide6.QtCore import QFileSystemWatcher, Qt
    from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
        QListWidget, QPlainTextEdit, QPushButton, QMessageBox, QSplitter,
        QDialog, QDialogButtonBox)

    class Window(QWidget):
        def __init__(self):
            super().__init__()
            self.engine = DeploymentEngine(root)
            self.plan = None
            self.setWindowTitle('Process ChatGPT Update')
            self.resize(1050, 750)
            layout = QVBoxLayout(self)
            layout.addWidget(QLabel(f'Projects: {root}\nZIP directory: {zipdir}'))
            splitter = QSplitter(Qt.Orientation.Vertical)
            self.archives = QListWidget()
            self.console = QPlainTextEdit()
            self.console.setReadOnly(True)
            splitter.addWidget(self.archives)
            splitter.addWidget(self.console)
            splitter.setSizes([180, 500])
            layout.addWidget(splitter)
            buttons = QHBoxLayout()
            refresh = QPushButton('Refresh')
            refresh.clicked.connect(self.refresh)
            copy = QPushButton('Copy Diagnostics')
            copy.clicked.connect(lambda: QApplication.clipboard().setText(self.console.toPlainText()))
            comparison = QPushButton('Copy Comparison')
            comparison.clicked.connect(self.copy_comparison)
            self.deploy_button = QPushButton('Deploy Update')
            self.deploy_button.setEnabled(False)
            self.deploy_button.clicked.connect(self.deploy)
            buttons.addWidget(refresh)
            buttons.addWidget(copy)
            buttons.addWidget(comparison)
            buttons.addStretch()
            buttons.addWidget(self.deploy_button)
            layout.addLayout(buttons)
            self.archives.currentTextChanged.connect(self.preview)
            self.watcher = QFileSystemWatcher([str(zipdir)], self)
            self.watcher.directoryChanged.connect(lambda _: self.refresh())
            self.refresh()

        def refresh(self):
            selected = self.archives.currentItem()
            name = selected.text() if selected else ''
            names = sorted(p.name for p in zipdir.iterdir() if p.is_file() and not p.is_symlink() and p.suffix.lower() == '.zip')
            self.archives.blockSignals(True)
            self.archives.clear()
            self.archives.addItems(names)
            if name in names:
                self.archives.setCurrentRow(names.index(name))
            self.archives.blockSignals(False)
            if name in names:
                self.preview(name)
            else:
                self.plan = None
                self.deploy_button.setEnabled(False)

        def preview(self, name):
            self.plan = self.engine.preview(zipdir / name) if name else None
            self.deploy_button.setEnabled(bool(self.plan and self.plan.valid))
            if self.plan:
                self.console.setPlainText(self.plan.report())

        def copy_comparison(self):
            if self.plan and self.plan.comparisons:
                QApplication.clipboard().setText('\n\n'.join(self.plan.comparisons))
            else:
                QMessageBox.information(self, 'Duplicate comparison', 'No existing duplicate copies to compare.')

        def confirm_warnings(self, warnings: list[Diagnostic]) -> bool:
            """Present all warnings in a resizable, scrollable confirmation dialog."""
            dialog = QDialog(self)
            dialog.setWindowTitle('Deployment warnings')
            dialog.resize(800, 500)
            layout = QVBoxLayout(dialog)
            duplicate_count = sum(d.code == 'DUPLICATE_BASENAME' for d in warnings)
            heading = QLabel(f'{duplicate_count} duplicate filename group(s) detected. '
                             'Verify intended locations before deploying.' if duplicate_count else
                             'Review the following warnings before deploying.')
            heading.setWordWrap(True)
            layout.addWidget(heading)
            content = QPlainTextEdit()
            content.setReadOnly(True)
            content.setPlainText('\n\n'.join(format_warning(d) for d in warnings))
            layout.addWidget(content, 1)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel |
                                       QDialogButtonBox.StandardButton.Ok)
            proceed = buttons.button(QDialogButtonBox.StandardButton.Ok)
            proceed.setText('Continue')
            proceed.setAutoDefault(False)
            cancel = buttons.button(QDialogButtonBox.StandardButton.Cancel)
            cancel.setDefault(True)
            copy = buttons.addButton('Copy Diagnostics', QDialogButtonBox.ButtonRole.ActionRole)
            copy.clicked.connect(lambda: QApplication.clipboard().setText(
                json.dumps([asdict(d) for d in warnings], indent=2, ensure_ascii=False)))
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            cancel.setFocus()
            return dialog.exec() == QDialog.DialogCode.Accepted

        def deploy(self):
            if not self.plan or not self.plan.valid:
                return
            warnings = [d for d in self.plan.diagnostics if d.severity == 'warning']
            if warnings and not ignore_warnings:
                if not self.confirm_warnings(warnings):
                    return
            result = self.engine.deploy(self.plan)
            self.refresh()
            self.console.setPlainText(result.report() + ('\nArchive deleted.\nSUCCESS' if result.valid else '\nFAILED: Review diagnostics.'))
            self.plan = None
            self.deploy_button.setEnabled(False)

    app = QApplication(sys.argv[:1])
    window = Window()
    window.show()
    return app.exec()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--zipdir', type=Path, default=Path('chatgpt'))
    parser.add_argument('--ignore_warnings', action='store_true')
    args = parser.parse_args()
    root = Path.cwd().resolve()
    zipdir = (root / args.zipdir).resolve()
    if not zipdir.is_dir():
        parser.error(f'ZIP directory does not exist: {zipdir}')
    try:
        return run_gui(root, zipdir, args.ignore_warnings)
    except ImportError as exc:
        print(f'PySide6 is required: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
