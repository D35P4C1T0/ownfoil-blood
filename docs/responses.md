# Response Benchmarks, Upstream Parity Gaps, and Client Limits

Milestone 6 track B report for Ownfoil in Blood at commit `6a0fd3f` (`6a0fd3f256c45f7860add910ea608764d8057dd2`).

## Follow-up after ef95b42

The measurements below this section describe the milestone 6 baseline. The follow-up indexes logical app versions, reuses title and file indexes for nested selections and limits file and app projection for direct title lookups and single-root grouped owned BASE pages ordered by ID or NAME. Each request still scans identities and reads TitleDB records. Cross-title bundles, inconsistent IDs, additional filters and multi-root documents use full projection. The implementation retains no projection cache between requests.

On the same host and seed, the initial 100,000-file page passed in 142.6 ms with server RSS 98,576 KiB. The indexed version before scoping took 2,919.3 ms. All 13 response hash prefixes matched across those builds. The 1,000-file hashes for the five GraphQL operations match milestone 6. These are exploratory timings from two warm trials per operation with concurrent work on the host.

| Operation | 1,000 files median ms | 100,000 files median ms | 100,000 files p95 ms |
|---|---:|---:|---:|
| Owned BASE page of 40 | 4.50 | 149.15 | 155.98 |
| Conditional 304 | 4.65 | 141.82 | 141.93 |
| Search | 2.84 | 141.48 | 141.84 |
| Title detail | 2.77 | 132.36 | 133.08 |
| Dashboard | 31.75 | 3455.03 | 3621.65 |

A second 100,000-file run on the integrated binary (`108583eb8fea2a1a`) returned the initial page in 161.3 ms and the warm page in 137.61 ms median. All 13 response hash prefixes and sizes matched the indexed build. Peak memory reached 1,104 MiB during the large dashboard. Conditional requests still execute the query. Use the following command with either file count to repeat the run.

```sh
python3 tests/bench_responses.py ./ownfoil --files 100000 --trials 2 --heavy-trials 2 --startup-timeout 180 --request-timeout 60 --graphql-probe-timeout 15
```

The 120-file paging fixture matched the milestone 6 snapshot with and without TitleDB. It covers ordering, role checks, invalidation and bundle preferences. It also exercises 28 Sphaira 2.5 and 17 native fixture cases with normalized IDs and download metadata. SQL-only timestamps and display versions still need coverage.

## Milestone 6 build, host and harness

- **Binary**: `./ownfoil` (`blood build`, stripped x86-64 ELF PIE, `9,434,120` bytes, SHA-256 `b9865f138d9971eb5fdd4754b308fc01a8aef964c17b95718bdd3b5b6bff844a`)
- **Compiler**: `blood 0.0.28 (#de7e0ab5, store vintage #b6a0044a)`
- **Host**: Intel Xeon E5-2680 v4 @ 2.40GHz (`4` online CPUs, `x86_64`), Linux `7.0.14-14-pve`, Python `3.13.5`
- **Benchmark harness**: `tests/bench_responses.py` built on `tests/smoke.py`
- **Isolation & limits**:
  - Watcher disabled (`config/settings.yaml`: `library.watcher.enabled: false`, `--scan-interval-seconds 86400`), discovery disabled (`OWNFOIL_DISCOVERY=false`), TitleDB disabled (`app.toml`: `[titledb] enabled = false`, `OWNFOIL_AUTO_REFRESH=false`, `OWNFOIL_FETCH_MEDIA=false`).
  - Memory checked via `/proc/<pid>/status` `VmHWM` after startup and after every benchmark case, guarded strictly below `2 GiB` (`2,097,152 KiB`).
  - Disk footprint kept minimal (`< 50 MiB` filesystem metadata at 100k files) using 0-byte synthetic placeholders sharded across `100` subdirectories (`b00`..`b99`).
  - Serialized with the other benchmarks using `nice -n 10 flock .local/benchmark6.lock`.
  - Unbounded GraphQL queries are avoided; all GraphQL queries enforce explicit `pageSize` pagination (`40`–`100`) and single-title lookups.

## Synthetic Fixture Specification

