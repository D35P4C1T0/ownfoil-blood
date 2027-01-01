# Delivery Benchmarks, Memory Profile and Known Gaps (Milestone 6 · C)

Repeatable throughput, memory (`VmHWM` / `VmRSS`), byte-equality and synthetic plaintext format-conversion measurements for the Milestone 5/6 Ownfoil Blood binary (`./ownfoil`), produced by `tests/bench_delivery.py`.

No real console keys, titlekeys, or cryptography are used. All fixtures are deterministically generated from a fixed seed using `tests/smoke.py` and `tests/formats.py`. Docker, Compose and release packaging are owned by the Lead.

## Build and Test Environment

| Field | Value |
|---|---|
| Git commit | `6a0fd3f` |
| Toolchain | `blood 0.0.28 (#de7e0ab5, store vintage #b6a0044a)` |
| Build command (existing binary) | `blood build` (`./ownfoil`) |
| Binary size / SHA-256 (16 hex) | `9,434,120` bytes / `b9865f138d9971eb` |
| Binary format | ELF 64-bit LSB PIE executable, x86-64, dynamically linked, stripped |
| CPU | Intel(R) Xeon(R) CPU E5-2680 v4 @ 2.40GHz (`4` online CPUs: `[18, 19, 22, 26]`) |
| OS / kernel | `Linux-7.0.14-14-pve-x86_64-with-glibc2.41` |
| Harness runtimes | Python `3.13.5`, Node `v26.15.1` |
| Fixture seed | `20270101` |

## Reproducing the Benchmark

Serialize against other Milestone 6 benchmarks on the shared host with `flock` and `nice`:

```sh
mkdir -p .local
flock .local/benchmark6.lock nice -n 10 python3 tests/bench_delivery.py --json .local/delivery-bench-final.json
```

Default parameters used for the results below:

- `--binary ./ownfoil`
- `--seed 20270101`
- `--trials 15 --workers 4 --range-file-mib 64 --range-mib 4`
- `--sparse-trials 9` (plus full `4,294,967,467`-byte sparse stream with 3 concurrent ranges and 12 mid-stream disconnects)
- `--conv-trials 7 --conv-sizes-mib 0,4,16,32` (`0` = standard `tests/formats.py` 2-NCA bundle, ~288 KiB)

Resource bounds enforced by assertions in `tests/bench_delivery.py`:

- Memory ceiling: `< 2 GiB` (`2,097,152 KiB`) — measured max server `VmHWM` was **`110,212 KiB`** (`107.6 MiB`), client peak RSS was **`237,652 KiB`** (`232.1 MiB`).
- Disk ceiling: `< 2 GiB` (`2,147,483,648` bytes) — peak temporary directory disk usage was **`67,108,864` bytes** (`64 MiB`) for the dense range fixture (`28,672` bytes on disk for the `4 GiB+` sparse file; `50,356,224` bytes peak for the `32 MiB` NSP + `16 MiB` NSZ conversion fixture).

## 1. Parallel Range Throughput (Dense Seeded NSP)

- **Fixture**: `BenchRange [0100AAAA00000000][v0].nsp`, `67,108,864` bytes (`64 MiB`), SHA-256 prefix `ff160fb6922365d9`.
- **Workload**: `4` concurrent workers × `4 MiB` byte ranges (`16 MiB` per batch) × `15` trials (`60` ranged requests + `4 KiB` and `4 MiB` warmup = `255,856,640` bytes / `244.00 MiB` total).
- **Route**: `/api/get_game/1` on `127.0.0.1` loopback.
- **Verification**: Exact byte-for-byte equality asserted on every response against the source buffer; `HEAD` returned `Content-Length: 67108864` and `Accept-Ranges: bytes`; `0` open download file descriptors remained in `/proc/<pid>/fd` after completion.

| Metric | Count | Min | Median | p95 | Max |
|---|---:|---:|---:|---:|---:|
| Parallel batch throughput (MiB/s) | 15 | 108.13 | **202.19** | **212.97** *(p05: 108.13)* | 212.97 |
| Parallel batch latency (ms, 16 MiB) | 15 | 75.13 | **79.13** | **147.97** | 147.97 |
| Per-request latency (ms, 4 MiB) | 60 | 34.67 | **56.50** | **77.32** | 137.03 |

