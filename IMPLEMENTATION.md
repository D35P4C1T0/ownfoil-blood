# Ownfoil in Blood

Target [ownfoil-rs 0.4.2](https://github.com/D35P4C1T0/ownfoil-rs/tree/fadb733d1b6723d75b562579c9a7ce44d05ad01d). Treat its tests, serialized responses and migration fixtures as the compatibility contract. Pin Blood 0.0.28 until all gates pass on a new release. Use the toolchain's share/skill/SKILL.md before editing.

## How to run the work

GPT-6.3 Astra Medium owns integration, the manifest, shared contracts, HTTP dispatch, acceptance tests, release notes and go/no-go decisions. Use four T3 subthreads on Gemini Neon High. Assign A and B to the first account and C and D to the second. Keep each assignment on its account across milestones. Share the checkout with exclusive file ownership. Each agent can run an isolated temporary Blood package with copies of the agreed types. Only the lead changes shared definitions and runs the integrated build. With one agent, execute the same columns A through D in order then run the lead's gate.

At kickoff the lead records the upstream commit, fixtures, function signatures and file ownership. Each subthread returns changed paths, commands, results, unresolved differences and any proposed contract changes. Bring incompatible changes to the lead before editing a shared interface. The lead reviews diffs, resolves overlaps, runs the gate, and records remaining failures before scheduling dependent work. Independent work may proceed with fixture inputs.

| Milestone | A · catalog | B · protocols | C · delivery | D · state and access | Lead acceptance gate |
|---|---|---|---|---|---|
| 0 · Reproducible build | Inventory scanner fixtures | Capture response shapes | Inspect static-file API | Map flags and auth | Install compiler, lock deps, preserve MIT notice, compile and run a test |
| 1 · Local shop | Recursive multi-root scan, filename identification, versions | Shop, search, sections, titles | Path and ID downloads, ranges | CLI, env, private shop | Start binary on loopback with synthetic files. Check health, auth failures, JSON, HEAD, partial and full downloads, traversal rejection |
| 2 · Persistent library | Incremental reconciliation and stable IDs | Native handshake and UDP discovery | Large concurrent transfers and cancellation | SQLite migrations, YAML, legacy settings | Upgrade a disposable legacy volume twice. Compare IDs after renames, deletes, rescan, restart. Check bounded RSS and byte equality on a sparse multi-GiB file |
| 3 · Administration | Library edits, watcher, preview and cleanup | Browser templates, theme and setup | Upload limits, task events, WebSocket and SSE | Bootstrap, password hashes, sessions, roles, origin checks, rate limits | Exercise first run through logout. Test private/public access per route, session expiry, last-admin protection, upload containment and task cancellation |
| 4 · Enrichment | TitleDB import, refresh, overrides, completeness | Dynamic GraphQL contract and Sphaira search/detail/install | Artwork cache, resizing and eviction | Scheduled jobs, progress and statistics | Replay upstream GraphQL and native fixtures, test offline cache and failed refresh rollback, compare browser flows |
| 5 · Formats and clients | Multi-content metadata and archive inventory | Client negotiation and encrypted shop interoperability | Compression, decompression and verification of authorized fixtures | Key handling, redaction and job isolation | Compare supported round trips, reject corrupt inputs, avoid exposing secrets. Track unavailable format support explicitly |
| 6 · Release | Scan benchmark | Response benchmark | Throughput, memory and packaging | Backup and migration rehearsal | Run validation matrix, container smoke tests and rollback. Publish parity table by endpoint, tested platforms and known differences |

## Verification and performance

Run blood check, blood test, blood lint and blood build at each integration gate. Use a clean checkout and the locked dependencies for the release gate. Compare against the Rust binary on separate copies of the same synthetic library and configuration. Compare status, relevant headers, normalized JSON, ordering, response bytes and state after restart. Never point destructive tests at a live library. Include empty roots, nested paths, duplicate names, invalid UTF-8, symlinks, stale IDs, bad ranges and interrupted writes.

Benchmark cold and warm scans of 1k and 100k files, repeated section/search calls and parallel range reads. Record CPU, build flags, fixture seed, peak RSS, median and p95 over repeated trials. Cache only catalog-derived data with explicit invalidation on catalog or settings changes. Accept an optimization only with unchanged fixture output and a measured improvement. No speedup is assumed.

## Milestone 6 checkpoint · 2027-01-01

Milestone 5 is on main at 6a0fd3f. Milestone 6 produced an evaluation package and a [release matrix](docs/release.md). Production sign-off is on hold. Read [README.md](README.md) for installation and [docs/backup.md](docs/backup.md) for rollback.

### Reproduce this checkpoint

Use Linux x86-64, Clang 16+, OpenSSL development headers, Git, Blood 0.0.28, Python 3 and Node 26 with built-in Zstandard support. The small openssl.c bridge calls libcrypto for the Tinfoil envelope. The HTTP server, scanner, configuration, authentication, SQLite reader integration and protocol logic are Blood. The UDP test needs loopback port 8465 available. The transfer test reads a sparse file larger than 4 GiB and uses Linux /proc.

```sh
export PATH="$HOME/.blood/bin:$PATH"
blood pkg fetch
blood check
blood test
blood lint
blood build
python3 tests/smoke.py
python3 tests/accounts.py
python3 tests/throttle.py
python3 tests/administration.py
python3 tests/browser.py
python3 tests/management.py
python3 tests/organize.py
python3 tests/cancellation.py
python3 tests/uploads.py
python3 tests/formats.py
python3 tests/realtime.py
python3 tests/events.py
python3 tests/legacy.py
python3 tests/reconcile.py
python3 tests/discovery.py
python3 tests/transfers.py
node tests/shop.mjs
python3 tests/titledb.py
python3 tests/enrichment.py
python3 tests/graphql.py
python3 tests/media.py
python3 tests/scheduler.py
```

Run the scripts sequentially so they can share the discovery port. The legacy script deliberately starts one invalid database and expects a startup I/O error with no published index.

For differential and upgrade tests, prepare the pinned Rust binary once. These commands assume an empty .local/ownfoil-rs and Cargo on PATH. The debug build was tested with Rust 1.97.0.

```sh
git clone https://github.com/D35P4C1T0/ownfoil-rs.git .local/ownfoil-rs
git -C .local/ownfoil-rs checkout --detach fadb733d1b6723d75b562579c9a7ce44d05ad01d
(cd .local/ownfoil-rs && CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0 cargo build --locked -j 3)
python3 tests/differential.py --save .local/compare
python3 tests/admin_differential.py
python3 tests/upgrade.py
python3 tests/graph_pages.py
python3 tests/graph_differential.py --save .local/graph
python3 tests/formats.py --rust
```

For a local trial, create a private working directory and a library folder. Run `OWNFOIL_INSECURE_ADMIN_COOKIE=true /path/to/ownfoil --bind 127.0.0.1:8465 -l ./library` there and open http://127.0.0.1:8465/login to create the first administrator. Keep the cookie override limited to plain HTTP on loopback. Keep library and state directories trusted and separate. Use disposable copies of existing configurations and databases. The pre-alpha server lacks production hardening.

### Administration and operations

- Use /admin/settings to edit shop visibility and identity, discovery, libraries, watcher polling and organizer templates. Changes go to data/blood-settings.json. Blood leaves Rust YAML untouched. Back up this file alongside the index, local users and data/blood-tasks.json. Explicit public and discovery environment values take precedence on startup. Library edits persist their root list, including across restarts. Store files and backups outside the library.
- Changes to organization settings alone never move or delete files. Review the move preview and use **Apply saved settings** to run the organizer. The Blood extension POST /api/library/organize/apply requires a JSON body with confirm set to true. If deletion is enabled, confirm_delete must also be true. Cleanup excludes malformed archive tables, multi-content bundles and identified files whose member metadata conflicts with the filename. Opaque files still rely on filename identification. An intact table provides no assurance of payload integrity. Keep deletion off unless the replacements are verified. Journal recovery preserves both files and stops for inspection if both source and destination exist.
- Use /admin/tasks for queued scans. POST /api/tasks/scan, GET /api/tasks and POST /api/tasks/{id}/cancel are Blood extensions. The existing POST /api/library/scan remains synchronous. The log retains at most 100 jobs. Running jobs are marked interrupted on restart and queued jobs resume. Cancellation checks the directory walk and prevents publication. A completed scan cannot be cancelled. Linux uses inotify plus periodic reconciliation. Polling provides a fallback.
- WebSocket routes /ws/realtime and /api/ws deliver task snapshots and changes. The tasks page also polls. The SSE endpoint /api/settings/titledb/progress accepts subscriptions and currently relays task updates. Refresh jobs publish progress lines there. GET /api/activity provides statistics, tasks and worker status for administrators. WebSocket upgrades were tested on HTTP/1.1 loopback. Native TLS upgrades are unsupported by the current Blood HTTP exchange. Recheck reverse proxy behavior before deployment.
- Session TTL defaults to 24 hours. OWNFOIL_SESSION_TTL_SECONDS accepts 1 through 31536000. Rate limits guard form login, signup and user administration. Failed Basic authentication for scrypt accounts is limited per user. General routes still need throttling. The HTTP exchange does not expose a trusted peer IP. No forwarded client IP is trusted. The keys upload accepts a single .txt or .keys payload up to 1 MiB within a 2 MiB request, writes only the configured destination with mode 0600 and reports key status. Adding or changing valid keys queues a full rescan. Repeating the same effective entries leaves the queue unchanged. Format workers operate on plaintext fixtures without consulting keys.

### Enrichment and native queries

- Put a UTF-8 title map in `data/titledb.json` before first startup. Each key is a 16-digit hexadecimal title ID. For example, `{"0100000000010000":{"name":"Demo","publisher":"Example"}}` supplies one name. Optional `versions.json`, `versions.txt`, `cnmts.json` and `languages.json` live in `data/titledb/` or `data/`. Blood stores its cache and overrides separately in `blood-titledb.json` and `blood-titledb-overrides.json`. Back up these files with the other Blood state.
- Save the region and language under Settings and select **Refresh TitleDB**. The Blood extension POST `/api/settings/titledb/refresh` takes an empty JSON object and returns a job ID. Watch Tasks for completion. An administrator can POST a JSON object to `/api/titledb/{id}` to replace the custom record or DELETE it to remove the override. GET returns the merged record for authenticated shoppers or a public shop. Preview organization again after metadata changes.
- Refresh searches the data directory for `titledb.json`, `titledb.json.zst`, `titledb.zip` and finally `titledb/titles.US.en.json` with the configured locale substituted. ZIP entries must be named `titles.US.en.json` or `US.en.json` at archive root. The input and decoded title limits for refresh are 128 MiB. Without local input, the worker invokes `/usr/bin/curl` for the operator-configured HTTPS source. A release base ending in `/releases/download/titledb` gets the regional Zstandard filename appended. Use trusted configuration and restrict outbound network access. Automatic checks require `OWNFOIL_AUTO_REFRESH=true` and use the configured TitleDB interval. Keep this off for offline installations.
- Native artwork requests use `/api/media/{title}/{kind}/{position}/{size}/{hash}`. Administrators can inspect `/api/settings/local_media/usage`. Local JPEG ingestion has a 16 MiB input limit and evicts to a 512 MiB or 65,536-file cache budget. Set `OWNFOIL_FETCH_MEDIA=true` to queue missing native artwork from the allowed Nintendo and Nintendo Life HTTPS origins. The first request can receive a redirect or a miss while the worker fills the cache. Other formats remain remote. Live upstream downloads and SQLite media asset migration remain unverified.
- GET and POST `/api/graphql` handle query documents. Bare GET serves GraphiQL, which requires external browser assets. Mutations require administrator access and same-origin POST. The live handler supports whole-library and selected-root scans, file jobs, TitleDB refresh, task cancellation, failed-task dismissal and title overrides. Pass a configured root to `scanLibrary(path: ...)` to leave the other roots alone.
- With a nonempty shop host, use the exact Host header for Tinfoil and CyberFoil. An administrator using Basic authentication can bind the client's first nonempty Hauth. Blood stores SHA-256 digests in per-host, per-client `blood-*.hauth` files. Include them in backups. Existing per-client YAML bindings apply when there is no Blood override. Flat shop.hauth applies to Tinfoil only.

### Milestone 4 validation scope

- Blood check and build succeeded. All 184 Blood tests passed. Lint reported 18 tested public functions unreachable from production and two suggestions to derive Copy.
- All 211 live comparisons matched on the migrated library. The three fixture suites cover 126 GraphQL cases, 68 Sphaira 2.5 cases and 17 native queries. The replay verifies the returned install URLs with full, ranged and unauthorized requests.

- The replay uses the pinned Rust executable and a synthetic library with two base games and an update. It copies the SQLite state after startup tasks finish, preserving IDs, download tokens and task history. Two imported accounts isolate shop and administrator permissions. A third has both permissions. The test compares HTTP status, media type and parsed JSON including array order for each upstream document. It also checks authentication, complete downloads and byte ranges using the returned native install URLs.
- This is a migration comparison. Independent fresh scans may assign different IDs and create different jobs. The reference project's mocked database includes additional metadata and multiple contents per file. A successful replay on these three files establishes compatibility only for the tested state.
- Blood resolves imported download tokens only for a matching live file ID, root, relative path and size. Native links for newly scanned Blood files use the ID route. Imported app identifiers are reused when available. Blood preserves scan input paths for imported tasks and omits unrelated input fields.
- Offline tests cover JSON, Zstandard and ZIP publication, an invalid feed, empty refreshes, overrides, version availability, restart, scheduled execution, and metadata-aware organization. The browser harness covers safe text rendering, metadata controls and worker activity. Test larger title feeds before deployment. GraphQL builds data for the catalog during a request, and large metadata operations can block other readers.

### Gate results and limits

- The administration comparison matched 29 checks against Rust for redirects, sessions, authorization, settings and library paths. Additional HTTP tests covered setup through logout, private and public role checks, expiration, last-admin protection, upload limits, live discovery, organizer confirmation and cancellation during a 12,000-file scan. The WebSocket test received scan events and verified disconnection on logout and expiry. Browser tests render the actual templates and exercise JavaScript with a Node DOM harness.

- The scanner reads legacy slot arrays and writes a versioned index with an increasing ID counter. Exact paths take priority. Filesystem identity supports renames and moves across roots during a full scan. Missing or unexpectedly empty roots retain recoverable entries. Copying to a new inode can produce a new ID. Periodic and selected-root scans run outside the HTTP loop and serialize index writes. A failed scan keeps the previous catalog. The scanner still walks the selected trees.
- The Rust → Blood → Blood → Rust test used the original generated account, UID and file ID. Blood left SQLite and YAML byte-identical. Two SQLite layouts also passed with committed changes in an active WAL. External accounts stay managed at their source. Blood writes blood-files.json, blood-users.json and a fallback blood-uid in the data directory. Back these up before switching builds. The earlier Blood build cannot read the version 2 index. Changes made in Blood do not sync back to Rust.
- All 38 HTTP fixtures matched on a synthetic, single-title public shop after checking each version string separately (Rust 0.4.2, Blood 0.1.0). Coverage includes catalog, search, sections, titles, OPTIONS, Sphaira, ID and path downloads, partial HEAD and malformed ranges. Loopback UDP tests cover identity, private and public modes, disabled discovery and client settings. The encrypted shop round-tripped with an independent Node client.
- A 4,294,967,467-byte sparse download matched byte for byte with three concurrent ranges and a scan. Twelve disconnects left no open download descriptors. Peak server RSS on the milestone 4 build was 12,492 KiB. Large GETs use HTTP/1.1 chunked transfer above 64 KiB. Rust sends a known length. HEAD reports the length. The Blood router rejects some traversal paths before the handler. Keep intermediate directories protected from untrusted writers during downloads.
- Interactive browsers, physical Switch clients, containers and other architectures still need testing. Docker daemon access was denied locally.

### Performance

`python3 tests/bench.py ./ownfoil` ran 25 warm loopback requests per route against 1,000 deterministic synthetic files on an Intel Xeon E5-2680 v4. Both binaries used `blood build`. Response hashes matched milestone 1 (272b031). The catalog, titles and default sections cache up to 8 MiB each and are invalidated when the catalog changes. Search remains uncached. These are local observations. Rust performance, cold scans and 100k-file workloads remain unmeasured.

| Route | M1 median / p95 (ms) | M2 median / p95 (ms) |
|---|---:|---:|
| /api/catalog | 2.50 / 2.95 | 0.82 / 1.36 |
| /api/shop/sections | 4.20 / 4.67 | 0.77 / 0.91 |
| /api/titles | 2.40 / 3.54 | 0.52 / 0.77 |
| /api/search?q=0002 | 0.91 / 1.40 | 0.97 / 1.47 |

### Milestone 5 formats and clients

The lead coordinated shared types, HTTP dispatch, durable jobs and integration against 4aa621c and the pinned Rust revision. A covered scanner inventory, cleanup and coverage. B covered client negotiation and GraphQL file links. C implemented the codec. D covered key storage, redaction and change detection. Each scanned Game holds an archive_invalid flag and a list of ArchiveApp records with title ID, version and kind. The codec entry point is `format_transform(input: [u8], action: str) -> Option<Vec<u8>>`.

- Inventory reads PFS0 and HFS0 tables and one level of named XCI partitions. Each table allows up to 100,000 members and 16 MiB of names. Named NCA and NCZ members with standalone 16-digit title IDs supply app identity. Repeated title and version pairs collapse into one app. The primary identity prefers base, then update, then DLC. One file can link to multiple apps. Shop filters list bundles under /multi. Catalog sections use the primary kind.
- Administrators can use **Check archive**, **Compress** or **Decompress** on /admin, or submit the GraphQL mutations `verifyFile`, `compressFile` and `decompressFile` with a fileId. Check the task result on /admin/tasks. The worker serializes library writes, checks file identity, length and modification time, and checks for cancellation before publication. Conversion writes a private temporary file and uses a hard link to publish a sibling without replacing any destination. The source remains in place. Move the original aside before converting back in the same folder. Filesystems without hard links cannot publish a conversion.
- Supported conversions use plaintext NCA members in PFS0 NSP archives and solid Zstandard NCZ members in NSZ archives. Both input and reconstructed output must fit within 64 MiB each. Processing is in memory. A round trip preserves supported member bytes and rebuilds the table, so padding may change. Verification checks archive structure, declared lengths and supported compression. It does not authenticate content, check signatures or certify a file as VALID. GraphQL verificationStatus remains UNVERIFIED.
- Unsupported work includes encrypted content, rights-managed archives, block NCZ, dictionary frames, XCI/XCZ conversion, CNMT and Control metadata extraction, streaming large conversions and automatic format processing after import. A recognized archive with hash-only member names still relies on outer filename metadata. Format workers share the server process. A crash can leave a hidden temporary file or a published sibling with an interrupted task. Inspect both before retrying.
- The upload handler rejects malformed multipart input and symlink targets, creates the immediate key directory with mode 0700 when needed and stores files with mode 0600. It masks unsafe diagnostic labels and redacts common secret patterns from task errors. Keep all ancestor directories under operator control. No claim is made that every transient copy of sensitive input is erased.
- Tinfoil encryption, CyberFoil JSON and Sphaira listings were tested on loopback. The sections endpoint enforces configured client restrictions even where upstream allows access. Use a physical client before deployment.

### Milestone 5 validation

- On Linux x86-64, Blood check and build passed. All 212 tests passed. Lint reported 16 public functions with no production caller and two Copy suggestions.
- The generated two-app fixture round-tripped byte for byte. Node independently decompressed the Blood output and produced a solid frame that Blood decoded. The optional `--rust` comparison builds a small test harness with rustc and the pinned checkout's existing debug dependencies. The upstream archive and NCZ readers rebuilt the original NSP and rejected a truncated archive. This tests the plaintext decoder directly. The upstream server requires keys before starting conversion tasks.
- The HTTP suite covers nested directories, scoped scans, a stale queued job after replacement, regular and symlink destination conflicts, malformed input, cleanup exclusions, dummy key changes and restart. The independent shop client compares decrypted JSON against each server's plaintext and compares the two servers after normalizing fresh file IDs and section item ordering.
- All 211 native and GraphQL comparisons, 38 public responses and 29 administration checks matched. The sparse transfer check covered 4,294,967,467 bytes with three concurrent ranges and twelve disconnects. Peak server RSS for that transfer was 12,880 KiB. Conversion memory and regional TitleDB performance remain unmeasured.

### Milestone 6 kickoff

Baseline 6a0fd3f uses the same pinned upstream revision and Blood 0.0.28. A owns tests/bench_scans.py and docs/scans.md, B owns tests/bench_responses.py and docs/responses.md, C owns tests/bench_delivery.py and docs/delivery.md, and D owns tests/backup.py and docs/backup.md. The lead owns the locked build, packaging, container smoke tests, endpoint matrix and release decision. Benchmark commands use the existing server CLI on generated files and isolated work directories. No new server interfaces are required.

### Milestone 6 results and remaining work

- The clean 6a0fd3f build matched the existing binary byte for byte. Two isolated builds of the candidate also matched each other. Blood 0.0.28 used frozen dependencies. Check, build and all 212 tests passed. Lint exited 1 with 16 unwired public helpers. Two private settings types now derive Copy. Review the public helper API separately before removing exports.
- The 26 sequential regression programs passed, including 211 GraphQL and native comparisons, 38 public responses, 29 administration checks, upgrade and rollback, and a 14-file cold backup rehearsal. Run `scripts/regression.sh` after preparing the reference binary and dependencies above.
- See [scans](docs/scans.md), [responses](docs/responses.md) and [delivery](docs/delivery.md) for fixture counts, resource use and reproduction steps. The 100k-file paginated GraphQL probe timed out after 15 seconds. Prioritize scoped data loading and repeat the query suite before approving large-library deployments. Keep the version 2 index pending profiling.
- The [Linux package](README.md) is for local evaluation. Docker Compose configuration validation and non-root Bubblewrap startup, restart and downloads passed. The Docker socket denied access. Build the image and run `python3 tests/container.py --docker` on a Docker-enabled runner before release. Test physical clients, interactive browsers, TLS proxying and other target platforms separately.
- Outstanding parity work includes large and encrypted formats, authentication throttling, host and media migration, token generation, transfer counters, large GET lengths, legacy settings and upstream SQL-mock coverage. No public release was published.

### Compatibility follow-up after ef95b42

The lead owns GraphQL performance, request dispatch, container validation and regression. A owns YAML host and media migration, B owns independent pagination tests, C owns file delivery and D owns Basic authentication throttling. Use the same frozen toolchain and upstream revision as milestone 6.

### Compatibility follow-up results

- The repeated scan for each known app was replaced by a logical app ID and version index. Nested title and file selections reuse snapshot indexes. Grouped owned BASE pages ordered by name or ID and direct title lookups can project just the matching title families. Other queries retain full projection. The 100,000-file page that timed out at 15 seconds returned in 143 ms. See [measurements and remaining costs](docs/responses.md).
- Read-only legacy YAML migration now covers local media and Tinfoil and CyberFoil host bindings. Blood overrides take precedence. See [backup and recovery](docs/backup.md) for rate limiting, credential cache expiry and rotation.
- The Linux server walks download paths relative to pinned directories, including native links. Keep the root and ancestors trusted. Large GET responses remain chunked because Blood 0.0.28 frames HTTP Pull streams that way.
- Frozen check and build passed, as did all 226 tests. Lint still exits 1 with 16 unwired public helpers. The Docker and Bubblewrap tests use a private synthetic library and verify startup, administrator setup, a range, a full download and restart.

The 28 regression programs include the paging comparison and Basic authentication checks. All 211 GraphQL and native queries, 38 public responses and 29 admin checks matched the reference. The transfer suite checked 4,294,967,467 bytes, parallel ranges, disconnects and intermediate symlink replacement. The 14-file backup rehearsal exercised rollback and confirmed that a burst of 12 invalid requests for one scrypt account produced five 401 and seven 429 responses.

### Next compatibility work

1. Reduce dashboard memory and time, especially with regional TitleDB feeds. Cover remaining SQL-mock timestamps, display versions, task relationships and verification metadata. Measure concurrency before introducing more caching.
2. Add native download tokens for fresh files, transfer counters, and known-length large GET support when a compatible streaming path is available. Cover GraphQL rate limiting and plaintext account protection.
3. Review remaining legacy settings and artwork migration, format limits, live refresh, TLS proxying, browser flows, physical clients and platform coverage. Keep the release evaluation-only pending these checks.
