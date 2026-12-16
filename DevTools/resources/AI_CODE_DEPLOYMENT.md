# **AI Code Deployment Specification**

## **Purpose and Rationale**

AI-assisted software development through a web-based chat interface, without direct repository access, frequently involves modifying multiple files across an existing project. Delivering these changes as individual files or code snippets requires manual placement and creates opportunities for incorrect destinations, duplicate modules, incomplete updates and accidental overwriting of newer source code.

This deployment mechanism establishes a standardized interface between AI coding assistants and DevWorkbench running on the user's machine. The AI is responsible for implementing changes and constructing a valid deployment archive. DevWorkbench is responsible for validating and deploying those changes into the user's local repository.

The deployment contract is designed to:

- **Ensure source integrity:** Use SHA-256 validation to prevent changes based on outdated source from overwriting newer implementations.
- **Ensure destination accuracy:** Explicitly identify where every file belongs without relying on naming conventions or assumptions.
- **Support coordinated changes:** Deliver related source files, tests and documentation together in a single archive.
- **Preserve user control:** Allow the user to preview, validate and approve changes before modifying the local repository.
- **Provide automatic traceability:** Generate deployment history and meaningful change-log entries from the archive manifest, eliminating manual recordkeeping.
- **Enforce architectural boundaries:** Protect project configuration and Git metadata, reject unsafe paths and identify undeclared dependencies.
- **Remain vendor-independent:** Support any AI coding assistant capable of reading source files and generating a compliant ZIP archive, without requiring IDE plugins, API keys or vendor-specific integrations.

The objective is to combine the accessibility of web-based AI development with the integrity of a controlled software deployment process. AI-generated software updates should be routine, reliable and repeatable, with minimal manual intervention and without granting the AI direct access to the user's development environment.

## **Example Workflow**

1. The user submits a task description and the relevant current source files to an AI coding assistant.
2. The AI implements the requested changes and generates a ZIP archive containing the complete new and modified files, along with a deployment manifest.
3. The user downloads the ZIP archive into the `deploy/` directory.
4. DevWorkbench discovers the archive and validates its manifest, destination paths, source hashes and other deployment requirements.
5. The user reviews the proposed changes and diagnostics, then clicks **Deploy Update**.
6. DevWorkbench applies the validated changes, records the deployment history, updates the project's change log and removes the successfully deployed archive.

Documentation generation and Git commit/push remain separate, user-controlled operations.

## 1. Instructions for the AI coding assistant

When the user requests software changes for deployment, implement
the agreed changes and deliver the complete new and modified files in a downloadable
ZIP archive conforming to this specification. 

- Use the current source supplied by the user or available in the workspace.
- Verify the repository name, destination paths and original file contents before editing.
  If any of these are uncertain, ask the user rather than guessing.
- Generate and verify the archive programmatically, then provide a link to the actual ZIP.
  Do not substitute pasted code, a patch, an example manifest or manual installation instructions.

This specification defines the delivery contract, not the requested software changes or coding standards.
Do not deploy, commit or push changes on the user's behalf merely because this prompt was supplied.

## 2. Project layout and destination

DevWorkbench runs from the directory containing one or more projects. For example:

```text
Projects/
    deploy/
    DevTools/
    GeoFramework/
    LandWeaver/
    LandWeaverServer/
    LiteBuild/
```

`deploy/` is the default deployment ZIP download directory. A repository is an existing
project directory. Its name need not be the same as its Python package name.

Each archive targets exactly one repository. Verify the exact repository name, spelling,
capitalization and repository-relative paths using current source, a supplied archive, a
directory listing or explicit user instructions. The project name alone is not evidence of
the internal package layout.

## 3. Canonical ZIP layout

```text
GeoFramework_history_cleanup_20261203_01.zip
    deployment.json
    GeoFramework/
        geo_framework/
            yaml_util/
                yaml_configuration_history.py
                yaml_history_cleanup.py
```

- `deployment.json` is required at the ZIP root, outside the repository directory.
- Every payload file is stored under the exact repository name followed by its
  repository-relative path.
- Include only new or modified files needed for the agreed change, including necessary
  changed dependencies, tests and documentation. Do not include unchanged files, entire
  repositories, caches or unrelated artifacts.
- Use a fresh, descriptive, unique ZIP filename for each revision. The filename does not
  determine routing; the manifest does.
- Multiple repositories require separate deployment ZIPs.
- Prefer regular ZIP members without explicit directory entries. If directory entries
  are present, include only necessary ancestor directories.

## 4. Deployment manifest

