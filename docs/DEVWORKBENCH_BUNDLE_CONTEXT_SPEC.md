# DevWorkbench — Bundle Context Specification

**Status:** Proposed implementation specification

## 1. Purpose and rationale

DevWorkbench provides a controlled interface for deploying AI-generated software changes
into a local repository. The complementary workflow is to supply the AI with the exact
local source on which those changes will be based.

Today, the user manually attaches source files or archives to an AI conversation.
That approach can lose repository-relative path information, omit related modules,
introduce newline changes through copy/paste, or cause the AI to work from an older
revision. These errors are particularly important because DevWorkbench validates
replacement files against the SHA-256 hash of the original source.

Bundle Context provides a standardized, read-only export of selected repository files.
It preserves exact file bytes, paths and hashes and includes the current deployment
specification. The resulting ZIP can be attached to any capable AI coding assistant.

The AI remains responsible for implementing the requested change and constructing a
deployment ZIP. DevWorkbench remains responsible for validating and applying that
deployment. Neither side needs to know how the other is implemented.

## 2. Scope

### In scope

- A new **Bundle Context** tab in DevWorkbench.
- Selection of files and directories from the project selected in the shared toolbar.
- A reviewable list of the precise files to be exported.
- Creation of a ZIP containing unmodified source bytes, repository-relative paths,
  a context manifest and the current AI deployment specification.
- Export safeguards, actionable diagnostics and automated tests.

### Out of scope

- AI provider integration, API keys, prompt submission or automatic cloud uploads.
- Automatic determination of which source modules an AI needs.
- Importing, applying or executing AI-generated changes.
- File editing, dependency modification, documentation generation, committing or pushing.
- Changes to the existing deployment ZIP schema or its source-hash validation.
- Multi-repository bundles, persistent snapshots, incremental exports or Git history.

A separate **Copy AI Prompt** action on the Deploy tab can use the same packaged
deployment specification. That action is complementary and is not required for
Bundle Context to function.

## 3. User workflow

1. Select a repository using the existing DevWorkbench project toolbar.
2. Open the **Bundle Context** tab.
3. Select one or more files or directories in the repository tree.
4. Review the resolved file list, total file count, total uncompressed size, and
   any exclusions. Add or remove files as needed.
5. Click **Export Context** and choose the destination ZIP filename and directory.
6. After a successful export, attach the ZIP to an AI conversation and describe the
   requested software change.
7. Receive the AI-generated deployment ZIP, download it to the configured deployment
   directory, then continue with the existing Deploy tab.

No repository changes occur as a consequence of steps 1–6.

## 4. User interface

Place the tabs in workflow order:

```text
[Bundle Context] [Deploy] [Generate Docs] [Dependency] [Commit/Push]
```

The Bundle Context tab inherits the shared project toolbar. It must not have an
independent repository selector.

### 4.1 Layout

```text
Project: LandWeaverServer                         [Refresh]

[Bundle Context] [Deploy] [Generate Docs] [Dependency] [Commit/Push]

Repository files                    Bundle contents
+--------------------------------+  +------------------------------------------+
| [ ] docs                       |  | File                         Size        |
| [◩] landweaverserver           |  | landweaverserver/render/...  19 KB       |
|     [ ] common                 |  | tests/test_shading.py         4 KB       |
|     [✓] render                 |  | pyproject.toml               2 KB (Ref) |
| [◩] tests                      |  | AI_CODE_DEPLOYMENT.md       13 KB (Spec)|
| [✓] pyproject.toml             |  |                                          |
+--------------------------------+  +------------------------------------------+
[Clear Selection]                   4 files · 38 KB
                                    [Export Context]
```

The layout above is illustrative. Use the existing Qt 6 widgets and DevWorkbench
stylesheet. Preserve the existing sizing, colors, button style and project-toolbar
behavior; do not modify the global stylesheet.

### 4.2 Repository tree

- Display repository-relative file and directory names in a hierarchical tree.
- Support checkbox selection of individual files and whole directories.
- Directory checkboxes are tri-state to reflect partially selected descendants.
- A directory selection includes all eligible descendants. Excluded descendants
  remain excluded.
- Collapse or expand directories without changing selection.
- Start with no user-selected source files. Display the deployment specification
  separately as an automatically included resource.
- If root-level `pyproject.toml` exists and is eligible, preselect it visibly as
  reference material. Allow deselection. Do not require its presence.
- **Clear Selection** removes all selected repository files, including optional
  reference material. The bundled deployment specification remains included.
- Switching projects discards the previous project's selection and export status,
  and displays the new project's tree.
- Refresh the repository tree without selecting new files automatically. Keep
  selected file paths that remain eligible and report any removed paths.

### 4.3 Bundle contents and status

Show the actual resolved file list, not merely the selected directories. Show the
repository-relative path, file size and reference/specification status where applicable.

