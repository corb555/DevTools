# AI CODE DEPLOYMENT Specification

## 1. Purpose

This mechanism is designed to ease deployment of AI coding results into a user's project:

Deliver new and modified files in a ZIP archive that can be previewed, validated and deployed into 
an existing project utilizing a tool (chatgpt_update) instead of manual file placement. Prevent incorrect destination paths, accidental 
duplicate modules and replacement of newer local source with changes based on stale source.

## 2. Project layout and destination

chatgpt_update runs from the directory containing all the project folders. For example:

```text
PyCharm/
    chatgpt/
        history/                 # Created automatically on deployment
    GeoFramework/
    LandWeaver/
    LandWeaverServer/
    GeoRasterTools/
    GeoVectorTools/
    LiteBuild/
```

`chatgpt/` is the zipfile download directory. A repository is an existing 
project directory.

Each archive targets exactly one project. Verify the exact project name, spelling, capitalization 
and repository-relative destination paths from current source, a supplied archive, a directory 
listing or explicit user instructions. 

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
- Every payload file is stored under the exact repository name, followed by its repository-relative
path.
- Include only new and modified files and their necessary changed dependencies/tests. Do not include
unchanged source, entire repositories, caches or unrelated artifacts unless 
 requested as deployable changes.
- Use a fresh, unique archive filename for each revision. The filename is descriptive only; it 
does not determine routing.
- Multiple projects require separate deployment ZIPs.
- Prefer regular ZIP members without explicit directory entries. If directory entries are present,
include only necessary ancestor directories.

## 4. Deployment manifest

The manifest is a UTF-8 JSON object with exactly four top-level keys: `repository`, `title`,
`description`, and `files`. All four are required. No schema-version field or additional fields
are accepted by the current utility.

```json
{
  "repository": "GeoFramework",
  "title": "Improve YAML history cleanup",
  "description": "Refine configuration history handling and add a dedicated cleanup utility.",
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


| Field           | Requirement                                                                               |
|-----------------|-------------------------------------------------------------------------------------------|
| `repository`    | Exact name of one existing project directory; a single path component.                    |
| `title`         | Nonempty string, one line, no NUL characters. Used as the change-log entry heading. |
| `description`   | Nonempty string, no NUL characters. May contain multiple lines and Markdown. Used as the change-log entry body. |
| `files`         | Nonempty object mapping exact repository-relative POSIX paths to file declarations.       |
| `action`        | Exactly `add` or `replace`.                                                               |
| `source_sha256` | Required for `replace`; forbidden for `add`. Exactly 64 lowercase hexadecimal characters. |

Use a concise, descriptive title and a useful description of the actual changes, their purpose,
and any relevant behavior changes. Both must contain non-whitespace text. They are displayed in the
preview and persisted in deployment history and the project change log. Do not use placeholder text.
The example hash above is illustrative only; always generate real hashes from original bytes.

An `add` declaration contains only `action`. A `replace` declaration contains exactly `action` and 
`source_sha256`. Duplicate JSON keys and additional fields are invalid. Manifest paths do not 
repeat the repository name. The set of manifest entries must match the archive payload exactly: 
for each key `path`, there must be one member `repository/path`, and no undeclared payload files. The utility ignores safe macOS metadata members (top-level
`__MACOSX/` and members named `.DS_Store`); omit them from generated archives. Do not declare
them in the manifest. `docs/CHANGE_LOG.md` is reserved, case-insensitively, and must never be
a payload file; the utility maintains it automatically.

The protocol does not 
support deleting, renaming or moving files. Handle such changes explicitly outside this archive 
contract with the user's agreement.

## 5. Source freshness and hashes

For every replacement:

1. Obtain the actual current original source file from the user or a  current source archive.
2. Calculate SHA-256 from its exact bytes **before editing**. Preserve the original independently 
from the working copy.
3. Modify a separate copy and package the complete resulting file, not a diff.
4. Record the original hash as `source_sha256`.

Use raw bytes, not decoded text, reserialized YAML, normalized line endings, copied snippets or a 
reconstructed file. Do not hash the modified output as the original. Do not invent a hash, use a 
hash of a different file, or obtain a fresh hash for a stale implementation merely to make 
deployment pass.

Do not reconstruct a replacement module from memory. If the current source is unavailable or its 
freshness is uncertain, request the current file. A previous assistant-generated revision is 
suitable as a baseline only when its deployment/current status is established and its exact bytes 
are accessible. Do not disguise a replacement as `add` to avoid source verification.

Example using Python's standard library:

```python
from hashlib import sha256
from pathlib import Path

