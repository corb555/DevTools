# Canonical dependency catalog

The catalog is project-local TOML boilerplate shared across GeoSuite. It defines approved distributions, not installed packages or project usage. Phase 1 establishes this schema and a reader; phase 2 extracts existing deployment analysis without changing its behavior.

```toml
[tool.dependencies.catalog]
numpy = { version = "~=2.2.6", group = "core" }
PyYAML = { version = "~=6.0.2", group = "core", imports = ["yaml"] }
"ruamel.yaml" = { version = "", group = "core" }
PySide6 = { version = ">=6.8.0", group = "core" }
```

Examples illustrate the format; they are not a complete approved catalog.

- Distribution keys are canonical names; normalized duplicates are rejected.
- `version` is required; empty string explicitly means unconstrained. Comma-separated version specifiers are preserved verbatim. Validation is structural, not full PEP 440 validation or compatibility evaluation.
- `group` is required. `core` maps to project.dependencies; other valid group names map to project.optional-dependencies. Conflicting normalized group spellings are rejected.
- `imports` is optional. When omitted, the exact distribution name must be a valid qualified Python module name. When supplied, the array defines the complete mapping, replacing the implicit name. Import identifiers are case-sensitive. Duplicate mappings are rejected. Longest qualified prefix wins, permitting shared namespaces. Unknown modules resolve to None; no installed package inspection or name guessing occurs.
- Unknown fields and missing required fields are errors.
- The catalog loader requires the canonical table; it has no fallback or legacy conversion.

## Phase boundary

The existing deployment contract remains unchanged in this refactoring step. Its current declaration and import_names checks are moved into the shared module, and the deployment adapter uses shared AST discovery while retaining its previous top-level import diagnostics. The new catalog model is not yet connected to deployment validation. Switching the deployment contract to the catalog requires an explicit subsequent change and separate migration of project TOML files. No dual-mode catalog reader is introduced.

Step 4 adds namespace member resolution, catalog auditing and proposal generation. Dynamic dependency policy and the UI remain subsequent work.

## Step 3: repository source discovery

`scan_repository(repository: Path) -> SourceScan` inventories the selected Git working tree. It uses existing Git helpers, not a separate ignore-pattern implementation. The repository argument must identify the Git root; a non-Git directory or a subdirectory produces a scan error, with no fallback to a recursive filesystem scan.

- Includes tracked and non-ignored untracked `.py` files, reading their current working-tree contents.
- Excludes ignored paths even when tracked, consistent with the existing publish policy. Git's standard ignore sources apply, including nested `.gitignore`, repository excludes and configured global excludes.
- Excludes cache and environment directories, `.history`, directories marked with `pyvenv.cfg`, symbolic links, missing/deleted paths and non-regular files. Does not descend into separate Git submodule repositories.
- Parses source bytes using shared AST discovery, retaining qualified absolute import names, source paths and line numbers. Relative imports are excluded. No project modules are executed.
- Reports successful file paths (including files with no imports), sorted unique per-line import references, and read, parse or discovery errors. `complete` is false if any error was encountered. Successful partial results are retained for diagnostics.
- Performs no writes, dependency resolution or catalog comparison. Standard-library and local-project classification belongs to step 4; raw references deliberately include those imports.

The scan operates on the live working tree, not an atomic filesystem snapshot. Rerun after source changes. The deployment audit and UI are unchanged in this step.

## Revised step 4: audit, generation and command-line validation

From the DevTools repository root:

```sh
python -m DevTools.dependency_analyzer /path/to/GeoRasterTools
# Installed CLI:
dependencies /path/to/GeoRasterTools
dependencies /path/to/GeoRasterTools --verbose
```

The selected repository must have a valid `pyproject.toml` with the canonical
catalog. The command scans, reports existing and proposed requirements and
reference counts, and prints the proposed TOML. Pass `--verbose` to display
all source paths, line numbers, qualified modules and from-import members. Exit status 0 means the audit is complete (not necessarily that existing declarations match);
status 2 means configuration, scan or unresolved-import problems. Incomplete
audits still print a partial proposal with a warning; invalid configuration
prevents generation.
Nothing is written to the selected repository. There is no package discovery,
installation, catalog editing or automatic migration.