The summary includes the number of ZIP payload files and their total uncompressed size;
it includes reference and specification files but excludes the generated manifest.
The list must distinguish the bundled deployment specification from repository files.

Export requires at least one selected, eligible repository file and a valid deployment
specification. Disable the primary action while validation or export is in progress.
Prevent concurrent project changes or conflicting operations using the existing
DevWorkbench busy mechanism.

After completion, show the output filename and path, file count and final ZIP size.
The status must be associated with that export and cleared on project change, new
selection or new export. Provide an **Open Folder** action for the successful export
location. Do not automatically open or upload the ZIP.

## 5. Context ZIP contract

### 5.1 Canonical layout

A context ZIP is an input to an AI coding assistant, **not** a deployment archive.

```text
LandWeaverServer_context_20261215_193000.zip
    context.json
    AI_CODE_DEPLOYMENT.md
    LandWeaverServer/
        pyproject.toml
        landweaverserver/
            render/
                factor_library.py
        tests/
            test_terrain_shading.py
```

- Exactly one repository per context ZIP.
- The exact repository name is the first directory component of every exported
  repository file, followed by its exact repository-relative POSIX path.
- `context.json` and `AI_CODE_DEPLOYMENT.md` are required root-level members.
- No root-level `deployment.json` is permitted.
- Include only the reviewed files, the packaged specification and the context manifest.
- Do not add absolute local paths, Git metadata, usernames, device information or
  environment variables to archive metadata.
- Do not encode the export destination or repository location in the manifest.
- Prefer regular ZIP file members without explicit directory entries.
- The timestamp in a suggested filename is local time and is descriptive only.
  Use a unique suffix if a name already exists; never silently overwrite an archive.

Use a Save dialog with a distinct context export location by default (for example,
a sibling `context/` directory beside the configured inbound deployment directory).
Reject a destination inside the selected repository or inside the configured inbound
ZIP directory, including its descendants. This avoids self-inclusion, accidental Git
commits and context archives appearing as pending deployments.

### 5.2 Context manifest

`context.json` is UTF-8 JSON and describes the exact exported snapshot.
It is generated by DevWorkbench, not by the AI.

The version 1 manifest contains exactly these top-level fields:

| Field | Requirement |
|---|---|
| `schema_version` | Integer `1`. |
| `repository` | Exact repository directory name; one safe path component. |
| `files` | Nonempty mapping of repository-relative file paths to file records. |
| `deployment_spec_sha256` | SHA-256 of the root deployment specification member. |

Each file record contains exactly:

| Field | Requirement |
|---|---|
| `sha256` | SHA-256 of the exact archived file bytes; 64 lowercase hexadecimal characters. |
| `size_bytes` | Nonnegative integer byte length of the archived file. |
| `role` | `source` or `reference`; see below. |

Example (hashes are illustrative only):

```json
{
  "schema_version": 1,
  "repository": "LandWeaverServer",
  "files": {
    "landweaverserver/render/factor_library.py": {
      "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "size_bytes": 19200,
      "role": "source"
    },
    "tests/test_terrain_shading.py": {
      "sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
      "size_bytes": 4096,
      "role": "source"
    },
    "pyproject.toml": {
      "sha256": "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
      "size_bytes": 2048,
      "role": "reference"
    }
  },
  "deployment_spec_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
}
```

The file mapping describes repository members only; the manifest itself is not hashed
and the deployment specification has its own hash field.

The role distinguishes deployable source context from read-only project information.
It is not an instruction to modify a file.

- `source`: ordinary selected material that the AI may modify if required by the
  user's explicit task and permitted by the deployment contract.
- `reference`: architect-controlled or reserved material that the AI may consult
  but must not propose as a deployment payload. This includes any eligible
  `pyproject.toml` and `docs/CHANGE_LOG.md` when explicitly selected.

All file paths must correspond one-to-one to actual archive members. Reject duplicate
JSON keys, malformed records, repeated paths, case-insensitive collisions, unsafe
path components and file/directory conflicts. Serialize records in stable path order
for readability.

The context manifest is deliberately different from the deployment manifest. Its
`sha256` represents exported content; a replacement's deployment `source_sha256`
must represent those same original bytes. The context manifest is never included
in the returned deployment ZIP.

### 5.3 Deployment specification resource

Load `AI_CODE_DEPLOYMENT.md` from the installed DevTools package resources using a
package-resource API, not a path relative to the current working directory or the
selected project.

Copy its bytes unchanged into the root of every archive. Verify that the resource
exists, is readable, nonempty and valid UTF-8. If unavailable or invalid, block the
export with an actionable message. Do not silently substitute a stale or abbreviated
specification.

There is one authoritative resource for AI deployment instructions. Do not duplicate
its contents in Python code.

