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
import tempfile
import shutil
import stat
import tomllib
from typing import Callable

CONFIG = 'pyproject.toml'
GITIGNORE = '.gitignore'
HISTORY = '.history'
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


def git(context: PublishContext, *args: str, allowed: tuple[int, ...] = (0,),
        input_data: bytes | None = None, index_file: Path | None = None) -> bytes:
    """Execute Git with literal pathspecs and noninteractive credentials.

    Args:
        context: Selected project and output sink.
        *args: Git arguments, never shell-expanded.
        allowed: Accepted process return codes.
        input_data: Optional raw standard input.
        index_file: Explicit isolated index; inherited overrides are ignored.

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
    if index_file is not None:
        env['GIT_INDEX_FILE'] = str(index_file)
    # check-ignore does not support literal pathspec magic. Its caller supplies
    # ./-prefixed paths via NUL-delimited stdin instead.
    if args[0] == 'check-ignore':
        for key in ('GIT_LITERAL_PATHSPECS', 'GIT_GLOB_PATHSPECS',
                    'GIT_NOGLOB_PATHSPECS', 'GIT_ICASE_PATHSPECS'):
            env.pop(key, None)
    input_options = ({'stdin': subprocess.DEVNULL} if input_data is None
                     else {'input': input_data})
    try:
        result = subprocess.run(['git', *args], cwd=context.project, env=env,
                                **input_options, capture_output=True, check=False)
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
    """Require a repository root on a named branch, including an unborn branch."""
    try:
        root = Path(decode(git(context, 'rev-parse', '--show-toplevel')).rstrip('\n')).resolve()
    except PublishError as exc:
        if 'not a git repository' in str(exc).lower():
            raise PublishError('MISSING_REPOSITORY',
                               'Initialize Git in the selected project before publishing.') from exc
        raise
    if root != context.project.resolve():
        raise PublishError('INVALID_PROJECT', 'Selected directory is not the Git repository root')
    ignore = context.project / GITIGNORE
    if not ignore.is_file() or ignore.is_symlink():
        raise PublishError('MISSING_GITIGNORE',
                           f'Required regular .gitignore is missing or invalid: {ignore}',
                           path=str(ignore))
    context.branch = decode(git(context, 'symbolic-ref', '--short', 'HEAD')).strip()
    context.head = decode(git(context, 'rev-parse', '--verify', '--quiet', 'HEAD', allowed=(0, 1))).strip()
    for name in ('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'rebase-merge', 'rebase-apply', 'sequencer', 'BISECT_LOG'):
        path = Path(decode(git(context, 'rev-parse', '--git-path', name)).strip())
        if (context.project / path).exists():
            raise PublishError('GIT_OPERATION_IN_PROGRESS', f'Finish existing Git operation: {name}')


def git_paths(context: PublishContext, *args: str) -> set[str]:
    """Read NUL-delimited Git paths without losing whitespace."""
    return {decode(path) for path in git(context, *args).split(b'\0') if path}


def load_configuration(context: PublishContext) -> None:
    """Read the sole project publishing configuration in declaration order."""
    try:
        path = context.project / CONFIG
        raw = path.read_bytes() if path.exists() else b''
        config = tomllib.loads(raw.decode('utf-8'))
        jobs = config.get('tool', {}).get('publish', {}).get('jobs', {})
        if not isinstance(jobs, dict) or any(not isinstance(v, str) or not v.strip() or not k.strip()
                                             for k, v in jobs.items()):
            raise ValueError('Expected a table of nonempty job names and shell commands')
    except (OSError, UnicodeError, KeyError, TypeError, ValueError, AttributeError) as exc:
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
        context.job_status(name, 'Cancelled' if isinstance(exc, PublishError) and exc.code == 'CANCELLED' else 'Failed')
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
    if not context.head:
        return {}
    result = {}
    for record in git(context, 'ls-tree', '-r', '-z', 'HEAD').split(b'\0'):
        if not record:
            continue
        meta, path = record.split(b'\t', 1)
        _, kind, oid = meta.split()
        if kind == b'blob':
            result[decode(path)] = oid.decode('ascii')
    return result


def ignored_paths(context: PublishContext, paths: set[str]) -> set[str]:
    """Apply Git's ignore rules even to tracked or staged-deleted paths.

    Args:
        context: Selected repository.
        paths: Repository-relative paths returned by Git status.

    Returns:
        Paths excluded by Git's standard ignore mechanism.
    """
    if not paths:
        return set()
    data = b''.join(b'./' + os.fsencode(path) + b'\0' for path in sorted(paths))
    ignored = git(context, 'check-ignore', '--no-index', '-z', '--stdin',
                  allowed=(0, 1), input_data=data)
    return {decode(path[2:]) for path in ignored.split(b'\0') if path}


def collect_git_changes(context: PublishContext) -> None:
    """Capture reviewable whole-file changes and index identity."""
    # Disable rename detection: old and new paths remain explicit selection units.
    records = git(context, 'status', '--porcelain=v1', '-z', '--untracked-files=all', '--no-renames')
    entries = [record for record in records.split(b'\0') if record]
    ignored = ignored_paths(context, {decode(record[3:]) for record in entries})
    blobs = head_blobs(context)
    changes = {}
    for record in entries:
        status = record[:2].decode('ascii')
        path = decode(record[3:])
        if 'U' in status or status in ('AA', 'DD'):
            raise PublishError('UNMERGED_PATH', f'Unmerged path: {path}')
        if path in ignored:
            continue
        before = digest(git(context, 'cat-file', 'blob', blobs[path])) if path in blobs else None
        after, mode = working_identity(context.project / path)
        if not context.head:
            # The initial snapshot contains only existing, eligible working files.
            # Keep the actual index identity for stale-plan detection.
            if after is not None:
                changes[path] = Change(path, 'A ', None, after, mode)
            continue
        # Preserve an explicit index-only removal rather than treating its
        # retained working file as a new addition in the same publication.
        if status == '??' and path in changes and changes[path].status[0] == 'D':
            continue
        changes[path] = Change(path, status, before, after, mode)
    context.changes = sorted(changes.values(), key=lambda item: item.path)
    context.index = git(context, 'ls-files', '--stage', '-z')
    context.log(f'INFO {len(changes)} publishable changed paths; {len(ignored)} ignored paths excluded')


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
                       f'Deployment history directory does not exist: {directory}', 'info')
    context.receipts = read_receipts(context)
    context.log(f'INFO {len(context.receipts)} valid deployment receipts')
    context.attribution = {}
    incomplete = 0
    for change in context.changes:
        cursor = change.working_sha256
        if change.status[0] == 'D' or cursor is None or cursor == change.head_sha256:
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
            context.report('PARTIAL_ATTRIBUTION', f'Incomplete deployment chain: {change.path}', 'info')
            # Do not assert incomplete engineering intent as verified.
    matched = len(context.attribution)
    context.log(f'INFO Deployment attribution: {matched} matched, '
                f'{len(context.changes) - matched} unmatched, '
                f'{incomplete} incomplete chains')
    if context.changes and not matched:
        context.report('NO_DEPLOYMENT_ATTRIBUTION',
                       'No changed paths match deployment receipts; review commit message manually.', 'info')


def generate_commit_message(context: PublishContext, selected: set[str] | None = None) -> str:
    """Generate deterministic text from receipts and actual selected paths."""
    changes = [c for c in context.changes if selected is None or c.path in selected]
    if not context.head:
        context.message = 'Initial project snapshot' if changes else ''
        return context.message
    relevant = {r['deployment_id'] for c in changes for r in context.attribution.get(c.path, [])}
    receipts = [r for r in context.receipts if r['deployment_id'] in relevant]
    title = receipts[0]['manifest']['title'] if len(receipts) == 1 else f'Update {context.project.name}'
    lines = [title, '']
    if len(receipts) > 1:
        lines.extend(f'- {r["manifest"]["title"]}' for r in receipts)
    unmatched = sum(c.path not in context.attribution for c in changes)
    if unmatched:
        noun = 'file' if unmatched == 1 else 'files'
        qualifier = 'additional ' if receipts else ''
        lines.append(f'- Include {unmatched} {qualifier}changed {noun}.')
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


def capture_configuration_identity(context: PublishContext) -> None:
    """Fingerprint project configuration without interpreting documentation jobs."""
    path = context.project / CONFIG
    context.config_hash = digest(path.read_bytes()) if path.exists() else ''


def prepare_publish(context: PublishContext) -> None:
    """Review Git changes without running documentation jobs."""
    context.prepared = False
    context.committed = ''
    context.diagnostics.clear()
    execute_steps(context, validate_project, capture_configuration_identity,
                  collect_git_changes, reconcile_deployment_history, generate_commit_message)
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
        capture_configuration_identity(probe)
        collect_git_changes(probe)
    except (PublishError, OSError, ValueError):
        context.prepared = False
        raise
    if (probe.head, probe.branch, probe.index, probe.config_hash, probe.changes) != (
            context.head, context.branch, context.index, context.config_hash, context.changes):
        context.prepared = False
        raise PublishError('PLAN_CHANGED', 'Project changed after preparation; prepare again')


def commit(context: PublishContext, selected: set[str], message: str) -> None:
    """Commit reviewed whole files using an isolated index based on HEAD or an empty tree.

    Args:
        context: Prepared publication plan.
        selected: Repository-relative paths approved for publication.
        message: Approved commit message.

    Raises:
        PublishError: If review is stale, staging is unsafe, or Git fails.
    """
    validate_commit_plan(context)
    paths = sorted(selected)
    if not context.changes:
        raise PublishError('NOTHING_TO_COMMIT', 'No eligible files to commit.')
    if not paths or not selected <= {c.path for c in context.changes} or not message.strip():
        raise PublishError('INVALID_SELECTION', 'Select reviewed paths and provide a commit message')
    changes = [c for c in context.changes if c.path in selected]
    absent = [c.path for c in changes if c.head_sha256 is None and c.working_sha256 is None]
    if absent:
        raise PublishError('NO_WORKING_VERSION',
                           'Selected staged additions no longer exist in the working tree; '
                           'deselect them or resolve their staged snapshots in Git.', paths=absent)
    removals = sorted(c.path for c in changes if c.status[0] == 'D' and c.working_sha256 is not None)
    working = sorted(selected - set(removals))
    index = Path(decode(git(context, 'rev-parse', '--git-path', 'index')).rstrip('\n'))
    if not index.is_absolute():
        index = context.project / index
    lock = index.with_name(index.name + '.lock')
    try:
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as exc:
        raise PublishError('INDEX_LOCK_FAILED', f'Cannot lock Git index: {exc}') from exc
    owns_lock = True
    try:
        with os.fdopen(fd, 'wb') as locked, tempfile.TemporaryDirectory(
                prefix='publish-', dir=index.parent) as directory:
            validate_commit_plan(context)
            context.prepared = False
            isolated = Path(directory) / 'commit.index'
            reconciled = Path(directory) / 'real.index'
            context.step = 'stage_changes'
            context.log('INFO stage_changes (isolated index)')
            base = context.head or '--empty'
            git(context, 'read-tree', base, index_file=isolated)
            original_tree = (decode(git(context, 'rev-parse', f'{context.head}^{{tree}}')).strip()
                             if context.head else decode(git(context, 'write-tree', index_file=isolated)).strip())
            if working:
                git(context, 'add', '-A', '--', *working, index_file=isolated)
            if removals:
                git(context, 'update-index', '--force-remove', '--', *removals, index_file=isolated)
            tree = decode(git(context, 'write-tree', index_file=isolated)).strip()
            if tree == original_tree:
                raise PublishError('NOTHING_TO_COMMIT', 'Selected working files already match HEAD; no commit needed.')
            # Prepare the replacement index from the original, not the isolated
            # commit index. Only selected entries are reset to the proposed tree.
            if index.exists():
                shutil.copyfile(index, reconciled)
                os.fchmod(locked.fileno(), stat.S_IMODE(index.stat().st_mode))
            else:
                git(context, 'read-tree', base, index_file=reconciled)
            git(context, 'reset', '-q', tree, '--', *paths, index_file=reconciled)
            # Check reviewed state again after running filters and preparing both indexes.
            context.prepared = True
            validate_commit_plan(context)
            context.prepared = False
            context.step = 'create_commit'
            context.log('INFO create_commit (isolated index)')
            output = git(context, 'commit', '-m', message, index_file=isolated)
            context.committed = decode(git(context, 'rev-parse', 'HEAD')).strip()
            context.log(redact(decode(output)))
            actual_tree = decode(git(context, 'rev-parse', f'{context.committed}^{{tree}}')).strip()
            context.step = 'reconcile_index'
            if actual_tree != tree:
                # Hooks may edit the isolated index. Reconcile the selected paths
                # with the actual commit, then report the deviation; do not push.
                git(context, 'reset', '-q', actual_tree, '--', *paths, index_file=reconciled)
            locked.write(reconciled.read_bytes())
            locked.flush()
            os.fsync(locked.fileno())
        os.replace(lock, index)
        owns_lock = False
        if actual_tree != tree:
            raise PublishError('COMMIT_TREE_CHANGED',
                               'Commit created, but its tree differs from the reviewed tree; inspect the local commit before pushing.')
    except OSError as exc:
        raise PublishError('INDEX_UPDATE_FAILED', str(exc)) from exc
    finally:
        if owns_lock:
            lock.unlink(missing_ok=True)


def push_destination(context: PublishContext) -> tuple[str, str, bool]:
    """Resolve an existing upstream or an unambiguous first-push destination.

    Args:
        context: Validated project with a named branch.

    Returns:
        Remote name, destination ref and whether upstream must be established.

    Raises:
        PublishError: If the configured destination is missing or ambiguous.
    """
    remote = decode(git(context, 'config', '--get-all', f'branch.{context.branch}.remote',
                        allowed=(0, 1))).strip()
    destination = decode(git(context, 'config', '--get-all', f'branch.{context.branch}.merge',
                             allowed=(0, 1))).strip()
    remotes = decode(git(context, 'remote')).splitlines()
    establish = not remote and not destination
    if establish:
        if not remotes:
            raise PublishError('MISSING_REMOTE', 'No Git remote configured. Add a remote before pushing; local commits are still available.')
        if len(remotes) != 1:
            raise PublishError('INVALID_UPSTREAM', 'Multiple remotes configured. Set the branch upstream explicitly before pushing.')
        remote = remotes[0]
        destination = f'refs/heads/{context.branch}'
    if (remote not in remotes or remote == '.' or remote.startswith('-')
            or '\n' in remote or '\n' in destination or not destination.startswith('refs/heads/')):
        raise PublishError('INVALID_UPSTREAM', 'Configure a valid remote branch upstream before pushing.')
    git(context, 'check-ref-format', destination)
    if establish:
        mirror = decode(git(context, 'config', '--type=bool', '--get',
                            f'remote.{remote}.mirror', allowed=(0, 1))).strip()
        urls = decode(git(context, 'remote', 'get-url', '--push', '--all', remote)).splitlines()
        if mirror == 'true' or len(urls) != 1:
            raise PublishError('INVALID_UPSTREAM', 'Configure one non-mirror push destination before establishing an upstream.')
    return remote, destination, establish


def push(context: PublishContext, *, expected_commit: str | None = None,
         expected_branch: str | None = None,
         expected_destination: tuple[str, str, bool] | None = None) -> None:
    """Push the branch, establishing a missing upstream when unambiguous."""
    execute_steps(context, validate_project)
    context.step = 'validate_upstream'
    if not context.head:
        raise PublishError('NO_COMMITS', 'Create an initial commit before pushing.')
    if expected_commit is not None and (context.head != expected_commit or context.branch != expected_branch):
        raise PublishError('PLAN_CHANGED', 'Branch or HEAD changed after commit; review before pushing')
    if expected_branch is not None and context.branch != expected_branch:
        raise PublishError('PLAN_CHANGED', 'Branch changed after review; review before pushing')
    target = push_destination(context)
    if expected_destination is not None and target != expected_destination:
        raise PublishError('PLAN_CHANGED', 'Push destination changed after review; authorize again.')
    remote, destination, establish = target
    context.step = 'push_changes'
    options = ('--no-force', '--no-follow-tags', '--recurse-submodules=no')
    if establish:
        # A named local branch is required for Git to record its tracking ref.
        output = git(context, 'push', *options, '--set-upstream', remote,
                     f'refs/heads/{context.branch}:{destination}')
    else:
        output = git(context, 'push', *options, remote, f'HEAD:{destination}')
    context.log(redact(decode(output)))


def review_diff(context: PublishContext, paths: list[str]) -> str:
    """Return selected file differences, including initial working additions."""
    if not paths:
        return ''
    if context.head:
        return redact(decode(git(context, 'diff', '--no-ext-diff', '--no-textconv',
                                 'HEAD', '--', *paths)))
    # There is no HEAD to diff against. Compare working files with an empty
    # file without touching either the real index or an isolated staging index.
    return redact(decode(b''.join(
        git(context, 'diff', '--no-index', '--no-ext-diff', '--no-textconv',
            '--', os.devnull, f'./{path}', allowed=(0, 1))
        for path in paths
    )))


RELEASE_VERSION = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:\.(0|[1-9][0-9]*))?')
RELEASE_INCREMENTS = ('Patch', 'Minor', 'Major')
PROJECT_TABLE = re.compile(rb'^[ \t]*\[project\][ \t]*(?:#[^\r\n]*)?\r?$', re.MULTILINE)
TABLE_HEADER = re.compile(rb'^[ \t]*\[\[?[^\r\n\]]+\]\]?[ \t]*(?:#[^\r\n]*)?\r?$', re.MULTILINE)
VERSION_LINE = re.compile(rb'^(?P<prefix>[ \t]*version[ \t]*=[ \t]*)(?P<quote>["\'])(?P<value>[0-9.]+)(?P=quote)(?P<suffix>[ \t]*(?:#[^\r\n]*)?\r?)$', re.MULTILINE)


@dataclass(frozen=True)
class ReleasePlan:
    """Reviewed package version, source identity, and exact Git destination."""

    project: Path
    current_version: str
    version: str
    config_hash: str
    branch: str
    head: str
    remote: str
    destination: str
    push_url: str

    @property
    def tag(self) -> str:
        """Return the release tag derived from the proposed package version."""
        return f'v{self.version}'


@dataclass(frozen=True)
class ReleaseReceipt:
    """A local release commit and annotated tag, ready for publication."""

    plan: ReleasePlan
    commit: str
    tag_object: str


def release_versions(version: str) -> dict[str, str]:
    """Calculate the three supported release increments.

    Args:
        version: Static two- or three-component numeric package version.

    Returns:
        Proposed patch, minor and major versions.

    Raises:
        PublishError: The version cannot be incremented unambiguously.
    """
    match = RELEASE_VERSION.fullmatch(version) if isinstance(version, str) else None
    if match is None:
        raise PublishError('INVALID_VERSION', f'Unsupported package version {version!r}. '
                           'Use an explicit numeric version such as 1.5 or 1.5.0 in [project].version.')
    major, minor, patch = (int(part or 0) for part in match.groups())
    return dict(zip(RELEASE_INCREMENTS, (
        f'{major}.{minor}.{patch + 1}', f'{major}.{minor + 1}.0', f'{major + 1}.0.0',
    )))


def read_release_version(project: Path) -> tuple[str, bytes]:
    """Read the authoritative static version and exact original TOML bytes."""
    path = project / CONFIG
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError('Expected a regular pyproject.toml file')
        raw = path.read_bytes()
        metadata = tomllib.loads(raw.decode('utf-8'))['project']
        if 'version' in metadata.get('dynamic', []):
            raise ValueError('Dynamic package versions are not supported')
        version = metadata['version']
        release_versions(version)
    except (OSError, UnicodeError, KeyError, TypeError, ValueError, AttributeError, PublishError) as exc:
        raise PublishError('INVALID_VERSION', f'{path}: {exc}. Set a static numeric [project].version.') from exc
    return version, raw


def update_version_bytes(raw: bytes, current: str, new: str) -> bytes:
    """Replace only the literal project version while preserving all other bytes.

    Args:
        raw: Original UTF-8 TOML data.
        current: Previously reviewed version.
        new: Approved increment.

    Returns:
        TOML data with only the version value changed.

    Raises:
        PublishError: The version cannot be safely edited in place.
    """
    try:
        original = tomllib.loads(raw.decode('utf-8'))
        if original['project']['version'] != current:
            raise ValueError('Current version changed')
        tables = list(PROJECT_TABLE.finditer(raw))
        if len(tables) != 1:
            raise ValueError('Expected one literal [project] table')
        start = tables[0].end()
        following = TABLE_HEADER.search(raw, start)
        end = following.start() if following else len(raw)
        matches = list(VERSION_LINE.finditer(raw, start, end))
        if len(matches) != 1 or matches[0]['value'].decode('ascii') != current:
            raise ValueError('Expected one literal quoted version property in [project]')
        match = matches[0]
        result = raw[:match.start('value')] + new.encode('ascii') + raw[match.end('value'):]
        original['project']['version'] = new
        if tomllib.loads(result.decode('utf-8')) != original:
            raise ValueError('Editing the version would change other TOML data')
        return result
    except (KeyError, TypeError, ValueError, UnicodeError) as exc:
        raise PublishError('VERSION_EDIT_FAILED', f'Cannot safely update {CONFIG}: {exc}. '
                           'Use a literal version = "1.2.3" in [project].') from exc


def release_clean(context: PublishContext) -> None:
    """Require a clean named branch and a tracked regular package configuration."""
    validate_project(context)
    if not context.head:
        raise PublishError('NO_COMMITS', 'Create an initial commit before creating a release.')
    if git(context, 'status', '--porcelain=v1', '-z', '--untracked-files=all', '--ignore-submodules=none'):
        raise PublishError('RELEASE_DIRTY', 'Commit or resolve existing working tree and index changes '
                           'using the normal Commit/Push workflow before creating a release.')
    if not git(context, 'ls-tree', 'HEAD', '--', CONFIG):
        raise PublishError('RELEASE_UNTRACKED_CONFIG', f'{CONFIG} must already be tracked in Git.')


def release_destination(context: PublishContext) -> tuple[str, str, str]:
    """Resolve a single configured branch push target and its exact push URL."""
    remote = decode(git(context, 'config', '--get-all', f'branch.{context.branch}.remote', allowed=(0, 1))).strip()
    destination = decode(git(context, 'config', '--get-all', f'branch.{context.branch}.merge', allowed=(0, 1))).strip()
    if '\n' in remote or '\n' in destination or not remote or remote == '.' or remote.startswith('-') or not destination.startswith('refs/heads/'):
        raise PublishError('INVALID_UPSTREAM', 'Configure a remote branch upstream before creating a release.')
    git(context, 'check-ref-format', destination)
    mirror = decode(git(context, 'config', '--type=bool', '--get', f'remote.{remote}.mirror', allowed=(0, 1))).strip()
    if mirror == 'true':
        raise PublishError('INVALID_UPSTREAM', 'Release publishing does not support a mirror remote.')
    urls = decode(git(context, 'remote', 'get-url', '--push', '--all', remote)).splitlines()
    if len(urls) != 1 or not urls[0] or urls[0].startswith('-'):
        raise PublishError('INVALID_UPSTREAM', 'Configure exactly one push URL for the release remote.')
    return remote, destination, urls[0]


def local_tag_object(context: PublishContext, tag: str) -> str:
    """Return the exact local tag object if present, without matching other tags."""
    ref = f'refs/tags/{tag}'
    for line in decode(git(context, 'for-each-ref', '--format=%(objectname) %(refname)', ref)).splitlines():
        oid, _, name = line.partition(' ')
        if name == ref:
            return oid
    return ''


def prepare_release(context: PublishContext, increment: str) -> ReleasePlan:
    """Construct a read-only release plan for the confirmation dialog."""
    release_clean(context)
    current, raw = read_release_version(context.project)
    versions = release_versions(current)
    if increment not in versions:
        raise PublishError('INVALID_INCREMENT', 'Select Patch, Minor or Major.')
    new = versions[increment]
    # Verify that the literal version is editable before presenting confirmation.
    update_version_bytes(raw, current, new)
    remote, destination, url = release_destination(context)
    plan = ReleasePlan(context.project.resolve(), current, new, digest(raw), context.branch,
                       context.head, remote, destination, url)
    if local_tag_object(context, plan.tag):
        raise PublishError('RELEASE_TAG_EXISTS', f'Local tag {plan.tag} already exists. '
                           'Review existing releases; tags are never overwritten.')
    return plan


def release_remote_refs(context: PublishContext, plan: ReleasePlan) -> dict[str, str]:
    """Inspect the actual push endpoint, including the exact proposed release tag."""
    output = git(context, 'ls-remote', '--refs', plan.push_url, plan.destination, f'refs/tags/{plan.tag}')
    return {ref: oid for line in decode(output).splitlines() if '\t' in line
            for oid, ref in (line.split('\t', 1),)}


def check_release_remote(context: PublishContext, plan: ReleasePlan, *, commit_id: str,
                         tag_object: str = '') -> dict[str, str]:
    """Reject incoming branch changes or conflicting remote release tags."""
    refs = release_remote_refs(context, plan)
    existing = refs.get(f'refs/tags/{plan.tag}')
    if existing and existing != tag_object:
        raise PublishError('RELEASE_TAG_EXISTS', f'Remote tag {plan.tag} already exists. '
                           'Review existing releases; tags are never overwritten.')
    remote_head = refs.get(plan.destination)
    if not remote_head:
        raise PublishError('INVALID_UPSTREAM', f'Remote branch {plan.destination} does not exist; '
                           'publish the branch through the normal workflow first.')
    if remote_head != commit_id:
        try:
            base = decode(git(context, 'merge-base', remote_head, commit_id)).strip()
        except PublishError as exc:
            raise PublishError('RELEASE_REMOTE_CHANGED', 'Cannot verify the remote branch. Fetch and review '
                               'incoming changes before publishing the release.') from exc
        if base != remote_head:
            raise PublishError('RELEASE_REMOTE_CHANGED', 'Remote branch contains incoming or divergent changes. '
                               'Review and integrate them before creating or pushing the release.')
    return refs


def _revalidate_release(context: PublishContext, plan: ReleasePlan) -> bytes:
    release_clean(context)
    current, raw = read_release_version(context.project)
    remote, destination, url = release_destination(context)
    if (context.project.resolve(), current, digest(raw), context.branch, context.head, remote, destination, url) != (
            plan.project, plan.current_version, plan.config_hash, plan.branch, plan.head,
            plan.remote, plan.destination, plan.push_url):
        raise PublishError('PLAN_CHANGED', 'Project version, branch, HEAD or push destination changed. '
                           'Review and confirm the release again.')
    if local_tag_object(context, plan.tag):
        raise PublishError('RELEASE_TAG_EXISTS', f'Local tag {plan.tag} already exists; no release created.')
    return raw


def create_release(context: PublishContext, plan: ReleasePlan) -> ReleaseReceipt:
    """Set the package version, create an isolated version commit and annotated tag.

    The remote is checked before any write. A failure leaves completed local
    steps intact and identifies them in the diagnostics.
    """
    raw = _revalidate_release(context, plan)
    updated = update_version_bytes(raw, plan.current_version, plan.version)
    context.step = 'check_release_remote'
    check_release_remote(context, plan, commit_id=plan.head)
    _revalidate_release(context, plan)
    path = context.project / CONFIG
    temporary = None
    context.committed = ''
    context.prepared = False
    context.step = 'update_release_version'
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.release-', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(updated)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(stat.S_IMODE(path.stat().st_mode))
        if path.is_symlink() or digest(path.read_bytes()) != plan.config_hash:
            raise PublishError('PLAN_CHANGED', 'pyproject.toml changed during release preparation; retry.')
        os.replace(temporary, path)
        context.log(f'INFO Updated {CONFIG}: {plan.current_version} → {plan.version}')
        for step in (validate_project, capture_configuration_identity, collect_git_changes):
            context.step = step.__name__
            context.log(f'INFO {context.step}')
            step(context)
        if (context.head != plan.head or context.branch != plan.branch or
                context.config_hash != digest(updated) or [change.path for change in context.changes] != [CONFIG]):
            raise PublishError('PLAN_CHANGED', f'Only {CONFIG} may change during a release; '
                               'review the local version edit and repository state.')
        context.prepared = True
        commit(context, {CONFIG}, f'Release {plan.version}')
        commit_id = context.committed
        context.log(f'INFO Release commit: {commit_id}')
        release_clean(context)
        if context.head != commit_id or context.branch != plan.branch or read_release_version(context.project)[0] != plan.version:
            raise PublishError('PLAN_CHANGED', 'Release commit or version changed; inspect before tagging.')
        if (decode(git(context, 'rev-list', '--parents', '-n', '1', commit_id)).split() != [commit_id, plan.head]
                or git(context, 'diff-tree', '--no-commit-id', '--name-only', '-r', '-z', commit_id) !=
                CONFIG.encode() + b'\0'):
            raise PublishError('PLAN_CHANGED', 'Release commit differs from the approved version-only change.')
        verify_release_config(context, commit_id, updated)
        if release_destination(context) != (plan.remote, plan.destination, plan.push_url):
            raise PublishError('PLAN_CHANGED', 'Push destination changed; inspect before tagging.')
        context.step = 'create_release_tag'
        git(context, 'tag', '-a', plan.tag, commit_id, '-m', f'Release {plan.version}')
        tag_object = local_tag_object(context, plan.tag)
        context.log(f'INFO Created annotated tag {plan.tag}')
        return ReleaseReceipt(plan, commit_id, tag_object)
    except (PublishError, OSError, ValueError) as exc:
        completed = (f'Local commit {context.committed} was created.' if context.committed else
                     f'Check whether {CONFIG} was updated; no automatic rollback was performed.')
        code = exc.code if isinstance(exc, PublishError) else 'RELEASE_FAILED'
        raise PublishError(code, f'{exc}\n{completed} Inspect the local repository before retrying.') from exc
    finally:
        context.prepared = False
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def verify_release_config(context: PublishContext, commit_id: str, expected: bytes) -> None:
    """Verify the committed TOML data, allowing Git line-ending normalization."""
    try:
        committed = git(context, 'show', f'{commit_id}:{CONFIG}')
        if tomllib.loads(committed.decode('utf-8')) != tomllib.loads(expected.decode('utf-8')):
            raise ValueError('Committed configuration differs from the approved package configuration')
    except (UnicodeError, ValueError) as exc:
        raise PublishError('RELEASE_CONFIG_MISMATCH', f'{exc}. Inspect the local commit before publishing.') from exc


def current_release(context: PublishContext) -> ReleaseReceipt | None:
    """Recognize an existing version commit and matching annotated tag for retry."""
    version, raw = read_release_version(context.project)
    validate_project(context)
    if not context.head:
        return None
    tag = f'v{version}'
    obj = local_tag_object(context, tag)
    if not obj or decode(git(context, 'cat-file', '-t', obj)).strip() != 'tag':
        return None
    if decode(git(context, 'rev-parse', f'{obj}^{{commit}}')).strip() != context.head:
        return None
    if decode(git(context, 'log', '-1', '--format=%s')).strip() != f'Release {version}':
        return None
    remote, destination, url = release_destination(context)
    plan = ReleasePlan(context.project.resolve(), version, version, digest(raw), context.branch,
                       context.head, remote, destination, url)
    return ReleaseReceipt(plan, context.head, obj)


def push_release(context: PublishContext, receipt: ReleaseReceipt, *, allow_non_atomic: bool = False) -> None:
    """Push only the verified release commit and annotated tag.

    Args:
        context: Selected project and diagnostic sink.
        receipt: Exact local release commit and tag intended for publication.
        allow_non_atomic: Explicit approval to use two separate pushes.
    """
    plan = receipt.plan
    context.step = 'validate_release_push'
    release_clean(context)
    current, raw = read_release_version(context.project)
    if (context.project.resolve(), context.branch, context.head, current, release_destination(context)) != (
            plan.project, plan.branch, receipt.commit, plan.version, (plan.remote, plan.destination, plan.push_url)):
        raise PublishError('PLAN_CHANGED', 'Local release or push destination changed; review the release again.')
    verify_release_config(context, receipt.commit, raw)
    obj = local_tag_object(context, plan.tag)
    if (obj != receipt.tag_object or not obj or decode(git(context, 'cat-file', '-t', obj)).strip() != 'tag'
            or decode(git(context, 'rev-parse', f'{obj}^{{commit}}')).strip() != receipt.commit):
        raise PublishError('PLAN_CHANGED', f'Local annotated tag {plan.tag} no longer identifies the reviewed release.')
    check_release_remote(context, plan, commit_id=receipt.commit, tag_object=obj)
    branch_ref = f'{receipt.commit}:{plan.destination}'
    tag_ref = f'{obj}:refs/tags/{plan.tag}'
    options = ('--no-force', '--no-follow-tags', '--recurse-submodules=no')
    context.step = 'push_release'
    try:
        if allow_non_atomic:
            git(context, 'push', *options, plan.remote, branch_ref)
            context.log('INFO Release branch pushed; pushing release tag.')
            git(context, 'push', *options, plan.remote, tag_ref)
        else:
            git(context, 'push', '--atomic', *options, plan.remote, branch_ref, tag_ref)
        refs = release_remote_refs(context, plan)
        if refs.get(plan.destination) != receipt.commit or refs.get(f'refs/tags/{plan.tag}') != obj:
            raise PublishError('RELEASE_VERIFY_FAILED', 'Remote release refs do not match the approved commit and tag. '
                               'Inspect the remote before retrying.')
    except PublishError as exc:
        unsupported = 'atomic' in str(exc).lower() and ('not support' in str(exc).lower() or 'unsupported' in str(exc).lower())
        code = 'ATOMIC_PUSH_UNSUPPORTED' if unsupported and not allow_non_atomic else exc.code
        raise PublishError(code, f'{exc}\nLocal release commit {receipt.commit[:12]} and tag {plan.tag} are preserved. '
                           'Use Push Current Release to retry without incrementing the version. '
                           + ('Separate pushes require explicit approval.' if code == 'ATOMIC_PUSH_UNSUPPORTED' else
                              'Check the remote branch and tag state; a push may have partially completed.')) from exc
    context.log(f'INFO Verified published release {plan.tag} at {receipt.commit}')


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


def create_publish_panel(root: Path, history_dir: Path, *, on_busy=lambda busy: None, embedded=False):
    """Launch the PySide6 publishing interface."""
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtWidgets import (QApplication, QComboBox, QHBoxLayout, QLabel,
                                   QDialog, QMessageBox, QPlainTextEdit, QPushButton,
                                   QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

    from DevTools.stylesheet import JOB_STATUS_COLORS, set_job_status, set_primary_action

    class Window(QWidget):
        def __init__(self):
            super().__init__()
            self.setWindowTitle('Git Publish')
            self.resize(1100, 850)
            self.context = None
            self.thread = None
            self.operation = ''
            self.phase_states = {}
            self.committed_paths = set()
            self.reviewed_branch = ''
            self.diff_text = ''
            self.selection_notice = QLabel('')
            self.selection_notice.setWordWrap(True)
            self.events = queue.Queue()
            self.event_timer = QTimer(self)
            self.event_timer.setInterval(round(POLL_SECONDS * 1000))
            self.event_timer.timeout.connect(self.drain_events)
            self.projects = QComboBox()
            for project in discover_projects(root):
                self.projects.addItem(project.name, str(project))
            self.branch = QLabel('Not prepared')
            self.changes = QTreeWidget()
            self.changes.setHeaderLabels(['Path (whole file)', 'Change', 'Status'])
            self.changes.setColumnWidth(0, 490)
            self.message = QPlainTextEdit()
            self.console = QPlainTextEdit()
            self.console.setReadOnly(True)
            self.console.setMaximumBlockCount(10000)
            self.prepare_button = QPushButton('Prepare')
            self.commit_button = QPushButton('Commit')
            self.push_button = QPushButton('Push')
            self.both_button = QPushButton('Commit & Push')
            self.copy_button = QPushButton('Copy Diagnostics')
            self.regenerate_button = QPushButton('Regenerate Message')
            self.diff_button = QPushButton('View Changes')
            self.release_version_label = QLabel()
            self.release_version_label.setTextFormat(Qt.TextFormat.PlainText)
            self.release_version_label.setWordWrap(True)
            self.release_tag_label = QLabel()
            self.release_tag_label.setTextFormat(Qt.TextFormat.PlainText)
            self.release_buttons = {name: QPushButton(name) for name in RELEASE_INCREMENTS}
            self.release_retry_button = QPushButton('Push Current Release')
            self.release_retry_button.setToolTip('Push the existing version commit and tag without incrementing.')
            self.release_targets = {}
            self.release_retry_receipt = None
            self.release_non_atomic = False
            self.release_published = None
            self.release_target = ''
            for name, button in self.release_buttons.items():
                button.clicked.connect(lambda checked=False, increment=name: self.release_increment(increment))
            self.release_retry_button.clicked.connect(self.retry_release)
            layout = QVBoxLayout()
            if not embedded:
                top = QHBoxLayout()
                top.addWidget(QLabel('Project:'))
                top.addWidget(self.projects, 1)
                top.addWidget(self.branch)
                layout.addLayout(top)
            else:
                self.projects.setParent(self)
                self.branch.setParent(self)
                self.projects.hide()
                self.branch.hide()
            phases = QHBoxLayout()
            self.phase_labels = {}
            for name in ('Prepare', 'Commit', 'Push'):
                label = QLabel()
                label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                label.setStyleSheet('padding: 10px; border: 1px solid palette(mid); border-radius: 6px;')
                phases.addWidget(label, 1)
                self.phase_labels[name] = label
            layout.addLayout(phases)
            self.result_label = QLabel()
            self.result_label.setWordWrap(True)
            self.result_label.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(self.result_label)
            self.result_detail = QLabel()
            self.result_detail.setWordWrap(True)
            self.result_detail.setTextFormat(Qt.TextFormat.PlainText)
            self.result_detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(self.result_detail)
            release_heading = QHBoxLayout()
            release_heading.addWidget(QLabel('Release Version'))
            release_heading.addStretch()
            release_heading.addWidget(self.release_tag_label)
            layout.addLayout(release_heading)
            release_row = QHBoxLayout()
            release_row.addWidget(self.release_version_label, 1)
            for button in self.release_buttons.values():
                release_row.addWidget(button)
            release_row.addWidget(self.release_retry_button)
            layout.addLayout(release_row)
            split = QSplitter(Qt.Orientation.Vertical)
            self.changes_title = QLabel('Pending changes')
            for title, widget in [('Pending changes', self.changes),
                                  ('Commit message', self.message)]:
                group = QWidget()
                group_layout = QVBoxLayout(group)
                group_layout.setContentsMargins(0, 0, 0, 0)
                heading = QHBoxLayout()
                heading.addWidget(self.changes_title if widget is self.changes else QLabel(title))
                heading.addStretch()
                if widget is self.message:
                    heading.addWidget(self.regenerate_button)
                group_layout.addLayout(heading)
                group_layout.addWidget(widget)
                if widget is self.message:
                    group_layout.addWidget(self.selection_notice)
                split.addWidget(group)
            split.setSizes([460, 180])
            layout.addWidget(split, 1)
            self.diagnostics_button = QPushButton('Show Diagnostics')
            self.diagnostics_button.setCheckable(True)
            self.diagnostics_panel = QWidget()
            diagnostic_layout = QVBoxLayout(self.diagnostics_panel)
            diagnostic_layout.setContentsMargins(0, 0, 0, 0)
            diagnostic_layout.addWidget(self.console)
            diagnostic_layout.addWidget(self.copy_button, alignment=Qt.AlignmentFlag.AlignRight)
            self.diagnostics_panel.setVisible(False)
            layout.addWidget(self.diagnostics_panel)
            self.diagnostics_button.toggled.connect(self.toggle_diagnostics)
            buttons = QHBoxLayout()
            for button in (self.prepare_button, self.diff_button,
                           self.diagnostics_button):
                buttons.addWidget(button)
            buttons.addStretch()
            for button in (self.commit_button, self.push_button, self.both_button):
                buttons.addWidget(button)
            layout.addLayout(buttons)
            self.setLayout(layout)
            self.projects.currentIndexChanged.connect(self.reset_project)
            self.prepare_button.clicked.connect(self.prepare)
            self.commit_button.clicked.connect(lambda: self.publish(False))
            self.both_button.clicked.connect(lambda: self.publish(True))
            self.push_button.clicked.connect(self.push_only)
            self.copy_button.clicked.connect(self.copy_diagnostics)
            self.regenerate_button.clicked.connect(self.regenerate)
            self.diff_button.clicked.connect(self.view_changes)
            self.changes.itemChanged.connect(self.selection_changed)
            self.message.textChanged.connect(self.update_buttons)
            self.reset_project()

        def set_project(self, path):
            """Reset the review to the supplied application project."""
            if self.thread is not None:
                raise RuntimeError('Cannot change project during Git operation')
            self.projects.blockSignals(True)
            try:
                self.projects.clear()
                if path is not None:
                    self.projects.addItem(path.name, str(path))
            finally:
                self.projects.blockSignals(False)
            self.reset_project()

        def reset_project(self):
            path = self.projects.currentData()
            self.context = PublishContext(Path(path), history_dir) if path else None
            self.release_non_atomic = False
            self.release_published = None
            self.release_retry_receipt = None
            self.release_targets = {}
            self.changes.clear()
            self.message.clear()
            self.branch.setText('Not prepared')
            self.console.clear()
            self.diagnostics_button.setChecked(False)
            self.committed_paths.clear()
            self.reviewed_branch = ''
            self.selection_notice.clear()
            self.changes_title.setText('Pending changes')
            for phase in self.phase_labels:
                self.set_phase(phase, 'Pending')
            self.set_result('Not prepared')
            self.refresh_release()
            self.update_buttons()

        def refresh_release(self):
            self.release_targets = {}
            self.release_retry_receipt = None
            self.release_tag_label.setText('Latest release tag: —')
            self.release_tag_label.setToolTip('')
            self.release_version_label.setToolTip('')
            if self.context is None:
                self.release_version_label.setText('Current version: —')
            else:
                probe = PublishContext(self.context.project, history_dir, log=lambda _: None)
                try:
                    version, _ = read_release_version(probe.project)
                    self.release_targets = release_versions(version)
                    self.release_version_label.setText(f'Current version: {version}')
                except PublishError as exc:
                    self.release_version_label.setText('Version unavailable — check [project].version in pyproject.toml')
                    self.release_version_label.setToolTip(str(exc))
                else:
                    self.release_version_label.setToolTip('')
                    try:
                        validate_project(probe)
                        if not probe.head:
                            self.release_targets = {}
                            raise PublishError('NO_COMMITS', 'Create an initial commit before creating a release.')
                        tags = decode(git(probe, 'tag', '--list', '--merged', 'HEAD',
                                          '--sort=-version:refname', 'v*')).splitlines()
                        latest = next((tag for tag in tags if RELEASE_VERSION.fullmatch(tag[1:])), '—')
                        self.release_tag_label.setText(f'Latest release tag: {latest}')
                        receipt = current_release(probe)
                        if receipt is not None and (receipt.plan.version, receipt.commit) != self.release_published:
                            self.release_retry_receipt = receipt
                    except PublishError as exc:
                        self.release_tag_label.setToolTip(str(exc))
            for name, button in self.release_buttons.items():
                target = self.release_targets.get(name)
                button.setText(f'{name}: {target}' if target else name)

        def confirm_release(self, title, detail):
            return QMessageBox.question(
                self, title, detail, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

        def begin_release(self, version, *, retry=False):
            context = self.context
            context.prepared = False
            context.committed = ''
            context.diagnostics.clear()
            context.cancel.clear()
            self.committed_paths.clear()
            self.reviewed_branch = ''
            self.changes.clear()
            self.message.clear()
            self.selection_notice.clear()
            self.changes_title.setText('Pending changes')
            self.console.clear()
            self.release_target = version
            self.set_phase('Prepare', 'Complete')
            self.set_phase('Commit', 'Complete' if retry else 'Running')
            self.set_phase('Push', 'Running' if retry else 'Pending')
            self.set_result(f'{"Pushing" if retry else "Creating"} release {version}…', state='running')

        def release_increment(self, increment):
            if self.thread is not None or self.context is None:
                return
            probe = PublishContext(self.context.project, history_dir, log=lambda _: None)
            try:
                plan = prepare_release(probe, increment)
                if self.release_targets.get(increment) != plan.version:
                    self.refresh_release()
                    self.update_buttons()
                    raise PublishError('PLAN_CHANGED', 'The package version changed. Review the refreshed increment buttons.')
            except PublishError as exc:
                self.set_result('Release not started', str(exc), state='failed')
                return
            if not self.confirm_release('Authorize release',
                    f'Project: {plan.project.name}\nVersion: {plan.current_version} → {plan.version}\n'
                    f'Tag: {plan.tag}\nBranch: {plan.branch}\nRemote: {plan.remote}\n'
                    f'Destination: {plan.destination}\nPush URL: {redact(plan.push_url)}\n\n'
                    'Update pyproject.toml, commit, create the tag and push both?'):
                return
            self.release_non_atomic = False
            self.begin_release(plan.version)
            context = self.context

            def operation():
                receipt = create_release(context, plan)
                self.events.put(('phase', ('Commit', 'Complete')))
                self.events.put(('phase', ('Push', 'Running')))
                push_release(context, receipt)

            self.start('release', operation)

        def retry_release(self):
            if self.thread is not None or self.release_retry_receipt is None:
                return
            receipt = self.release_retry_receipt
            plan = receipt.plan
            separate = self.release_non_atomic
            detail = (f'Project: {plan.project.name}\nTag: {plan.tag}\nCommit: {receipt.commit[:12]}\n'
                      f'Branch: {plan.branch}\nRemote: {plan.remote}\nDestination: {plan.destination}\n'
                      f'Push URL: {redact(plan.push_url)}\n\n')
            detail += ('Atomic push is unsupported. Approve separate branch and tag pushes? '
                       'One push may succeed without the other.' if separate else
                       'Push this existing release commit and tag without changing the version?')
            if not self.confirm_release('Retry release publication', detail):
                return
            self.begin_release(plan.version, retry=True)
            context = self.context
            self.start('release_retry', lambda: push_release(context, receipt, allow_non_atomic=separate))

        def toggle_diagnostics(self, visible):
            self.diagnostics_panel.setVisible(visible)
            self.diagnostics_button.setText('Hide Diagnostics' if visible else 'Show Diagnostics')

        def set_phase(self, name, status):
            self.phase_states[name] = status
            symbol = {'Complete': '✓', 'Failed': '✕', 'Running': '…',
                      'Cancelled': '–'}.get(status, '○')
            self.phase_labels[name].setText(f'{symbol}  {name} — {status}')
            state = {'Complete': 'success', 'Failed': 'failed', 'Running': 'running',
                     'Cancelled': 'cancelled'}.get(status, 'ready')
            fg, bg, border = JOB_STATUS_COLORS[state]
            self.phase_labels[name].setStyleSheet(
                f'color: {fg}; background: {bg}; border: 1px solid {border}; '
                'padding: 10px; border-radius: 6px; font-weight: 600;')

        def set_result(self, title, detail='', *, state='ready'):
            set_job_status(self.result_label, state, title)
            self.result_detail.setText(detail)

        @staticmethod
        def describe_change(change):
            if change.status[0] == 'D' or change.working_sha256 is None:
                return 'Deleted'
            if change.head_sha256 is None:
                return 'Added'
            return 'Modified'

        def selected(self):
            return {self.changes.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)
                    for i in range(self.changes.topLevelItemCount())
                    if self.changes.topLevelItem(i).checkState(0) == Qt.CheckState.Checked}

        def update_buttons(self):
            busy = self.thread is not None
            ready = bool(not busy and self.context and self.context.prepared)
            valid = ready and bool(self.selected()) and bool(self.message.toPlainText().strip())
            self.projects.setEnabled(not busy)
            for name, button in self.release_buttons.items():
                button.setEnabled(not busy and name in self.release_targets)
            self.release_retry_button.setVisible(self.release_retry_receipt is not None)
            self.release_retry_button.setEnabled(not busy and self.release_retry_receipt is not None)
            self.prepare_button.setEnabled(bool(self.context) and not busy)
            self.commit_button.setEnabled(valid)
            self.both_button.setEnabled(valid)
            self.push_button.setEnabled(bool(self.context) and not busy)
            self.diff_button.setEnabled(ready)
            self.regenerate_button.setVisible(ready)
            self.commit_button.setVisible(not self.committed_paths)
            self.both_button.setVisible(not self.committed_paths)
            self.regenerate_button.setEnabled(ready)
            self.copy_button.setEnabled(not busy)
            self.changes.setEnabled(ready)
            self.message.setReadOnly(not ready)
            # Highlight the next meaningful action, not every available action.
            self.primary_action = (self.both_button if valid and not self.committed_paths
                                   else self.push_button if self.committed_paths or
                                   (ready and not self.context.changes) else self.prepare_button)
            for button in (self.prepare_button, self.commit_button, self.push_button, self.both_button):
                set_primary_action(button, button is self.primary_action)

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
            on_busy(True)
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
                elif kind == 'phase':
                    self.set_phase(*payload)
                    if payload == ('Push', 'Running'):
                        title = (f'Pushing release {self.release_target}…'
                                 if self.operation.startswith('release') else 'Pushing…')
                        self.set_result(title, state='running')
                elif kind == 'diff':
                    self.diff_text = payload
                elif kind == 'finished':
                    self.thread.join()
                    self.event_timer.stop()
                    try:
                        self.completed(payload)
                    finally:
                        self.thread = None
                        self.refresh_release()
                        self.update_buttons()
                        on_busy(False)
                    return

        def append_console(self, message: str) -> None:
            """Append worker output exclusively on the GUI thread."""
            self.console.appendPlainText(message)

        def prepare(self):
            self.console.clear()
            self.changes.clear()
            self.message.clear()
            self.context.cancel.clear()
            self.committed_paths.clear()
            self.reviewed_branch = ''
            self.selection_notice.clear()
            self.changes_title.setText('Pending changes')
            self.set_phase('Prepare', 'Running')
            self.set_phase('Commit', 'Pending')
            self.set_phase('Push', 'Pending')
            self.set_result('Preparing…', state='running')
            self.append_console(f'INFO Project: {self.context.project}')
            context = self.context
            self.start('prepare', lambda: prepare_publish(context))

        def completed(self, success):
            context = self.context
            errors = [d['message'] for d in context.diagnostics if d['severity'] == 'error']
            detail = errors[-1] if errors else 'Review diagnostics for details.'
            if context.branch:
                self.branch.setText(context.branch)
            if self.operation in ('release', 'release_retry'):
                context.prepared = False
                local_complete = self.phase_states.get('Commit') == 'Complete'
                self.release_non_atomic = any(d['code'] == 'ATOMIC_PUSH_UNSUPPORTED'
                                              for d in context.diagnostics)
                if success:
                    self.set_phase('Commit', 'Complete')
                    self.set_phase('Push', 'Complete')
                    self.release_published = (self.release_target, context.head)
                    self.set_result(f'Release {self.release_target} published',
                                    f'Commit and annotated tag v{self.release_target} verified on the remote.',
                                    state='success')
                else:
                    self.set_phase('Push' if local_complete else 'Commit', 'Failed')
                    self.set_result('Release push failed — local release preserved' if local_complete else
                                    'Release creation failed', detail, state='failed')
                context.committed = ''
                return
            if self.operation == 'diff':
                if success:
                    self.set_result('Change review generated', state='success')
                    dialog = QDialog(self)
                    dialog.setWindowTitle('Review changes')
                    dialog.resize(900, 650)
                    layout = QVBoxLayout(dialog)
                    text = QPlainTextEdit(self.diff_text)
                    text.setReadOnly(True)
                    layout.addWidget(text)
                    close = QPushButton('Close')
                    close.clicked.connect(dialog.accept)
                    layout.addWidget(close)
                    dialog.exec()
                else:
                    self.set_result('Could not view changes', detail, state='failed')
                    QMessageBox.warning(self, 'Could not view changes', detail)
                return
            if self.operation == 'prepare':
                if not success:
                    cancelled = any(d['code'] == 'CANCELLED' for d in context.diagnostics)
                    self.set_phase('Prepare', 'Cancelled' if cancelled else 'Failed')
                    self.set_result('Preparation cancelled' if cancelled else 'Preparation failed', detail,
                                    state='cancelled' if cancelled else 'failed')
                    return
                self.set_phase('Prepare', 'Complete')
                self.changes.blockSignals(True)
                for change in context.changes:
                    item = QTreeWidgetItem(self.changes, [change.path, self.describe_change(change), 'Pending'])
                    item.setData(0, Qt.ItemDataRole.UserRole, change.path)
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setCheckState(0, Qt.CheckState.Checked)
                self.changes.blockSignals(False)
                self.message.setPlainText(context.message)
                count = len(context.changes)
                self.changes_title.setText(f'Pending changes ({count})')
                title = 'Ready for initial commit' if not context.head else 'Ready to publish'
                empty_detail = ('No eligible files for the initial commit.' if not context.head
                                else 'You can still push existing local commits.')
                self.set_result(title if count else 'Nothing to commit',
                                f'{count} publishable files.' if count else empty_detail, state='success')
                return
            if self.operation in ('commit', 'commit_push'):
                context.prepared = False
                if not context.committed:
                    self.committed_paths.clear()
                    self.set_phase('Commit', 'Failed')
                    self.set_result('Commit failed', detail, state='failed')
                    return
                self.set_phase('Commit', 'Complete')
                self.changes.blockSignals(True)
                for index in range(self.changes.topLevelItemCount()):
                    item = self.changes.topLevelItem(index)
                    committed = item.data(0, Qt.ItemDataRole.UserRole) in self.committed_paths
                    item.setText(2, '✓ Committed' if committed else 'Not selected')
                self.changes.blockSignals(False)
                self.changes_title.setText(f'Commit result ({len(self.committed_paths)} files)')
                if self.operation == 'commit':
                    self.set_result('Committed locally', f'Commit {context.committed[:12]} — push pending.', state='success')
                    return
            if self.operation in ('push', 'commit_push'):
                self.set_phase('Push', 'Complete' if success else 'Failed')
                if success:
                    self.set_result('Published successfully' if self.committed_paths else 'Push succeeded',
                                    f'Branch {context.branch} pushed to its configured upstream.', state='success')
                else:
                    self.set_result('Push failed — local commit preserved' if self.committed_paths else 'Push failed', detail, state='failed')

        def selection_changed(self, *_):
            if self.thread is None and self.context and self.context.prepared:
                if self.message.toPlainText() == self.context.message:
                    self.regenerate()
                else:
                    self.selection_notice.setText('Selection changed; review the edited commit message.')
            self.update_buttons()

        def regenerate(self):
            self.message.setPlainText(generate_commit_message(self.context, self.selected()))
            self.selection_notice.clear()

        def view_changes(self):
            context = self.context
            paths = sorted(self.selected())
            self.diff_text = ''
            def view():
                if not context.head:
                    validate_commit_plan(context)
                text = review_diff(context, paths)
                note = '\nUntracked files are listed in the changes table.' if context.head else ''
                self.events.put(('diff', text + note))
            self.set_result('Reading changes…', state='running')
            self.start('diff', view)

        def authorize_push_target(self):
            """Resolve and display the exact branch destination before authorization."""
            probe = PublishContext(self.context.project, history_dir, log=lambda _: None)
            validate_project(probe)
            target = push_destination(probe)
            remote, destination, establish = target
            detail = f'{remote}/{destination.removeprefix("refs/heads/")}'
            if establish:
                detail += ' (establish upstream)'
            return probe, target, detail

        def publish(self, do_push):
            paths = self.selected()
            message = self.message.toPlainText()
            target = None
            suffix = '?'
            if do_push:
                try:
                    probe, target, detail = self.authorize_push_target()
                    if (probe.branch, probe.head) != (self.context.branch, self.context.head):
                        raise PublishError('PLAN_CHANGED', 'Branch or HEAD changed; prepare again.')
                except PublishError as exc:
                    self.set_result('Push unavailable — use Commit to save locally', str(exc), state='failed')
                    return
                suffix = f' and push to {detail}?'
            if QMessageBox.question(self, 'Authorize publication',
                                    f'Commit {len(paths)} whole files in {self.context.project.name}' +
                                    suffix) != QMessageBox.StandardButton.Yes:
                return
            context = self.context
            context.committed = ''
            context.diagnostics.clear()
            self.committed_paths = set(paths)
            self.reviewed_branch = context.branch
            self.set_phase('Commit', 'Running')
            self.set_phase('Push', 'Pending')
            self.set_result('Committing…', state='running')
            def operation():
                commit(context, paths, message)
                if do_push:
                    self.events.put(('phase', ('Commit', 'Complete')))
                    self.events.put(('phase', ('Push', 'Running')))
                    push(context, expected_commit=context.committed, expected_branch=context.branch,
                         expected_destination=target)
            self.start('commit_push' if do_push else 'commit', operation)

        def push_only(self):
            try:
                probe, target, detail = self.authorize_push_target()
                if not probe.head:
                    raise PublishError('NO_COMMITS', 'Create an initial commit before pushing.')
                if self.reviewed_branch and probe.branch != self.reviewed_branch:
                    raise PublishError('PLAN_CHANGED', 'Branch changed after commit; review before pushing.')
                if self.context.committed and probe.head != self.context.committed:
                    raise PublishError('PLAN_CHANGED', 'HEAD changed after commit; review before pushing.')
            except PublishError as exc:
                self.set_result('Push unavailable', str(exc), state='failed')
                return
            if QMessageBox.question(self, 'Authorize push', f'Push {self.context.project.name} current branch to {detail}?') == QMessageBox.StandardButton.Yes:
                context = self.context
                context.diagnostics.clear()
                self.set_phase('Push', 'Running')
                self.set_result('Pushing…', state='running')
                self.start('push', lambda: push(context, expected_commit=probe.head,
                                                expected_branch=probe.branch,
                                                expected_destination=target))

        def copy_diagnostics(self):
            records = self.context.diagnostics if self.context else []
            QApplication.clipboard().setText(self.console.toPlainText() + '\n\n' + json.dumps(records, indent=2, ensure_ascii=True))

        def closeEvent(self, event):
            if self.thread is not None:
                event.ignore()
                self.console.appendPlainText('Finish the running operation before closing.')
            else:
                event.accept()

    return Window()


def run_gui(root: Path, history_dir: Path) -> int:
    """Launch the independent Git interface."""
    from PySide6.QtWidgets import QApplication
    app = QApplication([])
    window = create_publish_panel(root, history_dir)
    window.show()
    return app.exec()


def main() -> int:
    """Run the publishing utility from the projects root."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--zipdir', type=Path, default=Path('deploy'),
                        help='Deployment archive directory, relative to projects root')
    args = parser.parse_args()
    root = Path.cwd().resolve()
    try:
        return run_gui(root, (root / args.zipdir / HISTORY).resolve())
    except ImportError as exc:
        parser.exit(1, f'PySide6 is required: {exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
