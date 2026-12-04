"""Prepare, review, commit and push projects from the projects root."""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import signal
import subprocess
import threading
import tomllib
from typing import Callable

CONFIG = 'pyproject.toml'
GITIGNORE = '.gitignore'
ARTIFACT_DIRECTORIES = frozenset({
    '__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache',
    '.venv', 'venv', '.eggs', '.idea', 'zipfiles', 'htmlcov',
})
ARTIFACT_SUFFIXES = ('.pyc', '.pyo', '.zip')
HISTORY = 'history'
POLL_SECONDS = 0.1
CANCEL_TIMEOUT = 3
SHA256 = re.compile(r'[0-9a-f]{64}')


def redact(text: str) -> str:
    """Remove common credential representations from command output."""
    text = re.sub(r'(?i)(https?://)[^\s/@]+@', r'\1[REDACTED]@', text)
    text = re.sub(r'\b(?:gh[pousr]_[A-Za-z0-9]+|github_pat_[A-Za-z0-9_]+)\b', '[REDACTED]', text)
    return re.sub(r'(?im)(authorization\s*:\s*)[^\r\n]+', r'\1[REDACTED]', text)


class PublishError(RuntimeError):
    """Structured workflow failure."""

    def __init__(self, code: str, message: str, **details):
        super().__init__(redact(message))
        self.code = code
        self.details = details


@dataclass(frozen=True)
class Change:
    """A whole-file working tree change, with its reviewed content identity."""

    path: str
    status: str
    head_sha256: str | None
    working_sha256: str | None
    mode: int | None


@dataclass
class PublishContext:
    """State shared by the linear publishing steps."""

    project: Path
    history_dir: Path
    log: Callable[[str], None] = print
    job_status: Callable[[str, str], None] = lambda name, status: None
    cancel: threading.Event = field(default_factory=threading.Event)
    jobs: dict[str, str] = field(default_factory=dict)
    changes: list[Change] = field(default_factory=list)
    receipts: list[dict] = field(default_factory=list)
    attribution: dict[str, list[dict]] = field(default_factory=dict)
    diagnostics: list[dict] = field(default_factory=list)
    branch: str = ''
    head: str = ''
    index: bytes = b''
    config_hash: str = ''
    ignore_hash: str = ''
    message: str = ''
    prepared: bool = False
    committed: str = ''
    step: str = ''

    def report(self, code: str, message: str, severity: str = 'warning', **details) -> None:
        """Record and log a diagnostic for humans and automation."""
        record = dict(severity=severity, code=code, project=self.project.name,
                      step=self.step, message=redact(message), details=details)
        self.diagnostics.append(record)
        self.log(f'{severity.upper()} [{code}] {record["message"]}')


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git(context: PublishContext, *args: str, allowed: tuple[int, ...] = (0,)) -> bytes:
    """Execute Git with literal pathspecs and noninteractive credentials.

    Args:
        context: Selected project and output sink.
        *args: Git arguments, never shell-expanded.
        allowed: Accepted process return codes.

    Returns:
        Raw standard output, including NUL-delimited records.
    """
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='Never',
               GIT_LITERAL_PATHSPECS='1', GIT_OPTIONAL_LOCKS='0',
               SSH_ASKPASS_REQUIRE='never')
    # Prevent inherited Git repository overrides from redirecting operations.
    for key in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_COMMON_DIR',
                'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_PREFIX'):
        env.pop(key, None)
    try:
        result = subprocess.run(['git', *args], cwd=context.project, env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, check=False)
    except OSError as exc:
        raise PublishError('GIT_EXEC_FAILED', str(exc)) from exc
    if result.returncode not in allowed:
        message = redact(result.stderr.decode(errors='replace').strip() or
                         result.stdout.decode(errors='replace').strip())
        raise PublishError('GIT_FAILED', message or 'Git command failed',
                           operation=args[0], exit_code=result.returncode)
    if result.stderr:
        context.log(redact(result.stderr.decode(errors='replace').rstrip()))
    return result.stdout


def decode(data: bytes) -> str:
    return os.fsdecode(data)