The manifest is a UTF-8 JSON object with exactly four top-level keys:
`repository`, `title`, `description` and `files`. No schema-version field or other
additional metadata is accepted.

```json
{
  "repository": "GeoFramework",
  "title": "Simplify configuration history cleanup",
  "description": "Centralize history cleanup and preserve existing configuration history behavior.",
  "files": {
    "geo_framework/yaml_util/yaml_configuration_history.py": {
      "action": "replace",
      "source_sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    },
    "geo_framework/yaml_util/yaml_history_cleanup.py": {
      "action": "add"
    }
  }
}
```

The hash above is illustrative only. Never use it in a real deployment.

| Field           | Requirement                                                                               |
|-----------------|-------------------------------------------------------------------------------------------|
| `repository`    | Exact name of one existing project directory; a single path component.                    |
| `title`         | Nonempty, single-line, concise change title.                                              |
| `description`   | Nonempty description of the actual changes.                                               |
| `files`         | Nonempty object mapping exact repository-relative POSIX paths to declarations.            |
| `action`        | Exactly `add` or `replace`.                                                               |
| `source_sha256` | Required for `replace`; forbidden for `add`. Exactly 64 lowercase hexadecimal characters. |

The title and description are displayed in DevWorkbench and recorded in the repository
change log. Describe what changed and, where useful, why. Do not include the deployment
timestamp, file list, test claims that were not verified, or deployment ID in these fields.

An `add` declaration contains only `action`. A `replace` declaration contains exactly
`action` and `source_sha256`. Duplicate JSON keys and additional fields are invalid.
Manifest paths do not repeat the repository name.

The declared file set must match the archive payload exactly: for each manifest key
`path`, there must be one member `repository/path` and no undeclared payload files.

The protocol does not support deleting, renaming or moving files. Handle such changes
explicitly outside this archive contract with the user's agreement.

## 5. Source freshness and hashes

For every replacement:

1. Obtain the actual current original source file from the user or the current repository
   or source archive.
2. Calculate SHA-256 from its exact bytes **before editing**. Preserve the original
   independently from the working copy.
3. Modify a separate copy and package the complete resulting file, not a diff.
4. Record the original hash as `source_sha256`.

Use raw bytes, not decoded text, reserialized YAML, normalized line endings, copied
snippets or a reconstructed file. Do not hash the modified output as the original.
Do not invent a hash, use a hash of a different file, or obtain a fresh hash for a stale
implementation merely to make deployment pass.

Do not reconstruct a replacement module from memory. If the current source is unavailable
or its freshness is uncertain, request the current file. A previous AI-generated revision
is suitable as a baseline only when its current deployment status is established and its
exact bytes are accessible. Do not disguise a replacement as `add` to avoid source verification.

Example using Python's standard library:

```python
from hashlib import sha256
from pathlib import Path

original = Path("original/yaml_configuration_history.py")
source_sha256 = sha256(original.read_bytes()).hexdigest()
```

At deployment, a differing replacement target must match the original hash. A missing
replacement target or an existing addition target with different bytes is an error.
If the destination already equals the payload byte-for-byte, the engine reports
`UNCHANGED`; this permits safe retries of previously written files. No Git commit,
clean working tree or tracked-file status is required.

## 6. Path, archive and protected-file requirements

Use forward-slash-separated relative paths with exact case. Do not include absolute
paths, drive prefixes, backslashes, NUL characters, empty components, `.` or `..`
components, or colons. Do not target `.git` at any level.

Do not package symlinks or other nonregular payloads, duplicate names, case-conflicting
paths, file/directory conflicts or filesystem artifacts such as `__MACOSX` and
`.DS_Store`. Existing destination parents and files must not be symlinks.
New destination subdirectories are permitted when explicitly intended.

The following are not deployable payloads:

- **`pyproject.toml`** (any directory, case-insensitive): architect-controlled.
  If a dependency or other project configuration change is required, explain the precise
  proposed change separately for user review. Do not include the file in the ZIP.
- **`docs/CHANGE_LOG.md`**: reserved for the deployment engine, which generates entries
  using the manifest and actual deployment results.
- Deployment receipts or history records: generated by the engine under the download
  directory's `.history/` folder.

Review any new third-party imports against the existing dependency declarations if
available. Do not silently introduce dependencies or alter project configuration to
suppress warnings. Note required dependency changes separately.

## 7. Required packaging verification

Before delivering a ZIP, the AI assistant must:

- Confirm each repository and destination path, and classify each file as an addition
  or replacement.
- Confirm replacement hashes against the actual preserved original bytes.
- Confirm all files are complete and changed, and include every necessary changed
  dependency and relevant changed test.
