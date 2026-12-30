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

## Pause checkpoint · 2026-12-30

Milestones 0 and 1 have a working build and local acceptance coverage. Milestones 2, 3 and 5 have individual features implemented. **Resume at milestone 2.** No release or full upstream parity is claimed. The four initial subthreads finished and their work is integrated in the main checkout.

### Reproduce this checkpoint

Use Linux with Clang 16+, OpenSSL development headers, Git and Blood 0.0.28. The small openssl.c bridge calls libcrypto for the Tinfoil envelope. The HTTP server, scanner, configuration, authentication, SQLite reader integration and protocol logic are Blood. With Blood installed, run these commands from the repository root.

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
node tests/shop.mjs
```

The build and all 60 Blood tests passed. All four integration scripts passed on Linux x86-64 with Python 3 and Node 26. The Node script needs built-in Zstandard support. Lint reported 22 unwired exports and one Copy annotation suggestion. The browser scripts received syntax and HTTP checks only. Physical Switch clients, interactive browser flows, container builds, other architectures and differential testing against a running Rust server remain unverified. Docker daemon access was denied locally.

For a local trial, create a private working directory and a library folder. Run the built executable there with `OWNFOIL_INSECURE_ADMIN_COOKIE=true /path/to/ownfoil --bind 127.0.0.1:8465 -l ./library` and open http://127.0.0.1:8465/login to create the first administrator. Keep the cookie override limited to plain HTTP on loopback. Keep the library and state directories trusted and separate. Use disposable copies of existing configurations and databases. The pre-alpha server lacks production hardening.

### Working behavior

- Multi-root recursive scans and timed or admin-triggered refresh, filename identification for NSP, NSZ, XCI and XCZ, grouped sections, titles, version lookup, search, browser filtering and default organization preview.
- Catalog-only downloads by ID and path, HEAD, conditional and range responses, 64 KiB streaming, nested Sphaira browsing, UDP discovery and OPTIONS handshake. The encrypted shop and sections responses round-trip against an independent Node client using temporary keys.
- Configuration and auth file subsets, Basic auth, scrypt verification, first-admin creation, login, logout, role checks and local user management. Library and setup pages are available. Admin controls are on /admin.
- Read-only import of enabled accounts and initial file IDs from two SQLite layouts. The Blood server writes blood-files.json, blood-users.json and blood-uid under the data directory. External accounts remain managed at their source. Snapshot tests confirmed the SQLite input stayed byte-identical across two starts.
- The title builder now indexes base ownership and DLC versions in one pass. On this host, 25 warm loopback requests over 1,000 synthetic files gave a median of 242.63 ms before and 7.28 ms after for /api/titles, with identical response hashes. Both were Blood development builds. Use `python3 tests/bench.py ./ownfoil` to repeat the workload. No Rust baseline was measured.

### Next assignments and open acceptance gates

1. **Lead** — Recreate the pinned Rust checkout in ignored .local/ownfoil-rs if missing. Establish a route-by-route differential harness with fixture snapshots and a migration rollback test. Resolve lint warnings by integrating, consolidating or removing unused helpers. Verify the four scripts after each merge.
2. **A** — Replace path-only slots with durable indexed reconciliation including rename, missing roots, duplicates and removal. Move scans off the request loop, handle watcher events and selected-path rescans, and test malformed indexes. Add organizer template settings, collision handling, recovery and opt-in cleanup. Current preview uses default templates only.
3. **B** — Implement the pinned GraphQL schema and query/permission fixtures, TitleDB enrichment, overrides, artwork, completeness and native client details. Finish browser settings, profile, statistics and task screens. Cover client policy, verified host and referrer handling.
4. **C** — Align invalid and multi-range responses and HEAD with upstream, test real client compatibility with chunked streams, and implement token lookup, counters and throttling. Test interrupted multi-GiB transfers, trusted-root assumptions and concurrent file replacement. Add uploads, task events, WebSockets and SSE.
5. **D** — Complete migration and durable storage for mutable settings, users and tasks. Harden bootstrap, origin checks, session expiry, rate limits, file permissions and authentication under load. Validate real YAML/TOML fixtures and preserve settings outside the supported subset. Add endpoint coverage for last-admin protection and roles across imported and local accounts.
6. **Later gates** — Finish background scheduling, metadata refresh, compression and verification for supported authorized formats, multi-content identification, packaging, Docker/Compose and platform testing. Reconcile all differences with the matrix above. Record platform or format limitations explicitly.
