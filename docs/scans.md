# Scan Benchmarks & Inventory Caching Evaluation (Milestone 6 · A)

Repeatable cold-startup and warm-rescan measurements for `./ownfoil` on synthetic 1,000-file and 100,000-file mixed-root libraries, generated and verified by `tests/bench_scans.py`.

## Environment & Build Details

| Property | Value |
|---|---|
| Repository commit | `6a0fd3f256c45f7860add910ea608764d8057dd2` (`6a0fd3f`) |
| Binary | `./ownfoil` (existing `blood build`, 9,434,120 B, ELF 64-bit PIE x86-64, dynamically linked, stripped) |
| Toolchain | `blood 0.0.28 (#de7e0ab5, store vintage #b6a0044a)` |
| CPU | `Intel(R) Xeon(R) CPU E5-2680 v4 @ 2.40GHz` (4 online logical CPUs: affinity `[18, 19, 22, 26]`) |
| Kernel / OS | `Linux-7.0.14-14-pve-x86_64-with-glibc2.41` |
| Python | `3.13.5` (harness uses `tests/smoke.py` `serve`) |
| Benchmark workdir FS | `tmpfs` (`/tmp`, in-RAM filesystem; eliminates disk seek latency) |
| Execution controls | `flock .local/benchmark6.lock`, `nice -n 10`, file watcher off (`config/settings.yaml`: `library.watcher.enabled: false`), UDP discovery off (`OWNFOIL_DISCOVERY=false`) |
| Resource caps | Peak process RSS (`VmHWM`) `< 2 GiB`, total fixture + state disk `< 2 GiB` |

## Reproduction Command

```sh
mkdir -p .local
flock .local/benchmark6.lock nice -n 10 python3 tests/bench_scans.py \
  --counts 1000,100000 --mode both --seed 20270101 \
  --cold-trials 7 --warm-trials 15 \
  --large-cold-trials 5 --large-warm-trials 7 \
  --timeout 300
```

## Synthetic Fixture Composition (`seed=20270101`)

Each run creates two configured library roots (`root_a` with 20% of files across 20 shards; `root_b` with 80% of files across 80 shards) plus an ignored `README.txt` and an ignored `symlink_ignored.nsp` per root.

- **`mixed` mode** (archive-heavy workload):
  - **~35% named single-app PFS0** (`Archive_XXXXXX.nsp`, no title ID in outer filename; inner `.nca` supplies title ID/version/kind).
  - **~10% named multi-content PFS0 bundles** (`Bundle_XXXXXX.nsp`, base + update `.nca` + `notes.txt`; surfaced under `/multi`).
  - **~5% cleanup-exclusion PFS0 cases**: truncated/corrupt PFS0 (`archive_invalid = true`) and filename-vs-member version mismatch PFS0, plus two deterministic older-update opaque pairs in `root_a`.
  - **~25% non-empty opaque files** (16 bytes; triggers `open` + `fstat` + 4-byte `pread` in `inspect_archive_file`).
  - **~25% zero-byte opaque files** (`hinted_size < 4` fast path in `inspect_archive_file`).
- **`opaque` mode** (control workload):
  - **100% zero-byte opaque files** (`.nsp`/`.xci`/`.nsz`/`.xcz`) in the same `root_a`/`root_b` shard layout. Isolates directory walk, `lstat`, filename parsing, and index reconciliation from per-file archive header inspection.

| Mode & Count | `root_a` / `root_b` | Named PFS0 Single | Named PFS0 Bundles | Corrupt / Mismatch PFS0 | Non-empty / Zero Opaque | Logical / Alloc Disk | `blood-files.json` |
|---|---:|---:|---:|---:|---:|---:|---:|
| `mixed` · 1,000 | 200 / 800 | 334 | 95 | 32 / 18 | 282 / 239 | 0.27 / 3.22 MiB | 0.22 MiB |
| `opaque` · 1,000 | 200 / 800 | 0 | 0 | 0 / 0 | 0 / 1,000 | 0.23 / 0.25 MiB | 0.23 MiB |
| `mixed` · 100,000 | 20,000 / 80,000 | 34,873 | 9,914 | 3,024 / 1,955 | 25,230 / 25,004 | 27.60 / 315.46 MiB | 22.48 MiB |
| `opaque` · 100,000 | 20,000 / 80,000 | 0 | 0 | 0 / 0 | 0 / 100,000 | 23.16 / 23.18 MiB | 23.16 MiB |

## Benchmark Results

- **Cold startup**: fresh `data/` (no `blood-files.json`) on each trial; wall time from `smoke.serve` launch to first `200 OK` on `/health`. Note: `smoke.serve` polls `/health` every 30 ms, which sets a ~31–32 ms measurement floor on 1k cold startup; at 100k scale the 30 ms poll interval is < 4% of runtime.
- **Warm selected rescan**: `POST /api/library/scan` with `{"path":"root_a"}` (20% of files) against a running server with existing `blood-files.json`.
- **Warm full rescan**: `POST /api/library/scan` with `{}` (100% of files) against the same running server.
- **Peak RSS**: kernel-reported `VmHWM` from `/proc/<pid>/status` captured after each phase (before post-trial `/api/catalog` verification).

### 1,000 Files (`seed=20270101`, 7 cold trials / 15 warm trials)

