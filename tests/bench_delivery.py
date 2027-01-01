"""Repeatable Milestone 6 delivery benchmark for Ownfoil in Blood.

Measures and verifies:
1. Parallel HTTP byte-range throughput, latency, headers and peak server RSS
   against a deterministic seeded dense NSP fixture.
2. Sparse >4 GiB transfer, concurrent boundary ranges and disconnect FD cleanup
   with bounded server RSS.
3. Synthetic plaintext PFS0/NCZ format jobs (verifyFile, compressFile,
   verifyFile on NSZ, decompressFile) with byte-for-byte round-trip equality
   and per-size peak server RSS. No real keys or cryptography are used.

Serialize across agents on shared hosts with:
    flock .local/benchmark6.lock nice -n 10 python3 tests/bench_delivery.py
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import platform
import random
import resource
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from administration import TASKS, WATCH, change, read
from enrichment import graph
import formats
import smoke

MIB = 1 << 20
GIB = 1 << 30
SPARSE_SIZE = (1 << 32) + 171
STREAM_CHUNK = 1 << 20
MEM_LIMIT_KIB = 2 * 1024 * 1024   # 2 GiB ceiling
DISK_LIMIT_BYTES = 2 * GIB        # 2 GiB ceiling


def percentile(values, pct):
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return ordered[idx]


def summarize_ms(samples_ms):
    return {
        "count": len(samples_ms),
        "min_ms": round(min(samples_ms), 3),
        "median_ms": round(statistics.median(samples_ms), 3),
        "p95_ms": round(percentile(samples_ms, 95), 3),
        "max_ms": round(max(samples_ms), 3),
    }


def summarize_rate(samples_mib_s):
    return {
        "count": len(samples_mib_s),
        "min_mib_s": round(min(samples_mib_s), 2),
        "p05_mib_s": round(percentile(samples_mib_s, 5), 2),
        "median_mib_s": round(statistics.median(samples_mib_s), 2),
        "p95_mib_s": round(percentile(samples_mib_s, 95), 2),
        "max_mib_s": round(max(samples_mib_s), 2),
    }


def proc_mem_kib(pid):
    status = Path(f"/proc/{pid}/status").read_text().splitlines()
    out = {}
    for line in status:
        if line.startswith(("VmHWM:", "VmRSS:", "VmSize:")):
            key, val = line.split(":", 1)
            out[key] = int(val.strip().split()[0])
    return out


def dir_disk_bytes(root):
    total = 0
    for dirpath, _, filenames in os.walk(root):
        for name in filenames:
            p = Path(dirpath) / name
            try:
                st = p.lstat()
                total += st.st_blocks * 512
            except OSError:
                pass
    return total


def cmd_output(args, env=None):
    try:
        return subprocess.check_output(args, stderr=subprocess.STDOUT, text=True, env=env).strip()
    except Exception:
        return "unavailable"


def collect_environment(binary):
    cpu_model = "unknown"
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu_model = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    try:
        online_cpus = sorted(os.sched_getaffinity(0))
    except AttributeError:
        online_cpus = list(range(os.cpu_count() or 1))
    env = dict(os.environ)
    blood_bin = Path.home() / ".blood/bin"
    if blood_bin.is_dir():
        env["PATH"] = f"{blood_bin}:{env.get('PATH', '')}"
    binary = binary.resolve()
    b_stat = binary.stat()
    b_sha = hashlib.sha256(binary.read_bytes()).hexdigest()[:16]
    return {
        "cpu_model": cpu_model,
        "online_cpu_count": len(online_cpus),
        "online_cpus": online_cpus,
        "architecture": platform.machine(),
        "kernel": platform.platform(),
        "git_commit": cmd_output(["git", "-C", str(TESTS_DIR.parent), "rev-parse", "--short", "HEAD"]),
        "blood_version": cmd_output(["blood", "--version"], env=env),
        "binary_path": str(binary),
        "binary_bytes": b_stat.st_size,
        "binary_sha256_16": b_sha,
        "binary_file_info": cmd_output(["file", "-b", str(binary)]),
        "python_version": platform.python_version(),
        "node_version": cmd_output(["node", "--version"]),
    }


def make_dense_bytes(size_bytes, seed):
    """Deterministic seeded dense bytes built in 64 KiB blocks for fast generation."""
    rng = random.Random(seed)
    block_size = 65536
    # Combine 16 seeded 64 KiB blocks with per-block counter XOR so every 64 KiB block is unique.
    palette = [rng.randbytes(block_size) for _ in range(16)]
    out = bytearray(size_bytes)
    n_blocks = (size_bytes + block_size - 1) // block_size
    for idx in range(n_blocks):
        start = idx * block_size
        end = min(size_bytes, start + block_size)
        blk = bytearray(palette[idx & 15][: end - start])
        tag = struct.pack("<II", idx, (seed ^ (idx * 2654435761)) & 0xFFFFFFFF)
        if len(blk) >= 8:
            blk[:8] = tag
            blk[-8:] = tag
        out[start:end] = blk
    return bytes(out)


def make_seeded_plaintext_nca(size_bytes, seed):
    """Synthetic plaintext NCA3 matching tests/formats.py header layout with semi-compressible seeded data.

    Each 4 KiB payload page mixes 2 KiB of unique seeded pseudo-random bytes with 2 KiB of
    structured deterministic runs so Zstd produces a realistic ~50% compression ratio and
    exercises both literal coding and match finding while keeping both NSP and NSZ buffers
    materially sized in server memory.
    """
    assert size_bytes > 0x4000 and size_bytes % 0x200 == 0, size_bytes
    data = bytearray(size_bytes)
    data[0x200:0x204] = b"NCA3"
    struct.pack_into("<Q", data, 0x208, size_bytes)
    struct.pack_into("<II", data, 0x240, 0x20, size_bytes // 512)
    data[0x400:0x405] = bytes([2, 0, 1, 2, 1])

    payload_len = size_bytes - 0x4000
    rng = random.Random(seed)
    n_pages = (payload_len + 4095) // 4096
    rand_pool = rng.randbytes(n_pages * 2048)
    pattern_unit = bytes(((j * 13 + seed) % 251) for j in range(32))
    structured = pattern_unit * 64  # 2048 bytes

    pos = 0x4000
    for page in range(n_pages):
        take = min(4096, size_bytes - pos)
        half = min(2048, take)
        r_off = page * 2048
        data[pos : pos + half] = rand_pool[r_off : r_off + half]
        if take > half:
            rem = take - half
            data[pos + half : pos + take] = structured[:rem]
        if take >= 16:
            struct.pack_into("<QQ", data, pos, seed & 0xFFFFFFFFFFFFFFFF, page)
        pos += take
    return bytes(data)


def decode_verify_nsz_with_node(nsz_bytes, expected_entries):
    """Independently verify PFS0 + NCZSECTN + Node Zstd decompression against original members."""
    magic, count, names_size, _ = struct.unpack_from("<4sIII", nsz_bytes)
    assert magic == b"PFS0", magic
    assert count == len(expected_entries), (count, len(expected_entries))
    names_off = 16 + 24 * count
    data_off = names_off + names_size
    decoded = []
    for i in range(count):
        start, length, name_pos, _ = struct.unpack_from("<QQII", nsz_bytes, 16 + i * 24)
        name = nsz_bytes[names_off + name_pos : data_off].split(b"\0", 1)[0].decode()
        member = nsz_bytes[data_off + start : data_off + start + length]
        assert len(member) == length
        if name.endswith(".ncz"):
            tag, sec_count, sec_off, sec_size, crypto = struct.unpack_from("<8sQQQQ", member, 0x4000)
            assert tag == b"NCZSECTN" and sec_count == 1 and sec_off == 0x4000 and crypto == 1
            raw = subprocess.check_output(
                [
                    "node",
                    "-e",
                    "process.stdout.write(require('node:zlib').zstdDecompressSync(require('node:fs').readFileSync(0)))",
                ],
                input=member[0x4050:],
            )
            assert len(raw) == sec_size
            decoded.append((name[:-3] + "nca", member[:0x4000] + raw))
        else:
            decoded.append((name, member))
    assert decoded == expected_entries, "Independent Node Zstd decode mismatch"


def run_format_job(get, operation, timeout_s=120.0, poll_s=0.005):
    t0 = time.perf_counter_ns()
    result = graph(get, "mutation{job:" + operation + "{id status}}")
    assert "errors" not in result, result
    task_id = str(result["data"]["job"]["id"])
    deadline = time.monotonic() + timeout_s
    while True:
        task = next(t for t in read(get, TASKS)["tasks"] if str(t["id"]) == task_id)
        if task["status"] not in ("queued", "running"):
            elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
            assert task["status"] == "completed", task
            return elapsed_ms, task
        if time.monotonic() > deadline:
            raise TimeoutError(f"Format job {operation} timed out after {timeout_s}s: {task}")
        time.sleep(poll_s)


def fetch_range_verify(port, url, expected_buf, start, length, total_size):
    end_inc = start + length - 1
    t0 = time.perf_counter_ns()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        conn.request("GET", url, headers={"Range": f"bytes={start}-{end_inc}"})
        res = conn.getresponse()
        assert res.status == 206, (url, start, end_inc, res.status)
        assert res.headers.get("Content-Range") == f"bytes {start}-{end_inc}/{total_size}", res.headers
        assert res.headers.get("Accept-Ranges") == "bytes", res.headers
        transfer_encoding = res.headers.get("Transfer-Encoding")
        content_length = res.headers.get("Content-Length")
        body = res.read()
    finally:
        conn.close()
    elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
    assert len(body) == length, (len(body), length)
    assert memoryview(body) == memoryview(expected_buf)[start : start + length], (start, length)
    return elapsed_ms, transfer_encoding, content_length


def bench_parallel_ranges(args):
    file_bytes = args.range_file_mib * MIB
    range_bytes = args.range_mib * MIB
    assert range_bytes <= file_bytes, "--range-mib must be <= --range-file-mib"
    payload = make_dense_bytes(file_bytes, args.seed)
    payload_sha = hashlib.sha256(payload).hexdigest()[:16]

    # Pre-generate deterministic range start offsets for every trial and worker.
    rng = random.Random(args.seed + 101)
    max_start = file_bytes - range_bytes
    schedules = []
    for t in range(args.trials):
        starts = []
        for w in range(args.workers):
            if t == 0 and w == 0:
                starts.append(0)
            elif t == 0 and w == 1:
                starts.append(max_start)
            elif t == 0 and w == 2:
                starts.append(max(0, min(max_start, 65536 - 13)))
            else:
                starts.append(rng.randint(0, max_start))
        schedules.append(starts)

    with tempfile.TemporaryDirectory(prefix="ownfoil-bench-range-") as work:
        root = Path(work)
        lib = root / "library"
        lib.mkdir()
        fname = f"BenchRange [{formats.BASE}][v0].nsp"
        fpath = lib / fname
        fpath.write_bytes(payload)
        disk_used = dir_disk_bytes(root)
        assert disk_used < DISK_LIMIT_BYTES, disk_used

        server = []
        with smoke.serve(root, public=True, interval=3600, process=server) as get:
            proc, port = server[0]
            proc_dir = Path(f"/proc/{proc.pid}")
            entry = json.loads(get("/api/catalog", headers={})[0])["entries"][0]
            url = entry["url"].split("#")[0]
            head_body, head_hdrs = get(url, method="HEAD", headers={})
            assert head_body == b"" and int(head_hdrs["Content-Length"]) == file_bytes
            assert head_hdrs.get("Accept-Ranges") == "bytes"

            idle_mem = proc_mem_kib(proc.pid)

            # Warmup: one small range (<= 64 KiB) and one large range (> 64 KiB) to inspect headers.
            _, small_te, small_cl = fetch_range_verify(port, url, payload, 123, 4096, file_bytes)
            _, large_te, large_cl = fetch_range_verify(port, url, payload, 0, range_bytes, file_bytes)

            batch_ms = []
            batch_mib_s = []
            req_ms = []
            total_verified_bytes = 4096 + range_bytes
            batch_bytes = args.workers * range_bytes

            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                for starts in schedules:
                    t0 = time.perf_counter_ns()
                    futs = [
                        pool.submit(fetch_range_verify, port, url, payload, s, range_bytes, file_bytes)
                        for s in starts
                    ]
                    for fut in futs:
                        r_ms, _, _ = fut.result()
                        req_ms.append(r_ms)
                    dt_s = (time.perf_counter_ns() - t0) / 1e9
                    batch_ms.append(dt_s * 1000.0)
                    batch_mib_s.append((batch_bytes / MIB) / dt_s)
                    total_verified_bytes += batch_bytes

            # Confirm no leaked download file descriptors.
            for _ in range(50):
                if not any(p.resolve() == fpath for p in (proc_dir / "fd").iterdir()):
                    break
                time.sleep(0.02)
            else:
                raise AssertionError("Download descriptor still open after parallel ranges")

            post_mem = proc_mem_kib(proc.pid)
            assert post_mem["VmHWM"] < MEM_LIMIT_KIB, post_mem

    return {
        "fixture_file": fname,
        "file_bytes": file_bytes,
        "file_sha256_16": payload_sha,
        "route": url,
        "workers": args.workers,
        "trials": args.trials,
        "range_bytes": range_bytes,
        "batch_bytes": batch_bytes,
        "total_verified_bytes": total_verified_bytes,
        "byte_equality": "verified",
        "headers": {
            "head_content_length": int(head_hdrs["Content-Length"]),
            "small_range_4k_transfer_encoding": small_te,
            "small_range_4k_content_length": small_cl,
            "large_range_transfer_encoding": large_te,
            "large_range_content_length": large_cl,
        },
        "batch_latency": summarize_ms(batch_ms),
        "batch_throughput": summarize_rate(batch_mib_s),
        "request_latency": summarize_ms(req_ms),
        "server_mem_kib": {
            "idle_rss": idle_mem["VmRSS"],
            "post_rss": post_mem["VmRSS"],
            "peak_hwm": post_mem["VmHWM"],
        },
        "disk_used_bytes": disk_used,
    }


def stream_sparse_verify(port, path, start, length):
    t0 = time.perf_counter_ns()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    try:
        is_full = start == 0 and length == SPARSE_SIZE
        headers = {} if is_full else {"Range": f"bytes={start}-{start + length - 1}"}
        conn.request("GET", "/download/sparse_bench.nsp", headers=headers)
        res = conn.getresponse()
        assert res.status == (200 if is_full else 206), res.status
        if not is_full:
            assert res.headers["Content-Range"] == f"bytes {start}-{start + length - 1}/{SPARSE_SIZE}"
        with path.open("rb") as src:
            src.seek(start)
            remaining = length
            while remaining:
                n = min(STREAM_CHUNK, remaining)
                got = res.read(n)
                exp = src.read(n)
                assert len(got) == n and got == exp, (start, length - remaining)
                remaining -= n
            assert not res.read(1)
    finally:
        conn.close()
    dt_s = (time.perf_counter_ns() - t0) / 1e9
    return dt_s * 1000.0, (length / MIB) / dt_s


def bench_sparse_large(args):
    range_bytes = args.range_mib * MIB
    sentinels = (0, 65530, (1 << 31) - 5, (1 << 32) - 8, SPARSE_SIZE - 16)
    with tempfile.TemporaryDirectory(prefix="ownfoil-bench-sparse-") as work:
        root = Path(work)
        lib = root / "library"
        lib.mkdir()
        fpath = lib / "sparse_bench.nsp"
        with fpath.open("wb") as f:
            f.truncate(SPARSE_SIZE)
            for off in sentinels:
                f.seek(off)
                f.write(struct.pack("<QQ", off, args.seed & 0xFFFFFFFFFFFFFFFF))
        disk_used = dir_disk_bytes(root)
        assert disk_used < DISK_LIMIT_BYTES, disk_used

        server = []
        with smoke.serve(root, public=True, interval=3600, process=server) as get:
            proc, port = server[0]
            proc_dir = Path(f"/proc/{proc.pid}")
            assert int(get("/download/sparse_bench.nsp", method="HEAD", headers={})[1]["Content-Length"]) == SPARSE_SIZE
            idle_mem = proc_mem_kib(proc.pid)

            # 12 aborted downloads to verify FD cleanup on client disconnect.
            for _ in range(12):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                conn.request("GET", "/download/sparse_bench.nsp")
                res = conn.getresponse()
                assert res.status == 200 and len(res.read(4096)) == 4096
                res.close()
                conn.close()

            # Repeated parallel boundary ranges across 64 KiB, 2 GiB, 4 GiB and EOF.
            offsets = (
                0,
                65536 - 12345,
                (1 << 31) - 12345,
                SPARSE_SIZE - range_bytes,
            )
            batch_ms = []
            batch_mib_s = []
            req_ms = []
            with ThreadPoolExecutor(max_workers=len(offsets)) as pool:
                for _ in range(args.sparse_trials):
                    t0 = time.perf_counter_ns()
                    futs = [pool.submit(stream_sparse_verify, port, fpath, off, range_bytes) for off in offsets]
                    for fut in futs:
                        r_ms, _ = fut.result()
                        req_ms.append(r_ms)
                    dt_s = (time.perf_counter_ns() - t0) / 1e9
                    batch_ms.append(dt_s * 1000.0)
                    batch_mib_s.append(((len(offsets) * range_bytes) / MIB) / dt_s)

            # Full >4 GiB stream verified byte-for-byte in parallel with 3 boundary ranges.
            full_ms = None
            full_mib_s = None
            if not args.skip_full_sparse:
                with ThreadPoolExecutor(max_workers=4) as pool:
                    full_fut = pool.submit(stream_sparse_verify, port, fpath, 0, SPARSE_SIZE)
                    side_futs = [
                        pool.submit(stream_sparse_verify, port, fpath, off, range_bytes)
                        for off in offsets[1:]
                    ]
                    full_ms, full_mib_s = full_fut.result()
                    for sf in side_futs:
                        sf.result()

            for _ in range(50):
                if not any(p.resolve() == fpath for p in (proc_dir / "fd").iterdir()):
                    break
                time.sleep(0.02)
            else:
                raise AssertionError("Sparse download descriptor still open")

            post_mem = proc_mem_kib(proc.pid)
            assert post_mem["VmHWM"] < MEM_LIMIT_KIB, post_mem

    return {
        "logical_file_bytes": SPARSE_SIZE,
        "disk_used_bytes": disk_used,
        "disconnects_checked": 12,
        "boundary_workers": len(offsets),
        "boundary_trials": args.sparse_trials,
        "range_bytes": range_bytes,
        "byte_equality": "verified",
        "boundary_batch_latency": summarize_ms(batch_ms),
        "boundary_batch_throughput": summarize_rate(batch_mib_s),
        "boundary_request_latency": summarize_ms(req_ms),
        "full_4gib_stream": None if full_ms is None else {
            "bytes": SPARSE_SIZE,
            "elapsed_ms": round(full_ms, 2),
            "throughput_mib_s": round(full_mib_s, 2),
        },
        "server_mem_kib": {
            "idle_rss": idle_mem["VmRSS"],
            "post_rss": post_mem["VmRSS"],
            "peak_hwm": post_mem["VmHWM"],
        },
    }


def bench_one_conversion_size(size_mib, args):
    if size_mib == 0:
        label = "formats.py-bundle (~288 KiB)"
        entries = [
            (f"Base [{formats.BASE}][v0].nca", formats.plaintext(args.seed & 0xFF)),
            (f"Update [{formats.UPDATE}][v3].nca", formats.plaintext((args.seed + 1) & 0xFF)),
            ("notes.txt", b"fixture"),
        ]
    else:
        label = f"{size_mib} MiB plaintext NSP"
        nca_size = size_mib * MIB
        entries = [
            (f"Bench [{formats.BASE}][v0].nca", make_seeded_plaintext_nca(nca_size, args.seed + size_mib)),
            ("notes.txt", f"seed={args.seed};size_mib={size_mib}".encode()),
        ]
    original = formats.pfs(entries)
    orig_sha = hashlib.sha256(original).hexdigest()[:16]
    orig_len = len(original)

    with tempfile.TemporaryDirectory(prefix=f"ownfoil-bench-conv-{size_mib}m-") as work:
        root = Path(work)
        lib = root / "library"
        folder = lib / "bench"
        folder.mkdir(parents=True)
        src = folder / "Fixture.nsp"
        dst = src.with_suffix(".nsz")
        src.write_bytes(original)

        server = []
        with smoke.serve(root, roots=("library",), interval=3600, process=server) as get:
            proc, _ = server[0]
            change(get, WATCH, {"enabled": False})
            idle_mem = proc_mem_kib(proc.pid)

            verify_nsp_ms = []
            compress_ms = []
            verify_nsz_ms = []
            decompress_ms = []
            packed_len = None
            packed_sha = None
            peak_disk = dir_disk_bytes(root)

            for trial in range(args.conv_trials):
                idx = formats.files(get)
                nsp_id = idx[src.name]["id"]

                ms, _ = run_format_job(get, f'verifyFile(fileId:"{nsp_id}")')
                verify_nsp_ms.append(ms)

                ms, _ = run_format_job(get, f'compressFile(fileId:"{nsp_id}")')
                compress_ms.append(ms)
                assert dst.exists() and src.read_bytes() == original
                packed = dst.read_bytes()
                if packed_len is None:
                    packed_len = len(packed)
                    packed_sha = hashlib.sha256(packed).hexdigest()[:16]
                    if size_mib == 0:
                        assert list(formats.decode(packed)) == entries
                    else:
                        decode_verify_nsz_with_node(packed, entries)
                else:
                    assert len(packed) == packed_len and packed == packed_prev
                packed_prev = packed
                peak_disk = max(peak_disk, dir_disk_bytes(root))
                assert peak_disk < DISK_LIMIT_BYTES, peak_disk

                idx = formats.files(get)
                nsz_id = idx[dst.name]["id"]

                ms, _ = run_format_job(get, f'verifyFile(fileId:"{nsz_id}")')
                verify_nsz_ms.append(ms)

                # Remove original NSP so decompressFile can publish the restored sibling.
                src.unlink()
                ms, _ = run_format_job(get, f'decompressFile(fileId:"{nsz_id}")')
                decompress_ms.append(ms)

                restored = src.read_bytes()
                assert restored == original, f"Round-trip byte mismatch on {label} trial {trial}"
                assert dst.read_bytes() == packed
                assert not list(folder.glob(".ownfoil-*.tmp"))

                # Clean sibling NSZ and refresh before the next trial.
                dst.unlink()
                if trial + 1 < args.conv_trials:
                    run_format_job(get, 'scanLibrary(path:"library")')

            post_mem = proc_mem_kib(proc.pid)
            assert post_mem["VmHWM"] < MEM_LIMIT_KIB, post_mem

    def rate_list(ms_list, nbytes):
        return [(nbytes / MIB) / (ms / 1000.0) for ms in ms_list]

    return {
        "label": label,
        "size_mib_arg": size_mib,
        "trials": args.conv_trials,
        "nsp_bytes": orig_len,
        "nsp_sha256_16": orig_sha,
        "nsz_bytes": packed_len,
        "nsz_sha256_16": packed_sha,
        "compression_ratio": round(packed_len / orig_len, 4),
        "byte_equality": "verified (round-trip + independent Node Zstd decode)",
        "verify_nsp": {
            "latency": summarize_ms(verify_nsp_ms),
            "throughput": summarize_rate(rate_list(verify_nsp_ms, orig_len)),
        },
        "compress": {
            "latency": summarize_ms(compress_ms),
            "throughput": summarize_rate(rate_list(compress_ms, orig_len)),
        },
        "verify_nsz": {
            "latency": summarize_ms(verify_nsz_ms),
            "throughput": summarize_rate(rate_list(verify_nsz_ms, orig_len)),
        },
        "decompress": {
            "latency": summarize_ms(decompress_ms),
            "throughput": summarize_rate(rate_list(decompress_ms, orig_len)),
        },
        "server_mem_kib": {
            "idle_rss": idle_mem["VmRSS"],
            "post_rss": post_mem["VmRSS"],
            "peak_hwm": post_mem["VmHWM"],
        },
        "peak_disk_bytes": peak_disk,
    }


def print_summary(report):
    env = report["environment"]
    print("=== Ownfoil Delivery Benchmark ===")
    print(f"Commit: {env['git_commit']} | Blood: {env['blood_version']} | Binary: {env['binary_bytes']} bytes ({env['binary_sha256_16']})")
    print(f"CPU: {env['cpu_model']} ({env['online_cpu_count']} online: {env['online_cpus']}) | {env['kernel']}")
    print(f"Seed: {report['config']['seed']}")

    pr = report["parallel_ranges"]
    print("\n[1] Parallel Range Throughput (Dense Seeded NSP)")
    print(
        f"  File: {pr['file_bytes'] // MIB} MiB ({pr['file_sha256_16']}) | "
        f"{pr['workers']} workers x {pr['range_bytes'] // MIB} MiB x {pr['trials']} trials = "
        f"{pr['total_verified_bytes'] / MIB:.2f} MiB verified ({pr['byte_equality']})"
    )
    print(
        f"  Batch throughput: median {pr['batch_throughput']['median_mib_s']:.2f} MiB/s "
        f"(p05 {pr['batch_throughput']['p05_mib_s']:.2f}, p95 {pr['batch_throughput']['p95_mib_s']:.2f}) | "
        f"Batch latency: median {pr['batch_latency']['median_ms']:.2f} ms, p95 {pr['batch_latency']['p95_ms']:.2f} ms"
    )
    print(
        f"  Per-request latency: median {pr['request_latency']['median_ms']:.2f} ms, "
        f"p95 {pr['request_latency']['p95_ms']:.2f} ms | "
        f"Server RSS idle/post/peak(VmHWM): {pr['server_mem_kib']['idle_rss']}/"
        f"{pr['server_mem_kib']['post_rss']}/{pr['server_mem_kib']['peak_hwm']} KiB"
    )
    print(f"  Headers: {pr['headers']}")

    sp = report["sparse_large"]
    print("\n[2] Sparse >4 GiB Stream & Boundary Ranges")
    print(
        f"  Logical: {sp['logical_file_bytes']} bytes (disk {sp['disk_used_bytes']} bytes) | "
        f"{sp['boundary_workers']} boundary ranges x {sp['range_bytes'] // MIB} MiB x {sp['boundary_trials']} trials | "
        f"{sp['disconnects_checked']} disconnects FD-clean"
    )
    print(
        f"  Boundary batch: median {sp['boundary_batch_throughput']['median_mib_s']:.2f} MiB/s "
        f"(p95 {sp['boundary_batch_throughput']['p95_mib_s']:.2f}), "
        f"latency median {sp['boundary_batch_latency']['median_ms']:.2f} ms / p95 {sp['boundary_batch_latency']['p95_ms']:.2f} ms"
    )
    if sp["full_4gib_stream"]:
        fs = sp["full_4gib_stream"]
        print(f"  Full >4 GiB stream (+3 concurrent ranges): {fs['elapsed_ms']:.1f} ms ({fs['throughput_mib_s']:.2f} MiB/s)")
    print(
        f"  Server RSS idle/post/peak(VmHWM): {sp['server_mem_kib']['idle_rss']}/"
        f"{sp['server_mem_kib']['post_rss']}/{sp['server_mem_kib']['peak_hwm']} KiB"
    )

    print("\n[3] Synthetic Plaintext Format Conversions (No Keys/Crypto)")
    for row in report["format_conversions"]:
        print(
            f"  {row['label']}: NSP {row['nsp_bytes']} B -> NSZ {row['nsz_bytes']} B "
            f"(ratio {row['compression_ratio']:.4f}), {row['trials']} trials, "
            f"peak RSS {row['server_mem_kib']['peak_hwm']} KiB (idle {row['server_mem_kib']['idle_rss']} KiB)"
        )
        for op in ("verify_nsp", "compress", "verify_nsz", "decompress"):
            lat = row[op]["latency"]
            thr = row[op]["throughput"]
            print(
                f"    {op:11s}: median {lat['median_ms']:7.2f} ms | p95 {lat['p95_ms']:7.2f} ms | "
                f"median {thr['median_mib_s']:7.2f} MiB/s"
            )

    print(
        f"\nPeak client RSS: {report['client_peak_rss_kib']} KiB | "
        f"Max server peak RSS: {report['max_server_peak_rss_kib']} KiB (< {MEM_LIMIT_KIB} KiB limit)"
    )


def main():
    parser = argparse.ArgumentParser(description="Repeatable delivery throughput, memory and plaintext conversion benchmark")
    parser.add_argument("--binary", type=Path, default=smoke.BINARY, help="Path to ownfoil binary (default: ./ownfoil)")
    parser.add_argument("--seed", type=int, default=20270101, help="Deterministic fixture seed")
    parser.add_argument("--trials", type=int, default=15, help="Parallel range batch trials")
    parser.add_argument("--workers", type=int, default=4, help="Parallel range workers")
    parser.add_argument("--range-file-mib", type=int, default=64, help="Dense range fixture size in MiB")
    parser.add_argument("--range-mib", type=int, default=4, help="Size of each byte-range request in MiB")
    parser.add_argument("--sparse-trials", type=int, default=9, help="Sparse boundary range batch trials")
    parser.add_argument("--skip-full-sparse", action="store_true", help="Skip full 4 GiB sparse stream")
    parser.add_argument("--conv-trials", type=int, default=7, help="Format conversion trials per fixture size")
    parser.add_argument(
        "--conv-sizes-mib",
        default="0,4,16,32",
        help="Comma-separated plaintext NCA sizes in MiB (0 = standard tests/formats.py 2-NCA bundle)",
    )
    parser.add_argument("--json", type=Path, default=None, help="Optional path to write full JSON report")
    args = parser.parse_args()

    smoke.BINARY = args.binary.resolve()
    assert smoke.BINARY.is_file(), f"Binary not found: {smoke.BINARY}"
    conv_sizes = [int(x.strip()) for x in args.conv_sizes_mib.split(",") if x.strip()]
    for sz in conv_sizes:
        assert 0 <= sz <= 60, f"Conversion fixture size must be 0..60 MiB (codec cap is 64 MiB): {sz}"

    env = collect_environment(smoke.BINARY)
    parallel_res = bench_parallel_ranges(args)
    sparse_res = bench_sparse_large(args)
    conv_res = [bench_one_conversion_size(sz, args) for sz in conv_sizes]

    client_peak_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    assert client_peak_kib < MEM_LIMIT_KIB, client_peak_kib
    max_server_peak_kib = max(
        [parallel_res["server_mem_kib"]["peak_hwm"], sparse_res["server_mem_kib"]["peak_hwm"]]
        + [r["server_mem_kib"]["peak_hwm"] for r in conv_res]
    )

    report = {
        "schema": "ownfoil-delivery-bench-v1",
        "environment": env,
        "config": {
            "seed": args.seed,
            "trials": args.trials,
            "workers": args.workers,
            "range_file_mib": args.range_file_mib,
            "range_mib": args.range_mib,
            "sparse_trials": args.sparse_trials,
            "skip_full_sparse": args.skip_full_sparse,
            "conv_trials": args.conv_trials,
            "conv_sizes_mib": conv_sizes,
        },
        "parallel_ranges": parallel_res,
        "sparse_large": sparse_res,
        "format_conversions": conv_res,
        "client_peak_rss_kib": client_peak_kib,
        "max_server_peak_rss_kib": max_server_peak_kib,
    }
    print_summary(report)
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