`audit_repository()` returns a structured `DependencyAudit`; `generate_toml()`
returns a TOML string containing successfully resolved dependencies, even when
the audit is incomplete. Partial proposals carry a TOML comment warning so the
warning survives copying; `audit.complete` remains false. Imports are resolved against
the catalog, with standard-library roots from the running Python interpreter
and local roots from eligible files and setuptools package layout excluded.
For `from ruamel import yaml`, the explicit `ruamel.yaml` mapping is recognized.
A from-import member may be an attribute: a known base mapping covers it unless
a more specific explicit catalog prefix exists. Unresolved imports are consolidated by top-level import name, with the full
source reference and imported members preserved. A partially resolved namespace
import still produces an unresolved finding and marks the proposal incomplete. Static analysis does not discover dynamic imports,
external executables or dependencies required only by entry-point metadata.

The audit reports matches, missing declarations, version or group mismatches,
requirement mismatches (including markers, extras and URLs), multiple
existing declarations, possibly unused declarations and declarations outside the
catalog. Exact version text is compared, not semantic equivalence. Review
existing declarations without static references and any markers/extras/URLs
before copying: the proposal contains only catalog requirements identified by
static imports. Omitted or changed declarations are visible in the audit.
The generated TOML contains `[project]` and, when needed,
`[project.optional-dependencies]` headers for context. Replace only the
corresponding dependency arrays and groups in the original file, not the entire
project table. Remove old optional groups only after reviewing their omissions.
Version validation remains structural; the tool is not a PEP 440/508 solver.

### Candidate catalog for initial dogfooding

Review this example before copying it into the projects under test. Versions
are taken from the previously discussed examples; empty versions are proposed
unconstrained entries, not approved requirements. Import mappings are explicit.
Required runtime binary packages belong in `core` under the agreed pip-first
policy. Extend the catalog deliberately when the CLI reports unknown imports.

```toml
[tool.dependencies.catalog]
numpy = { version = "~=2.2.6", group = "core" }
YMLEditor = { version = "~=1.7.1", group = "core" }
rasterio = { version = "~=1.4.3", group = "core" }
scipy = { version = "~=1.16.2", group = "core" }
PyYAML = { version = "~=6.0.2", group = "core", imports = ["yaml"] }
tqdm = { version = "~=4.67.1", group = "core" }
PySide6 = { version = ">=6.8.0", group = "core" }
"ruamel.yaml" = { version = "", group = "core" }
Pillow = { version = "", group = "core", imports = ["PIL"] }
GDAL = { version = "", group = "core", imports = ["osgeo"] }
pytest = { version = "", group = "test" }
LiteBuild = { version = "", group = "core" }
Cerberus = { version = "", group = "core", imports = ["cerberus"] }
Fiona = { version = "", group = "core", imports = ["fiona"] }
pandas = { version = "", group = "core" }
pyproj = { version = "", group = "core" }
```

The five added entries are candidates from the GeoFramework audit, with no
approved version constraints yet. Review before copying. `tomli` remains
unresolved pending review of its compatibility purpose and supported Python
versions. Do not add `landweaver` to GeoFramework to resolve the architectural
reverse dependency. The imports `griffe_catalog_builder`, `typed_list_editor`
and `yaml_history_save` require local source review, not catalog entries.
The catalog is not a project-specific dependency declaration; copying it does
not install anything.

Existing deployment validation still uses its existing declaration contract;
this step does not change its behavior or introduce a compatibility fallback
for catalog analysis. A later explicit migration and deployment integration
step will address that separate contract. No UI changes are included.

## DevWorkbench Dependency tab

Select the project in the shared toolbar and open **Dependency**. Choose
**Scan Project** to audit the live working tree. The sortable table lists
catalog versions, groups, reference counts and audit statuses. Select a row
for source references and existing requirements. **Copy Diagnostics** copies
all source evidence and scan errors; **Copy TOML** copies the read-only proposal,
including its incomplete-result warning when applicable. Replace only the
corresponding dependency sections, after reviewing omissions and changes.
Invalid configuration produces diagnostics without a proposal.

Changing or refreshing the project, deploying files, generating documentation,
or completing a publishing operation invalidates the previous results. The
scan uses the shared operation interlock and runs outside the GUI thread.
The panel does not edit project files or introduce any dependency policy.
