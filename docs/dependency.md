# DevWorkbench — Dependency Management
## High-Level Specification

### 1. Objective

Eliminate manual dependency bookkeeping across our projects by analyzing Python source code and generating project-specific dependency declarations from a predefined dependency catalog.

The catalog defines the universe of supported external dependencies, including distribution names, version constraints, import mappings and dependency groups.

The source tree determines which dependencies an individual project requires.

DevWorkbench performs the analysis, auditing and TOML generation. The engineer retains control over dependency policy.

### 2. Design Principles

- **Configuration-driven:** Dependency policy is explicitly defined in `pyproject.toml`.
- **Deterministic:** Identical source trees and catalogs produce identical dependency declarations, regardless of the installed Python environment.
- **Canonical:** Each supported distribution has one authoritative catalog definition.
- **Project-independent policy:** The same catalog boilerplate can be used across all our projects.
- **Project-specific results:** Only dependencies required by the selected project appear in its generated dependency declarations.
- **Non-destructive:** Analysis and generation never modify project files.
- **Explicit error handling:** Unknown dependencies, ambiguous mappings and invalid configurations are reported rather than resolved through assumptions.
- **Shared implementation:** Deployment auditing and repository-wide dependency analysis share the same dependency analysis engine.

### 3. Dependency Catalog

Each project's `pyproject.toml` contains a catalog defining supported external dependencies.

The catalog is independent of the project's actual dependency declarations and may contain definitions for distributions that the project does not use.

#### 3.1 Catalog structure

Example:

```toml
[tool.dependencies.catalog]
numpy = { version = "~=2.2.6", group = "core" }
scipy = { version = "~=1.16.2", group = "core" }
rasterio = { version = "~=1.4.3", group = "full" }
PyYAML = { version = "~=6.0.2", group = "core", imports = ["yaml"] }
tqdm = { version = "~=4.67.1", group = "core" }
YMLEditor = { version = "~=1.7.1", group = "core" }
PySide6 = { version = ">=6.8.0", group = "full" }
"ruamel.yaml" = { version = "", group = "core" }
Pillow = { version = "", group = "core", imports = ["PIL"] }
GDAL = { version = "", group = "full", imports = ["osgeo"] }
pytest = { version = "", group = "test" }
```

The values above illustrate the proposed catalog structure and do not constitute an approved  dependency policy.

#### 3.2 Catalog fields

| Field | Description |
|---|---|
| Distribution name | Canonical Python distribution name, specified by the catalog key. |
| `version` | Explicit version constraint. An empty string indicates an intentionally unconstrained dependency. |
| `group` | Destination dependency group. |
| `imports` | Explicit import names when they differ from the distribution name. |

Version and group are required fields. Import mappings are required when the distribution cannot be identified directly from its name.

#### 3.3 Catalog maintenance

The catalog is maintained as reusable  TOML boilerplate.

Individual repositories retain their own copy of the catalog, allowing projects to maintain stable dependency baselines independently of subsequent  development.

Catalog version constraints represent approved compatibility requirements, not necessarily the latest available package versions.

Changes to version constraints and dependency groups are explicit engineering decisions.

No automatic catalog synchronization is required.

### 4. Dependency Discovery

The dependency analyzer scans the selected project's local Python source tree.

#### 4.1 Source analysis

The analyzer shall:

- Use Python AST parsing to identify import statements.
- Include tracked and eligible untracked Python source files.
- Respect repository exclusion rules.
- Exclude virtual environments, caches, Git metadata and symbolic links.
- Exclude standard library imports.
- Exclude imports belonging to the selected project.
- Exclude relative imports.
- Recognize imports within functions, classes and conditional blocks.
- Preserve qualified import names where necessary to identify distributions.
- Consolidate multiple imports of the same distribution.
- Record source file paths and line numbers.

Source modules must not be imported or executed during analysis.

#### 4.2 Distribution resolution

External imports are resolved exclusively against the dependency catalog.

Resolution supports:

- Direct distribution-name matching.
- Explicit catalog import mappings.
- Qualified package names, such as `ruamel.yaml`.

Ambiguous mappings are configuration errors.

External imports that cannot be resolved against the catalog are reported as unknown dependencies.

The analyzer shall not inspect installed distributions, query package repositories or infer distribution names from external sources.

### 5. Dependency Groups

The catalog determines the dependency group for each distribution.

#### 5.1 Core dependencies

Distributions assigned to `core` appear in the standard project dependency array.

```toml
dependencies = [
    "numpy~=2.2.6",
    "scipy~=1.16.2",
]
```

#### 5.2 Optional dependencies

Other group names represent named optional dependency groups.

```toml
[project.optional-dependencies]
full = [
    "PySide6>=6.8.0",
    "rasterio~=1.4.3",
]

test = [
    "pytest",
]
```

Optional group names are defined by the catalog. The analyzer does not assign special meaning to names such as `full`, `test`, `dev` or `docs`.

Group membership is determined by catalog policy, not by the location of the import statement.

This allows binary dependencies to be separated from core dependencies where appropriate for Conda-managed environments.

### 6. Dependency Auditing

The analyzer compares discovered dependencies and their catalog definitions against existing declarations in `pyproject.toml`.

| Status | Description |
|---|---|
| Match | Existing declaration matches catalog policy. |
| Missing | A required distribution is absent from the project declarations. |
| Version mismatch | Existing version constraint differs from the catalog. |
| Group mismatch | Distribution is declared in an incorrect dependency group. |
| Possibly unused | Distribution is declared but no corresponding static import was discovered. |
| Not in catalog | External import has no corresponding catalog definition. |
| Configuration error | Catalog or existing dependency configuration is invalid or ambiguous. |
| Scan error | A source file could not be read or analyzed. |