original = Path("original/yaml_configuration_history.py")
source_sha256 = sha256(original.read_bytes()).hexdigest()
```

At deployment, a differing replacement target must match this hash. A missing replacement target or 
an existing addition target with different bytes is an error. If the destination already equals 
the payload byte-for-byte, the engine reports `UNCHANGED`; this permits safe retries of previously 
written files. No Git commit, clean working tree or tracked-file status is required.

## 6. Path and archive requirements

Use forward-slash-separated relative paths with exact case. Do not include absolute paths, drive 
prefixes, backslashes, NUL characters, empty components, `.` or `..` components, or colons. Do not 
target `.git` at any level. Do not package symlinks or other nonregular payloads. Avoid duplicate 
names, case-conflicting paths, and file/directory conflicts. Existing destination parents and 
files must not be symlinks. New destination subdirectories are permitted when explicitly intended.

## 7. Required packaging verification

Before delivering a ZIP, the assistant must:

- Confirm each project and destination path, and classify each file as an addition or 
replacement.
- Confirm replacement hashes against the actual preserved original bytes.
- Review the modified files and include every necessary changed dependency.
- Validate all four required manifest fields, title and description constraints, and strict file
  declarations; reject extra fields and duplicate JSON keys.
- Validate exact one-to-one payload correspondence, including case and safe paths, and exclude
  the reserved change-log path and macOS metadata.
- Check ZIP integrity and use a fresh archive filename.

Generate the manifest programmatically from verified paths and original files rather than typing 
source hashes manually. If the deployment engine is available, validate the finished archive 
against a temporary project populated with the exact original source bytes using
`DeploymentEngine(root).preview(archive)`. The engine can be imported without PySide6 because Qt
imports are confined to the GUI. Review errors and warnings; do not claim a successful engine
validation unless it actually ran. This does not substitute for the user's local preview.

## 8. User deployment workflow

From the projects root, after downloading the archive into `chatgpt/`:

```bash
python chatgpt_update.py --zipdir chatgpt
```

Optional:

```bash
python chatgpt_update.py --zipdir chatgpt --ignore_warnings
```

`--zipdir` defaults to `chatgpt`; `--ignore_warnings` defaults to false. PySide6 is required for the GUI.

Select the archive, review the planned `ADD`, `REPLACE` and `UNCHANGED` actions and diagnostics, then click **Deploy Update**. More than six declared files triggers a warning. Warnings remain visible even when dialogs are suppressed. Errors cannot be bypassed. No payload or deployment metadata is written during preview. The ZIP directory must already exist;
the GUI lists regular, nonsymlink ZIP files directly within it and watches for directory changes.
Use **Refresh** to refresh the list manually.

Duplicate basename warnings are case-insensitive and cover incoming paths plus existing project
files. Duplicate Python filenames may be reported even when the deployment does not affect them;
other duplicate basenames are reported when affected. `__init__.py` and `__main__.py` are exempt.
The scan does not follow symlinks and excludes version-control directories, common caches and virtual
environments (including directories containing `pyvenv.cfg`). Warnings include existing copies'
size, modification time and SHA-256, whether copies are identical, and the newest paths. **Copy
Comparison** copies comparisons of existing copies (unified UTF-8 diffs where applicable), not a
comparison of incoming payloads against local source. The warning dialog supports Continue or Cancel;
`--ignore_warnings` suppresses this dialog, not the warning diagnostics.

The utility revalidates the approved plan, stages the payloads and rechecks targets before writing. Individual file replacements are atomic; multi-file deployment is not transactional. On a partial write failure, inspect the reported written paths before retrying. Identical already-deployed files can be skipped on a subsequent preview. After all payload actions succeed (including an all-UNCHANGED retry), the utility records deployment
history and updates the change log. Only after both metadata operations succeed does it recheck the
archive hash and attempt to delete the ZIP. Metadata or archive-deletion failures retain the archive
where possible; payload changes may already have been written. No automatic backup or Git rollback
is performed.

### 8.1 Deployment history and change log

The utility automatically creates or updates two metadata records; neither belongs in the ZIP payload.

- History receipt: `<zipdir>/history/<repository>/<archive_sha256>.json`. The deployment ID is the
  SHA-256 of the complete archive bytes, not its filename. The receipt includes `deployment_id`,
  `deployed_at` (local offset-aware ISO timestamp), `archive_name`, the full `manifest`, and
  `deployment_results` (each path, effective action and deployed payload SHA-256, under
  `path`, `action`, and `deployed_sha256`). An existing receipt is reused only after checking its
  deployment ID, manifest and path-to-payload-hash mapping.
- Change log: `<repository>/docs/CHANGE_LOG.md`. Created if absent. Entries use `## YYYY-MM-DD`
  date headings, `### <title>` headings and the description as Markdown. New entries are inserted
  at the start of the matching date section, or a new date section is inserted near the top.
  The date comes from the receipt. An HTML comment `<!-- deployment:<archive_sha256> -->`
  prevents duplicate entries for the same archive bytes.

