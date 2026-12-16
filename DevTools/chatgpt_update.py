#!/usr/bin/env python3
"""Preview and deploy canonical ChatGPT ZIP archives into local repositories."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import tempfile
import zipfile

from DevTools.dependency_analyzer import DependencyContract, SCAN_EXCLUDED, discover_imports

MANIFEST = 'deployment.json'
PROTECTED_FILES = frozenset({'pyproject.toml'})
UNDECLARED_IMPORT_SEVERITY = 'warning'
CHANGE_LOG = 'docs/CHANGE_LOG.md'
HISTORY_DIR = '.history'
SHA_PATTERN = re.compile(r'[0-9a-f]{64}')
DIAGNOSTIC_HEIGHT = 200
DEPLOY_SUCCESS_TIMEOUT_MS = 10_000


@dataclass(frozen=True)
class Diagnostic:
    severity: str
    code: str
    message: str
    path: str = ''
    details: dict = field(default_factory=dict)


def format_diagnostic(diagnostic: Diagnostic) -> str:
    """Render actionable details consistently in the UI and copied report."""
    details = diagnostic.details
    lines = [f'{diagnostic.severity.upper()} [{diagnostic.code}] {diagnostic.message}']
    if diagnostic.path:
        lines.append(f'Path: {diagnostic.path}')
    if 'line' in details:
        lines.append(f"Line: {details['line']}")
    if 'distribution' in details:
        lines.append(f"Distribution: {details['distribution']}")
    if 'expected_destination' in details:
        lines.append(f"Expected destination: {details['expected_destination']}")
    for key, label in (('expected_sha256', 'Expected SHA-256'),
                       ('actual_sha256', 'Actual SHA-256'),
                       ('size_bytes', 'Existing size (bytes)'),
                       ('modified_at', 'Last modified')):
        if key in details and details[key] is not None:
            lines.append(f'{label}: {details[key]}')
    if 'candidates' in details:
        lines.append('Matching filenames (diagnostic only):')
        if not details['candidates']:
            lines.append('  No matching files found in scanned directories.')
        for candidate in details['candidates']:
            lines.append(f"  {candidate['path']}")
            if 'sha256' in candidate:
                lines.append(f"    SHA-256: {candidate['sha256']} "
                             f"({'matches' if candidate['matches_expected'] else 'does not match'} expected source)")
            if 'error' in candidate:
                lines.append(f"    Cannot inspect: {candidate['error']}")
    if 'available_repositories' in details:
        lines.append('Available project directories: ' + (', '.join(details['available_repositories']) or 'None found'))
    for error in details.get('scan_errors', []):
        lines.append(f'Scan incomplete: {error}')
    if 'resolution' in details:
        lines.append(f"Resolution: {details['resolution']}")
    return '\n'.join(lines)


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
    history_path: str = ''
    changelog_path: str = ''

    @property
    def valid(self) -> bool:
        return not any(d.severity == 'error' for d in self.diagnostics)

    def report(self) -> str:
        """Return human-readable and structured diagnostic output."""
        lines = [f'Archive: {self.archive}', f'Repository: {self.repository or "unknown"}']
        if self.manifest:
            lines.extend([self.manifest['title'], self.manifest['description']])
        lines.extend(f'{a.action.upper():10} {a.path}' for a in self.actions)
        for d in self.diagnostics:
            lines.append(format_diagnostic(d))
        if self.history_path:
            lines.append(f'History: {self.history_path}')
        if self.changelog_path:
            lines.append(f'Change log: {self.changelog_path}')
        lines.append(f'Files written: {len(self.written)}')
        if self.written:
            lines.extend(f'WRITTEN    {path}' for path in self.written)
        lines.append(json.dumps({'archive': self.archive.name, 'archive_path': str(self.archive), 'repository': self.repository,
                                 'diagnostics': [asdict(d) for d in self.diagnostics],
                                 'files_written': len(self.written), 'written_paths': self.written, 'history_path': self.history_path, 'changelog_path': self.changelog_path}, indent=2))
        return '\n'.join(lines)

    def error(self, code: str, message: str, path: str = '', **details) -> None:
        self.diagnostics.append(Diagnostic('error', code, message, path, details))


    def warning(self, code: str, message: str, path: str = '', **details) -> None:
        self.diagnostics.append(Diagnostic('warning', code, message, path, details))


def audit_imports(data: bytes, path: str, contract: DependencyContract, plan: Plan) -> None:
    """Report undeclared static imports in an incoming Python file."""
    try:
        imports = {(line, module.split('.')[0]) for line, module in discover_imports(data, path)}
    except (SyntaxError, ValueError) as exc:
        plan.warning('IMPORT_AUDIT_FAILED', str(exc), path,
                     resolution='Correct the Python source before deployment.')
        return
    for line, module in sorted(imports):
        if not contract.permits(module):
            plan.diagnostics.append(Diagnostic(
                UNDECLARED_IMPORT_SEVERITY, 'UNDECLARED_DEPENDENCY',
                f'Import {module!r} is not declared in pyproject.toml.', path,
                {'line': line, 'distribution': contract.distribution_for(module),
                 'resolution': 'Remove the import or review and update the local dependency contract.'}))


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


def file_identity(path: Path, sha256: str) -> dict:
    """Describe an already hashed regular file without changing its contents."""
    info = path.stat()
    return {'actual_sha256': sha256, 'size_bytes': info.st_size,
            'modified_at': datetime.fromtimestamp(info.st_mtime).astimezone().isoformat()}


def matching_files(repository: Path, filename: str, expected_hash: str) -> dict:
    """Find same-name regular files without following links or scanning caches.

    Matches are evidence for correcting a manifest, never alternate destinations.
    """
    candidates = []
    errors = []
    for directory, dirs, names in os.walk(repository, followlinks=False,
                                          onerror=lambda exc: errors.append(str(exc))):
        parent = Path(directory)
        dirs[:] = sorted(name for name in dirs if name not in SCAN_EXCLUDED
                         and not (parent / name).is_symlink()
                         and not (parent / name / 'pyvenv.cfg').is_file())
        for name in sorted(names):
            if name.casefold() != filename.casefold():
                continue
            path = parent / name
            candidate = {'path': str(path), 'relative_path': path.relative_to(repository).as_posix()}
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                sha256 = file_digest(path)
                candidate.update(sha256=sha256, matches_expected=sha256 == expected_hash,
                                 **file_identity(path, sha256))
            except OSError as exc:
                candidate['error'] = str(exc)
            candidates.append(candidate)
    return {'candidates': candidates, 'scan_errors': errors}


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
            timestamp = datetime.fromisoformat(record['deployed_at'])
            date = timestamp.date().isoformat()
            title = plan.manifest['title'].strip()
            description = plan.manifest['description'].strip()
            labels = {'replace': 'Modified', 'add': 'Added', 'unchanged': 'Unchanged'}
            results = record['deployment_results']
            counts = {action: sum(item['action'] == action for item in results)
                      for action in labels}
            summary = ' · '.join(
                f'{counts[action]} {label.lower()} file{"s" if counts[action] != 1 else ""}'
                for action, label in labels.items() if counts[action]
            )
            file_lines = []
            for item in results:
                path = item['path'].replace('\r', r'\r').replace('\n', r'\n')
                # Use a delimiter longer than any backtick run in the path.
                delimiter = '`' * (1 + max((len(run) for run in re.findall(r'`+', path)), default=0))
                file_lines.append(f'- {delimiter} {path} {delimiter} — {labels[item["action"]]}')
            entry = (f'{marker}\n### {timestamp:%H:%M} — {title}\n\n{description}\n\n'
                     f'{summary}\n\n' + '\n'.join(file_lines) + '\n\n')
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
            plan.error('ARCHIVE_CORRUPT', str(exc), str(archive), resolution='Wait for the download to finish, then refresh. If still invalid, download or regenerate the ZIP.')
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
                if PurePosixPath(name).name.casefold() in PROTECTED_FILES:
                    plan.error('PROTECTED_FILE', 'Archive contains an architect-controlled file.', name,
                               resolution='Remove pyproject.toml from the archive and review it separately.')
                    continue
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
            plan.error('MISSING_MANIFEST', 'Required root deployment.json is missing.', str(plan.archive), resolution='Regenerate the archive using the deployment specification.')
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
            plan.error('INVALID_MANIFEST', str(exc), str(plan.archive), resolution='Correct deployment.json or its payload paths and regenerate the archive.')
            return
        plan.manifest = manifest
        repository = self.root / repo
        if not repository.is_dir() or repository.is_symlink():
            available = []
            scan_errors = []
            try:
                available = sorted(p.name for p in self.root.iterdir()
                                   if p.is_dir() and not p.is_symlink() and not p.name.startswith('.'))
            except OSError as exc:
                scan_errors.append(str(exc))
            plan.error('REPOSITORY_NOT_FOUND', 'Expected an existing real repository directory', repo,
                       expected_destination=str(repository), available_repositories=available,
                       scan_errors=scan_errors,
                       resolution='Verify the repository name and projects root; regenerate the archive if the manifest is wrong.')
            return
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
                    plan.error('REPLACE_TARGET_MISSING', 'Replacement target does not exist.', path,
                               expected_destination=str(target), expected_sha256=expected_hash,
                               **matching_files(repository, target.name, expected_hash),
                               resolution='Verify the destination using the candidates in Copy Diagnostics. Regenerate the ZIP with the correct repository-relative path and current source bytes. No files were modified.')
                    continue
                elif intended == 'replace' and actual != expected_hash:
                    plan.error('SOURCE_HASH_MISMATCH', 'Current local source differs from the reviewed original.', path,
                               expected_destination=str(target), expected_sha256=expected_hash,
                               **file_identity(target, actual),
                               resolution='Upload the current destination source and regenerate the ZIP. Do not bypass the hash check.')
                    continue
                elif intended == 'add' and actual is not None:
                    plan.error('ADD_TARGET_EXISTS', 'Declared new file already exists with different contents.', path,
                               expected_destination=str(target), **file_identity(target, actual),
                               resolution='Confirm whether this should be a replacement; supply the existing source and regenerate the archive.')
                    continue
                else:
                    action = intended
                plan.actions.append(Action(path, action, expected_hash, payload_hash))
            except (OSError, ValueError) as exc:
                plan.error('INVALID_DESTINATION_PATH', str(exc), path, expected_destination=str(repository / path), resolution='Correct the destination path or unsafe filesystem component, then preview again.')
        if plan.valid:
            self._audit_dependencies(z, plan)
        try:
            self.history_target(plan)
            changelog = self.target(repo, CHANGE_LOG)
            if changelog.exists():
                changelog.read_text(encoding='utf-8')
        except (OSError, ValueError) as exc:
            plan.error('DEPLOYMENT_RECORD_FAILED', str(exc))

    def _audit_dependencies(self, z: zipfile.ZipFile, plan: Plan) -> None:
        """Audit incoming Python files against the existing local pyproject."""
        paths = [action.path for action in plan.actions if action.path.endswith('.py')]
        if not paths:
            return
        try:
            config_path = self.target(plan.repository, 'pyproject.toml')
            contract = DependencyContract.load(config_path, [a.path for a in plan.actions])
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            plan.warning('DEPENDENCY_CONTRACT_INVALID', str(exc), 'pyproject.toml',
                         resolution='Correct the local pyproject.toml; import audit could not run.')
            return
        for path in paths:
            audit_imports(z.read(f'{plan.repository}/{path}'), path, contract, plan)

    def deploy(self, approved: Plan) -> Plan:
        """Revalidate the approved plan, stage payloads, and deploy atomically per file."""
        fresh = self.preview(approved.archive)
        if not fresh.valid:
            return fresh
        if not approved.valid or (fresh.archive_sha256, fresh.actions, fresh.diagnostics) != (approved.archive_sha256, approved.actions, approved.diagnostics):
            fresh.error('PLAN_CHANGED', 'Archive or destination changed after preview. Review a new plan.')
            return fresh
        active_path = ''
        try:
            with tempfile.TemporaryDirectory(prefix='chatgpt-deploy-') as directory:
                staged = Path(directory)
                with zipfile.ZipFile(fresh.archive) as z:
                    for index, action in enumerate(fresh.actions):
                        active_path = action.path
                        data = z.read(f'{fresh.repository}/{action.path}')
                        if digest(data) != action.payload_sha256:
                            raise ValueError(f'Payload changed: {action.path}')
                        (staged / str(index)).write_bytes(data)
                active_path = ''
                if file_digest(fresh.archive) != fresh.archive_sha256:
                    raise ValueError('Archive changed during staging')
                # Recheck every target before the first write.
                for action in fresh.actions:
                    active_path = action.path
                    target = self.target(fresh.repository, action.path)
                    actual = file_digest(target) if target.exists() else None
                    expected = {'add': None, 'replace': action.source_sha256, 'unchanged': action.payload_sha256}[action.action]
                    if actual != expected:
                        raise ValueError(f'Destination changed: {action.path}')
                for index, action in enumerate(fresh.actions):
                    if action.action == 'unchanged':
                        continue
                    active_path = action.path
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
            fresh.error('WRITE_FAILED', str(exc) + '. Archive retained; inspect written paths before retrying.', active_path)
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


def file_statuses(plan: Plan) -> list[tuple[str, str]]:
    """Describe each manifest file using verified actions and write results.

    Args:
        plan: Preview or completed deployment plan.

    Returns:
        Repository-relative paths and their display statuses.
    """
    actions = {action.path: action for action in plan.actions}
    failed = {d.path for d in plan.diagnostics if d.severity == 'error'}
    written = set(plan.written)
    return [(path, 'Deployed' if path in written else
             'Failed' if path in failed else
             'Current' if path in actions and actions[path].action == 'unchanged' else
             'Pending') for path in plan.manifest.get('files', {})]


def create_deploy_panel(root: Path, zipdir: Path, *, on_busy=lambda busy: None, on_result=lambda result: None):
    """Present deployment summaries and results in a Qt master-detail view."""
    from PySide6.QtCore import QFileSystemWatcher, Qt, QThread, QTimer, Signal
    from PySide6.QtGui import QColor, QBrush
    from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout,
        QLabel, QListWidget, QPushButton, QSplitter, QTreeWidget, QTreeWidgetItem,
        QHeaderView, QFrame, QPlainTextEdit)

    from DevTools.stylesheet import set_job_status, set_primary_action

    class DeployWorker(QThread):
        completed = Signal(object)

        def __init__(self, engine, plan, parent):
            super().__init__(parent)
            self.engine = engine
            self.plan = plan

        def run(self):
            try:
                result = self.engine.deploy(self.plan)
            except Exception as exc:
                result = self.plan
                result.error('DEPLOYMENT_FAILED', str(exc))
            self.completed.emit(result)

    class Window(QWidget):
        def __init__(self):
            super().__init__()
            self.engine = DeploymentEngine(root)
            self.plan = None
            self.result = None
            self.worker = None
            self.success_timer = QTimer(self)
            self.success_timer.setSingleShot(True)
            self.success_timer.timeout.connect(self.expire_success)
            self.setWindowTitle('Deploy Updates')
            self.resize(1050, 650)
            layout = QVBoxLayout(self)
            layout.setContentsMargins(16, 16, 16, 16)
            layout.setSpacing(12)
            heading = QLabel('Deploy Updates')
            font = heading.font()
            font.setPointSize(font.pointSize() + 5)
            font.setBold(True)
            heading.setFont(font)
            layout.addWidget(heading)
            self.job_status = self.label(wrap=True)
            set_job_status(self.job_status, 'ready', 'Select an update.')
            layout.addWidget(self.job_status)
            splitter = QSplitter(Qt.Orientation.Horizontal)
            left = QWidget()
            left_layout = QVBoxLayout(left)
            left_layout.setContentsMargins(0, 0, 0, 0)
            left_layout.addWidget(QLabel('Available updates'))
            self.archives = QListWidget()
            self.archives.setToolTip(str(zipdir))
            left_layout.addWidget(self.archives, 1)
            self.refresh_button = QPushButton('Refresh')
            self.refresh_button.clicked.connect(self.manual_refresh)
            left_layout.addWidget(self.refresh_button)
            splitter.addWidget(left)
            right = QWidget()
            details = QVBoxLayout(right)
            details.setContentsMargins(12, 0, 0, 0)
            details.setSpacing(10)
            self.repository_label = self.label()
            details.addWidget(self.repository_label)
            self.title = self.label(wrap=True)
            self.title.setFont(font)
            details.addWidget(self.title)
            self.description = self.label(wrap=True)
            details.addWidget(self.description)
            status_row = QHBoxLayout()
            status_row.addWidget(QLabel('Status'))
            status_row.addStretch()
            self.status = self.label()
            status_row.addWidget(self.status)
            details.addLayout(status_row)
            line = QFrame()
            line.setFrameShape(QFrame.Shape.HLine)
            details.addWidget(line)
            self.files_label = QLabel('Files')
            details.addWidget(self.files_label)
            self.files = QTreeWidget()
            self.files.setHeaderLabels(['File', 'Status'])
            self.files.setRootIsDecorated(False)
            self.files.setAlternatingRowColors(True)
            self.files.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            self.files.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            details.addWidget(self.files, 1)
            self.outcome = self.label(wrap=True)
            details.addWidget(self.outcome)
            self.problem = QPlainTextEdit()
            self.problem.setReadOnly(True)
            self.problem.setMaximumHeight(DIAGNOSTIC_HEIGHT)
            details.addWidget(self.problem)
            buttons = QHBoxLayout()
            self.copy_button = QPushButton('Copy Diagnostics')
            self.copy_button.clicked.connect(self.copy_diagnostics)
            buttons.addWidget(self.copy_button)
            buttons.addStretch()
            self.deploy_button = QPushButton('Deploy')
            self.primary_action = self.deploy_button
            set_primary_action(self.deploy_button)
            self.deploy_button.clicked.connect(self.deploy)
            buttons.addWidget(self.deploy_button)
            details.addLayout(buttons)
            splitter.addWidget(right)
            splitter.setSizes([330, 680])
            splitter.setStretchFactor(1, 1)
            layout.addWidget(splitter, 1)
            self.archives.currentTextChanged.connect(self.preview)
            self.watcher = QFileSystemWatcher([str(zipdir)], self)
            self.watcher.directoryChanged.connect(lambda _: self.refresh())
            self.refresh()

        @staticmethod
        def label(*, wrap=False):
            label = QLabel()
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(wrap)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            return label

        def manual_refresh(self):
            if self.result is not None and not self.result.valid:
                self.result = None
            self.refresh()

        def refresh(self):
            """Synchronize the archive selection and its displayed details."""
            if self.worker is not None:
                return
            selected = self.archives.currentItem()
            name = selected.text() if selected else ''
            names = sorted(p.name for p in zipdir.iterdir() if p.is_file() and not p.is_symlink() and p.suffix.lower() == '.zip')
            active = name if name in names else (names[0] if names else '')
            # A newly available archive replaces a retained deployment result,
            # but ordinary refreshes preserve the user's current selection.
            previous_names = {self.archives.item(i).text() for i in range(self.archives.count())}
            new_names = [candidate for candidate in names if candidate not in previous_names]
            if self.result is not None and new_names:
                active = new_names[0]
            self.archives.blockSignals(True)
            try:
                self.archives.clear()
                self.archives.addItems(names)
                if active:
                    self.archives.setCurrentRow(names.index(active))
            finally:
                self.archives.blockSignals(False)

            if self.result is not None:
                # Keep the outcome when no archive is active, or when the
                # retained failed archive is still selected for retry.
                if not active or (not self.result.valid and
                                  active == self.result.archive.name):
                    return
            # Explicitly preview the active archive even when Qt emitted no
            # selection signal during the blocked list rebuild.
            self.preview(active)

        def preview(self, name):
            if self.worker is not None:
                return
            self.show_preview(self.engine.preview(zipdir / name) if name else None)

        def show_preview(self, plan):
            """Replace the last result and its diagnostics with the current preview."""
            self.success_timer.stop()
            self.result = None
            self.plan = plan
            set_job_status(self.job_status, 'ready',
                           'Review the selected update.' if plan else 'No updates available.')
            self.render(plan, 'Ready' if plan and plan.valid else 'Blocked')

        def expire_success(self):
            """Clear a completed success without dismissing current preview warnings."""
            if self.worker is None and self.result is not None and self.result.valid:
                self.result = None
                self.refresh()

        def render(self, plan, status):
            self.files.clear()
            self.repository_label.setText(plan.repository if plan else '')
            self.title.setText(plan.manifest.get('title', plan.archive.name) if plan else 'No updates available')
            self.description.setText(plan.manifest.get('description', '') if plan else '')
            warnings = [d for d in plan.diagnostics if d.severity == 'warning'] if plan else []
            display_status = f'{status} — {len(warnings)} warning(s)' if warnings else status
            self.status.setText(display_status if plan else '—')
            colors = {'Deployed': '#218739', 'Failed': '#d13b3b', 'Blocked': '#d13b3b'}
            status_color = colors.get(status, '#a66b00' if warnings else '')
            self.status.setStyleSheet('font-weight: bold;' + (f'color: {status_color};' if status_color else ''))
            rows = file_statuses(plan) if plan else []
            self.files_label.setText(f'Files ({len(rows)})')
            for path, state in rows:
                symbol = '✓ ' if state in ('Deployed', 'Current') else '✕ ' if state == 'Failed' else ''
                item = QTreeWidgetItem([path, symbol + state])
                item.setToolTip(0, path)
                if state in ('Deployed', 'Current', 'Failed'):
                    item.setForeground(1, QBrush(QColor(colors['Failed' if state == 'Failed' else 'Deployed'])))
                self.files.addTopLevelItem(item)
            done = sum(state in ('Deployed', 'Current') for _, state in rows)
            self.outcome.setText(
                f'Success — {done} of {len(rows)} files current. History and change log updated. ZIP removed.' if status == 'Deployed' else
                f'Deployment failed — {done} of {len(rows)} files current. ' + ('ZIP retained.' if plan.archive.exists() else 'ZIP unavailable.') if status == 'Failed' else
                'Validating and deploying update…' if status == 'Deploying' else '')
            diagnostics = plan.diagnostics if plan else []
            self.problem.setPlainText('\n\n'.join(format_diagnostic(d) for d in diagnostics))
            self.problem.setVisible(bool(diagnostics))
            self.copy_button.setVisible(bool(diagnostics))
            self.deploy_button.setText('Retry Deployment' if status == 'Failed' else 'Deploy Update')
            self.deploy_button.setEnabled(bool(plan and (status == 'Failed' or (status == 'Ready' and plan.valid))))

        def copy_diagnostics(self):
            plan = self.result or self.plan
            if plan:
                QApplication.clipboard().setText(plan.report())

        def deploy(self):
            if self.worker is not None:
                return
            if self.result is not None:
                # Retry only after a fresh preview; keep the result visible until clicked.
                previous = self.result
                self.plan = self.engine.preview(previous.archive)
                self.result = None
                if self.plan.archive_sha256 != previous.archive_sha256:
                    self.show_preview(self.plan)
                    return
            if not self.plan or not self.plan.valid:
                set_job_status(self.job_status, 'failed', 'Deployment blocked — review diagnostics.')
                self.render(self.plan, 'Blocked')
                return
            self.success_timer.stop()
            set_job_status(self.job_status, 'running', f'Deploying {self.plan.archive.name}')
            self.render(self.plan, 'Deploying')
            self.archives.setEnabled(False)
            self.refresh_button.setEnabled(False)
            self.worker = DeployWorker(self.engine, self.plan, self)
            self.worker.completed.connect(self.finish_deployment)
            self.worker.finished.connect(self.worker_finished)
            on_busy(True)
            self.worker.start()

        def finish_deployment(self, result):
            self.result = result
            self.plan = None
            self.render(result, 'Deployed' if result.valid else 'Failed')
            set_job_status(self.job_status, 'success' if result.valid else 'failed',
                           f'Last deployment: {result.archive.name} — ' + ('deployed' if result.valid else 'review diagnostics'))
            self.success_timer.stop()
            if result.valid:
                self.success_timer.start(DEPLOY_SUCCESS_TIMEOUT_MS)

        def worker_finished(self):
            worker = self.worker
            self.worker = None
            worker.deleteLater()
            self.archives.setEnabled(True)
            self.refresh_button.setEnabled(True)
            # Refresh may activate another archive and clear self.result.
            completed = self.result
            try:
                self.refresh()
            finally:
                try:
                    on_result(completed)
                finally:
                    on_busy(False)

        def closeEvent(self, event):
            if self.worker is not None:
                event.ignore()
            else:
                super().closeEvent(event)

    return Window()


def run_gui(root: Path, zipdir: Path) -> int:
    """Launch the independent deployment interface."""
    from PySide6.QtWidgets import QApplication
    app = QApplication(sys.argv[:1])
    window = create_deploy_panel(root, zipdir)
    window.show()
    return app.exec()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--zipdir', type=Path, default=Path('deploy'))
    args = parser.parse_args()
    root = Path.cwd().resolve()
    zipdir = (root / args.zipdir).resolve()
    if not zipdir.is_dir():
        parser.error(f'ZIP directory does not exist: {zipdir}')
    try:
        return run_gui(root, zipdir)
    except ImportError as exc:
        print(f'PySide6 is required: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