- **Server RSS**: idle `11,668 KiB` → post-load `11,996 KiB` → peak `VmHWM` **`11,996 KiB`** (+`328 KiB` above idle).
- **Observed response framing**:
  - `HEAD /api/get_game/1`: `Content-Length: 67108864`
  - `4 KiB` range (`<= 64 KiB` `DOWNLOAD_CHUNK_BYTES`): `Content-Length: 4096`, no `Transfer-Encoding`
  - `4 MiB` range (`> 64 KiB` `DOWNLOAD_CHUNK_BYTES`): `Transfer-Encoding: chunked`, no `Content-Length`

## 2. Sparse >4 GiB Stream, Boundary Ranges and Disconnect Cleanup

- **Fixture**: `sparse_bench.nsp`, logical size `4,294,967,467` bytes (`4 GiB + 171 B`), `28,672` bytes allocated on disk, with seeded 16-byte sentinels at offsets `0`, `65530`, `2 GiB - 5`, `4 GiB - 8`, and `EOF - 16`.
- **Workload**:
  1. `12` aborted `GET /download/sparse_bench.nsp` requests closed after reading `4 KiB`.
  2. `9` parallel trials of `4` concurrent `4 MiB` ranges crossing `0`, `64 KiB`, `2 GiB`, and `EOF - 4 MiB` (`36` ranged requests).
  3. `1` full `4,294,967,467`-byte stream running concurrently with `3` boundary `4 MiB` ranges.
- **Verification**: Exact byte-for-byte equality asserted across all boundary ranges and the full `>4 GiB` stream; `0` leaked descriptors in `/proc/<pid>/fd`.

| Metric | Count | Min | Median | p95 | Max |
|---|---:|---:|---:|---:|---:|
| Boundary batch throughput (MiB/s, 16 MiB) | 9 | 376.71 | **408.51** | **432.22** *(p05: 376.71)* | 432.22 |
| Boundary batch latency (ms, 16 MiB) | 9 | 37.02 | **39.17** | **42.47** | 42.47 |
| Boundary per-request latency (ms, 4 MiB) | 36 | 30.72 | **37.99** | **41.25** | 41.64 |
| Full `>4 GiB` stream (+3 concurrent ranges) | 1 | — | **11,152.22 ms** (**367.28 MiB/s**) | — | — |

- **Server RSS**: idle `11,616 KiB` → post-load `12,004 KiB` → peak `VmHWM` **`12,004 KiB`** (+`388 KiB` above idle), confirming bounded O(1) 64 KiB pull-streaming memory across multi-GiB transfers.

## 3. Synthetic Plaintext Format Conversions (`verifyFile`, `compressFile`, `decompressFile`)

Each fixture size ran in an isolated `./ownfoil` process (`watcher` disabled, `7` repeated trials per action) over GraphQL mutations `verifyFile` (NSP) → `compressFile` (NSP→NSZ) → `verifyFile` (NSZ) → `decompressFile` (NSZ→NSP).

- **Fixtures**:
  - `formats.py-bundle (~288 KiB)`: exact 2-NCA + `notes.txt` PFS0 fixture from `tests/formats.py` (`formats.plaintext(seed)`).
  - `4 MiB`, `16 MiB`, `32 MiB` plaintext NSPs: seeded NCA3 layout matching `tests/formats.py` with 50% unique pseudo-random / 50% structured 4 KiB pages (~`0.50` Zstd compression ratio so both NSP and NSZ buffers are materially sized in RAM).
- **Verification**: Every trial verified exact byte-for-byte equality of the decompressed `.nsp` against the original `.nsp`, deterministic `.nsz` output across trials, no leftover `.ownfoil-*.tmp` files, and independent verification of the `.nsz` `NCZSECTN` table and payload via Node's `node:zlib` `zstdDecompressSync` (`formats.decode` for the bundle fixture).

### Fixture Sizes and Server Memory

