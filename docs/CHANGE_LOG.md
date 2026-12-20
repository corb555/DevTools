# DevTools Change Log

## 2026-12-19

<!-- deployment:c921914ae21f667b73f321ce16e17d5d1206636707a5504e3c3333c71f2ebd3b -->
### 13:54 — Support initial Git commits in DevWorkbench

Prepare and review repositories with no HEAD, create reviewed root commits with the isolated index, and establish an unambiguous upstream on the first push. Keep release version changes separate. Add real Git regression tests for initial and established repositories, ignore rules, staging preservation, stale plans, and push failures.

1 modified file · 1 added file

- ` DevTools/git_publish.py ` — Modified
- ` tests/test_git_publish_initial.py ` — Added


## 2026-12-16

<!-- deployment:6a1bf0364b89e11493e0c9b94b0e98af2fb1765d1fbf16e2e0ed3057e6416db7 -->
### 13:58 — Release version increments in Commit/Push

Add Patch, Minor and Major release controls driven by the selected project pyproject.toml version. Confirm and validate the release, update only the version, create a version commit and annotated tag, and publish both with atomic push and explicit retry for unsupported atomic pushes. Preserve ordinary commit/push and deployment behavior. Add disposable Git repository regression tests.

1 modified file · 1 added file

- ` DevTools/git_publish.py ` — Modified
- ` DevTools/tests/test_release_version.py ` — Added


## 2026-12-15

<!-- deployment:b761783155185b7c5ccd2847b028bb52f04fc18d60dea4a0ea6cd7ff46a9e890 -->
### 16:22 — Expire completed deployment status

Clear the previous deployment banner and diagnostics when a new update is previewed. Expire successful deployment summaries after ten seconds when idle, retain failed results for retry until a new update is selected or arrives, and preserve active-archive warnings. No changes to deployment validation, history, or styles.

1 modified file

- ` DevTools/chatgpt_update.py ` — Modified


## 2026-12-14

<!-- deployment:a6cde1cec1b78e297f8c14d0121bb5f274abf7874157dd3051761e7f2e6f3472 -->
### 11:30 — Highlight job outcomes and primary actions

Show explicit color-coded job status banners in all four tabs and highlight and focus the current primary action. Preserve deployment outcomes during archive refresh and distinguish incomplete dependency scans from successful execution. No changes to operation logic.

5 modified files

- ` DevTools/dev_workbench.py ` — Modified
- ` DevTools/chatgpt_update.py ` — Modified
- ` DevTools/dependency_panel.py ` — Modified
- ` DevTools/git_publish.py ` — Modified
- ` DevTools/stylesheet.py ` — Modified


## 2026-12-13

<!-- deployment:1b860d8914957b918daa6714f16682938b3ca7a07509034d6ab1b342f264010e -->
### Include deployment time and files in change log

Add receipt-local HH:MM timestamps, file action counts, and repository-relative file lists to new change-log entries. Preserve existing date grouping, receipt-based retry protection, and historical entries.


## 2026-12-12

<!-- deployment:802ddbbd4a00f5f73db8fbf7040f5fac758c26e528d8c18b5c7c29b6453fe002 -->
### Refine dependency table sorting and proposal visibility

Default to status then distribution name, keep the TOML pane visible, and report an unexpected empty proposal. Add GUI regression coverage.


<!-- deployment:5511ce7a9d031e1aa4fa5accfb704fa4b1f89c7d3621664a4eade77130a3578c -->
### Add Dependency tab to DevWorkbench

Integrate a read-only dependency audit panel with shared project selection, operation interlock, sortable findings, source details, and copyable diagnostics and TOML. Invalidate stale results after source-changing workbench operations.


<!-- deployment:66efedb7319decc3d292c1e42b072269753ede922bbc6c71481f63cf25f0ad08 -->
### Generate partial dependency TOML

Generate catalog-derived proposals even when imports are unresolved or source scans are incomplete; clearly label partial proposals and preserve diagnostics and exit status. Invalid configuration continues to prevent generation.


<!-- deployment:0edf05f1163f2e834f2d56f84a5548451c4fcbdcbcba0bda8fd3c99cad832e2b -->
### Dependency audit dogfooding refinements

Correct package-qualified internal imports; consolidate unresolved imports by root; default to compact audit output with verbose source references on request; expand candidate catalog; test package CLI execution outside the source tree. Preserve generation safeguards and existing deployment behavior.


<!-- deployment:f18cfd8726e6a5e3049e6aa46500dcebc45702a34935c929d98ed0d25225f23d -->
### Catalog dependency audit and CLI proposal generation