Both metadata files are written atomically per file, not as a transaction with the payload or each
other. Preview checks metadata destination safety and reads an existing change log as UTF-8, but
full receipt consistency is checked during recording. If recording fails, fix the metadata problem
and retry the same archive; identical payloads become UNCHANGED and existing valid receipts and
change-log markers are reused. Repackaging changes the archive identity and is not the same retry.
Receipts are deployment records, not backups of original source. `files_written` counts only payload
files, not metadata writes.

## 9. Diagnostic contract

The console provides readable messages and a structured JSON report. Copy Diagnostics copies both. The JSON includes `archive`, `repository`, `diagnostics`, `files_written`, `written_paths`,
`history_path` and `changelog_path`; each diagnostic contains severity, code, message, path and details. Hash mismatches include expected and actual SHA-256 in details. Duplicate warnings include `matches`, `affected_paths`, `existing_paths`, `copies`,
`identical_contents` and `newest_paths`. Each copy includes `path`, `size`, `mtime_ns`, `modified_at`
and `sha256`. `identical_contents` is null when fewer than two existing copies can be compared.
The main window's Copy Diagnostics copies the full readable and JSON report; the warning dialog's
Copy Diagnostics copies only the warning diagnostics JSON array. Metadata paths are empty until the
corresponding operation succeeds.

| Code                       | Severity  | Meaning / corrective action                                                            |
|----------------------------|-----------|----------------------------------------------------------------------------------------|
| `MISSING_MANIFEST`         | Error     | Required root `deployment.json` is missing; regenerate using this specification.       |
| `INVALID_MANIFEST`         | Error     | Invalid JSON, schema, declarations or archive correspondence; regenerate.              |
| `SOURCE_HASH_MISMATCH`     | Error     | Obtain current destination source and reapply intended changes to it.                  |
| `REPLACE_TARGET_MISSING`   | Error     | Verify exact destination and obtain the current source; do not silently change to add. |
| `ADD_TARGET_EXISTS`        | Error     | Existing target differs from payload; investigate whether replacement was intended.    |
| `REPOSITORY_NOT_FOUND`     | Error     | Verify project directory and exact repository name.                                    |
| `REPOSITORY_SCAN_FAILED`   | Error     | Resolve filesystem scan failure.                                                       |
| `INVALID_DESTINATION_PATH` | Error     | Correct unsafe, conflicting or otherwise invalid archive/destination path.             |
| `ARCHIVE_CORRUPT`          | Error     | Archive cannot be read or verified; regenerate or download again.                      |
| `PLAN_CHANGED`             | Error     | Review a fresh plan; archive or destination changed after preview.                     |
| `WRITE_FAILED`             | Error     | Inspect written paths and resolve failure before retrying.                             |
| `DEPLOYMENT_RECORD_FAILED` | Error     | Metadata validation or recording failed. Correct history/change-log issues; if payloads were written, retry the same retained archive. |
| `ARCHIVE_DELETE_FAILED`    | Error     | Payload deployment and metadata recording completed but archive cleanup failed.                               |
| `DUPLICATE_BASENAME`       | Warning   | Review reported duplicate paths; never automatically delete or redirect a file.        |
| `FILE_COUNT_EXCEEDED`      | Warning   | More than six files; review intended scope.                                            |

When a deployment error is pasted into ChatGPT, use the diagnostic code and reported paths to 
resolve the specific issue. Preserve the intended changes, obtain fresh source when required, 
and produce a new uniquely named canonical archive. Do not recommend bypassing manifest or hash 
validation.

## 10. Standing instruction for coding assistants

For GeoSuite source-change deliveries intended for this utility, follow this document without 
requiring the user to repeat it. Deliver only the changed files in the canonical ZIP format, 
with a four-field manifest generated from verified destinations and exact original bytes, including
a meaningful title and description. Never package the automatically maintained change log or history
receipts. 

**One canonical packaging format. No guessing. No manual installs.**
