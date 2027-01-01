# Backup, Restore, Key Rotation, and Migration Runbook

This guide covers cold backups, clean restores, rollback, interrupted-job recovery, dummy-verified key rotation, account persistence, legacy host (`Hauth`) bindings, and remaining migration caveats for the Blood implementation of Ownfoil (`ownfoil`).

The rehearsal in `tests/backup.py` uses temporary directories, synthetic state and disabled discovery. Adapt the paths below to your deployment. For Compose, stop the service and back up the mounted volumes, not similarly named host folders.

## 1. Persisted State Inventory

Keep backups and state directories (`data/`, `config/`) **outside** configured library roots (`library/`, etc.).

| Path | Owner | Sensitivity / Mode | Purpose & Backup Policy |
|---|---|---|---|
| `data/blood-files.json` | Blood | Standard | Version 2 file index (`id`, root, relative path, inode/mtime metadata, `next_id`). **Required** to preserve stable file IDs across restarts and restores. Earlier milestone 1 builds cannot read schema version 2. |
| `data/blood-users.json` | Blood | **Secret** (`0600`) | Local accounts created via `/api/user/signup` (PHC scrypt `ln=15, r=8, p=1`, never plaintext). **Required**. Startup tightens group/other bits back to `0600` and fails closed on symlinks or corrupt JSON. |
| `data/blood-settings.json` | Blood | Standard | Persisted `/admin/settings` overrides (shop, clients, roots, watcher, management, TitleDB locale, `local_media`). **Required**. Takes precedence over `config/settings.yaml`; never serializes `hauth`, `clientCertKey`, or key contents. |
| `data/blood-tasks.json` | Blood | Standard | Durable job log (max 100 entries), legacy migration marker, and TitleDB refresh status. **Required** to retain task history and resume queued scans. |
| `data/blood-titledb.json` | Blood | Standard | Offline cached TitleDB base dataset imported from `titledb.json`/`.zst`/`.zip`. **Recommended** (regenerable offline if source feed is backed up). |
| `data/blood-titledb-overrides.json` | Blood | Standard | Administrator title metadata overrides (`/api/titledb/{id}` or GraphQL `setTitleOverride`). **Required** if overrides are used. |
| `data/blood-uid` | Blood | Standard | Fallback generated server UID used when `server.uid` is absent from `settings.yaml`. **Required** to keep client-visible shop identity stable. |
| `data/blood-<client>-<sha256(host)>.hauth` | Blood | **Access control** | Per-host, per-client (`tinfoil` or `cyberfoil`) SHA-256 hex digest of bound `Hauth` header. **Required** to avoid breaking bound console clients on restore. |
| `config/keys.txt` | Blood / Operator | **Secret** (`0600`, dir `0700`) | Uploaded console keys destination. **Required** if key validation/status is used; store encrypted in off-host backups. |
| `data/media/` | Blood | Standard | Optional local JPEG artwork cache (bounded to 512 MiB / 65,536 files). Optional in backups if artwork can be re-populated. |
| `config/settings.yaml`, `data/ownfoil.db` | Legacy Rust | Read-only in Blood | Legacy configuration and SQLite snapshot (IDs, users, tasks, native download tokens). Blood leaves both **byte-identical**. Back them up if you rely on legacy SQLite users, imported download tokens, or need a Rust rollback path. |
| `data/titledb.json` (and `versions.*`, `cnmts.json`, `languages.json`) | Operator | Standard | Offline TitleDB feed inputs read during refresh. **Recommended** for offline deployments. |

## 2. Cold Backup and Restore Procedure

Always stop `ownfoil` cleanly before archiving state so `blood-files.json`, `blood-tasks.json`, `blood-settings.json`, `blood-users.json`, and `blood-*.hauth` come from a single consistent point in time.

### Cold backup

Run this from the server working directory after shutdown. Choose a private, existing backup directory outside the library and state directories. The archive contains credentials. Protect it with encryption and restrict access. Back up the library, external authentication files and deployment configuration separately.

```sh
set -eu
umask 077
backup_dir=/path/to/private/backups
archive="ownfoil-state-$(date -u +%Y%m%dT%H%M%SZ).tar.gz"
tar --numeric-owner -czf "$backup_dir/$archive" config data
(cd "$backup_dir" && sha256sum "$archive" > "$archive.sha256")
```

