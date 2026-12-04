# ChatGPT Deployment Archive Specification

**Status:** Canonical — GeoSuite deployment contract  
**Applies to:** ChatGPT and other coding assistants preparing changes for `deploy_chatgpt.py` (v3).

## 1. Purpose

Deliver new and modified files in a ZIP archive that can be previewed, validated and deployed into an existing project without manual file placement. Prevent incorrect destination paths, accidental duplicate modules and replacement of newer local source with changes based on stale source.

The requirements in this document are mandatory. There is one archive format; do not introduce alternate layouts, compatibility aliases or fallback extraction behavior. Neither packaging nor deployment depends on Git.

## 2. Project layout and destination

The utility runs from the directory containing the projects. For example:

```text
PyCharm/
    deploy_chatgpt.py
    chatgpt/
        history/
    GeoFramework/
    LandWeaver/
    LandWeaverServer/
    GeoRasterTools/
    GeoVectorTools/
    LiteBuild/
```

`chatgpt/` is the download directory, not the destination repository. A repository is an existing project directory, whether or not it is under version control.

Each archive targets exactly one project. Verify the exact project name, spelling, capitalization and repository-relative destination paths from current source, a supplied archive, a directory listing or explicit user instructions. An uploaded standalone filename does not establish its destination directory. Do not guess paths from module names or prior conversations. If a required path cannot be established, ask for it before packaging.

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

- `deployment.json` is required at the ZIP root, outside the project directory.
- Every payload file is stored under the exact repository name, followed by its repository-relative path.
- Include only new and modified files and their necessary changed dependencies/tests. Do not include unchanged source, entire repositories, generated help files, caches or unrelated artifacts unless explicitly requested as deployable changes.
- Use a fresh, unique archive filename for each revision. The filename is descriptive only; it does not determine routing.
- Multiple projects require separate deployment ZIPs.
- Prefer regular ZIP members without explicit directory entries. If directory entries are present, include only necessary ancestor directories.

## 4. Deployment manifest

The manifest is a UTF-8 JSON object with exactly four top-level keys: `repository`, `title`, `description` and `files`. No schema-version field or additional metadata is accepted by the current utility. Archives missing title or description are invalid; regenerate them before deployment.

```json
{
  "repository": "GeoFramework",
  "title": "Implement configuration history retention",
  "description": "Protect active snapshots and compact older history by calendar date.",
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

The hash above is illustrative only. Never use a placeholder hash in a deliverable.

| Field | Requirement |
|---|---|
| `repository` | Exact name of one existing project directory; a single path component. |
| `title` | Mandatory nonempty single-line change summary. |
| `description` | Mandatory nonempty description of behavior, purpose and significant decisions; may span lines. |
| `files` | Nonempty object mapping exact repository-relative POSIX paths to file declarations. |
| `action` | Exactly `add` or `replace`. |
| `source_sha256` | Required for `replace`; forbidden for `add`. Exactly 64 lowercase hexadecimal characters. |

An `add` declaration contains only `action`. A `replace` declaration contains exactly `action` and `source_sha256`. Duplicate JSON keys and additional fields are invalid. Manifest paths do not repeat the repository name. The set of manifest entries must match the archive payload exactly: for each key `path`, there must be one member `repository/path`, and no undeclared payload files.

`unchanged` is a deployment-engine result, not a valid manifest action. The protocol does not support deleting, renaming or moving files. Handle such changes explicitly outside this archive contract with the user's agreement.

## 5. Source freshness and hashes

For every replacement:

1. Obtain the actual current original source file from the user or a verified current source archive.
2. Calculate SHA-256 from its exact bytes **before editing**. Preserve the original independently from the working copy.
3. Modify a separate copy and package the complete resulting file, not a diff.
4. Record the original hash as `source_sha256`.

Use raw bytes, not decoded text, reserialized YAML, normalized line endings, copied snippets or a reconstructed file. Do not hash the modified output as the original. Do not invent a hash, use a hash of a different file, or obtain a fresh hash for a stale implementation merely to make deployment pass.

Do not reconstruct a replacement module from memory. If the current source is unavailable or its freshness is uncertain, request the current file. A previous assistant-generated revision is suitable as a baseline only when its deployment/current status is established and its exact bytes are accessible. Do not disguise a replacement as `add` to avoid source verification.

Example using Python's standard library:

```python
from hashlib import sha256
from pathlib import Path