During implementation, add a brief context-consumption paragraph to the canonical
deployment resource explaining how to use `context.json` when present: interpret
repository paths, verify raw-byte hashes, treat reference files as read-only,
and translate original hashes into replacement `source_sha256` values. This is
a documentation addition only; the deployment archive contract remains unchanged.

## 6. Source integrity

Bundle the current saved on-disk working tree, not Git HEAD. Include explicitly selected
uncommitted and untracked files; Git commit status is not a prerequisite.

For every selected repository file:

1. Resolve and validate its exact location inside the selected repository.
2. Read its raw bytes without decoding, newline normalization or serialization.
3. Compute the SHA-256 and byte length of the same data that will be written to the ZIP.
4. Write that data unchanged under its canonical archive path.
5. Record the hash and size in the context manifest.

Stream large files in chunks rather than loading the complete bundle into memory.
Use the same byte stream for hashing, counting and archiving.

The manifest and payload must represent each other exactly. If a file is removed,
replaced or detectably changed during export, abort with an actionable diagnostic
rather than silently omit it or publish a mixed read. Compare file identity, size,
modification metadata and, where needed, hashes during validation. Do not promise
a transactional filesystem snapshot across all files: changes can still occur after
export, and the deployment engine must independently validate current destination hashes.

Build the ZIP at a temporary path in the chosen output directory. Reopen it and verify
ZIP integrity, the exact member set, all hashes and byte lengths before publishing
the completed file. On success, publish to the approved filename without overwriting
an existing file. On failure or cancellation, clean up the temporary file and do not
publish a partial bundle.

## 7. Export safeguards and privacy

A bundle is local until the user chooses to share it. The UI must clearly identify
every file that will leave the workstation if the bundle is attached to an AI service.
No automatic upload, network request or content logging is permitted.

Reuse relevant existing project-scan exclusion constants, extending them for export
safety without changing existing dependency-scanner behavior.

### 7.1 Non-exportable paths

Do not traverse or export:

- Git metadata (`.git`, including worktree Git-pointer files) or other VCS metadata directories.
- Symbolic links, including links to files inside the repository.
- Special files, devices, sockets, FIFOs or paths outside the repository.
- Deployment history (`.history`).
- Virtual environments: `.venv`, `venv`, `.tox`, `.nox`, or directories identified
  as virtual environments by `pyvenv.cfg`.
- Cache directories (including `__pycache__`, `.pytest_cache`, `.mypy_cache`,
  `.ruff_cache`) and compiled Python artifacts.
- OS metadata such as `.DS_Store` and `__MACOSX`.
- Common generated-output directories (`build`, `dist`, `*.egg-info`) when
  identified by the explicit export exclusion policy.
- Conventional local secret files such as `.env`, `.env.*` (except an explicitly
  recognized non-secret example/template name), SSH private-key files, and private
  key/container extensions such as `.key`, `.p12` and `.pfx`.

Apply exclusions before expanding directory selections. Show excluded paths or an
accessible exclusion summary and reason. Never silently substitute a different file
for an excluded selection.

These are deterministic filename/path safeguards, not comprehensive secret detection.
Secrets may be embedded in legitimate Python, YAML or other files. The user remains
responsible for reviewing the bundle before external sharing.

Git-ignored files are not automatically categorically excluded: they may contain
legitimate configuration or source needed for a task. Apply the above safety rules
regardless of Git tracking or ignore status. Do not automatically include data files
or unrelated dependencies; export only the user's reviewed selection.

### 7.2 Path safety

Use repository-relative POSIX paths and reject absolute paths, drive prefixes,
backslashes, NULs, empty components, `.`, `..`, colons and case-insensitive
collisions. Verify canonical containment and check all path components for symlinks
when reading. Use safe file-opening and identity validation to avoid following a link
introduced between selection and export.

The packaged deployment instructions retain their own protected-file rules.
Reference material in a context archive does not grant permission to modify it.

## 8. AI consumption contract

The user attaches the bundle and supplies the actual engineering task separately.
The AI should:

1. Read the root deployment specification and context manifest.
2. Validate the repository name, file paths and raw-byte hashes when tool access permits.
3. Use the exported source as its working baseline, preserving the original bytes.
4. Request additional current files if the bundle is insufficient. A missing file in a
   selected subset does not establish that the file is absent from the repository.
5. Implement only the requested changes.
6. For each replacement, compute or verify the original SHA-256 from the actual bundle
   bytes and use that value as the returned deployment manifest's `source_sha256`.
7. Deliver a canonical deployment ZIP containing only the complete changed and new
   files permitted by the existing deployment specification.

If the AI cannot inspect the raw bytes or cannot verify the context, it must not
fabricate a replacement hash. The context manifest provides the expected hashes,
but does not justify generating a replacement from stale, reconstructed or unrelated
source.

