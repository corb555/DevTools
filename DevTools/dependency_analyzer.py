"""Shared static dependency analysis and canonical catalog schema."""
from __future__ import annotations

import argparse
import ast
import json
from dataclasses import dataclass
from pathlib import Path
import re
import stat
import sys
import tomllib

DEPENDENCY_NAME = re.compile(r'^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?(?=\s|\[|[<>=!~;@]|$)')
SCAN_EXCLUDED = {'.git', '__pycache__', '.venv', 'venv', '.tox', '.mypy_cache', '.pytest_cache'}


def normalize_distribution(name: str) -> str:
    """Return the canonical distribution name for dependency comparisons."""
    return re.sub(r'[-_.]+', '-', name).lower()


@dataclass(frozen=True)
class DependencyContract:
    """Local package declarations used for static import validation."""

    distributions: frozenset[str]
    aliases: dict[str, str]
    local_modules: frozenset[str]

    @classmethod
    def load(cls, path: Path, incoming: list[str]) -> DependencyContract:
        """Read the existing contract without importing any project modules.

        Args:
            path: Existing repository pyproject.toml.
            incoming: Repository-relative paths in the validated archive.

        Returns:
            Dependency declarations and local import roots.

        Raises:
            ValueError: Invalid or unsupported dependency declarations.
            OSError: The local configuration cannot be read.
        """
        with path.open('rb') as stream:
            config = tomllib.load(stream)
        project = config['project']
        groups = project.get('optional-dependencies', {})
        if not isinstance(groups, dict):
            raise ValueError('project.optional-dependencies must be a table')
        if set(project.get('dynamic', [])) & {'dependencies', 'optional-dependencies'}:
            raise ValueError('Dynamic dependencies cannot be audited from pyproject.toml')
        distributions = set()
        for requirements in [project.get('dependencies', []), *groups.values()]:
            if not isinstance(requirements, list):
                raise ValueError('Dependency declarations must be arrays')
            for requirement in requirements:
                match = DEPENDENCY_NAME.match(requirement.strip()) if isinstance(requirement, str) else None
                if match is None:
                    raise ValueError(f'Invalid dependency declaration: {requirement!r}')
                distributions.add(normalize_distribution(match.group()))
        aliases = config.get('tool', {}).get('chatgpt_update', {}).get('import_names', {})
        if not isinstance(aliases, dict):
            raise ValueError('tool.chatgpt_update.import_names must be a table')
        for module, distribution in aliases.items():
            if (not module.isidentifier() or not isinstance(distribution, str)
                    or normalize_distribution(distribution) not in distributions):
                raise ValueError(f'Invalid import mapping {module!r}: {distribution!r}; '
                                 'target must be a declared distribution')
        local = cls._local_modules(path.parent, config, incoming)
        return cls(frozenset(distributions), aliases, frozenset(local))

    @staticmethod
    def _local_modules(repository: Path, config: dict, incoming: list[str]) -> set[str]:
        """Recognize modules in this repository, never neighboring projects."""
        setuptools = config.get('tool', {}).get('setuptools', {})
        package_dirs = setuptools.get('package-dir', {})
        find = setuptools.get('packages', {})
        roots = {package_dirs.get('', '.')}
        if isinstance(find, dict):
            roots.update(find.get('find', {}).get('where', []))
        local = set()
        for name, location in package_dirs.items():
            if name:
                relative = Path(location)
                if relative.is_absolute() or '..' in relative.parts:
                    raise ValueError(f'Package directory outside repository: {location}')
                local.add(name.split('.')[0])
        for root in sorted(roots):
            relative = Path(root)
            if relative.is_absolute() or '..' in relative.parts:
                raise ValueError(f'Package directory outside repository: {root}')
            directory = repository / relative
            if any((repository / Path(*relative.parts[:i])).is_symlink()
                   for i in range(1, len(relative.parts) + 1)):
                raise ValueError(f'Symbolic link in package directory: {root}')
            if directory.is_dir():
                for child in directory.iterdir():
                    if child.is_symlink():
                        continue
                    if child.is_file() and child.suffix == '.py':
                        local.add(child.stem)
                    elif child.is_dir() and (child / '__init__.py').is_file() and not (child / '__init__.py').is_symlink():
                        local.add(child.name)
            for name in incoming:
                try:
                    parts = Path(name).relative_to(relative).parts
                except ValueError:
                    continue
                if len(parts) == 1 and parts[0].endswith('.py'):
                    local.add(Path(parts[0]).stem)
                elif (len(parts) >= 2 and parts[-1].endswith('.py')
                      and all(part.isidentifier() for part in parts[:-1])
                      and parts[0] not in SCAN_EXCLUDED):
                    # Validated incoming Python paths also establish local
                    # namespace packages, which need not have __init__.py.
                    local.add(parts[0])
        return local

    def distribution_for(self, module: str) -> str:
        """Resolve an import name using the explicit mapping, if present."""
        return self.aliases.get(module, module)

    def permits(self, module: str) -> bool:
        """Check the import against the local dependency contract."""
        return (module in sys.stdlib_module_names or module in self.local_modules
                or normalize_distribution(self.distribution_for(module)) in self.distributions)