- **Seed**: `20270101` (`random.Random(20270101)`)
- **Structure**: Repeating 5-file title families with non-colliding 16-hex-digit title IDs (base prefixes spaced by `0x10000` so DLC `high + 1` never overlaps another base title):
  - 60% `base` (`v0`, `.nsp`/`.xci`), 20% `update` (`v65536`, `.nsp`/`.nsz`), 20% `dlc` (`v0`, `.nsp`/`.nsz`).
  - **1k fixture**: `1,000` files (`600` base, `200` update, `200` DLC; `800` entries in `/api/titles`).
  - **100k fixture**: `100,000` files (`60,000` base, `20,000` update, `20,000` DLC; `80,000` entries in `/api/titles`).
- **Verification**: Every case verifies HTTP status, `Content-Type`, response byte equality (SHA-256) across all warm trials, and parsed JSON invariants (`total`, `len(entries)`, `len(files)`, `len(games)`, 5 section IDs and per-section item limits, search hit counts and match predicates, GraphQL zero `errors`, `total`, page sizes, ownership flags, and `stats` totals).

## Reproduction Commands

```sh
mkdir -p .local
nice -n 10 flock .local/benchmark6.lock python3 tests/bench_responses.py ./ownfoil \
  --files 1000 --trials 25 --heavy-trials 5

nice -n 10 flock .local/benchmark6.lock python3 tests/bench_responses.py ./ownfoil \
  --files 100000 --trials 25 --heavy-trials 5 \
  --startup-timeout 180 --request-timeout 60 --graphql-probe-timeout 15
```

## Measured Results — 1,000 Files

Startup scan: `0.034 s`. Peak server RSS (`VmHWM`): `26,160 KiB` (`25.5 MiB`) — `16.2 MiB` across all REST endpoints, rising to `25.5 MiB` during GraphQL queries.

| Case | Route / Query | N | Cold (ms) | Median (ms) | p95 (ms) | Bytes | Peak HWM (MiB) | SHA-256 (16) |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `catalog` | `GET /api/catalog` | 25 | 5.90 | 0.90 | 1.97 | 605,604 | 15.1 | `95580c82d4d5cb3f` |
| `shop_sections_default` | `GET /api/shop/sections` (`limit=50`) | 25 | 5.61 | 0.75 | 1.47 | 634,786 | 16.2 | `2c8d44813d3a8ca0` |
| `shop_sections_limit20` | `GET /api/shop/sections?limit=20` | 25 | 4.43 | 4.25 | 7.19 | 571,124 | 16.2 | `73702b31fb47d101` |
| `sections_list` | `GET /api/sections` | 25 | 0.58 | 0.35 | 0.50 | 173 | 16.2 | `bb00febb21e76471` |
| `sections_games` | `GET /api/sections/games` | 25 | 1.76 | 1.95 | 2.16 | 358,151 | 16.2 | `638e840d87436c19` |
| `titles` | `GET /api/titles` | 25 | 2.89 | 0.53 | 0.75 | 343,415 | 16.2 | `9d54cd38921fe03e` |
| `search_selective` | `GET /api/search?q=FAM00001` (5 hits) | 25 | 0.54 | 0.51 | 0.54 | 3,055 | 16.2 | `0674cd2067036052` |
| `search_broad` | `GET /api/search?q=Amber` (~6% hits) | 25 | 0.89 | 0.73 | 0.99 | 40,528 | 16.2 | `41872f4018998456` |
| `gql_sphaira_all_p40` | `POST /api/graphql` (`apps`, `pageSize=40`) | 25 | 45.12 | 41.20 | 59.47 | 8,778 | 22.2 | `182959fbb23ecf0e` |
| `gql_sphaira_all_etag304` | `POST /api/graphql` (`If-None-Match` → 304) | 25 | 44.86 | 45.01 | 71.46 | 0 | 22.2 | `e3b0c44298fc1c14` |
| `gql_sphaira_search_p40` | `POST /api/graphql` (`apps(search:...)`, `p40`) | 25 | 47.03 | 39.50 | 43.84 | 2,184 | 22.2 | `1a1936693a411f46` |
| `gql_sphaira_title_detail` | `POST /api/graphql` (`TITLE_QUERY`, 1 title) | 25 | 38.17 | 38.77 | 43.23 | 523 | 22.2 | `42f0b82b6ec8d45d` |
| `gql_large_multiroot` | `POST /api/graphql` (titles+apps+files+stats) | 25 | 68.01 | 65.52 | 67.31 | 57,189 | 25.5 | `884350fd1286538a` |