Declared dependencies that cannot be discovered through static analysis require review. They may be required by dynamic imports, plugin mechanisms, entry points or other runtime behavior.

Unused catalog definitions are normal and are not reported as unused project dependencies.

### 7. Dependency Declaration Generation

The generator produces a proposed TOML dependency snippet using discovered distributions and their catalog definitions.

The generator shall:

- Include each discovered distribution once.
- Use canonical distribution names.
- Apply catalog version constraints exactly.
- Assign distributions to their catalog-defined groups.
- Sort distributions and groups deterministically.
- Omit unused catalog entries.
- Omit unused optional dependency groups.
- Generate valid TOML.
- Identify existing declarations that would be removed or changed.

Existing declarations do not override catalog policy.

Unknown dependencies, ambiguous mappings, invalid configuration and incomplete source scans prevent generation of a complete authoritative snippet.

Potentially unused declarations must be clearly identified so that the engineer can review proposed omissions before applying the snippet.

Generation does not modify `pyproject.toml`.

### 8. DevWorkbench User Interface

Add a **Dependency** tab to DevWorkbench.

The tab uses the existing application-wide project selection and shared stylesheet.

#### 8.1 Analysis controls

- **Scan Project:** Analyze the selected project's current source tree.
- **Copy TOML:** Copy the generated dependency declarations.
- **Copy Diagnostics:** Copy the dependency audit results.

#### 8.2 Summary

Display counts for:

- Python files scanned.
- Discovered distributions.
- Matching declarations.
- Missing declarations.
- Version and group mismatches.
- Possibly unused declarations.
- Unknown dependencies and errors.

#### 8.3 Dependency results table

Display one row per distribution or unresolved external import.

| Column | Description |
|---|---|
| Distribution | Canonical distribution or unresolved import name. |
| Version | Catalog version constraint. |
| Group | Catalog dependency group. |
| References | Number of source references. |
| Status | Dependency audit result. |

Selecting a row displays its source references, existing declarations and relevant diagnostics.

#### 8.4 Generated TOML

Display the proposed dependency declarations in a read-only text panel.

The generated snippet is suitable for copying into the corresponding sections of `pyproject.toml`.

The panel must clearly distinguish a successful result from incomplete or invalid analysis.

#### 8.5 Project integration

Changing the selected project invalidates previous analysis results.

Source-changing operations, including ZIP deployment and documentation generation, invalidate existing dependency analysis results.

Scanning must not block the user interface and must participate in the existing DevWorkbench operation interlock.

### 9. Software Architecture

Introduce a shared dependency analysis module independent of the user interface.

| Module | Responsibility |
|---|---|
| `dependency_analyzer.py` | Catalog loading, validation, import discovery, distribution resolution, dependency auditing and TOML generation. |
| `dependency_panel.py` | Qt6 Dependency tab and presentation of analysis results. |
| `chatgpt_update.py` | Consume shared dependency analysis for incoming ZIP deployment auditing. |
| `dev_workbench.py` | Integrate Dependency tab, project context and operation interlock. |
| `git_publish.py` | Existing Git operations and repository exclusion utilities. |
| `stylesheet.py` | Existing application styling. |

Deployment auditing analyzes incoming Python files. Repository-wide analysis examines the selected project's complete eligible source tree.

Both operations use shared import discovery and dependency resolution logic.

Existing deployment safeguards, including protection of `pyproject.toml`, remain unchanged.

### 10. Out of Scope

The initial implementation does not include:

- Installed distribution discovery.
- Package installation.
- Package repository queries.
- Automatic version selection or upgrades.
- Dependency version conflict resolution.
- Transitive dependency analysis.
- Catalog editing through the user interface.
- Catalog synchronization across repositories.
- Automatic modification of `pyproject.toml`.
- Automatic dependency repair ZIP generation.
- Production migration or legacy compatibility mechanisms.

### 11. Acceptance Criteria

The feature is complete when:

1. DevWorkbench provides a functional Dependency tab for the selected project.
2. The analyzer discovers external static imports without executing source code.
3. All distribution resolution uses the explicit TOML catalog.
4. Standard library and local project imports are correctly excluded.
5. Qualified imports and explicit import mappings resolve correctly.
6. Generated requirements use the exact catalog version constraints and dependency groups.
7. Unused catalog entries do not appear in generated declarations.
8. Existing declaration discrepancies are clearly identified.
9. Unknown dependencies and incomplete scans are reported without guessing.
10. Generated TOML is valid, deterministic and available for copying.
11. No project files are modified by the Dependency tab.
12. Existing deployment, documentation and Git publishing workflows continue to function.
13. Analysis is independent of installed third-party packages.
14. Automated regression tests cover catalog validation, discovery, resolution, auditing and generation.

### 12. Implementation Approach

1. Establish the canonical dependency catalog schema.
2. Extract reusable dependency analysis logic from the deployment implementation.
3. Implement repository-wide source discovery.
4. Implement catalog-based resolution and dependency auditing.
5. Implement deterministic TOML generation.
6. Implement and integrate the Dependency tab.
7. Verify existing deployment behavior.
8. Dogfood the feature across representative  repositories.

### 13. Outstanding Design Decisions

Before implementation, establish:

- The initial approved  dependency catalog.
- The canonical treatment of dependencies required through mechanisms other than static imports.
- The transition from the existing `tool.chatgpt_update.import_names` configuration to the new catalog.

Any required configuration migration shall be performed separately from production code.

### 14. Expected Outcome

Dependency management becomes a repeatable, configuration-driven engineering workflow.

The engineer maintains a relatively small catalog of approved distributions, version constraints and installation groups. DevWorkbench determines which distributions each project uses and produces the corresponding dependency declarations.

**The catalog defines our general supports. The source tree determines what each project needs. DevWorkbench performs the bookkeeping.**