def discover_imports(data: bytes, path: str) -> list[tuple[int, str]]:
    """Discover qualified absolute imports without executing source.

    Args:
        data: Python source bytes.
        path: Source filename for parse diagnostics.

    Returns:
        Sorted unique pairs of line number and qualified module name.

    Raises:
        SyntaxError: Source is invalid Python.
        ValueError: Source cannot be parsed.
    """
    return sorted({(line, module) for line, module, _ in _import_details(data, path)})


def _import_details(data: bytes, path: str) -> list[tuple[int, str, tuple[str, ...]]]:
    """Retain from-import members for explicit namespace resolution."""
    imports = set()
    for node in ast.walk(ast.parse(data, filename=path)):
        if isinstance(node, ast.Import):
            imports.update((node.lineno, item.name, ()) for item in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            imports.add((node.lineno, node.module, tuple(sorted(item.name for item in node.names))))
    return sorted(imports)


CATALOG_FIELDS = frozenset({'version', 'group', 'imports'})
REQUIRED_FIELDS = frozenset({'version', 'group'})
NAME_PATTERN = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?')
# Structural validation only; this does not evaluate PEP 440 compatibility.
VERSION_PATTERN = re.compile(r'(?:~=|==|!=|<=|>=|<|>|===)\s*[A-Za-z0-9.*!+_-]+(?:\.[A-Za-z0-9.*!+_-]+)*')
CORE_GROUP = 'core'


@dataclass(frozen=True)
class CatalogEntry:
    """One explicitly approved distribution and its installation policy."""

    distribution: str
    version: str
    group: str
    imports: tuple[str, ...]

    @property
    def requirement(self) -> str:
        """Return the canonical distribution and exact version constraint."""
        return self.distribution + self.version


@dataclass(frozen=True)
class DependencyCatalog:
    """Validated catalog with deterministic qualified import resolution."""

    entries: tuple[CatalogEntry, ...]

    @classmethod
    def load(cls, path: Path) -> DependencyCatalog:
        """Load the canonical catalog from a project's TOML file.

        Args:
            path: Path to pyproject.toml.

        Returns:
            Validated dependency catalog.

        Raises:
            OSError: Configuration cannot be read.
            ValueError: Configuration or catalog is invalid.
        """
        with path.open('rb') as stream:
            return cls.from_config(tomllib.load(stream))

    @classmethod
    def from_config(cls, config: dict) -> DependencyCatalog:
        """Validate explicit catalog definitions without environment discovery."""
        try:
            raw = config['tool']['dependencies']['catalog']
        except (KeyError, TypeError) as exc:
            raise ValueError('Required table [tool.dependencies.catalog] is missing') from exc
        if not isinstance(raw, dict):
            raise ValueError('tool.dependencies.catalog must be a table')
        entries = []
        names = set()
        owners = {}
        for name, definition in sorted(raw.items()):
            if not NAME_PATTERN.fullmatch(name):
                raise ValueError(f'Invalid distribution name: {name!r}')
            normalized = normalize_distribution(name)
            if normalized in names:
                raise ValueError(f'Duplicate normalized distribution: {name}')
            names.add(normalized)
            if (not isinstance(definition, dict) or not REQUIRED_FIELDS <= definition.keys()
                    or definition.keys() - CATALOG_FIELDS):
                raise ValueError(f'{name}: expected version, group and optional imports')
            version, group = definition['version'], definition['group']
            if not isinstance(version, str) or (version and not all(
                    VERSION_PATTERN.fullmatch(part.strip()) for part in version.split(','))):
                raise ValueError(f'{name}: invalid version constraint {version!r}')
            if not isinstance(group, str) or not NAME_PATTERN.fullmatch(group):
                raise ValueError(f'{name}: invalid group {group!r}')
            if normalize_distribution(group) == CORE_GROUP and group != CORE_GROUP:
                raise ValueError(f'{name}: reserved group must be spelled core')
            imports = definition.get('imports', [name])
            if (not isinstance(imports, list) or not imports or any(
                    not isinstance(module, str) or not all(part.isidentifier() for part in module.split('.'))
                    for module in imports)):
                raise ValueError(f'{name}: imports must contain valid qualified module names')
            if len(set(imports)) != len(imports):
                raise ValueError(f'{name}: duplicate import mapping')
            for module in imports:
                if module in owners:
                    raise ValueError(f'Ambiguous import {module!r}: {owners[module]} and {name}')
                owners[module] = name
            entries.append(CatalogEntry(name, version, group, tuple(imports)))
        groups = {}
        for entry in entries:
            key = normalize_distribution(entry.group)
            if key in groups and groups[key] != entry.group:
                raise ValueError(f'Ambiguous group spelling: {groups[key]} and {entry.group}')
            groups[key] = entry.group
        return cls(tuple(entries))

    def resolve(self, module: str) -> CatalogEntry | None:
        """Resolve the longest explicit module prefix, or return None.

        Import identifiers are case-sensitive. An explicit imports array replaces
        the implicit same-name mapping. Shared namespace prefixes are supported.
        """
        matches = [(len(prefix), entry) for entry in self.entries for prefix in entry.imports
                   if module == prefix or module.startswith(prefix + '.')]
        return max(matches, key=lambda match: match[0])[1] if matches else None


@dataclass(frozen=True, order=True)
class ImportReference:
    """One absolute static import in a repository-relative source file."""

    path: str
    line: int
    module: str
    members: tuple[str, ...] = ()


@dataclass(frozen=True, order=True)
class SourceScanError:
    """A discovery or parsing failure that makes the scan incomplete."""

    path: str
    message: str


@dataclass(frozen=True)
class SourceScan:
    """Repository source inventory, raw import references and scan failures."""

    files: tuple[str, ...]
    references: tuple[ImportReference, ...]
    errors: tuple[SourceScanError, ...]

    @property
    def complete(self) -> bool:
        """Whether all eligible sources were successfully analyzed."""
        return not self.errors


SOURCE_EXCLUDED = frozenset(SCAN_EXCLUDED) | {'.history', '.ruff_cache', '.nox'}


def _eligible_source(repository: Path, name: str) -> bool:
    """Check a Git-listed path without following symbolic links.

    Missing working-tree paths (including deleted tracked files) are excluded.
    Other filesystem errors are propagated to the scan report.
    """
    relative = Path(name)
    if relative.is_absolute() or '..' in relative.parts:
        raise ValueError(f'Path outside repository: {name!r}')
    if relative.suffix != '.py' or SOURCE_EXCLUDED.intersection(relative.parts):
        return False
    current = repository
    try:
        for index, part in enumerate(relative.parts):
            current = current / part
            mode = current.lstat().st_mode
            if stat.S_ISLNK(mode):
                return False
            if index < len(relative.parts) - 1:
                if not stat.S_ISDIR(mode):
                    return False
                # Also exclude virtual environments with nonstandard names.
                try:
                    marker = (current / 'pyvenv.cfg').lstat()
                except FileNotFoundError:
                    pass
                else:
                    if stat.S_ISREG(marker.st_mode) or stat.S_ISLNK(marker.st_mode):
                        return False
            else:
                return stat.S_ISREG(mode)
    except FileNotFoundError:
        return False
    return False


def scan_repository(repository: Path) -> SourceScan:
    """Discover Python sources and absolute imports in a Git working tree.

    Uses the existing Git helpers and exclusion policy, including ignore rules
    for tracked files. Reads working-tree bytes, not staged or committed bytes.
    This phase collects raw imports; distribution resolution, local-module
    classification and dependency auditing are separate operations.

    Args:
        repository: Explicit Git repository root.

    Returns:
        Deterministically ordered successful source paths, import references,
        and errors. An incomplete scan must not be used to generate authoritative
        dependency declarations.
    """
    # Keep Git discovery out of the deployment-only import path.
    from DevTools.git_publish import PublishContext, PublishError, decode, git, git_paths, ignored_paths

    files = []
    references = []
    errors = []
    messages = []
    context = PublishContext(repository, repository / '.history', log=messages.append)
    try:
        if repository.is_symlink() or not repository.is_dir():
            raise ValueError('Select a regular Git repository directory')
        root = Path(decode(git(context, 'rev-parse', '--show-toplevel')).rstrip('\n')).resolve()
        if root != repository.resolve():
            raise ValueError('Select the Git repository root, not a subdirectory')
        names = git_paths(context, 'ls-files', '-z', '--cached', '--others', '--exclude-standard')
        eligible = set()
        for name in sorted(names):
            try:
                if _eligible_source(repository, name):
                    eligible.add(name)
            except (OSError, ValueError) as exc:
                errors.append(SourceScanError(name, str(exc)))
        eligible -= ignored_paths(context, eligible)
        for name in sorted(eligible):
            try:
                # Recheck before reading to avoid following changed paths.
                if not _eligible_source(repository, name):
                    raise ValueError('Source disappeared or became ineligible during scan')
                imports = _import_details((repository / name).read_bytes(), name)
            except (OSError, SyntaxError, ValueError, RecursionError) as exc:
                errors.append(SourceScanError(name, str(exc)))
                continue
            files.append(name)
            references.extend(ImportReference(name, line, module, members) for line, module, members in imports)
    except (OSError, ValueError, PublishError) as exc:
        errors.append(SourceScanError('.', str(exc)))
    # Git can report discovery failures on stderr even with a successful exit.
    errors.extend(SourceScanError('.', message) for message in messages if message.strip())
    return SourceScan(tuple(files), tuple(sorted(references)), tuple(sorted(set(errors))))


@dataclass(frozen=True, order=True)
class Declaration:
    """One existing requirement, retaining its exact text and group."""

    group: str
    requirement: str
    distribution: str
    suffix: str


def read_declarations(config: dict) -> tuple[Declaration, ...]:
    """Read existing static dependency arrays without interpreting markers."""
    project = config.get('project')
    if not isinstance(project, dict):
        raise ValueError('Required [project] table is missing')
    dynamic = project.get('dynamic', [])
    if not isinstance(dynamic, list) or any(not isinstance(x, str) for x in dynamic):
        raise ValueError('project.dynamic must be an array of strings')
    if set(dynamic) & {'dependencies', 'optional-dependencies'}:
        raise ValueError('Dynamic dependency declarations cannot be audited')
    groups = project.get('optional-dependencies', {})
    if not isinstance(groups, dict):
        raise ValueError('project.optional-dependencies must be a table')
    seen_groups = {CORE_GROUP}
    for group in groups:
        normalized = normalize_distribution(group)
        if not NAME_PATTERN.fullmatch(group) or normalized in seen_groups:
            raise ValueError(f'Invalid or ambiguous optional group: {group!r}')
        seen_groups.add(normalized)
    result = []
    for group, requirements in [(CORE_GROUP, project.get('dependencies', [])), *groups.items()]:
        if not isinstance(requirements, list):
            raise ValueError(f'{group}: expected an array of requirements')
        for requirement in requirements:
            match = DEPENDENCY_NAME.match(requirement.strip()) if isinstance(requirement, str) else None
            if match is None:
                raise ValueError(f'Invalid dependency declaration: {requirement!r}')
            result.append(Declaration(group, requirement, match.group(), requirement.strip()[match.end():]))
    return tuple(sorted(result))


def _local_source_modules(config: dict, files: tuple[str, ...]) -> frozenset[str]:
    """Identify local import roots from eligible source paths and package layout."""
    setuptools = config.get('tool', {}).get('setuptools', {})
    package_dirs = setuptools.get('package-dir', {})
    packages = setuptools.get('packages', {})
    roots = {package_dirs.get('', '.')}
    if isinstance(packages, dict):
        roots.update(packages.get('find', {}).get('where', []))
    local = set()
    for name, location in package_dirs.items():
        relative = Path(location)
        if relative.is_absolute() or '..' in relative.parts:
            raise ValueError(f'Package directory outside repository: {location}')
        if name and any(Path(f).is_relative_to(relative) for f in files):
            local.add(name.split('.')[0])
    for root in roots:
        relative = Path(root)
        if relative.is_absolute() or '..' in relative.parts:
            raise ValueError(f'Package directory outside repository: {root}')
        for name in files:
            path = Path(name)
            if not path.is_relative_to(relative):
                continue
            parts = path.relative_to(relative).parts
            if not parts:
                continue
            if len(parts) == 1:
                if path.stem.isidentifier():
                    local.add(path.stem)
            elif all(part.isidentifier() for part in parts[:-1]):
                local.add(parts[0])
    return frozenset(local)


@dataclass(frozen=True)
class DependencyFinding:
    """One resolved distribution, unresolved import or unused declaration."""

    name: str
    entry: CatalogEntry | None
    references: tuple[ImportReference, ...]
    declarations: tuple[Declaration, ...]
    statuses: tuple[str, ...]


@dataclass(frozen=True)
class DependencyAudit:
    """Complete audit inputs and findings; no project files are modified."""

    scan: SourceScan
    findings: tuple[DependencyFinding, ...]

    @property
    def complete(self) -> bool:
        """Whether the source inventory and import resolution are complete."""
        return self.scan.complete and not any('Not in catalog' in f.statuses for f in self.findings)


def _resolve_reference(catalog: DependencyCatalog, ref: ImportReference) -> tuple[CatalogEntry | None, ...]:
    """Resolve members only against explicit catalog prefixes, never imports at runtime.

    A from-import member may be an attribute. A known base distribution covers
    such members unless a more specific catalog mapping exists. An unresolved
    namespace member remains unknown, even when another member resolves.
    """
    if not ref.members:
        return (catalog.resolve(ref.module),)
    base = catalog.resolve(ref.module)
    return tuple(catalog.resolve(f'{ref.module}.{member}') or base
                 if member != '*' else base for member in ref.members)


def audit_repository(repository: Path) -> DependencyAudit:
    """Audit a Git working tree against its canonical project-local catalog.

    Args:
        repository: Git repository root containing pyproject.toml.

    Returns:
        Structured audit with source evidence and existing declarations.

    Raises:
        OSError: Configuration cannot be read.
        ValueError: Configuration is invalid or unsupported.
    """
    with (repository / 'pyproject.toml').open('rb') as stream:
        config = tomllib.load(stream)
    catalog = DependencyCatalog.from_config(config)
    declarations = read_declarations(config)
    scan = scan_repository(repository)
    local = _local_source_modules(config, scan.files)
    by_name = {normalize_distribution(e.distribution): e for e in catalog.entries}
    existing: dict[str, list[Declaration]] = {}
    for declaration in declarations:
        existing.setdefault(normalize_distribution(declaration.distribution), []).append(declaration)
    resolved: dict[str, set[ImportReference]] = {}
    unknown: dict[str, set[ImportReference]] = {}
    for ref in scan.references:
        root = ref.module.split('.')[0]
        if root in sys.stdlib_module_names or root in local:
            continue
        for entry in _resolve_reference(catalog, ref):
            if entry is None:
                unknown.setdefault(root, set()).add(ref)
            else:
                resolved.setdefault(normalize_distribution(entry.distribution), set()).add(ref)
    findings = []
    for key in sorted(resolved.keys() | existing.keys()):
        entry = by_name.get(key)
        refs = tuple(sorted(resolved.get(key, ())))
        declared = tuple(existing.get(key, ()))
        statuses = []
        if not refs:
            statuses.append('Possibly unused')
        elif not declared:
            statuses.append('Missing')
        else:
            if any(d.group != entry.group for d in declared):
                statuses.append('Group mismatch')
            if any(d.suffix != entry.version for d in declared):
                statuses.append('Requirement mismatch' if any(
                    any(mark in d.suffix for mark in ('[', ';', '@')) for d in declared)
                    else 'Version mismatch')
            if len(declared) > 1:
                statuses.append('Multiple declarations')
            if not statuses:
                statuses.append('Match')
        if entry is None:
            statuses.append('Declared outside catalog')
        findings.append(DependencyFinding(entry.distribution if entry else declared[0].distribution,
                                          entry, refs, declared, tuple(statuses)))
    findings.extend(DependencyFinding(name, None, tuple(sorted(refs)), (), ('Not in catalog',))
                    for name, refs in sorted(unknown.items()))
    return DependencyAudit(scan, tuple(findings))


def generate_toml(audit: DependencyAudit) -> str:
    """Generate a deterministic catalog-only proposal, possibly incomplete.

    Existing requirements without static references are omitted from the proposal
    and remain visible in the audit for explicit human review. Incomplete
    proposals contain a TOML comment warning; callers should also inspect
    audit.complete.
    """
    groups: dict[str, list[str]] = {CORE_GROUP: []}
    for finding in audit.findings:
        if finding.entry is not None and finding.references:
            entry = finding.entry
            groups.setdefault(entry.group, []).append(entry.requirement)

    def array(key: str, requirements: list[str]) -> str:
        if not requirements:
            return f'{key} = []'
        lines = [f'{key} = [', *(f'    {json.dumps(r, ensure_ascii=False)},' for r in sorted(requirements, key=str.casefold)), ']']
        return '\n'.join(lines)

    sections = [] if audit.complete else [
        '# WARNING: Incomplete dependency proposal. Review unresolved imports and scan errors.',
        '# Do not treat omitted dependencies as safe to remove.',
    ]
    sections.extend(['[project]', array('dependencies', groups.pop(CORE_GROUP))])
    if groups:
        sections.extend(['', '[project.optional-dependencies]'])
        sections.extend(array(json.dumps(group) if not re.fullmatch(r'[A-Za-z0-9_-]+', group) else group, groups[group])
                        for group in sorted(groups, key=str.casefold))
    return '\n'.join(sections) + '\n'


def format_audit(audit: DependencyAudit, *, verbose: bool = False) -> str:
    """Render dependency findings, optionally including every source reference."""
    lines = [f'Python files scanned: {len(audit.scan.files)}',
             f'External distributions: {sum(bool(f.entry and f.references) for f in audit.findings)}',
             f'Unknown import roots: {sum("Not in catalog" in f.statuses for f in audit.findings)}',
             f'Scan errors: {len(audit.scan.errors)}', '', 'Dependency audit:']
    for finding in audit.findings:
        lines.append(f'{finding.name}: {", ".join(finding.statuses)}')
        if finding.entry and finding.references:
            lines.append(f'  Proposed [{finding.entry.group}]: {finding.entry.requirement}')
        for declaration in finding.declarations:
            lines.append(f'  Existing [{declaration.group}]: {declaration.requirement}')
        if finding.references:
            lines.append(f'  References: {len(finding.references)}')
        for ref in finding.references if verbose else ():
            members = f' (from-import members: {", ".join(ref.members)})' if ref.members else ''
            lines.append(f'  {ref.path!r}:{ref.line}: {ref.module}{members}')
    for error in audit.scan.errors:
        lines.append(f'SCAN ERROR {error.path!r}: {error.message}')
    return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
    """Run read-only dependency auditing and proposal generation from the CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repository', type=Path, help='Git repository root containing pyproject.toml')
    parser.add_argument('--verbose', action='store_true', help='Show all source references and imported members')
    args = parser.parse_args(argv)
    try:
        audit = audit_repository(args.repository)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        print(f'CONFIGURATION ERROR: {exc}', file=sys.stderr)
        return 2
    print(f'Project: {args.repository}')
    print(format_audit(audit, verbose=args.verbose))
    if not audit.complete:
        print('\nWARNING: Generated dependency declarations are incomplete.', file=sys.stderr)
    print('\nProposed TOML (review omissions and changes before copying; replace only dependency sections):')
    print(generate_toml(audit), end='')
    return 0 if audit.complete else 2


if __name__ == '__main__':
    sys.exit(main())