Include the entire data directory, including SQLite WAL files when present. If the config directory has never been created, omit it from the command.

### Restore and rollback

Select a trusted archive, verify its checksum and extract into a new private directory. Preserve the existing working directory until validation passes. Use the same user as the service.

```sh
set -eu
umask 077
backup_dir=/path/to/private/backups
archive=ownfoil-state-20270101T120000Z.tar.gz
(cd "$backup_dir" && sha256sum -c "$archive.sha256")
restore=$(mktemp -d)
tar -xzpf "$backup_dir/$archive" -C "$restore"
printf 'Restored into %s\n' "$restore"
```

Restore the library at the original paths or explicitly configure the replacement paths. Start the server from the restored directory with discovery disabled. Confirm the file count, IDs, downloaded bytes, local login, settings, TitleDB overrides and client bindings. Check that the keys file and local users file have mode 0600 when present. Keep the prior volumes available for rollback. Avoid merging two sets of state files because stale host bindings or account records can remain active.

### Rollback to legacy `ownfoil-rs`

Blood opens `config/settings.yaml` and `data/ownfoil.db` read-only and leaves both byte-identical.

- **One-way caveat**: Changes made while running Blood (`blood-settings.json`, `blood-users.json`, `blood-files.json`, `blood-tasks.json`, `blood-titledb*.json`, `blood-*.hauth`) **do not sync back** to `settings.yaml` or `ownfoil.db`.
- Rolling back to `ownfoil-rs` restores the pre-Blood SQLite/YAML state; remove or archive `data/blood-*` if you want a clean legacy directory. Any local users, settings edits, file IDs for newly added files, or `Hauth` bindings created exclusively in Blood will not exist in `ownfoil-rs`.

## 3. Key Rotation (`config/keys.txt`)

`POST /api/upload` manages `config/keys.txt` with strict containment:
- Creates the immediate key directory with mode `0700` (when absent) and atomically writes `config/keys.txt` with mode `0600`.
- Rejects symlinks on the target file or immediate parent directory, traversal filenames, non-`.txt`/`.keys` extensions, payloads over 1 MiB, and multipart requests over 2 MiB.
- **Change detection**: Uploading a valid key file with changed effective key entries durably queues a `scan_library` job (`trigger: "keys_upload"`) in `data/blood-tasks.json`. Re-uploading an equivalent file (differing only in comments, whitespace, or hex case) leaves the queue unchanged. Corrupt uploads return `valid_keys: false` and do not queue a rescan.
- **Redaction**: Responses, `/api/settings`, and `blood-tasks.json` mask invalid diagnostic labels (e.g. `line_N`) and redact common secret patterns so raw key hex is not persisted into task logs or API output. Transient in-memory copies are not zeroized.
- **Scope limit**: Current format workers operate on plaintext fixtures without consulting `keys.txt`.
- **Rotation & rollback**: Take a cold backup before rotating keys. To roll back a rotation, either upload the previous key file via `POST /api/upload` (which queues a rescan) or restore `config/keys.txt` (`0600`) from the backup while stopped.

## 4. Account Persistence and Basic Authentication Load

- **Local accounts**: Persisted in `data/blood-users.json` (`0600`) using PHC scrypt (`ln=15, r=8, p=1`, ~32 MiB working memory per verification). Corrupt JSON, invalid hashes, duplicate names/IDs, external-range IDs (`>= 2^32`), or symlinks fail closed on startup without modifying the file.
- **Bootstrap caveat with legacy SQLite**: First-admin browser bootstrap (`/login` → `/api/user/signup`) is enabled **only** when no auth file/env users exist, `blood-users.json` is empty, **and `data/ownfoil.db` does not exist**. When migrating from SQLite, sign in using a migrated SQLite admin account (or temporarily supply `USER_ADMIN_NAME`/`USER_ADMIN_PASSWORD`) to manage local users.
- **External vs local users**: SQLite, `auth.toml`, and env users remain managed at their source (IDs `>= 2^32`) and cannot be deleted via `/api/user`. Last-admin protection prevents deleting the sole remaining admin account.
- **Sessions**: Browser sessions are in-memory (default TTL 24h, `OWNFOIL_SESSION_TTL_SECONDS` 1..31536000) and are invalidated on server restart or user deletion.

