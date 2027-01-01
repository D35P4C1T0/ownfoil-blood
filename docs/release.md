# Milestone 6 release matrix

**Decision: evaluation only.** Use synthetic fixtures or a private copy of a library. Production sign-off remains open. This build targets Linux amd64 and the HTTP behavior of ownfoil-rs 0.4.2 at fadb733d1b6723d75b562579c9a7ce44d05ad01d.

## Runtime and build coverage

| Environment | Result | Scope |
|---|---|---|
| Debian 13, Linux x86-64-v3, Blood 0.0.28 | Passed | Locked check, 212 tests and native build |
| Blood lint | Warnings | 16 tested public helpers have no executable caller. The linter exits 1. No warning rule is disabled. |
| Non-root Linux user namespace | Passed | Bubblewrap UID 10001, read-only root and library, writable data and config, first administrator, private catalog, range and full downloads, restart |
| Docker Compose | Configuration validated | Docker socket access denied. Image build and Compose runtime unverified. |
| Physical consoles, interactive browsers | Untested | Automated HTTP, Node client and DOM tests only |
| Windows, macOS, arm64, older Linux CPUs | Untested | No binaries or portability claims |

## HTTP and state coverage

The reference runs use separate temporary volumes. Counts below describe the tested cases. They do not establish parity for arbitrary configurations or all upstream datasets.

| Interface | Evidence | Known limits |
|---|---|---|
| /health, /robots.txt, /favicon.ico, OPTIONS / | Public differential and discovery scripts | LAN topology and physical clients untested |
| /, /shop, /api/shop, /base, /update, /dlc, /multi | Node independently decodes encrypted replies and checks CyberFoil JSON and Sphaira HTML | Fresh file IDs and section item order normalized for the Rust comparison. Legacy Hauth migration remains open. |
| /api/catalog, /index, /api/index, /titles, /api/titles, /api/search | Public differential, enrichment and formats | Member identification relies on named entries. No CNMT or Control extraction. |
| /api/sections, /api/sections/{section}, /api/shop/sections, /api/title/{title}/versions | Public differential, formats and client suites | Catalog sections use primary kind. Shop filters separate bundles. Client restrictions on shop sections can be stricter than Rust. |
| /download/*, /api/download/*, /api/get_game/{id} | Full, partial, HEAD, stale ID, traversal, disconnect and 4 GiB sparse transfer tests | Large GETs use chunked encoding. New files use ID links. Throttling and counters remain open. |
| /api/graphql | 126 GraphQL, 68 Sphaira 2.5 and 17 native queries on a migrated three-file fixture. Separate tests for role checks, mutations and multi-content links. | No full comparison against the upstream mocked database. Large query materialization can delay other requests. |
| /api/media/*, /api/shop/icon/*, /api/shop/banner/*, /api/titledb/* | Offline cache, eviction, overrides, JPEG resampling, invalid refresh rollback | Live network sources, regional production feeds and SQLite artwork migration unverified |
| /setup, /login, /admin, /settings, /profile, /api/users, /api/user/*, /api/settings/* | Session, role, origin, credential and settings tests plus Node DOM harness | Basic authentication rate limiting and complete legacy settings migration remain open |
| /api/library/scan, /api/library/organize/* | Watcher, selected root, move preview, confirmation, cleanup exclusions | Opaque files still rely on names. Only use automatic deletion with independently verified replacements. |
| /api/tasks, /api/activity, /api/settings/titledb/progress, /ws/realtime, /api/ws | Durable queue, cancellation, progress, restart and logout revocation | Some task routes are Blood extensions. Native TLS upgrades are unverified. |
| /api/upload and GraphQL file jobs | Dummy key changes and redaction, malformed multipart, structural checks, Node Zstandard and Rust NCZ decoding | Key uploads only. Plaintext NSP/NSZ conversions up to 64 MiB. No signature or content authentication, encrypted formats, XCI/XCZ conversion, block NCZ or streaming. |
| /api/saves/list | Backup permission check and empty list | Save synchronization is unavailable |
| Volume upgrade and rollback | Rust to Blood twice and back to Rust on a copied fixture, unchanged SQLite and YAML | Blood-specific changes do not propagate back into Rust. Keep independent backups. |

The public differential covers 38 responses and the administration differential covers 29 checks. See [the implementation notes](../IMPLEMENTATION.md) for exact reproduction steps and [backup instructions](backup.md) before touching an existing volume.

## Performance and release criteria

The 100,000-file Sphaira GraphQL probe exceeded its 15-second deadline even with a 40-item page. The process reached 458 MiB peak RSS before the abort. Treat this as a release blocker for large libraries. Investigate request-scoped hydration and bounded projection caches, then repeat the same query and validate ordering, roles and invalidation on all 211 query fixtures.

The benchmarks used the locked build of 6a0fd3f. The packaged candidate adds Copy derivations for two private settings types. Its separate regression and backup tests passed. Review the [scan](scans.md), [response](responses.md) and [delivery](delivery.md) results independently. They measure synthetic workloads on a shared host. They do not establish a speedup over Rust. Before production use, complete the container and physical-client checks, assess the outstanding format and migration differences, review authentication under load and verify recovery on an operator-owned copy.
