"""Repeatable cold startup and warm selected/full rescan benchmarks for ./ownfoil.

Measures 1k and 100k synthetic mixed-root libraries (including named PFS0 archives,
multi-content bundles, cleanup-exclusion fixtures, non-empty opaque files, and 0-byte
opaque files) with watcher disabled, verifying catalog output, stable index state,
selected-root isolation, cleanup exclusions, and memory/disk bounds (< 2 GiB each).
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import random
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import smoke  # noqa: E402

MAX_RSS_KIB = 2 * 1024 * 1024  # 2 GiB
MAX_DISK_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB
ROOT_A = "root_a"
ROOT_B = "root_b"
JSON_HEADERS = {**smoke.AUTH, "Content-Type": "application/json"}
SETTINGS_YAML = (
    "library:\n"
    "  watcher:\n"
    "    enabled: false\n"
    "    polling_interval: 3600\n"
    "services:\n"
    "  discovery:\n"
    "    enabled: false\n"
)


def make_pfs0(entries):
    names, table, data = bytearray(), bytearray(), bytearray()
    for name, payload in entries:
        table.extend(struct.pack("<QQII", len(data), len(payload), len(names), 0))
        data.extend(payload)
        names.extend(name.encode("utf-8") + b"\x00")
    return struct.pack("<4sIII", b"PFS0", len(entries), len(names), 0) + table + names + data


def percentile(values, p):
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((p / 100.0) * len(ordered)) - 1))
    return ordered[idx]


def summarize_ms(samples):
    return {
        "trials": len(samples),
        "min_ms": round(min(samples), 2),
        "median_ms": round(statistics.median(samples), 2),
        "p95_ms": round(percentile(samples, 95), 2),
        "max_ms": round(max(samples), 2),
        "samples_ms": [round(x, 2) for x in samples],
    }


def read_proc_rss_kib(pid):
    hwm = None
    rss = None
    status_path = Path(f"/proc/{pid}/status")
    for line in status_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("VmHWM:"):
            hwm = int(line.split()[1])
        elif line.startswith("VmRSS:"):
            rss = int(line.split()[1])
    if hwm is None or rss is None:
        raise RuntimeError(f"Could not read VmHWM/VmRSS from {status_path}")
    return hwm, rss


def measure_dir_bytes(base: Path):
    logical = 0
    allocated = 0
    for dirpath, _dirnames, filenames in os.walk(base, followlinks=False):
        for fn in filenames:
            st = os.lstat(os.path.join(dirpath, fn))
            logical += st.st_size
            allocated += st.st_blocks * 512
    return logical, allocated


def gather_env_metadata(binary: Path, work_dir: Path):
    repo = Path(__file__).resolve().parents[1]

    def run_text(cmd, cwd=repo):
        try:
            return subprocess.check_output(cmd, cwd=cwd, stderr=subprocess.STDOUT, text=True).strip()
        except Exception as exc:
            return f"unavailable ({exc})"

    cpu_model = "unknown"
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("model name"):
                cpu_model = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass

    env = os.environ.copy()
    env["PATH"] = f"{Path.home() / '.blood' / 'bin'}:{env.get('PATH', '')}"
    try:
        blood_ver = subprocess.check_output(
            ["blood", "--version"], env=env, stderr=subprocess.STDOUT, text=True
        ).strip()
    except Exception as exc:
        blood_ver = f"unavailable ({exc})"

    fs_type = run_text(["stat", "-f", "-c", "%T", str(work_dir)])
    affinity = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else []
    return {
        "git_head": run_text(["git", "rev-parse", "HEAD"]),
        "git_short": run_text(["git", "rev-parse", "--short", "HEAD"]),
        "binary_path": str(binary.resolve()),
        "binary_size_bytes": binary.stat().st_size,
        "binary_file": run_text(["file", str(binary.resolve())]),
        "blood_version": blood_ver,
        "kernel": platform.platform(),
        "cpu_model": cpu_model,
        "online_cpus": len(affinity),
        "cpu_affinity": affinity,
        "python_version": platform.python_version(),
        "workdir_fs": fs_type,
        "nice_value": os.nice(0),
    }


def write_config(root: Path):
    cfg_dir = root / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "settings.yaml").write_text(SETTINGS_YAML, encoding="utf-8")


def generate_fixture(root: Path, count: int, seed: int, mode: str):
    """Create deterministic synthetic files across root_a (20%) and root_b (80%)."""
    rng = random.Random(seed)
    t0 = time.perf_counter()

    root_a_count = max(1, count // 5)
    root_b_count = count - root_a_count
    shards_a = 20 if root_a_count >= 200 else 4
    shards_b = 80 if root_b_count >= 800 else 8

    for rname, nshards in ((ROOT_A, shards_a), (ROOT_B, shards_b)):
        rpath = root / rname
        for s in range(nshards):
            (rpath / f"s{s:02d}").mkdir(parents=True, exist_ok=True)
        # Ignored non-content file and symlink in each root to verify filtering.
        readme = rpath / "README.txt"
        readme.write_bytes(b"ignored non-content fixture\n")
        (rpath / "symlink_ignored.nsp").symlink_to(readme)

    counts = {
        "total": count,
        "root_a": root_a_count,
        "root_b": root_b_count,
        "pfs0_single": 0,
        "pfs0_bundle": 0,
        "pfs0_corrupt": 0,
        "pfs0_mismatch": 0,
        "opaque_nonempty": 0,
        "opaque_zero": 0,
        "cleanup_old_updates": 0,
    }
    probes = {
        "pfs0_single_tid": None,
        "pfs0_single_name": None,
        "bundle_upd_tid": None,
        "bundle_name": None,
        "cleanup_old_paths": [],
        "corrupt_names": [],
        "mismatch_names": [],
    }

    # Reserve 2 deterministic older-update files in root_a (in mixed mode, when count >= 20)
    # paired with a corrupt PFS0 and a metadata-mismatch PFS0 to verify cleanup exclusions.
    cleanup_enabled = mode == "mixed" and count >= 20
    corrupt_pair_tid = 0x01007F0000000800
    mismatch_pair_tid = 0x01007F0000002800

    opaque_payload = b"OPAQUE_FIXTURE!\n"

    for i in range(count):
        in_a = i < root_a_count
        rname = ROOT_A if in_a else ROOT_B
        nshards = shards_a if in_a else shards_b
        shard_dir = root / rname / f"s{i % nshards:02d}"

        base_tid = 0x0100000000000000 + i * 0x2000
        upd_tid = base_tid + 0x800
        dlc_tid = base_tid + 0x1

        if mode == "opaque":
            ext = ("nsp", "xci", "nsz", "xcz")[i % 4]
            fname = f"Opaque_{i:06d} [{base_tid:016X}][v0].{ext}"
            (shard_dir / fname).touch()
            counts["opaque_zero"] += 1
            continue

        # Special deterministic cleanup-exclusion pairs at the start of root_a
        if cleanup_enabled and i == 0:
            fname = f"OldForCorrupt_{i:06d} [{corrupt_pair_tid:016X}][v1].nsp"
            p = shard_dir / fname
            p.write_bytes(opaque_payload)
            counts["opaque_nonempty"] += 1
            counts["cleanup_old_updates"] += 1
            probes["cleanup_old_paths"].append(p)
            continue
        if cleanup_enabled and i == 1:
            fname = f"CorruptPair_{i:06d} [{corrupt_pair_tid:016X}][v131072].nsp"
            data = make_pfs0([(f"Upd [{corrupt_pair_tid:016X}][v131072].nca", b"NCA1")])[:-2]
            (shard_dir / fname).write_bytes(data)
            counts["pfs0_corrupt"] += 1
            probes["corrupt_names"].append(fname)
            continue
        if cleanup_enabled and i == 2:
            fname = f"OldForMismatch_{i:06d} [{mismatch_pair_tid:016X}][v1].nsp"
            p = shard_dir / fname
            p.write_bytes(opaque_payload)
            counts["opaque_nonempty"] += 1
            counts["cleanup_old_updates"] += 1
            probes["cleanup_old_paths"].append(p)
            continue
        if cleanup_enabled and i == 3:
            fname = f"MismatchPair_{i:06d} [{mismatch_pair_tid:016X}][v131072].nsp"
            data = make_pfs0([(f"Upd [{mismatch_pair_tid:016X}][v65536].nca", b"NCA1")])
            (shard_dir / fname).write_bytes(data)
            counts["pfs0_mismatch"] += 1
            probes["mismatch_names"].append(fname)
            continue

        roll = rng.randrange(100)
        if roll < 35:
            # Named single-app PFS0 with NO title ID in outer filename (proves header inventory).
            kind_pick = i % 3
            if kind_pick == 0:
                tid, ver = base_tid, 0
            elif kind_pick == 1:
                tid, ver = upd_tid, 65536
            else:
                tid, ver = dlc_tid, 0
            fname = f"Archive_{i:06d}.nsp"
            data = make_pfs0([(f"Content [{tid:016X}][v{ver}].nca", b"NCA0")])
            (shard_dir / fname).write_bytes(data)
            counts["pfs0_single"] += 1
            if probes["pfs0_single_tid"] is None:
                probes["pfs0_single_tid"] = f"{tid:016X}"
                probes["pfs0_single_name"] = fname
        elif roll < 45:
            # Multi-content named PFS0 bundle (base + update + txt) with no outer title ID.
            fname = f"Bundle_{i:06d}.nsp"
            data = make_pfs0([
                (f"Base [{base_tid:016X}][v0].nca", b"NCA0"),
                (f"Update [{upd_tid:016X}][v65536].nca", b"NCA1"),
                ("notes.txt", b"ok"),
            ])
            (shard_dir / fname).write_bytes(data)
            counts["pfs0_bundle"] += 1
            if probes["bundle_upd_tid"] is None:
                probes["bundle_upd_tid"] = f"{upd_tid:016X}"
                probes["bundle_name"] = fname
        elif roll < 48:
            # Malformed / truncated PFS0 archive (archive_invalid = true).
            fname = f"Corrupt_{i:06d} [{upd_tid:016X}][v131072].nsp"
            data = make_pfs0([(f"Upd [{upd_tid:016X}][v131072].nca", b"NCA1")])[:-2]
            (shard_dir / fname).write_bytes(data)
            counts["pfs0_corrupt"] += 1
        elif roll < 50:
            # Filename/archive metadata conflict PFS0.
            fname = f"Mismatch_{i:06d} [{upd_tid:016X}][v131072].nsp"
            data = make_pfs0([(f"Upd [{upd_tid:016X}][v65536].nca", b"NCA1")])
            (shard_dir / fname).write_bytes(data)
            counts["pfs0_mismatch"] += 1
        elif roll < 75:
            # Non-empty opaque file (>= 4 bytes: exercises open + stat_fd + 4-byte pread).
            ext = ("nsp", "xci", "nsz")[i % 3]
            fname = f"Opaque16_{i:06d} [{base_tid:016X}][v0].{ext}"
            (shard_dir / fname).write_bytes(opaque_payload)
            counts["opaque_nonempty"] += 1
        else:
            # Zero-byte opaque file (< 4 bytes: fast-path in inspect_archive_file).
            ext = ("nsp", "xci", "nsz", "xcz")[i % 4]
            fname = f"Opaque0_{i:06d} [{base_tid:016X}][v0].{ext}"
            (shard_dir / fname).touch()
            counts["opaque_zero"] += 1

    gen_s = time.perf_counter() - t0
    return counts, probes, round(gen_s, 3)


def sha256_file(path: Path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def verify_server_output(get, root: Path, counts, probes, mode: str):
    settings = json.loads(get("/api/settings")[0])
    assert settings["library"]["watcher"]["enabled"] is False, settings["library"]["watcher"]

    health = json.loads(get("/health", headers={})[0])
    assert health["catalog_files"] == counts["total"], (health, counts["total"])

    index_path = root / "data" / "blood-files.json"
    assert index_path.exists(), "blood-files.json missing after scan"
    index_data = json.loads(index_path.read_bytes())
    assert index_data["version"] == 2, index_data.get("version")
    assert len(index_data["entries"]) == counts["total"], len(index_data["entries"])
    assert index_data["next_id"] == counts["total"] + 1, index_data["next_id"]

    if mode == "mixed":
        if probes["pfs0_single_tid"]:
            res = json.loads(get("/api/search?q=" + probes["pfs0_single_tid"])[0])
            names = [e["name"] for e in res["entries"]]
            assert probes["pfs0_single_name"] in names, (probes["pfs0_single_name"], names[:5])
        if probes["bundle_upd_tid"]:
            res = json.loads(get("/api/search?q=" + probes["bundle_upd_tid"])[0])
            names = [e["name"] for e in res["entries"]]
            assert probes["bundle_name"] in names, (probes["bundle_name"], names[:5])
        multi = json.loads(get("/multi")[0])
        assert len(multi["files"]) == counts["pfs0_bundle"], (len(multi["files"]), counts["pfs0_bundle"])

    catalog_bytes = get("/api/catalog")[0]
    catalog_hash = hashlib.sha256(catalog_bytes).hexdigest()[:16]
    index_hash = sha256_file(index_path)[:16]
    return {
        "catalog_files": health["catalog_files"],
        "catalog_bytes": len(catalog_bytes),
        "catalog_sha256": catalog_hash,
        "index_bytes": index_path.stat().st_size,
        "index_sha256": index_hash,
        "multi_files": counts["pfs0_bundle"] if mode == "mixed" else 0,
    }


def verify_selected_isolation(get, root: Path, expected_total: int):
    probe_file = root / ROOT_B / "s00" / "IsolationProbe [01007FFE00000000][v0].nsp"
    probe_file.write_bytes(b"OPAQUE_PROBE")
    try:
        res_sel = json.loads(
            get("/api/library/scan", 200, "POST", JSON_HEADERS, json.dumps({"path": ROOT_A}))[0]
        )
        assert res_sel["success"] is True, res_sel
        assert json.loads(get("/health", headers={})[0])["catalog_files"] == expected_total

        res_full = json.loads(get("/api/library/scan", 200, "POST", JSON_HEADERS, "{}")[0])
        assert res_full["success"] is True, res_full
        assert json.loads(get("/health", headers={})[0])["catalog_files"] == expected_total + 1
    finally:
        if probe_file.exists():
            probe_file.unlink()
        res_restore = json.loads(get("/api/library/scan", 200, "POST", JSON_HEADERS, "{}")[0])
        assert res_restore["success"] is True, res_restore
        assert json.loads(get("/health", headers={})[0])["catalog_files"] == expected_total


def verify_cleanup_exclusions(get, probes):
    res_cfg = json.loads(
        get(
            "/api/settings/library/management",
            200,
            "POST",
            JSON_HEADERS,
            json.dumps({"organizer": {"enabled": False}, "delete_older_updates": True}),
        )[0]
    )
    assert res_cfg["success"] is True, res_cfg
    report = json.loads(
        get(
            "/api/library/organize/apply",
            200,
            "POST",
            JSON_HEADERS,
            json.dumps({"confirm": True, "confirm_delete": True}),
        )[0]
    )
    assert report["success"] is True, report
    assert report["deleted_updates"] == 0, report
    for p in probes["cleanup_old_paths"]:
        assert p.exists(), f"Excluded older update was unexpectedly deleted: {p}"
    return report


def run_benchmark(binary: Path, count: int, seed: int, mode: str,
                  cold_trials: int, warm_trials: int, timeout: int,
                  run_cleanup_check: bool):
    smoke.BINARY = binary.resolve()
    with tempfile.TemporaryDirectory(prefix=f"ownfoil-scan-bench-{mode}-{count}-") as work:
        root = Path(work)
        write_config(root)
        counts, probes, gen_s = generate_fixture(root, count, seed, mode)

        # 1. Cold startup benchmark (fresh data/ per trial, no blood-files.json).
        cold_samples = []
        cold_hwm_kib = []
        cold_rss_kib = []
        first_verify = None

        for trial in range(cold_trials):
            data_dir = root / "data"
            if data_dir.exists():
                shutil.rmtree(data_dir)
            proc_info = []
            t0 = time.perf_counter_ns()
            with smoke.serve(
                root,
                roots=(ROOT_A, ROOT_B),
                interval=3600,
                timeout=timeout,
                process=proc_info,
            ) as get:
                cold_ms = (time.perf_counter_ns() - t0) / 1e6
                p, _port = proc_info[0]
                hwm, rss = read_proc_rss_kib(p.pid)
                assert hwm < MAX_RSS_KIB, f"Peak RSS exceeded 2 GiB: {hwm} KiB"
                cold_samples.append(cold_ms)
                cold_hwm_kib.append(hwm)
                cold_rss_kib.append(rss)

                health = json.loads(get("/health", headers={})[0])
                assert health["catalog_files"] == count, health
                if trial == 0:
                    first_verify = verify_server_output(get, root, counts, probes, mode)
                else:
                    idx_hash = sha256_file(root / "data" / "blood-files.json")[:16]
                    assert idx_hash == first_verify["index_sha256"], (idx_hash, first_verify["index_sha256"])

        # 2. Warm selected-root & warm full rescan benchmark (same persistent data/ and live server).
        warm_selected_samples = []
        warm_full_samples = []
        warm_proc_info = []
        t_warm_boot = time.perf_counter_ns()
        with smoke.serve(
            root,
            roots=(ROOT_A, ROOT_B),
            interval=3600,
            timeout=timeout,
            process=warm_proc_info,
        ) as get:
            warm_boot_ms = (time.perf_counter_ns() - t_warm_boot) / 1e6
            p, _port = warm_proc_info[0]
            # Confirm watcher off and catalog count before timed trials (without /api/catalog spike).
            settings = json.loads(get("/api/settings")[0])
            assert settings["library"]["watcher"]["enabled"] is False, settings["library"]["watcher"]
            assert json.loads(get("/health", headers={})[0])["catalog_files"] == count
            hwm_after_warm_boot, rss_after_warm_boot = read_proc_rss_kib(p.pid)
            assert hwm_after_warm_boot < MAX_RSS_KIB, f"Peak RSS exceeded 2 GiB: {hwm_after_warm_boot} KiB"

            sel_body = json.dumps({"path": ROOT_A})
            for _ in range(warm_trials):
                t0 = time.perf_counter_ns()
                res = json.loads(get("/api/library/scan", 200, "POST", JSON_HEADERS, sel_body)[0])
                dt_ms = (time.perf_counter_ns() - t0) / 1e6
                assert res["success"] is True and res["errors"] == [], res
                warm_selected_samples.append(dt_ms)

            hwm_after_selected, rss_after_selected = read_proc_rss_kib(p.pid)
            assert hwm_after_selected < MAX_RSS_KIB, f"Peak RSS exceeded 2 GiB: {hwm_after_selected} KiB"

            for _ in range(warm_trials):
                t0 = time.perf_counter_ns()
                res = json.loads(get("/api/library/scan", 200, "POST", JSON_HEADERS, "{}")[0])
                dt_ms = (time.perf_counter_ns() - t0) / 1e6
                assert res["success"] is True and res["errors"] == [], res
                warm_full_samples.append(dt_ms)

            hwm_after_full, rss_after_full = read_proc_rss_kib(p.pid)
            assert hwm_after_full < MAX_RSS_KIB, f"Peak RSS exceeded 2 GiB: {hwm_after_full} KiB"

            warm_verify_end = verify_server_output(get, root, counts, probes, mode)
            assert warm_verify_end["catalog_sha256"] == first_verify["catalog_sha256"]
            assert warm_verify_end["index_sha256"] == first_verify["index_sha256"]

            # Post-trial functional checks (do not affect timed samples).
            verify_selected_isolation(get, root, count)
            cleanup_checked = False
            if run_cleanup_check and mode == "mixed" and probes["cleanup_old_paths"]:
                verify_cleanup_exclusions(get, probes)
                cleanup_checked = True

            hwm_final, rss_final = read_proc_rss_kib(p.pid)
            assert hwm_final < MAX_RSS_KIB, f"Peak RSS exceeded 2 GiB: {hwm_final} KiB"

        logical_bytes, alloc_bytes = measure_dir_bytes(root)
        assert logical_bytes < MAX_DISK_BYTES and alloc_bytes < MAX_DISK_BYTES, (logical_bytes, alloc_bytes)

        return {
            "mode": mode,
            "count": count,
            "seed": seed,
            "fixture_gen_s": gen_s,
            "counts": counts,
            "disk_logical_bytes": logical_bytes,
            "disk_allocated_bytes": alloc_bytes,
            "verification": {
                **first_verify,
                "selected_isolation_ok": True,
                "cleanup_exclusions_checked": cleanup_checked,
            },
            "cold_startup": {
                **summarize_ms(cold_samples),
                "peak_rss_kib": max(cold_hwm_kib),
                "median_rss_kib": int(statistics.median(cold_rss_kib)),
                "hwm_samples_kib": cold_hwm_kib,
            },
            "warm_startup_ms": round(warm_boot_ms, 2),
            "warm_selected_rescan": {
                "root": ROOT_A,
                "root_files": counts["root_a"],
                **summarize_ms(warm_selected_samples),
                "peak_rss_kib": hwm_after_selected,
                "rss_kib": rss_after_selected,
            },
            "warm_full_rescan": {
                "root_files": counts["total"],
                **summarize_ms(warm_full_samples),
                "peak_rss_kib": hwm_after_full,
                "rss_kib": rss_after_full,
            },
            "warm_server_rss": {
                "after_warm_boot_hwm_kib": hwm_after_warm_boot,
                "after_warm_boot_rss_kib": rss_after_warm_boot,
                "final_hwm_kib": hwm_final,
                "final_rss_kib": rss_final,
            },
        }


def print_summary(report):
    meta = report["environment"]
    print(f"=== Ownfoil Scan Benchmark ({meta['git_short']}) ===")
    print(f"CPU: {meta['cpu_model']} ({meta['online_cpus']} online) | {meta['kernel']}")
    print(f"Binary: {meta['binary_path']} ({meta['binary_size_bytes']} B) | {meta['blood_version']}")
    print(f"Workdir FS: {meta['workdir_fs']} | nice: {meta['nice_value']} | watcher: off")
    print()
    for r in report["runs"]:
        c = r["counts"]
        print(
            f"[{r['mode']} · {r['count']:,} files · seed={r['seed']} · "
            f"roots={c['root_a']:,}/{c['root_b']:,} · PFS0={c['pfs0_single'] + c['pfs0_bundle'] + c['pfs0_corrupt'] + c['pfs0_mismatch']:,} "
            f"(bundles={c['pfs0_bundle']:,})]"
        )
        print(
            f"  disk: {r['disk_logical_bytes'] / (1024*1024):.2f} MiB logical / "
            f"{r['disk_allocated_bytes'] / (1024*1024):.2f} MiB alloc | "
            f"index: {r['verification']['index_bytes'] / (1024*1024):.2f} MiB "
            f"(sha256={r['verification']['index_sha256']}) | "
            f"catalog sha256={r['verification']['catalog_sha256']}"
        )
        cs = r["cold_startup"]
        ws = r["warm_selected_rescan"]
        wf = r["warm_full_rescan"]
        print(
            f"  cold startup ({cs['trials']}x):         median {cs['median_ms']:8.2f} ms | "
            f"p95 {cs['p95_ms']:8.2f} ms | peak RSS {cs['peak_rss_kib'] / 1024:6.2f} MiB"
        )
        print(
            f"  warm selected {ws['root']} ({ws['trials']}x): median {ws['median_ms']:8.2f} ms | "
            f"p95 {ws['p95_ms']:8.2f} ms | peak RSS {ws['peak_rss_kib'] / 1024:6.2f} MiB"
        )
        print(
            f"  warm full ({wf['trials']}x):            median {wf['median_ms']:8.2f} ms | "
            f"p95 {wf['p95_ms']:8.2f} ms | peak RSS {wf['peak_rss_kib'] / 1024:6.2f} MiB"
        )
        print()


def main():
    parser = argparse.ArgumentParser(description="Repeatable ownfoil scan benchmarks.")
    parser.add_argument("--binary", type=Path, default=smoke.BINARY, help="Path to ownfoil binary")
    parser.add_argument("--counts", default="1000,100000", help="Comma-separated file counts")
    parser.add_argument("--seed", type=int, default=20270101, help="Fixture PRNG seed")
    parser.add_argument("--mode", choices=("mixed", "opaque", "both"), default="both")
    parser.add_argument("--cold-trials", type=int, default=7, help="Cold trials for <= 10k files")
    parser.add_argument("--warm-trials", type=int, default=15, help="Warm trials for <= 10k files")
    parser.add_argument("--large-cold-trials", type=int, default=5, help="Cold trials for > 10k files")
    parser.add_argument("--large-warm-trials", type=int, default=7, help="Warm trials for > 10k files")
    parser.add_argument("--timeout", type=int, default=180, help="Server/HTTP timeout in seconds")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional JSON report path")
    parser.add_argument("--skip-cleanup-check", action="store_true")
    args = parser.parse_args()

    counts = [int(x.strip()) for x in args.counts.split(",") if x.strip()]
    modes = ["mixed", "opaque"] if args.mode == "both" else [args.mode]

    with tempfile.TemporaryDirectory(prefix="ownfoil-env-") as env_dir:
        meta = gather_env_metadata(args.binary, Path(env_dir))

    runs = []
    for count in counts:
        ct = args.cold_trials if count <= 10_000 else args.large_cold_trials
        wt = args.warm_trials if count <= 10_000 else args.large_warm_trials
        for mode in modes:
            run_cleanup = (not args.skip_cleanup_check) and (count <= 5_000)
            result = run_benchmark(
                binary=args.binary,
                count=count,
                seed=args.seed,
                mode=mode,
                cold_trials=ct,
                warm_trials=wt,
                timeout=args.timeout,
                run_cleanup_check=run_cleanup,
            )
            runs.append(result)

    report = {"environment": meta, "runs": runs}
    print_summary(report)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
