# DevTools Change Log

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