| Workload | Operation | Trials | Min (ms) | Median (ms) | p95 (ms) | Max (ms) | Peak RSS (`VmHWM`) |
|---|---|---:|---:|---:|---:|---:|---:|
| `mixed` (479 PFS0) | Cold startup | 7 | 31.59 | 31.89 | 33.85 | 33.85 | 12.60 MiB (12,904 KiB) |
| `mixed` (479 PFS0) | Warm selected (`root_a`, 200) | 15 | 6.83 | 6.96 | 8.45 | 8.45 | 14.05 MiB (14,392 KiB) |
| `mixed` (479 PFS0) | Warm full (1,000) | 15 | 16.11 | 17.14 | 19.31 | 19.31 | 14.47 MiB (14,816 KiB) |
| `opaque` (0 PFS0) | Cold startup | 7 | 31.55 | 31.75 | 32.18 | 32.18 | 12.61 MiB (12,916 KiB) |
| `opaque` (0 PFS0) | Warm selected (`root_a`, 200) | 15 | 5.01 | 5.18 | 13.00 | 13.00 | 14.52 MiB (14,864 KiB) |
| `opaque` (0 PFS0) | Warm full (1,000) | 15 | 9.16 | 9.98 | 11.02 | 11.02 | 14.73 MiB (15,084 KiB) |

### 100,000 Files (`seed=20270101`, 5 cold trials / 7 warm trials)

| Workload | Operation | Trials | Min (ms) | Median (ms) | p95 (ms) | Max (ms) | Peak RSS (`VmHWM`) |
|---|---|---:|---:|---:|---:|---:|---:|
| `mixed` (49,766 PFS0) | Cold startup | 5 | 1,518.44 | 1,716.84 | 1,777.32 | 1,777.32 | 110.19 MiB (112,836 KiB) |
| `mixed` (49,766 PFS0) | Warm startup (1x) | 1 | — | 1,904.12 | — | — | 151.03 MiB (154,656 KiB) |
| `mixed` (49,766 PFS0) | Warm selected (`root_a`, 20,000) | 7 | 752.57 | 772.57 | 896.67 | 896.67 | 256.71 MiB (262,868 KiB) |
| `mixed` (49,766 PFS0) | Warm full (100,000) | 7 | 1,705.09 | 1,837.75 | 1,869.61 | 1,869.61 | 320.57 MiB (328,264 KiB) |
| `opaque` (0 PFS0) | Cold startup | 5 | 822.29 | 822.65 | 884.25 | 884.25 | 113.64 MiB (116,372 KiB) |
| `opaque` (0 PFS0) | Warm startup (1x) | 1 | — | 944.34 | — | — | 163.85 MiB (167,780 KiB) |
| `opaque` (0 PFS0) | Warm selected (`root_a`, 20,000) | 7 | 544.29 | 549.77 | 606.11 | 606.11 | 282.79 MiB (289,580 KiB) |
| `opaque` (0 PFS0) | Warm full (100,000) | 7 | 942.47 | 954.22 | 1,058.23 | 1,058.23 | 309.68 MiB (317,116 KiB) |

Post-trial full-verification peak RSS (including serializing the ~50–53 MiB `/api/catalog` response and running selected-root isolation checks) reached at most **337.23 MiB** (`345,328 KiB`, `mixed` 100k) and **352.03 MiB** (`360,480 KiB`, `opaque` 100k) — roughly **17%** of the 2 GiB memory cap.

## Output Verification Summary

Every run asserted all of the following:

1. **Watcher disabled**: `GET /api/settings` reported `library.watcher.enabled == false`.
2. **Exact catalog & index counts**: `GET /health` reported `catalog_files == count` (skipping ignored `.txt` files and symlinks), and `data/blood-files.json` decoded as schema `version == 2` with `len(entries) == count` and `next_id == count + 1`.
3. **Deterministic hashes across cold and warm rescans**:
   - `mixed` 1k: `/api/catalog` SHA-256 prefix `2bedd8bcaf2b8485` (521,480 B), `blood-files.json` `aeadd19b21aa36ae` (234,364 B).
   - `opaque` 1k: `/api/catalog` SHA-256 prefix `a1d25a8d985ef768` (549,812 B), `blood-files.json` `ea48522832260e9e` (241,019 B).
   - `mixed` 100k: `/api/catalog` SHA-256 prefix `3d0a241bcd118ee7` (52,737,198 B), `blood-files.json` `b83d7bf4bb879989` (23,576,822 B).
   - `opaque` 100k: `/api/catalog` SHA-256 prefix `7ba953d4ff5e1807` (55,755,822 B), `blood-files.json` `56587f0fa5508eb4` (24,289,023 B).
4. **Named PFS0 & multi-content inventory**: `/api/search?q=<title_id>` located `Archive_XXXXXX.nsp` (no title ID in outer filename) and `Bundle_XXXXXX.nsp` via its secondary update title ID; `/multi` returned the exact bundle count (`95` at 1k, `9,914` at 100k).
5. **Selected-root isolation**: Adding a probe file in `root_b` left `catalog_files` unchanged after `POST /api/library/scan {"path":"root_a"}`, increased by 1 after a full rescan `{}`, and returned to `count` after removal and rescan.
6. **Cleanup exclusions** (verified on 1k `mixed`): Enabling `delete_older_updates: true` and invoking `POST /api/library/organize/apply` with `{"confirm":true,"confirm_delete":true}` returned `deleted_updates == 0` and kept both older-update files paired with corrupt and metadata-mismatched PFS0 replacements intact.

## Inventory caching decision

Keep the version 2 index for this checkpoint. The mixed and opaque workloads differ in file sizes, member metadata and per-file reads. The difference in total scan time cannot isolate the cost of archive inspection. Selected scans also reload the full index. Profile both operations on a disk-backed library before changing the schema.

For a future cache, compare the root, relative path, device, inode, length and modification time. Reinspect files when identity is missing or changes, after key rotation and when the parser changes. Require identical catalog, multi-content and cleanup results before accepting a measured speedup.