Basic authentication for scrypt accounts allows a burst of five failures per user and replenishes one attempt every two seconds. Excess failures return HTTP 429 with `Retry-After`. The form login limiter is separate. The server keeps keyed tags in memory for up to five minutes for verified credentials and five seconds for recent failures. A previously verified password can still work during throttling. After restart or cache expiry, a legitimate user may have to wait for a refill. Use TLS and rate limiting at the reverse proxy for additional protection, including accounts configured with plaintext passwords.

## 5. Settings Precedence and Remaining Migration Caveats

Startup merges settings in order:
1. CLI flags / explicit startup env overrides (`OWNFOIL_PUBLIC` / `AEROFOIL_PUBLIC`, `OWNFOIL_DISCOVERY`, `OWNFOIL_AUTO_REFRESH`, `OWNFOIL_FETCH_MEDIA`, `OWNFOIL_SESSION_TTL_SECONDS`).
2. `data/blood-settings.json` (administrator edits saved via `/api/settings/*`). Note: explicit `OWNFOIL_PUBLIC` and `OWNFOIL_DISCOVERY` env vars override `blood-settings.json` at runtime **without mutating** `blood-settings.json`.
3. `data/settings.toml` → `config.toml` → `config/settings.yaml` → defaults.

**Supported YAML compatibility and remaining migration gaps** (verified in `tests/backup.py`):
- `local_media.enabled` in `config/settings.yaml` (block or inline `{enabled: ...}` mapping, default `true`, fail-closed on invalid values) is parsed by Blood's YAML reader. Persisted edits saved via `POST /api/settings/local_media` in `data/blood-settings.json` override the YAML value without modifying `settings.yaml`.
- Per-client legacy host `hauth` maps in `config/settings.yaml` (`shop.clients.tinfoil.hauth`, `shop.clients.cyberfoil.hauth`, and legacy flat `shop.hauth` mapped to `tinfoil` when `shop.clients.tinfoil.hauth` is absent) are loaded as per-host SHA-256 hex digests; see Section 6.
- `shop.clients.tinfoil.clientCertKey` and unknown YAML sections (e.g. `unknown.*`) are ignored by Blood and never written to `blood-settings.json` (original `settings.yaml` remains untouched).
- SQLite `media_assets` table migration is not implemented.
- Native download tokens imported from SQLite resolve only when the live file ID, root, relative path, and size still match; newly scanned Blood files use `/api/get_game/{id}`.

## 6. Legacy Host (`shop.host`) and `Hauth` Binding Behavior

When `shop.host` is non-empty (stripped of any `http://` or `https://` scheme prefix on save):
- Tinfoil and CyberFoil requests must send an exact matching `Host` header; mismatches return `"Incorrect URL referrer detected: <host>."`.
- Bindings are strictly scoped per client (`tinfoil` vs `cyberfoil`) and exact `Host` value; a binding for one client or host never authorizes another client or host.
- **Verification precedence**:
  1. **Persisted Blood override (`data/blood-<tinfoil|cyberfoil>-<sha256(host)>.hauth`)**: if present, Blood verifies the incoming `Hauth` SHA-256 digest in constant time (`ct_eq`) against the stored 64-char hex digest. Symlinks, non-regular files, or unreadable `.hauth` files fail closed (`500`) rather than falling back to YAML.
  2. **Legacy YAML `hauth` (`config/settings.yaml`)**: if no Blood `.hauth` file exists for `(client, host)`, Blood checks the in-memory SHA-256 digest loaded from `shop.clients.<client>.hauth[host]` (or flat `shop.hauth[host]` for `tinfoil` when `shop.clients.tinfoil.hauth` is absent). Plaintext YAML `hauth` values are hashed on load, never retained in `Config`, never serialized to `/api/settings` or `blood-settings.json`, and verified read-only without creating a `.hauth` file.
  3. **First-bind rule (unbound host)**: only when neither a Blood `.hauth` file nor a legacy YAML entry exists for `(client, host)` does an **administrator authenticating with HTTP Basic auth** (no session cookie) sending a non-empty `Hauth` header create `data/blood-<client>-<sha256(host)>.hauth`. Non-admin shoppers do not bind a new host, but once bound (via Blood or legacy YAML), all clients — including admins — must present the matching `Hauth` or receive `"Incorrect Hauth for URL `<host>`."`.