### 1k Observations

- **Cache effectiveness**: `/api/catalog` (`605 KiB`), `/api/shop/sections` (`635 KiB`), and `/api/titles` (`343 KiB`) all fit well under Blood's `8 MiB` (`8,388,608` bytes) `cached_json` threshold (`library.blood:16-20`), dropping from `2.9–5.9 ms` cold to `0.53–0.90 ms` warm median.
- **Non-default sections limit**: `/api/shop/sections?limit=20` bypasses the `limit == 50` cache branch (`envelope.blood:48-51`), staying at `4.25 ms` median (`5.7×` slower than default).
- **GraphQL fixed per-request cost**: Even a single-title lookup (`gql_sphaira_title_detail`, `523` bytes) takes `38.77 ms` median, and a conditional `304 Not Modified` (`gql_sphaira_all_etag304`) takes `45.01 ms` median. Both reflect `graphql.blood:1195` calling `graph_data_build` over the entire catalog on every request and checking `If-None-Match` only after full execution and JSON encoding (`graphql.blood:1320-1326`).

## Measured Results — 100,000 Files

Startup scan: `0.976 s`. Peak server RSS (`VmHWM`): `268.6 MiB` across all REST routes; `469,048 KiB` (`458.1 MiB`) during the aborted 15-second bounded GraphQL probe.

| Case | Route / Query | N | Cold (ms) | Median (ms) | p95 (ms) | Bytes | Peak HWM (MiB) | SHA-256 (16) |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `catalog` | `GET /api/catalog` | 5 | 481.81 | 420.68 | 459.36 | 61,360,594 | 240.1 | `9e497a933eec2323` |
| `shop_sections_default` | `GET /api/shop/sections` (`limit=50`) | 5 | 1067.55 | 888.77 | 1005.65 | 53,389,276 | 268.6 | `0f7f6cb55f9d8986` |
| `shop_sections_limit20` | `GET /api/shop/sections?limit=20` | 5 | 902.13 | 902.76 | 918.77 | 53,325,358 | 268.6 | `1ab3664db7e32eb9` |
| `sections_list` | `GET /api/sections` | 25 | 0.64 | 0.35 | 0.50 | 173 | 268.6 | `bb00febb21e76471` |
| `sections_games` | `GET /api/sections/games` | 5 | 201.39 | 203.97 | 217.73 | 36,288,053 | 268.6 | `442de071b91172cf` |
| `titles` | `GET /api/titles` | 5 | 394.66 | 406.53 | 421.49 | 34,350,225 | 268.6 | `15c1008db8ce1ad8` |
| `search_selective` | `GET /api/search?q=FAM00001` (5 hits) | 25 | 18.09 | 14.32 | 17.46 | 3,055 | 268.6 | `0674cd2067036052` |
| `search_broad` | `GET /api/search?q=Amber` (~6.25% hits) | 25 | 35.84 | 30.47 | 31.20 | 3,853,414 | 268.6 | `807ca8cd3f466254` |
| `gql_sphaira_all_p40` | `POST /api/graphql` (`pageSize=40` probe) | 0 | >15,000 | infeasible | infeasible | — | 458.1 | timeout (`15.0s`) |

### 100k Observations

- **8 MiB cache cutoff**: At 100k files, `/api/catalog` (`58.5 MiB`), `/api/shop/sections` (`50.9 MiB`), and `/api/titles` (`32.8 MiB`) all exceed Blood's `8 MiB` cache ceiling (`library.blood:19`). Consequently every warm request rebuilds and re-serializes the full payload (`407–889 ms` median), and `/api/shop/sections` (`limit=50`) has no latency advantage over `limit=20` (`889 ms` vs `903 ms`) because the `all` section still materializes all `100,000` items.
- **Linear search remains fast and bounded**: Uncached `/api/search` scales linearly to `14.32 ms` (selective, 5 hits) and `30.47 ms` (broad, ~6,250 hits, `3.7 MiB` JSON) without raising `VmHWM` past `268.6 MiB`.
- **GraphQL infeasible at 100k**: Even a strictly paginated Sphaira query (`pageSize=40`, returning 40 items) timed out after `15.0 s` while driving `VmHWM` from `268.6 MiB` to `458.1 MiB` (`+189.5 MiB` mid-build). Repeated or larger GraphQL queries on 100k libraries are infeasible until `graph_data_build` is replaced by indexed/scoped pagination or a cached catalog-derived GraphQL projection.