Implement revised step 4: resolve repository import references against the canonical catalog, audit current requirements and groups, generate deterministic TOML proposals, and expose a read-only CLI for dogfooding. Preserve deployment validation; add regression coverage and candidate catalog documentation. No UI or project configuration writes.


<!-- deployment:33133c66c3a851be19168f751b3c86112985545ec6861220653607d3c55c329b -->
### Repository-wide dependency source discovery

Implement read-only Git working-tree source discovery with repository exclusions, qualified AST import references and explicit incomplete-scan diagnostics. Reuse existing Git utilities and shared AST parsing; retain deployment behavior. Add regression tests and document the scan contract. No catalog auditing, TOML generation or UI changes.


<!-- deployment:b4b11f6d06d2b51b15ac53b797d20f1a2944f3422a0537ad95ca584d88852ec3 -->
### Dependency catalog schema and shared analysis extraction

Establish the canonical TOML catalog model and validation, extract existing deployment dependency analysis and shared qualified AST import discovery without changing deployment diagnostics, and add schema documentation and regression tests. No repository scanning, generator, UI or project configuration migration.


## 2026-12-09

<!-- deployment:0cdafba4b86da66d2024b18c754f7b472dc1184107072c18151b4f113c10d463 -->
### Improve deployment diagnostics and hide receipt history

Display absolute destinations, candidate filenames and source hash comparisons, file identities and corrective actions in a scrollable diagnostic panel and copied report. Keep replacement routing strict. Use .history for deployment receipts and Git publication attribution; the existing folder must be renamed manually. Update regression coverage.


<!-- deployment:1d028b1486efb5129b3d43a8b5d1b5182ce6a9b42e28e387a102c3a0e9b58686 -->
### Synchronize deployment archive selection and status

Refresh the deployment preview whenever a different archive becomes active. Preserve completed results while the archive list is empty and preserve failed results for the selected retry archive. Keep the completed deployment callback independent of the refreshed selection.


## 2026-12-04

<!-- deployment:e405a34d22118c3c2894049d461da59f1e5926fb9ba5c98bc24a8ef6098eede3 -->
### Honor Git ignore rules in publication plans

Exclude ignored paths, including previously tracked and staged files, from publication review and commit messages using Git check-ignore. Preserve excluded staged changes and existing preparation and publication functionality.


<!-- deployment:e2a0e7ec24820b4a772e8bf43033d5a844a1ee239fd0be0cf37705c85b74d115 -->
### Simplify Git Publish repository validation

Require a root .gitignore without enforcing repository artifact policies. Preserve configured preparation jobs, deployment-aware messages, selected commits and push; handle staged index-only removals without re-adding local files. Update regression tests.


<!-- deployment:f0168039832c812fece1814e31d3f91b24be045d302286f92ae3a1482cd74644 -->
### Improve deployment warning presentation

Group duplicate filenames and display readable file metadata in a scrollable confirmation dialog while preserving structured diagnostics and existing deployment safeguards.


## 2026-12-03

<!-- deployment:3fbdc5b09bb1a2c86bbaef3ef24655f9b7d820b527460bb63eac3664c57be877 -->
### Clear console on Prepare

Start each preparation attempt with an empty console before logging the project and workflow diagnostics.


<!-- deployment:a83ef514602b8f6efa5079267051b63c3493e8073186b00a83a36b45e019118c -->
### Guard Git publication against repository hygiene failures

Require a root .gitignore, reject tracked ignored files and visible development artifacts, revalidate before commit and push, protect index-only removals, and report deployment attribution statistics.


<!-- deployment:5d7cf247c35c747c62457c060a6c3d66f11b55bae84018ddb755451d3676ef9d -->
### Isolate publishing worker from Qt

Replace Qt worker signals with a plain Python thread and thread-safe event queue drained by a GUI-thread timer. Add background commit/push and error-delivery regression tests.


<!-- deployment:2e11202b3d8d92bed31095a1492bf52512e83e756c61008c36675cb6d7a64270 -->
### Fix publishing GUI thread affinity

Route worker output, status and completion through explicitly queued GUI slots; clean up workers on thread termination. Improve missing publishing configuration diagnostics and log the selected project path. Disable diagnostic copying during active operations.


<!-- deployment:78b3434b4f212fe255547460e982facab688142776cce488049f7d3bfe33cdd5 -->
### Implement generic project publishing workflow

Execute explicitly configured preparation jobs, reconcile Git changes with deployment receipts, generate editable commit messages, and commit or push selected changes using existing Git credentials. Add a PySide6 interface and regression tests.