An exported bundle may become stale while the AI works. DevWorkbench's current
deployment hash validation remains the authority at deployment time.

## 9. Implementation boundaries

Follow the existing DevWorkbench architecture: GUI orchestration separate from file
selection, validation and archive construction.

Suggested module split (names are implementation proposals):

| Component | Responsibility |
|---|---|
| `context_bundle.py` | Headless repository enumeration, exclusion policy, path validation, manifest creation, raw-byte archive generation and verification. No Qt dependency. |
| `context_panel.py` | Qt 6 repository tree, selection, preview, destination dialog, worker orchestration and user-visible status. |
| `dev_workbench.py` | Register the tab, propagate the existing shared project selection, coordinate busy state and primary-action focus. |
| `resources/AI_CODE_DEPLOYMENT.md` | Existing canonical deployment specification; loaded by the exporter. |

Use Python's standard library for filesystem operations, ZIP creation, JSON,
SHA-256 and package-resource loading. Do not introduce new third-party dependencies.
Use the existing Qt 6 style and background-worker conventions for responsive
scanning/exporting, with cancellation if the operation is long-running.

The headless component accepts the selected repository path, explicitly selected
relative file paths, deployment specification bytes and approved output path. It
returns a structured result including output path, file count, byte counts and
diagnostics. GUI widgets do not determine archive paths or compute hashes.

The implementation must preserve all existing Deploy, Generate Docs, Dependency
and Commit/Push behavior. Do not modify the deployment schema, Git publication
process or protected dependency configuration as part of this feature.

## 10. Diagnostic requirements

Diagnostics should identify the specific file/path, what failed and what the user can
do to resolve it. Suggested stable codes:

| Code | Meaning / resolution |
|---|---|
| `PROJECT_INVALID` | Selected repository is unavailable or unsafe; refresh project selection. |
| `NO_FILES_SELECTED` | Select at least one eligible repository file. |
| `FILE_EXCLUDED` | Show the path and exclusion rule; choose eligible material. |
| `SOURCE_READ_FAILED` | File could not be read; check path and permissions. |
| `SOURCE_CHANGED` | Selected file changed during preview/export; refresh and retry. |
| `INVALID_PATH` | Unsafe or conflicting repository-relative path; correct selection. |
| `SPEC_UNAVAILABLE` | Deployment resource missing, unreadable or invalid; repair DevTools resources. |
| `OUTPUT_LOCATION_INVALID` | Output is inside repository or inbound deployment directory; choose another location. |
| `OUTPUT_EXISTS` | Output filename already exists; choose a new name. |
| `EXPORT_FAILED` | Could not construct or publish ZIP; check destination and available disk space. |
| `VERIFICATION_FAILED` | ZIP content, hash or manifest mismatch; no archive published; retry or report defect. |

Excluded files discovered while expanding a directory are informational exclusions,
not fatal errors. A previously approved file that becomes ineligible, disappears,
or cannot be read before export is a blocking error; never silently omit it.

## 11. Acceptance criteria

### Functional

- A user can select individual files, nested directories or a combination.
- Overlapping selections produce one entry per file.
- Directory selection and partial-selection state agree with the resolved file list.
- The existing shared project selector controls the tab; no stale selections cross projects.
- The preview lists exactly the repository files and resource to be exported.
- The archive has the defined layout and a valid context manifest and specification.
- All archived file bytes, sizes and hashes match the original exported data,
  including CRLF, non-ASCII text, empty files and eligible binary files.
- Two same-name files in different directories preserve their respective paths.
- The manifest identifies protected reference files correctly.
- The specification is loaded from the installed package, independent of working directory.
- The archive can be handed to an AI without manually reconstructing paths or hashes.

### Safety and failure handling

- Excluded files, unsafe paths and symlinks cannot enter the archive, even through
  directory selection or a changed path after preview.
- A missing or unreadable original file, invalid deployment resource, changed source,
  existing output or failed verification results in actionable feedback and no
  completed archive.
- Cancelled or unsuccessful exports leave no partially published ZIP.
- Output cannot enter the watched deployment directory or selected repository.
- No repository content, Git state, change log or deployment receipt is modified.
- Existing deployment archives continue to validate and deploy as before.

### End-to-end verification

Export a test repository, construct a canonical deployment ZIP replacing one exported
file using its exact context source hash, and preview it with the existing deployment
engine. The preview must accept the replacement against the unchanged original and
reject it after the local file is modified. This test establishes that the two
interfaces work together without changing either deployment validation rule.

## 12. Completion criteria

The feature is complete when a user can select the necessary project context, export
one self-describing ZIP, attach it to a vendor-independent AI conversation, and receive
a valid deployment ZIP through the existing DevWorkbench workflow.

The two archive contracts remain separate, and the user remains in control of what
leaves the repository and what is subsequently deployed.