- **Rotation and reset**:
  - To override a legacy YAML `Hauth` in Blood without editing `settings.yaml`, write the new 64-char lowercase SHA-256 hex digest to `data/blood-<client>-<sha256(host)>.hauth` (or change `shop.host` and re-bind via admin Basic auth).
  - To reset a Blood-only `Hauth`, stop `ownfoil`, remove `data/blood-<client>-<sha256(host)>.hauth`, restart, and re-bind with an admin Basic auth request (note: if a legacy YAML entry still exists for that host, removing the Blood file reverts to the YAML digest).

## 7. Interrupted Jobs, Crash Artifacts, and Journal Recovery

On every startup, `load_tasks` inspects `data/blood-tasks.json` (and, once, any legacy SQLite `tasks` table):

| Pre-restart / Legacy State | Post-restart State in Blood | Operator Action |
|---|---|---|
| `running` (`scan_library`, `titledb_refresh`, format job) | `interrupted` (`workerId: null`) | Inspect cause and re-queue if needed. For `titledb_refresh`, `last_refresh_ok` becomes `false` and `last_refresh_failed_at` is updated. |
| `queued` (`scan_library`, `titledb_refresh`) | Remains `queued` and **resumes automatically** | Wait for completion on `/admin/tasks`. |
| Legacy SQLite `pending` + `cancel_requested=1` | `cancelled` | None. |
| Legacy SQLite `pending` format or non-executable task (`compress_file`, `startup`, etc.) | `interrupted` | Re-submit manually if still desired. |
| Mid-conversion crash (`compress_file` / `decompress_file`) | Task marked `interrupted`; may leave hidden `.ownfoil-<hex>.tmp` or a newly linked sibling in the library folder | Hidden `.ownfoil-*.tmp` files are ignored by the scanner. Inspect and remove `.ownfoil-*.tmp` (and verify any published `.nsz`/`.nsp` sibling) before retrying. |
| Organizer crash with `.ownfoil-organizer-journal.json` where **both** source and destination exist | Organizer apply fails closed (`500`), preserves **both** files and retains the journal | Manually compare both files, remove the unwanted copy and `.ownfoil-organizer-journal.json`, then re-preview before applying. |

The rehearsal verified that corrupt `blood-users.json` and `blood-settings.json` files stop startup without overwriting the damaged files. Restore the damaged file from a verified cold backup.

## 8. Reproducing the Rehearsal

Run the offline rehearsal suite against the built `./ownfoil` binary (uses temporary directories, synthetic fixtures, dummy keys, and `OWNFOIL_DISCOVERY=false`):

```sh
python3 tests/backup.py
```

The script verifies:
1. Legacy SQLite + YAML import (leaving both byte-identical), YAML `local_media.enabled` + per-client host `hauth` enforcement, Blood override precedence, and `clientCertKey` secret redaction.
2. Local account creation (`0600`), role isolation, settings persistence, `OWNFOIL_PUBLIC` env precedence, and offline TitleDB refresh + overrides.
3. `shop.host` enforcement and per-client `blood-<client>-<sha256(host)>.hauth` binding.
4. Dummy key upload (`v1`), rotation (`v2`), normalized duplicate suppression, `0600`/`0700` permissions, and secret redaction across responses and state files.
5. Cold tar.gz backup creation and manifest/mode verification.
6. Crash-interrupted job recovery (`scan_library`, `titledb_refresh`, `compress_file`), queued scan resumption, orphan `.ownfoil-*.tmp` handling, and organizer conflict-journal preservation.
7. Post-backup drift, fail-closed startup rejection on corrupt `blood-settings.json` and `blood-users.json`, clean directory restore (including `0644` → `0600` tightening), in-place rollback, and legacy-only rollback verification.
8. Fallback `data/blood-uid` backup/restore and concurrent Basic Auth load vs form `/login` rate-limiting checks.