original = Path("original/yaml_configuration_history.py")
source_sha256 = sha256(original.read_bytes()).hexdigest()
```

At deployment, a differing replacement target must match this hash. A missing replacement target or an existing addition target with different bytes is an error. If the destination already equals the payload byte-for-byte, the engine reports `UNCHANGED`; this permits safe retries of previously written files. No Git commit, clean working tree or tracked-file status is required.

Hashes detect source mismatches; they do not prove that the new code is correct or that all dependencies are present. Test the changes and disclose verification limitations.

## 6. Path and archive requirements

Use forward-slash-separated relative paths with exact case. Do not include absolute paths, drive prefixes, backslashes, NUL characters, empty components, `.` or `..` components, or colons. Do not target `.git` at any level. Do not package symlinks or other nonregular payloads. Avoid duplicate names, case-conflicting paths, and file/directory conflicts. Existing destination parents and files must not be symlinks. New destination subdirectories are permitted when explicitly intended.

Avoid macOS metadata (`__MACOSX`, `.DS_Store`); the engine ignores ordinary instances of these artifacts, but they should not be shipped. Do not include a second manifest, enclosing download folder, unrelated README, or another project wrapper as an undeclared payload.

The utility scans the actual destination filesystem for duplicate basenames, including untracked files. It warns about duplicates affecting planned files and existing duplicate Python module names even if unrelated to the deployment. Scans exclude standard caches, version-control metadata, virtual environments and symlinks; common package entry points `__init__.py` and `__main__.py` are exempt from duplicate reporting. The utility does not select a canonical copy or repair paths automatically. Legitimate duplicate names may require user review.

## 7. Required packaging verification

Before delivering a ZIP, the assistant must:

- Confirm each project and destination path, and classify each file as a genuine addition or replacement.
- Confirm replacement hashes against the actual preserved original bytes.
- Review the modified files and include every necessary changed dependency.
- Validate the strict manifest structure and exact one-to-one payload correspondence, including case and safe paths.
- Reopen the final archive, check its integrity (for example, `ZipFile.testzip()`), and verify extracted payload bytes against the intended output files.
- Run appropriate compilation, regression tests and other relevant checks when feasible. Distinguish packaging validation from actual application testing; report missing dependencies or unavailable test environments.
- Verify the exact deliverable exists and provide a link to that file. Report any manual deployment steps, exclusions or known limitations.

Generate the manifest programmatically from verified paths and original files rather than typing source hashes manually. If the deployment engine is available, validate the finished archive against a temporary project populated with the exact original source bytes. This does not substitute for the user's local preview.

## 8. User deployment workflow

From the projects root, after downloading the archive into `chatgpt/`:

```bash
python deploy_chatgpt.py --zipdir chatgpt
```

Optional:

```bash
python deploy_chatgpt.py --zipdir chatgpt --ignore_warnings
```

`--zipdir` defaults to `chatgpt`; `--ignore_warnings` defaults to false. PySide6 is required for the GUI.

Select the archive, review the planned `ADD`, `REPLACE` and `UNCHANGED` actions and diagnostics, then click **Deploy**. More than six declared files triggers a warning. Warnings remain visible even when dialogs are suppressed. Errors cannot be bypassed. No payload is written during preview.

The utility revalidates the approved plan, stages the payloads and rechecks targets before writing. Individual file replacements are atomic; multi-file deployment is not transactional. On a partial write failure, inspect the reported written paths before retrying. Identical already-deployed files can be skipped on a subsequent preview. The ZIP is deleted only after payload deployment, receipt archival and change-log update succeed; otherwise it is retained where possible. No automatic backup or Git rollback is performed.

## 9. Diagnostic contract

The console provides readable messages and a structured JSON report. Copy Diagnostics copies both. The JSON includes archive, repository, diagnostics, files_written and written_paths; each diagnostic contains severity, code, message, path and details. Hash mismatches include expected and actual SHA-256 in details. Duplicate warnings include matching and affected paths, existing file sizes, local modification timestamps, SHA-256 hashes, newest paths and byte-identity status. Copy Comparison copies unified text diffs of existing copies (first sorted path versus each other path); non-UTF-8 files are reported without text diffs.

| Code | Severity | Meaning / corrective action |
|---|---|---|
| `MISSING_MANIFEST` | Error | Required root `deployment.json` is missing; regenerate using this specification. |
| `INVALID_MANIFEST` | Error | Invalid JSON, schema, declarations or archive correspondence; regenerate. |
| `SOURCE_HASH_MISMATCH` | Error | Obtain current destination source and reapply intended changes to it. |
| `REPLACE_TARGET_MISSING` | Error | Verify exact destination and obtain the current source; do not silently change to add. |
| `ADD_TARGET_EXISTS` | Error | Existing target differs from payload; investigate whether replacement was intended. |
| `REPOSITORY_NOT_FOUND` | Error | Verify project directory and exact repository name. |
| `REPOSITORY_SCAN_FAILED` | Error | Resolve filesystem scan failure. |
| `INVALID_DESTINATION_PATH` | Error | Correct unsafe, conflicting or otherwise invalid archive/destination path. |
| `ARCHIVE_CORRUPT` | Error | Archive cannot be read or verified; regenerate or download again. |
| `PLAN_CHANGED` | Error | Review a fresh plan; archive or destination changed after preview. |
| `WRITE_FAILED` | Error | Inspect written paths and resolve failure before retrying. |
| `DEPLOYMENT_RECORD_FAILED` | Error | Receipt or change-log validation/write failed; resolve the problem and retry the retained ZIP. |
| `ARCHIVE_DELETE_FAILED` | Error | Payload deployment completed but archive cleanup failed. |
| `DUPLICATE_BASENAME` | Warning | Review reported duplicate paths; never automatically delete or redirect a file. |
| `FILE_COUNT_EXCEEDED` | Warning | More than six files; review intended scope. |

When a deployment error is pasted into ChatGPT, use the diagnostic code and reported paths to resolve the specific issue. Preserve the intended changes, obtain fresh source when required, and produce a new uniquely named canonical archive. Do not recommend bypassing manifest or hash validation.

## 10. Deployment records and project change logs

After all payload files are successfully written or verified identical, the utility writes a receipt to `<zipdir>/history/<repository>/<deployment_id>.json`. `deployment_id` is the SHA-256 of the complete ZIP. The receipt contains `deployment_id`, `deployed_at` (offset-aware ISO timestamp), `archive_name`, `manifest` (original manifest), and `deployment_results` (one object per payload with `path`, actual `action` and `deployed_sha256`). This is a deployment result, not an input manifest. Keep receipts indefinitely; Git is not needed for archival.

The utility creates or updates `docs/CHANGE_LOG.md` in the project using the receipt date, title and description. New entries appear first in their date group, and existing entries are preserved. A hidden Markdown deployment-ID comment prevents duplicate entries on retries. The change log is utility-owned: never include it in a deployment payload. The receipt and change log use atomic individual writes, not a multi-file transaction. If either operation fails, the ZIP remains available for retry. A receipt may exist before the change-log update completes; a retry reuses it and finishes the missing step. Identical archives use the same receipt; a differently packaged ZIP is a separate deployment. A partially written payload retry may report previously written files as unchanged.

The future Git utility may use receipts and deployed hashes to generate commit messages and include the change log. Manual edits and deletions are not automatically documented by deployment. No automatic Git operations occur here.

## 11. Standing instruction for coding assistants

For GeoSuite source-change deliveries intended for this utility, follow this document without requiring the user to repeat it. Deliver only the changed files in the canonical ZIP format, with a manifest generated from verified destinations and exact original bytes, including an accurate title and description. Keep production code free of migration routines and compatibility aliases unless explicitly directed otherwise. Separate standalone migration tools from production changes. Never trade source freshness or destination certainty for convenience.

**One canonical packaging format. No guessing. No Git dependency.**