| Fixture | NSP bytes (SHA-256) | NSZ bytes (SHA-256) | Ratio | Trials | Idle RSS (KiB) | Post RSS (KiB) | Peak `VmHWM` (KiB) | Peak Delta (MiB) | Peak Disk (MiB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `formats.py` bundle | `295,083` (`913d54dac62edda6`) | `38,147` (`4ab79dd670d05b13`) | 0.1293 | 7 | 11,720 | 12,988 | **13,584** | +1.82 | 0.35 |
| `4 MiB` plaintext NSP | `4,194,435` (`2d1561ef3f709fde`) | `2,104,139` (`d84d5f4cd10ff167`) | 0.5017 | 7 | 11,672 | 26,696 | **26,696** | +14.67 | 6.04 |
| `16 MiB` plaintext NSP | `16,777,348` (`96514046f26cf9c5`) | `8,390,665` (`44bd04be093b6f40`) | 0.5001 | 7 | 11,804 | 63,700 | **63,700** | +50.68 | 24.03 |
| `32 MiB` plaintext NSP | `33,554,564` (`22e34b3281b55c18`) | `16,772,489` (`f47b0ab812989e74`) | 0.4999 | 7 | 11,524 | 29,108 | **110,212** | +96.38 | 48.02 |

### End-to-End Job Latency and Effective Throughput (7 Trials Each)

Throughput is reported in uncompressed NSP MiB/s across end-to-end GraphQL job completion time (queuing + worker pickup + codec + `fsync` + scoped rescan for write jobs).

| Fixture | Action | Median (ms) | p95 (ms) | Min / Max (ms) | Median MiB/s | p95 MiB/s |
|---|---|---:|---:|---:|---:|---:|
| `formats.py` bundle | `verify_nsp` | **251.18** | **252.24** | 226.77 / 252.24 | 1.12 | 1.24 |
| `formats.py` bundle | `compress` | **252.10** | **254.56** | 250.19 / 254.56 | 1.12 | 1.12 |
| `formats.py` bundle | `verify_nsz` | **247.96** | **249.94** | 131.81 / 249.94 | 1.13 | 2.14 |
| `formats.py` bundle | `decompress` | **251.14** | **254.03** | 249.60 / 254.03 | 1.12 | 1.13 |
| `4 MiB` plaintext NSP | `verify_nsp` | **252.73** | **253.80** | 232.39 / 253.80 | 15.83 | 17.21 |
| `4 MiB` plaintext NSP | `compress` | **263.57** | **269.30** | 259.78 / 269.30 | 15.18 | 15.40 |
| `4 MiB` plaintext NSP | `verify_nsz` | **248.97** | **250.49** | 152.88 / 250.49 | 16.07 | 26.17 |
| `4 MiB` plaintext NSP | `decompress` | **256.10** | **258.70** | 251.64 / 258.70 | 15.62 | 15.90 |
| `16 MiB` plaintext NSP | `verify_nsp` | **254.84** | **258.13** | 242.29 / 258.13 | 62.79 | 66.04 |
| `16 MiB` plaintext NSP | `compress` | **304.29** | **324.93** | 294.08 / 324.93 | 52.58 | 54.41 |
| `16 MiB` plaintext NSP | `verify_nsz` | **244.51** | **248.39** | 48.28 / 248.39 | 65.44 | 331.41 |
| `16 MiB` plaintext NSP | `decompress` | **268.32** | **279.15** | 260.43 / 279.15 | 59.63 | 61.44 |
| `32 MiB` plaintext NSP | `verify_nsp` | **276.06** | **277.83** | 251.66 / 277.83 | 115.92 | 127.16 |
| `32 MiB` plaintext NSP | `compress` | **374.81** | **388.13** | 363.31 / 388.13 | 85.38 | 88.08 |
| `32 MiB` plaintext NSP | `verify_nsz` | **248.13** | **252.16** | 141.09 / 252.16 | 128.97 | 226.82 |
| `32 MiB` plaintext NSP | `decompress` | **320.00** | **322.31** | 316.11 / 322.31 | 100.00 | 101.23 |

### Key Memory and Latency Observations

1. **~250 ms job dispatch floor**: The background loop (`rescan.blood`, `scan_timer`) sleeps on `stop.recv_timeout(250_000_000)` (250 ms) between queue checks, creating a ~245–255 ms baseline floor on queued format jobs regardless of file size. Above that floor, `32 MiB` in-process work adds roughly `~25 ms` for `verify_nsp`, `~125 ms` for `compress` + `fsync` + rescan, and `~70 ms` for `decompress` + `fsync` + rescan.
2. **~3.0× in-memory amplification on conversions**: Because `format_convert` reads the full input buffer, `codec_compress_pfs0` / `codec_decompress_pfs0` accumulates per-member `out_payloads`, and `codec_build_pfs0` assembles a contiguous output `Vec<u8>`, peak server RSS scales at ~3.0× the uncompressed NSP size (`+96.4 MiB` over idle for a `32 MiB` NSP with a `16 MiB` NSZ). Extrapolating to the `64 MiB` codec ceiling (`CODEC_MAX_BYTES = 67,108,864`) predicts ~`200–220 MiB` peak RSS — safely under `2 GiB`, while confirming that larger retail archives require a streaming pipeline.
3. **Memory return on large buffers**: After the `32 MiB` trials, `VmRSS` dropped from `110,212 KiB` (`VmHWM`) back to `29,108 KiB` as large `mmap`-backed allocations returned to the OS; smaller `4 MiB` and `16 MiB` runs remained resident in allocator arenas (`post_rss == peak_hwm`).

## Known Delivery Gaps and Tracking Status

1. **Streaming format conversions & 64 MiB cap**: `codec.blood` and `format_jobs.blood` buffer entire inputs and outputs in memory with a hard `64 MiB` (`67,108,864`-byte) cap. Multi-GiB retail Switch archives cannot be converted or verified in-place without streaming I/O and streaming Zstd framing.
2. **Unsupported archive and crypto formats**: Encrypted NCA/NCZ content, rights-managed archives, block-mode NCZ (`NCZBLOCK`), Zstd dictionary frames, XCI/XCZ conversion, CNMT/Control metadata extraction, cryptographic content verification (GraphQL `verificationStatus` remains `UNVERIFIED`), and automatic post-import conversion are not implemented.
3. **Known `Content-Length` on large `GET` responses**: In `streaming.blood` (`begin_transfer`), responses larger than `64 KiB` (`DOWNLOAD_CHUNK_BYTES`) switch to `http.Outcome.Pull` with HTTP/1.1 `Transfer-Encoding: chunked` and omit `Content-Length`. Upstream `ownfoil-rs` sends a known `Content-Length` on full and ranged `GET` responses (confirmed in Section 1 headers; `HEAD` and `<= 64 KiB` `GET` already send `Content-Length`).
4. **Native download tokens for newly scanned files**: `native_links.blood` loads and resolves 32-hex download tokens only when imported from a legacy Rust SQLite database with matching live root, path, and size. Newly scanned Blood files use `/api/get_game/{id}` rather than minting persistent native tokens.
5. **Transfer counters and delivery observability**: There are no live per-transfer byte/request/bandwidth counters or active download gauges exposed via `/api/activity` or `/admin/stats`.
6. **Throttling and client IP attribution**: Rate limits cover form login, signup, and user administration, but HTTP Basic authentication and download/general routes have no request or bandwidth throttling. `http.Exchange` does not expose a trusted peer IP, and forwarded IP headers are not trusted.
7. **Concurrent file replacement & filesystem preconditions**:
   - Downloads (`downloads.blood`) validate canonical containment under a trusted root, open with `O_NOFOLLOW | O_NONBLOCK`, check `Stat.file_id()` parity (retrying once on benign rename), and abort cleanly on mid-stream truncation. Because `std.sys.Fs` in Blood `0.0.28` lacks handle-relative `openat` + `O_DIRECTORY` traversal, intermediate directories must remain protected from untrusted writers.
   - Format conversions (`format_jobs.blood`) pin parent `DirFd`, verify `source_stamp` before and after transform, and publish siblings atomically via `linkat` without overwriting existing files or symlinks. Filesystems without hard links cannot publish conversions, and a server crash mid-job can leave a hidden `.ownfoil-*.tmp` or published sibling with an interrupted task.
8. **Media asset migration and live artwork fetching**: Local JPEG cache ingestion (`16 MiB` input cap, `512 MiB` / `65,536`-file eviction budget) is tested offline, while SQLite media asset migration from upstream Rust and live upstream Nintendo / Nintendo Life HTTPS fetches remain unverified.
9. **Native TLS upgrades**: The current Blood `http.Exchange` server does not support native TLS upgrades. Downloads, WebSockets (`/ws/realtime`, `/api/ws`), and SSE (`/api/settings/titledb/progress`) have only been verified on plain HTTP/1.1 loopback; reverse-proxy TLS termination requires deployment verification.
10. See the [release matrix](release.md) for container and physical client coverage.