## Upstream Mocked Dataset Gap

Upstream `ownfoil-rs` validates GraphQL and Sphaira parity against three SQL-seeded mocked fixtures in `.local/ownfoil-rs/ownfoil-rs/tests/fixtures/`, plus a SQL-backed scaling test in `sphaira_parity_tests.rs`:

| Upstream fixture / test | Cases | Mocked dataset shape | Blood coverage in `tests/graph_differential.py` |
|---|---:|---|---|
| `graphql_parity.json` | 126 | 1 title (`0100000000AAAAA0`), 5 apps (3 owned with files + **2 unowned** update/DLC rows with `filename: null`), 2 TitleDB metadata records, 2 tasks (completed parent + running child with `parent_id`). | Replayed against a **3-file live migrated DB** (2 base + 1 update, all owned; no unowned DB rows, no DLC, no child tasks). |
| `sphaira_250_parity.json` | 68 | 2 titles, 7 apps, 7 files across **2 library roots** (`/parity/games`, `/parity/secondary`), 1 **multi-content bundle** (`AlphaBundle.xci`, `nb_content=2`), `display_version`, `organized`, `added_at`, `identification_type="cnmt"`, per-file `download_token`, 3 TitleDB records, artwork fit/priority rules (`custom > titledb > extract`). | Live replay runs all 68 query documents on the 3-file single-root DB; does **not** exercise multi-root files, multi-content XCI `nb_content=2` DB joins, custom `display_version`, `organized` flags, or `added_at` sorting parity. |
| `sphaira_native.json` | 17 | Real Sphaira client queries (`all/new/updates/dlc/search` × `NAME/ADDED_AT/RELEASE_DATE`, `TITLE_QUERY`, `UPDATES_QUERY`). | All 17 live comparisons matched on the 3-file DB; `ADDED_AT` and `RELEASE_DATE` ordering are lightly exercised with 3 synthetic files and disabled TitleDB. |
| `sphaira_parity_tests::scaling_state` | bench | SQLite-backed `100` and `10,000` titles; verifies `GraphData::app_page` hydrates only the returned page (`_hydratedCounts = {titles: 40, apps: 40, files: 0}`). | **No Blood equivalent**: Blood lacks SQL-backed page-scoped GraphQL hydration (`graph_sql.rs`) and uses in-memory title families for scoped pages in the follow-up. |

## Ordering and Policy Gaps (Blood vs Pinned `ownfoil-rs 0.4.2`)

1. **`/api/shop/sections` client restrictions (stricter in Blood)**:
   - Blood routes `/api/shop/sections` through `shop_reply` (`main.blood:290`, `envelope.blood:42-46`), enforcing `tinfoil_only_mode` (`403` for non-Tinfoil) and `client_enabled` (`Shop access from this client is disabled.`).
   - Upstream Rust's `shop_sections` handler (`handlers.rs:691-764`) only checks `ensure_authorized` and does not apply `tinfoil_only_mode` or per-client enablement flags on `/api/shop/sections`.
2. **`/api/shop/sections` caching and encrypted delivery**:
   - Blood caches only `limit == 50` plaintext JSON up to `8 MiB` (`library.blood:19`, `envelope.blood:48-51`) and re-compresses (Zstandard) and re-encrypts (RSA-OAEP + AES-128-ECB) on every encrypted Tinfoil request.
   - Upstream Rust keeps a 4-entry LRU (`shop_sections_cache`) keyed by `(limit, catalog_fp, titledb_gen)` storing both uncompressed JSON and pre-compressed Zstandard bytes without an `8 MiB` cap.