def validate_project(context: PublishContext) -> None:
    """Require a repository root on a named branch with an existing commit."""
    root = Path(decode(git(context, 'rev-parse', '--show-toplevel')).rstrip('\n')).resolve()
    if root != context.project.resolve():
        raise PublishError('INVALID_PROJECT', 'Selected directory is not the Git repository root')
    ignore = context.project / GITIGNORE
    if not ignore.is_file() or ignore.is_symlink():
        raise PublishError('MISSING_GITIGNORE',
                           f'Required regular .gitignore is missing or invalid: {ignore}',
                           path=str(ignore))
    context.ignore_hash = digest(ignore.read_bytes())
    context.branch = decode(git(context, 'symbolic-ref', '--short', 'HEAD')).strip()
    context.head = decode(git(context, 'rev-parse', '--verify', 'HEAD')).strip()
    for name in ('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'rebase-merge', 'rebase-apply', 'sequencer', 'BISECT_LOG'):
        path = Path(decode(git(context, 'rev-parse', '--git-path', name)).strip())
        if (context.project / path).exists():
            raise PublishError('GIT_OPERATION_IN_PROGRESS', f'Finish existing Git operation: {name}')


def git_paths(context: PublishContext, *args: str) -> set[str]:
    """Read NUL-delimited Git paths without losing whitespace."""
    return {decode(path) for path in git(context, *args).split(b'\0') if path}


def is_development_artifact(path: str) -> bool:
    """Identify likely development debris; never filter Git's change list.

    Args:
        path: Repository-relative Git path.

    Returns:
        Whether the path matches a conservative development artifact policy.
    """
    parts = path.casefold().split('/')
    return (any(part in ARTIFACT_DIRECTORIES or part.endswith('.egg-info')
                for part in parts[:-1])
            or parts[-1] in {'.ds_store', '.coverage'}
            or parts[-1].endswith(ARTIFACT_SUFFIXES)
            or parts[:2] == ['tests', 'old']
            or parts == ['docs', 'api_v2.md'])


def validate_repository_hygiene(context: PublishContext) -> None:
    """Reject tracked ignored files and likely artifacts before publication.

    Git determines ignored paths. The artifact policy only reports and blocks
    suspicious paths; it never silently excludes, stages or removes files.
    Existing tracked debris must be cleaned up explicitly outside Publish.
    """
    ignored = git_paths(context, 'ls-files', '-ci', '--exclude-standard', '-z')
    tracked = git_paths(context, 'ls-files', '-z')
    untracked = git_paths(context, 'ls-files', '--others', '--exclude-standard', '-z')
    artifacts = {path for path in tracked | untracked if is_development_artifact(path)}
    staged_deletions = git_paths(context, 'diff', '--cached', '--diff-filter=D',
                                 '--name-only', '--no-renames', '-z')
    index_only_removals = sorted(path for path in staged_deletions
                                 if os.path.lexists(context.project / path))
    if index_only_removals:
        context.report('INDEX_ONLY_REMOVALS',
                       'Staged removals still exist on disk. Commit these index-only '
                       'removals explicitly with Git before using whole-file Publish.',
                       'error', paths=index_only_removals)
        for path in index_only_removals:
            context.log(f'  {path!r}')
    if ignored:
        context.report('TRACKED_IGNORED_FILES',
                       f'{len(ignored)} ignored paths remain in the Git index. '
                       'Review git ls-files -ci --exclude-standard; remove unwanted paths '
                       'from the index explicitly.', 'error', paths=sorted(ignored))
        for path in sorted(ignored):
            context.log(f'  {path!r}')
    if artifacts:
        context.report('DEVELOPMENT_ARTIFACTS',
                       f'{len(artifacts)} likely development artifact paths are visible to Git. '
                       'Review .gitignore and clean up tracked artifacts explicitly.',
                       'error', paths=sorted(artifacts))
        for path in sorted(artifacts):
            context.log(f'  {path!r}')
    if ignored or artifacts or index_only_removals:
        raise PublishError('REPOSITORY_HYGIENE_FAILED',
                           'Repository hygiene checks failed; operation stopped.',
                           tracked_ignored=sorted(ignored), artifacts=sorted(artifacts),
                           index_only_removals=index_only_removals)


def validate_push_tree(context: PublishContext) -> None:
    """Reject a committed tree containing known development artifacts.

    This checks the current commit, not every historical commit being pushed.
    """
    paths = git_paths(context, 'ls-tree', '-r', '--name-only', '-z', context.head)
    ignore_entry = git(context, 'ls-tree', context.head, '--', GITIGNORE)
    if not ignore_entry.startswith((b'100644 blob ', b'100755 blob ')):
        raise PublishError('UNCOMMITTED_GITIGNORE',
                           'Commit the root .gitignore before pushing.')
    artifacts = sorted(path for path in paths if is_development_artifact(path))
    if artifacts:
        for path in artifacts:
            context.log(f'  {path!r}')
        raise PublishError('COMMITTED_DEVELOPMENT_ARTIFACTS',
                           'HEAD contains development artifacts; commit an explicit cleanup first.',
                           paths=artifacts)


def load_configuration(context: PublishContext) -> None:
    """Read the sole project publishing configuration in declaration order."""
    try:
        raw = (context.project / CONFIG).read_bytes()
        config = tomllib.loads(raw.decode('utf-8'))
        try:
            jobs = config['tool']['publish']['jobs']
        except (KeyError, TypeError) as exc:
            raise ValueError('Missing required configuration table [tool.publish.jobs]; '
                             'an empty table is valid for projects without jobs') from exc
        if not isinstance(jobs, dict) or any(not isinstance(v, str) or not v.strip() or not k.strip()
                                             for k, v in jobs.items()):
            raise ValueError('Expected a table of nonempty job names and shell commands')
    except (OSError, UnicodeError, KeyError, TypeError, ValueError) as exc:
        raise PublishError('INVALID_CONFIGURATION', f'{context.project / CONFIG}: {exc}') from exc
    context.jobs = jobs
    context.config_hash = digest(raw)


def run_job(context: PublishContext, name: str, command: str) -> None:
    """Run one trusted project command, streaming output and allowing cancellation."""
    context.job_status(name, 'Running')
    context.log(f'INFO Starting {name}')
    try:
        with subprocess.Popen(command, shell=True, cwd=context.project, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              errors='replace', start_new_session=True) as process:
            lines: queue.Queue = queue.Queue()

            def read_output():
                try:
                    for line in process.stdout:
                        lines.put(line)
                finally:
                    lines.put(None)

            reader = threading.Thread(target=read_output, daemon=True)
            reader.start()
            done = False
            while not done or process.poll() is None:
                if context.cancel.is_set():
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        process.wait(timeout=CANCEL_TIMEOUT)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                    raise PublishError('CANCELLED', f'Cancelled job {name}', job=name)
                try:
                    line = lines.get(timeout=POLL_SECONDS)
                except queue.Empty:
                    continue
                if line is None:
                    done = True
                else:
                    context.log(redact(line.rstrip('\n')))
            if process.wait():
                raise PublishError('JOB_FAILED', f'{name} failed (exit {process.returncode})',
                                   job=name, exit_code=process.returncode)
    except (OSError, PublishError) as exc:
        context.job_status(name, 'Failed')
        if isinstance(exc, PublishError):
            raise
        raise PublishError('JOB_FAILED', str(exc), job=name) from exc
    context.job_status(name, 'Complete')
    context.log(f'INFO Completed {name}')


def run_jobs(context: PublishContext) -> None:
    """Execute configured jobs sequentially; stop at the first failure."""
    if context.cancel.is_set():
        raise PublishError('CANCELLED', 'Preparation cancelled')
    for name, command in context.jobs.items():
        if context.cancel.is_set():
            raise PublishError('CANCELLED', 'Preparation cancelled')
        run_job(context, name, command)


def working_identity(path: Path) -> tuple[str | None, int | None]:
    """Hash actual working bytes, or the link target for a symbolic link."""
    if path.is_symlink():
        return digest(os.fsencode(os.readlink(path))), path.lstat().st_mode
    if not path.exists():
        return None, None
    if not path.is_file():
        raise PublishError('UNSUPPORTED_CHANGE', f'Not a regular file: {path.name}')
    return digest(path.read_bytes()), path.stat().st_mode


def head_blobs(context: PublishContext) -> dict[str, str]:
    """Map tracked HEAD paths to Git blob identifiers."""
    result = {}
    for record in git(context, 'ls-tree', '-r', '-z', 'HEAD').split(b'\0'):
        if not record:
            continue
        meta, path = record.split(b'\t', 1)
        _, kind, oid = meta.split()
        if kind == b'blob':
            result[decode(path)] = oid.decode('ascii')
    return result


def collect_git_changes(context: PublishContext) -> None:
    """Capture reviewable whole-file changes and index identity."""
    # Disable rename detection: old and new paths remain explicit selection units.
    records = git(context, 'status', '--porcelain=v1', '-z', '--untracked-files=all', '--no-renames')
    blobs = head_blobs(context)
    changes = []
    for record in records.split(b'\0'):
        if not record:
            continue
        status = record[:2].decode('ascii')
        path = decode(record[3:])
        if 'U' in status or status in ('AA', 'DD'):
            raise PublishError('UNMERGED_PATH', f'Unmerged path: {path}')
        before = digest(git(context, 'cat-file', 'blob', blobs[path])) if path in blobs else None
        after, mode = working_identity(context.project / path)
        changes.append(Change(path, status, before, after, mode))
    context.changes = sorted(changes, key=lambda item: item.path)
    context.index = git(context, 'ls-files', '--stage', '-z')
    context.log(f'INFO {len(changes)} changed paths')


def read_receipts(context: PublishContext) -> list[dict]:
    """Read canonical v3 receipts; report malformed records without guessing."""
    receipts = []
    for path in sorted((context.history_dir / context.project.name).glob('*.json')):
        try:
            record = json.loads(path.read_text(encoding='utf-8'))
            manifest = record['manifest']
            if manifest['repository'] != context.project.name:
                raise ValueError('Wrong repository')
            if not all(isinstance(manifest[k], str) and manifest[k].strip() for k in ('title', 'description')):
                raise ValueError('Missing change description')
            stamp = datetime.fromisoformat(record['deployed_at'])
            if stamp.utcoffset() is None or not SHA256.fullmatch(record['deployment_id']):
                raise ValueError('Invalid receipt identity or timestamp')
            if path.stem != record['deployment_id']:
                raise ValueError('Receipt filename does not match identity')
            files = manifest['files']
            paths = set()
            for item in record['deployment_results']:
                name = item['path']
                declaration = files[name]
                if name in paths or not SHA256.fullmatch(item['deployed_sha256']):
                    raise ValueError('Duplicate path or invalid deployed hash')
                action = declaration['action']
                if action not in ('add', 'replace') or (action == 'replace' and not SHA256.fullmatch(declaration['source_sha256'])):
                    raise ValueError('Invalid source declaration')
                paths.add(name)
            if paths != set(files):
                raise ValueError('Receipt payload mismatch')
            receipts.append(record)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            context.report('INVALID_RECEIPT', f'{path.name}: {exc}')
    return sorted(receipts, key=lambda r: (datetime.fromisoformat(r['deployed_at']), r['deployment_id']))


def reconcile_deployment_history(context: PublishContext) -> None:
    """Link current files backwards through deployed hashes to HEAD.

    Unmatched histories are not presented as verified engineering intent.
    """
    directory = context.history_dir / context.project.name
    context.log(f'INFO Deployment history: {directory}')
    if not directory.is_dir():
        context.report('MISSING_DEPLOYMENT_HISTORY',
                       f'Deployment history directory does not exist: {directory}')
    context.receipts = read_receipts(context)
    context.log(f'INFO {len(context.receipts)} valid deployment receipts')
    context.attribution = {}
    incomplete = 0
    for change in context.changes:
        cursor = change.working_sha256
        if cursor is None or cursor == change.head_sha256:
            continue
        chain = []
        for receipt in reversed(context.receipts):
            if cursor == change.head_sha256:
                break
            for item in receipt['deployment_results']:
                if item['path'] != change.path or item['deployed_sha256'] != cursor:
                    continue
                declaration = receipt['manifest']['files'][change.path]
                chain.append(receipt)
                cursor = declaration.get('source_sha256')
                break
        if chain and cursor == change.head_sha256:
            context.attribution[change.path] = list(reversed(chain))
        elif chain:
            incomplete += 1
            context.report('PARTIAL_ATTRIBUTION', f'Incomplete deployment chain: {change.path}')
            # Do not assert incomplete engineering intent as verified.
    matched = len(context.attribution)
    context.log(f'INFO Deployment attribution: {matched} matched, '
                f'{len(context.changes) - matched} unmatched, '
                f'{incomplete} incomplete chains')
    if context.changes and not matched:
        context.report('NO_DEPLOYMENT_ATTRIBUTION',
                       'No changed paths match deployment receipts; review commit message manually.')


def generate_commit_message(context: PublishContext, selected: set[str] | None = None) -> str:
    """Generate deterministic text from receipts and actual selected paths."""
    changes = [c for c in context.changes if selected is None or c.path in selected]
    relevant = {r['deployment_id'] for c in changes for r in context.attribution.get(c.path, [])}
    receipts = [r for r in context.receipts if r['deployment_id'] in relevant]
    title = receipts[0]['manifest']['title'] if len(receipts) == 1 else f'Update {context.project.name}'
    lines = [title, '']
    for receipt in receipts:
        manifest = receipt['manifest']
        lines.append(f'- {manifest["title"]}: {manifest["description"]}')
        paths = [c.path for c in changes if receipt in context.attribution.get(c.path, [])]
        lines.append('  Affected selected paths: ' + ', '.join(paths))
    for change in changes:
        if change.path not in context.attribution:
            action = 'Delete' if change.working_sha256 is None else 'Add' if change.head_sha256 is None else 'Update'
            lines.append(f'- {action} {change.path}')
    context.message = '\n'.join(lines).strip()
    return context.message


def execute_steps(context: PublishContext, *steps: Callable) -> None:
    """Execute named workflow functions with consistent diagnostics."""
    for step in steps:
        context.step = step.__name__
        context.log(f'INFO {context.step}')
        try:
            step(context)
        except PublishError as exc:
            context.report(exc.code, str(exc), 'error', **exc.details)
            raise
        except (OSError, ValueError) as exc:
            context.report('WORKFLOW_FAILED', str(exc), 'error')
            raise PublishError('WORKFLOW_FAILED', str(exc)) from exc


def prepare_publish(context: PublishContext) -> None:
    """Execute the explicit preparation workflow."""
    context.prepared = False
    context.committed = ''
    context.diagnostics.clear()
    execute_steps(context, validate_project, validate_repository_hygiene, load_configuration)
    baseline = (context.head, context.branch, context.config_hash, context.ignore_hash)
    execute_steps(context, run_jobs, validate_project, validate_repository_hygiene, load_configuration)
    if baseline != (context.head, context.branch, context.config_hash, context.ignore_hash):
        error = PublishError('PREPARATION_CHANGED', 'Jobs changed the branch, HEAD, .gitignore or publishing configuration; review and prepare again')
        context.report(error.code, str(error), 'error')
        raise error
    execute_steps(context, collect_git_changes, reconcile_deployment_history, generate_commit_message)
    context.prepared = True


def validate_commit_plan(context: PublishContext) -> None:
    """Reject stale reviewed content, branch, configuration or index state."""
    if not context.prepared:
        raise PublishError('PLAN_REQUIRED', 'Prepare a publication plan first')
    context.step = 'validate_commit_plan'
    probe = PublishContext(context.project, context.history_dir, log=lambda _: None)
    probe.step = context.step
    try:
        validate_project(probe)
        # Preserve detailed hygiene diagnostics in the real operation context.
        probe.log = context.log
        probe.diagnostics = context.diagnostics
        validate_repository_hygiene(probe)
        probe.log = lambda _: None
        load_configuration(probe)
        collect_git_changes(probe)
    except (PublishError, OSError, ValueError):
        context.prepared = False
        raise
    if (probe.head, probe.branch, probe.index, probe.config_hash, probe.ignore_hash, probe.changes) != (
            context.head, context.branch, context.index, context.config_hash, context.ignore_hash, context.changes):
        context.prepared = False
        raise PublishError('PLAN_CHANGED', 'Project changed after preparation; prepare again')


def commit(context: PublishContext, selected: set[str], message: str) -> None:
    """Commit reviewed whole files only, preserving excluded staged paths."""
    validate_commit_plan(context)
    paths = sorted(selected)
    if not paths or not selected <= {c.path for c in context.changes} or not message.strip():
        raise PublishError('INVALID_SELECTION', 'Select reviewed paths and provide a commit message')
    if GITIGNORE not in head_blobs(context) and GITIGNORE not in selected:
        raise PublishError('UNCOMMITTED_GITIGNORE',
                           'Include the root .gitignore in the first publication that adds it.')
    # Whole-file publication cannot preserve a selected staged-only version
    # that has been reverted in the working tree. Do not silently discard it.
    for change in context.changes:
        if (change.path in selected and change.status[0] not in (' ', '?')
                and change.status[1] != ' '):
            raise PublishError('MIXED_STAGED_CHANGE',
                               f'Both staged and unstaged changes exist: {change.path}. '
                               'Resolve in Git before committing this path.')
    context.prepared = False
    stage_changes(context, paths)
    create_commit(context, paths, message)


def stage_changes(context: PublishContext, paths: list[str]) -> None:
    """Stage only reviewed paths, including additions and deletions."""
    context.step = 'stage_changes'
    context.log('INFO stage_changes')
    git(context, 'add', '-A', '--', *paths)


def create_commit(context: PublishContext, paths: list[str], message: str) -> None:
    """Commit selected working-tree files without including excluded index entries."""
    context.step = 'create_commit'
    context.log('INFO create_commit')
    output = git(context, 'commit', '--only', '-m', message, '--', *paths)
    context.log(redact(decode(output)))
    context.committed = decode(git(context, 'rev-parse', 'HEAD')).strip()


def push(context: PublishContext, *, expected_commit: str | None = None,
         expected_branch: str | None = None) -> None:
    """Push the current branch to its configured upstream, never force."""
    execute_steps(context, validate_project, validate_repository_hygiene, validate_push_tree)
    context.step = 'validate_upstream'
    if expected_commit is not None and (context.head != expected_commit or context.branch != expected_branch):
        raise PublishError('PLAN_CHANGED', 'Branch or HEAD changed after commit; review before pushing')
    remote = decode(git(context, 'config', '--get', f'branch.{context.branch}.remote')).strip()
    destination = decode(git(context, 'config', '--get', f'branch.{context.branch}.merge')).strip()
    if not remote or remote == '.' or remote.startswith('-') or not destination.startswith('refs/heads/'):
        raise PublishError('INVALID_UPSTREAM', 'Configure a remote branch upstream before pushing')
    context.step = 'push_changes'
    output = git(context, 'push', '--no-force', '--no-follow-tags', '--recurse-submodules=no', remote,
                 f'HEAD:{destination}')
    context.log(redact(decode(output)))


def discover_projects(root: Path) -> list[Path]:
    """Discover direct project directories containing Git metadata."""
    return sorted((p for p in root.iterdir() if p.is_dir() and not p.is_symlink() and
                   (p / '.git').exists()), key=lambda p: p.name.casefold())


def run_background_operation(context: PublishContext, operation: Callable[[], None],
                             events: queue.Queue) -> None:
    """Execute an operation without accessing Qt objects or callbacks.

    Args:
        context: Workflow state owned by the worker during execution.
        operation: Business operation with no GUI dependencies.
        events: Thread-safe queue consumed by the GUI event loop.
    """
    context.log = lambda message: events.put(('output', message))
    context.job_status = lambda name, status: events.put(('status', (name, status)))
    success = False
    try:
        operation()
        success = True
    except PublishError as exc:
        if not any(d['severity'] == 'error' and d['code'] == exc.code
                   for d in context.diagnostics):
            context.report(exc.code, str(exc), 'error', **exc.details)
    except Exception as exc:
        context.report('UNEXPECTED_ERROR', str(exc), 'error')
    finally:
        context.log = print
        context.job_status = lambda name, status: None
        events.put(('finished', success))


def run_gui(root: Path, history_dir: Path) -> int:
    """Launch the PySide6 publishing interface."""
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtWidgets import (QApplication, QComboBox, QHBoxLayout, QLabel,
                                   QMainWindow, QMessageBox, QPlainTextEdit, QPushButton,
                                   QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

    class Window(QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle('Git Publish')
            self.resize(1100, 850)
            self.context = None
            self.thread = None
            self.operation = ''
            self.events = queue.Queue()
            self.event_timer = QTimer(self)
            self.event_timer.setInterval(round(POLL_SECONDS * 1000))
            self.event_timer.timeout.connect(self.drain_events)
            self.projects = QComboBox()
            for project in discover_projects(root):
                self.projects.addItem(project.name, str(project))
            self.branch = QLabel('Not prepared')
            self.jobs = QTreeWidget()
            self.jobs.setHeaderLabels(['Preparation job', 'Status'])
            self.changes = QTreeWidget()
            self.changes.setHeaderLabels(['Path (whole file)', 'Git status', 'Deployment evidence'])
            self.changes.setColumnWidth(0, 490)
            self.message = QPlainTextEdit()
            self.console = QPlainTextEdit()
            self.console.setReadOnly(True)
            self.console.setMaximumBlockCount(10000)
            self.prepare_button = QPushButton('Prepare')
            self.cancel_button = QPushButton('Cancel preparation')
            self.commit_button = QPushButton('Commit')
            self.push_button = QPushButton('Push')
            self.both_button = QPushButton('Commit & Push')
            self.copy_button = QPushButton('Copy Diagnostics')
            self.regenerate_button = QPushButton('Regenerate Message')
            self.diff_button = QPushButton('View Changes')
            layout = QVBoxLayout()
            top = QHBoxLayout()
            top.addWidget(QLabel('Project:'))
            top.addWidget(self.projects, 1)
            top.addWidget(self.branch)
            layout.addLayout(top)
            split = QSplitter(Qt.Orientation.Vertical)
            for title, widget in [('Preparation jobs', self.jobs), ('Pending changes', self.changes),
                                  ('Commit message', self.message), ('Console', self.console)]:
                group = QWidget()
                group_layout = QVBoxLayout(group)
                group_layout.setContentsMargins(0, 0, 0, 0)
                group_layout.addWidget(QLabel(title))
                group_layout.addWidget(widget)
                split.addWidget(group)
            split.setSizes([110, 260, 180, 220])
            layout.addWidget(split, 1)
            buttons = QHBoxLayout()
            for button in (self.prepare_button, self.cancel_button, self.diff_button,
                           self.regenerate_button, self.copy_button, self.commit_button,
                           self.push_button, self.both_button):
                buttons.addWidget(button)
            layout.addLayout(buttons)
            central = QWidget()
            central.setLayout(layout)
            self.setCentralWidget(central)
            self.projects.currentIndexChanged.connect(self.reset_project)
            self.prepare_button.clicked.connect(self.prepare)
            self.cancel_button.clicked.connect(self.cancel_prepare)
            self.commit_button.clicked.connect(lambda: self.publish(False))
            self.both_button.clicked.connect(lambda: self.publish(True))
            self.push_button.clicked.connect(self.push_only)
            self.copy_button.clicked.connect(self.copy_diagnostics)
            self.regenerate_button.clicked.connect(self.regenerate)
            self.diff_button.clicked.connect(self.view_changes)
            self.changes.itemChanged.connect(self.selection_changed)
            self.message.textChanged.connect(self.update_buttons)
            self.reset_project()

        def reset_project(self):
            path = self.projects.currentData()
            self.context = PublishContext(Path(path), history_dir) if path else None
            self.jobs.clear()
            self.changes.clear()
            self.message.clear()
            self.branch.setText('Not prepared')
            self.update_buttons()

        def selected(self):
            return {self.changes.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)
                    for i in range(self.changes.topLevelItemCount())
                    if self.changes.topLevelItem(i).checkState(0) == Qt.CheckState.Checked}

        def update_buttons(self):
            busy = self.thread is not None
            ready = bool(not busy and self.context and self.context.prepared)
            valid = ready and bool(self.selected()) and bool(self.message.toPlainText().strip())
            self.projects.setEnabled(not busy)
            self.prepare_button.setEnabled(bool(self.context) and not busy)
            self.cancel_button.setEnabled(busy and self.operation == 'prepare')
            self.commit_button.setEnabled(valid)
            self.both_button.setEnabled(valid)
            self.push_button.setEnabled(bool(self.context) and not busy)
            self.diff_button.setEnabled(ready)
            self.regenerate_button.setEnabled(ready)
            self.copy_button.setEnabled(not busy)
            self.changes.setEnabled(not busy)
            self.message.setEnabled(not busy)

        def start(self, name, operation):
            if self.thread is not None or self.context is None:
                return
            self.operation = name
            self.events = queue.Queue()
            self.thread = threading.Thread(
                target=run_background_operation,
                args=(self.context, operation, self.events),
                name=f'publish-{name}',
            )
            self.thread.start()
            self.event_timer.start()
            self.update_buttons()

        def drain_events(self):
            """Consume plain Python events exclusively on the GUI thread."""
            for _ in range(500):
                try:
                    kind, payload = self.events.get_nowait()
                except queue.Empty:
                    return
                if kind == 'output':
                    self.append_console(payload)
                elif kind == 'status':
                    self.show_job(*payload)
                elif kind == 'finished':
                    self.thread.join()
                    self.event_timer.stop()
                    try:
                        self.completed(payload)
                    finally:
                        self.thread = None
                        self.update_buttons()
                    return

        def append_console(self, message: str) -> None:
            """Append worker output exclusively on the GUI thread."""
            self.console.appendPlainText(message)

        def show_job(self, name, status):
            matches = self.jobs.findItems(name, Qt.MatchFlag.MatchExactly, 0)
            item = matches[0] if matches else QTreeWidgetItem(self.jobs, [name, ''])
            item.setText(1, status)

        def prepare(self):
            self.console.clear()
            self.jobs.clear()
            self.changes.clear()
            self.message.clear()
            self.context.cancel.clear()
            self.append_console(f'INFO Project: {self.context.project}')
            context = self.context
            self.start('prepare', lambda: prepare_publish(context))

        def cancel_prepare(self):
            self.context.cancel.set()

        def completed(self, success):
            if self.operation == 'prepare' and success:
                self.branch.setText(self.context.branch)
                self.changes.blockSignals(True)
                for change in self.context.changes:
                    evidence = 'Receipt match' if change.path in self.context.attribution else 'No matching receipt'
                    item = QTreeWidgetItem(self.changes, [change.path, change.status, evidence])
                    item.setData(0, Qt.ItemDataRole.UserRole, change.path)
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setCheckState(0, Qt.CheckState.Checked)
                self.changes.blockSignals(False)
                self.message.setPlainText(self.context.message)
            elif self.operation in ('commit', 'commit_push'):
                self.context.prepared = False
                if self.context.committed:
                    self.console.appendPlainText(f'Local commit: {self.context.committed}')
            self.console.appendPlainText('SUCCESS' if success else 'FAILED — see diagnostics')

        def selection_changed(self, *_):
            if self.thread is None and self.context and self.context.prepared:
                if self.message.toPlainText() == self.context.message:
                    self.regenerate()
                else:
                    self.console.appendPlainText('Selection changed; review the edited commit message.')
            self.update_buttons()

        def regenerate(self):
            self.message.setPlainText(generate_commit_message(self.context, self.selected()))

        def view_changes(self):
            context = self.context
            def view():
                context.log(redact(decode(git(context, 'diff', '--no-ext-diff', '--no-textconv', 'HEAD', '--'))))
                context.log('Untracked files are listed in the pending changes table.')
            self.start('diff', view)

        def publish(self, do_push):
            paths = self.selected()
            message = self.message.toPlainText()
            if QMessageBox.question(self, 'Authorize publication',
                                    f'Commit {len(paths)} whole files in {self.context.project.name}' +
                                    (' and push to the configured upstream?' if do_push else '?')) != QMessageBox.StandardButton.Yes:
                return
            context = self.context
            context.committed = ''
            def operation():
                commit(context, paths, message)
                if do_push:
                    push(context, expected_commit=context.committed, expected_branch=context.branch)
            self.start('commit_push' if do_push else 'commit', operation)

        def push_only(self):
            if QMessageBox.question(self, 'Authorize push', f'Push {self.context.project.name} current branch to its configured upstream?') == QMessageBox.StandardButton.Yes:
                context = self.context
                context.diagnostics.clear()
                self.start('push', lambda: push(context))

        def copy_diagnostics(self):
            records = self.context.diagnostics if self.context else []
            QApplication.clipboard().setText(json.dumps(records, indent=2, ensure_ascii=True))

        def closeEvent(self, event):
            if self.thread is not None:
                event.ignore()
                self.console.appendPlainText('Finish the running operation before closing.')
            else:
                event.accept()

    app = QApplication([])
    window = Window()
    window.show()
    return app.exec()


def main() -> int:
    """Run the publishing utility from the projects root."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--zipdir', type=Path, default=Path('chatgpt'),
                        help='Deployment archive directory, relative to projects root')
    args = parser.parse_args()
    root = Path.cwd().resolve()
    try:
        return run_gui(root, (root / args.zipdir / HISTORY).resolve())
    except ImportError as exc:
        parser.exit(1, f'PySide6 is required: {exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
