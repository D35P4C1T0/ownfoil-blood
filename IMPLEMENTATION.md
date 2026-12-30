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

## Milestone 2 checkpoint · 2026-12-30

Milestones 0–2 passed their local gates. **Next up is milestone 3, administration.** Browser setup, accounts and encrypted shop support are partly implemented. Full upstream parity and release testing remain open.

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
python3 tests/legacy.py
python3 tests/reconcile.py
python3 tests/discovery.py
python3 tests/transfers.py
node tests/shop.mjs
```

All 90 Blood tests passed. Lint reported 19 public functions used by tests but unreachable from production. The legacy script deliberately starts one invalid database and expects a startup I/O error with no published index.

For differential and upgrade tests, prepare the pinned Rust binary once. These commands assume an empty .local/ownfoil-rs and Cargo on PATH. The debug build was tested with Rust 1.97.0.

```sh
git clone https://github.com/D35P4C1T0/ownfoil-rs.git .local/ownfoil-rs
git -C .local/ownfoil-rs checkout --detach fadb733d1b6723d75b562579c9a7ce44d05ad01d
(cd .local/ownfoil-rs && CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0 cargo build --locked -j 3)
python3 tests/differential.py --save .local/compare
python3 tests/upgrade.py
```

For a local trial, create a private working directory and a library folder. Run `OWNFOIL_INSECURE_ADMIN_COOKIE=true /path/to/ownfoil --bind 127.0.0.1:8465 -l ./library` there and open http://127.0.0.1:8465/login to create the first administrator. Keep the cookie override limited to plain HTTP on loopback. Keep library and state directories trusted and separate. Use disposable copies of existing configurations and databases. The pre-alpha server lacks production hardening.

### Gate results and limits

- The scanner reads legacy slot arrays and writes a versioned index with an increasing ID counter. Exact paths take priority. Filesystem identity supports renames and moves across roots during a full scan. Missing or unexpectedly empty roots retain recoverable entries. Copying to a new inode can produce a new ID. Periodic and selected-root scans run outside the HTTP loop and serialize index writes. A failed scan keeps the previous catalog. The scanner still walks the selected trees.
- The Rust → Blood → Blood → Rust test used the original generated account, UID and file ID. Blood left SQLite and YAML byte-identical. Two SQLite layouts also passed with committed changes in an active WAL. External accounts stay managed at their source. Blood writes blood-files.json, blood-users.json and a fallback blood-uid in the data directory. Back these up before switching builds. The earlier Blood build cannot read the version 2 index. Changes made in Blood do not sync back to Rust.
- All 38 HTTP fixtures matched on a synthetic, single-title public shop after checking each version string separately (Rust 0.4.2, Blood 0.1.0). Coverage includes catalog, search, sections, titles, OPTIONS, Sphaira, ID and path downloads, partial HEAD and malformed ranges. Loopback UDP tests cover identity, private and public modes, disabled discovery and client settings. The encrypted shop round-tripped with an independent Node client.
- A 4,294,967,467-byte sparse download matched byte for byte with three concurrent ranges and a scan. Twelve disconnects left no open download descriptors. Peak server RSS was 10,084 KiB. Large GETs use HTTP/1.1 chunked transfer above 64 KiB. Rust sends a known length. HEAD reports the length. The Blood router rejects some traversal paths before the handler. Keep intermediate directories protected from untrusted writers during downloads.
- Interactive browsers, physical Switch clients, containers and other architectures still need testing. Docker daemon access was denied locally.

### Performance

`python3 tests/bench.py ./ownfoil` ran 25 warm loopback requests per route against 1,000 deterministic synthetic files on an Intel Xeon E5-2680 v4. Both binaries used `blood build`. Response hashes matched milestone 1 (272b031). The catalog, titles and default sections cache up to 8 MiB each and are invalidated when the catalog changes. Search remains uncached. These are local observations. Rust performance, cold scans and 100k-file workloads remain unmeasured.

| Route | M1 median / p95 (ms) | M2 median / p95 (ms) |
|---|---:|---:|
| /api/catalog | 2.50 / 2.95 | 0.82 / 1.36 |
| /api/shop/sections | 4.20 / 4.67 | 0.77 / 0.91 |
| /api/titles | 2.40 / 3.54 | 0.52 / 0.77 |
| /api/search?q=0002 | 0.91 / 1.40 | 0.97 / 1.47 |

### Next assignments and open acceptance gates

1. **Lead** — Extend differential coverage to private roles, browser sessions, settings and task lifecycle. Run the milestone 3 gate and retain the milestone 2 regression scripts. Review remaining lint warnings with each owner.
2. **A** — Add filesystem watcher events, library edits and organizer templates with collision handling, recovery and opt-in cleanup. Current preview uses default templates.
3. **B** — Finish browser settings, profile, statistics and task screens. Cover host and referrer handling, live discovery toggling and browser workflows.
4. **C** — Implement upload containment and limits, cancellation, progress, WebSocket and SSE. Track download tokens, counters, throttling, known-length streaming and concurrent file replacement.
5. **D** — Add durable mutable settings, user and task migration. Harden bootstrap, origin checks, session expiry, rate limits, file permissions and authentication under load. Preserve unsupported YAML/TOML settings. Test roles and last-admin protection across imported and local accounts.
6. **Later gates** — Follow milestones 4–6 for GraphQL, TitleDB, artwork, background scheduling, formats, multi-content metadata, packaging, rollback, Docker/Compose and platform testing.