3. **`/api/shop/sections` item ordering on ties**:
   - Both Blood (`responses.blood:550,568,587`) and Rust (`responses.rs:326,657,684`) sort `updates` and `dlc` solely by descending `app_version` over hash-map values with no deterministic secondary tie-breaker, sort `all` by lowercase `name` without a tie-breaker, and sort `new`/`recommended` by descending `file_id` (which depends on directory walk order on fresh scans). Consequently item order on ties can differ between Blood and Rust (compensated in `tests/shop.mjs:196` by sorting `items` by `filename`).
4. **`/api/catalog`, `/api/titles`, and cache headers**:
   - Blood caches `/api/catalog` and `/api/titles` up to `8 MiB` and emits `Cache-Control: private, no-store` on plain JSON responses (`main.blood:303`).
   - Upstream Rust does not cache `/api/catalog`, caches `/api/titles` without an `8 MiB` cap, and omits `Cache-Control: private, no-store` on those JSON endpoints.
5. **GraphQL execution, conditional `304`, and rate-limiting policy**:
   - The follow-up limits failed Basic authentication for scrypt accounts. Blood still lacks general rate limits on `/api/graphql` and shop endpoints, whereas upstream Rust enforces a `20 req/s` (`50` burst) rate limit on `/api/graphql` (worked around in `tests/graph_differential.py:80`).
   - Blood checks `If-None-Match` after full `graph_data_build` + query execution (`graphql.blood:1320`), so `304 Not Modified` saves bandwidth only, not server CPU/memory.
   - Blood guards GraphQL input with `GQL_MAX_DEPTH = 15`, `GQL_MAX_COMPLEXITY = 50,000`, request body `<= 262,144` bytes, `titles.pageSize` clamped to `[1, 500]` (default `50`), `apps`/`files.pageSize` clamped to `[1, 1000]` (default `100`), and `tasks.limit` clamped to `[1, 500]`.
6. **Protocol and metadata differences**:
   - `OPTIONS /` advertises `version: "0.1.0"` (Blood) vs `"0.4.2"` (Rust).
   - Per-host `data/blood-*.hauth` digest files take precedence over legacy YAML bindings.
   - `GET /api/graphql` (bare) serves GraphiQL referencing external `unpkg.com` CDN assets.
   - Downloads larger than `64 KiB` use HTTP/1.1 chunked transfer encoding in Blood (`HEAD` reports `Content-Length`), whereas Rust sends a known `Content-Length` on `GET`.

## Physical Client Limits

- **No physical Nintendo Switch console testing**: Tinfoil, CyberFoil, and Sphaira compatibility has been verified only on loopback with synthetic clients (`tests/shop.mjs`, `tests/graphql.py`, `tests/graph_differential.py`). Physical console testing remains an open pre-release requirement.
- **Monolithic JSON payload size vs Switch RAM**: At `100k` files, `/api/catalog` is `58.5 MiB`, `/api/shop/sections` is `50.9 MiB`, and `/api/titles` is `32.8 MiB`. Console homebrew clients running under limited applet/title-override memory budgets can exhaust RAM or time out parsing multi-tens-of-MiB JSON documents. In particular, CyberFoil overrides `limit` on `/api/shop/sections` to `games.len()` (`envelope.blood:48`), expanding `new`/`recommended`/`updates`/`dlc` in addition to `all`.
- **Encrypted shop overhead on large libraries**: Tinfoil receives RSA-OAEP + AES-128-ECB + Zstandard envelopes. Because Blood does not cache compressed payloads, repeated Tinfoil requests against large catalogs repeatedly compress and encrypt multi-megabyte JSON bodies in memory.
- **Sphaira v2.5+ GraphQL pagination bottleneck**: Sphaira uses paginated GraphQL (`pageSize=40`) specifically to keep console memory bounded, which works smoothly at `1k` files (`~41 ms` median, `8.8 KiB` response), but server-side full-catalog `graph_data_build` makes `100k`-file libraries time out (`>15 s` per page) on Blood.
- **Transport, TLS, and LAN discovery**: Blood's HTTP server does not provide native TLS (requires a reverse proxy passing `Host` and `X-Forwarded-Proto` for `shop_host`/Hauth bindings); chunked `GET` bodies above `64 KiB` without `Content-Length` should be validated on physical installers that compute progress or verify transfer length from `GET` headers; UDP discovery has only been tested on loopback, not multicast/broadcast LAN segments.