- Validate the strict manifest structure and exact one-to-one payload correspondence,
  including case, safe paths and protected files.
- Reopen the finished ZIP and verify its contents and integrity.

Generate the manifest programmatically from verified paths and original files rather than
typing source hashes manually. If the deployment engine is available, validate the finished
archive against a temporary project populated with the exact original source bytes.
Do not deploy into the user's actual repository as part of archive verification.
This verification does not substitute for the user's local preview.

Deliver the ZIP with a concise summary of the changes and tests performed, along with
any limitations, manual steps or dependency changes requiring user review.

## 8. User deployment workflow

The user downloads the ZIP into the configured ZIP directory .
In DevWorkbench, open the **Deploy** tab, select the archive, review the planned
`ADD`, `REPLACE` and `UNCHANGED` actions and diagnostics, then click **Deploy Update**.
No payload is written during preview. Warnings require review; errors cannot be bypassed.

The utility revalidates the approved plan, stages the payloads and rechecks targets
before writing. Individual file replacements are atomic; multi-file deployment is
not transactional. No automatic source backup or Git rollback is performed.

After successful file deployment, the engine records a timestamped deployment receipt
in `.history/<repository>/<archive SHA-256>.json` under the ZIP directory and updates
`docs/CHANGE_LOG.md` in the repository. The engine uses the archive SHA-256 as a
deployment identifier to avoid duplicate change-log entries on retries. The change log
includes the deployment date and time, manifest title and description, and file outcomes.

The ZIP is deleted only after successful file deployment and metadata recording.
If a write, metadata or archive cleanup step fails, inspect the reported written paths
and fix the reported problem before retrying. Identical already-deployed files can be
skipped on a subsequent preview.

Documentation generation and Git commit/push are separate DevWorkbench operations;
deploying an archive does not perform them automatically.

## 9. Diagnostic contract

**Copy Diagnostics** provides readable messages and a structured JSON report. The report
includes archive, repository, diagnostics, files written, written paths, and history and
change-log paths when available. Each diagnostic contains severity, code, message, path
and details. Hash mismatches include expected and actual SHA-256 values. Missing targets
may include matching filenames and hashes for diagnosis, not automatic redirection.

| Code                          | Severity   | Corrective action                                                                           |
|-------------------------------|------------|---------------------------------------------------------------------------------------------|
| `MISSING_MANIFEST`            | Error      | Regenerate with the required root manifest.                                                 |
| `INVALID_MANIFEST`            | Error      | Correct JSON, schema, declarations or payload correspondence.                               |
| `SOURCE_HASH_MISMATCH`        | Error      | Obtain current destination source and reapply intended changes.                             |
| `REPLACE_TARGET_MISSING`      | Error      | Verify exact destination and obtain current source; do not silently change to add.          |
| `ADD_TARGET_EXISTS`           | Error      | Confirm whether replacement was intended and obtain existing source.                        |
| `REPOSITORY_NOT_FOUND`        | Error      | Verify the project directory and exact repository name.                                     |
| `INVALID_DESTINATION_PATH`    | Error      | Correct unsafe, conflicting or invalid paths.                                               |
| `PROTECTED_FILE`              | Error      | Remove the protected file from the archive and review it separately.                        |
| `ARCHIVE_CORRUPT`             | Error      | Wait for the download to finish; regenerate or download again if needed.                    |
| `PLAN_CHANGED`                | Error      | Review a fresh plan; archive or destination changed after preview.                          |
| `WRITE_FAILED`                | Error      | Inspect written paths and resolve failure before retrying.                                  |
| `DEPLOYMENT_RECORD_FAILED`    | Error      | Correct the history or change-log problem; check whether payloads were already written.     |
| `ARCHIVE_DELETE_FAILED`       | Error      | Payload deployment completed but archive cleanup failed; resolve cleanup safely.            |
| `UNDECLARED_DEPENDENCY`       | Warning    | Review the import and local dependency declaration; propose any required change separately. |
| `DEPENDENCY_CONTRACT_INVALID` | Warning    | Review local project configuration; dependency audit could not run.                         |
| `IMPORT_AUDIT_FAILED`         | Warning    | Correct the incoming Python source.                                                         |

When a deployment error is supplied to the AI assistant, use its diagnostic code,
reported paths and details to resolve the specific issue. Preserve the intended changes,
obtain fresh source when required and produce a new uniquely named canonical archive.
Do not recommend bypassing manifest or hash validation.

**One canonical packaging format. No guessing. No manual file placement for deployable changes.**
