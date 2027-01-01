"""Response benchmarks for Ownfoil (Blood) on deterministic synthetic libraries.

Measures cold/first and warm repeated loopback responses for catalog, sections,
titles, search, and bounded GraphQL queries at 1k and (where feasible) 100k
synthetic files using the existing ./ownfoil binary and tests/smoke.py harness.
"""
import argparse
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import platform
import random
import shutil
import statistics
import subprocess
import tempfile
import time

import smoke

DEFAULT_SEED = 20270101
CACHE_LIMIT_BYTES = 8_388_608
MAX_RSS_KIB = 2 * 1024 * 1024  # 2 GiB safety limit

ADJECTIVES = (
    "Amber", "Azure", "Cobalt", "Crimson", "Emerald", "Golden", "Iron", "Jade",
    "Lunar", "Obsidian", "Opal", "Ruby", "Sable", "Silver", "Solar", "Velvet",
)
NOUNS = (
    "Blade", "Chronicle", "Compass", "Crown", "Drifter", "Echo", "Frontier",
    "Harbor", "Horizon", "Kingdom", "Labyrinth", "Odyssey", "Quest", "Relic",
    "Spire", "Voyage",
)

SPHAIRA_ALL_QUERY = """
query SphairaAll($page: Int!, $pageSize: Int!) {
  apps(
    owned: true
    appType: [BASE]
    groupByAppId: true
    orderBy: { field: NAME, direction: ASC }
    page: $page
    pageSize: $pageSize
  ) {
    total
    items {
      appId
      appType
      owned
      downloadUrl
      downloadSize
      downloadExtension
      latestOwnedVersion { version }
      titledb {
        titleId
        icon(size: THUMB) { url local }
      }
    }
  }
}
""".strip()

SPHAIRA_SEARCH_QUERY = """
query SphairaSearch($page: Int!, $pageSize: Int!, $search: String) {
  apps(
    owned: true
    appType: [BASE]
    groupByAppId: true
    search: $search
    orderBy: { field: NAME, direction: ASC }
    page: $page
    pageSize: $pageSize
  ) {
    total
    items {
      appId
      titleId
      appType
      downloadUrl
      downloadExtension
    }
  }
}
""".strip()

SPHAIRA_TITLE_DETAIL_QUERY = """
query TitleDetail($id: ID!) {
  title(titleId: $id) {
    titleId
    ownership { haveBase upToDate complete }
    banner(size: CLIENT) { url local }
    fullBanner: banner(size: SCREEN) { url local }
    availableVersions { version releaseDate }
    screenshots(size: CLIENT) { url local }
    full: screenshots(size: SCREEN) { url local }
    base: apps(owned: true, appType: [BASE]) {
      downloadSize
      downloadUrl
      downloadExtension
      latestOwnedVersion { version }
    }
    updates: apps(owned: true, appType: [UPDATE]) {
      appVersion
      downloadUrl
      downloadExtension
    }
    dlc: apps(owned: true, appType: [DLC]) {
      appId
      appVersion
      downloadUrl
      downloadExtension
    }
  }
}
""".strip()

LARGE_MULTIROOT_QUERY = """
fragment AppSummary on App {
  appId
  titleId
  appType
  appVersion
  owned
  downloadUrl
  downloadExtension
}

query LargeBoundedDashboard(
  $titlePageSize: Int!
  $filePageSize: Int!
  $appPageSize: Int!
) {
  titles(owned: true, orderBy: { field: ID, direction: ASC }, page: 1, pageSize: $titlePageSize) {
    total
    items {
      titleId
      name
      ownership { haveBase upToDate complete }
      apps {
        ...AppSummary
        files { id filename size }
      }
    }
  }
  updates: apps(owned: true, appType: [UPDATE], orderBy: { field: ID, direction: ASC }, page: 1, pageSize: $appPageSize) {
    total
    items { ...AppSummary }
  }
  dlc: apps(owned: true, appType: [DLC], orderBy: { field: ID, direction: ASC }, page: 1, pageSize: $appPageSize) {
    total
    items { ...AppSummary }
  }
  files(orderBy: { field: SIZE, direction: DESC }, page: 1, pageSize: $filePageSize) {
    total
    items {
      id
      filename
      size
      library { id path }
    }
  }
  stats {
    totalFiles
    totalSize
    identifiedFiles
    totalApps
    ownedApps
    appsByType { key count owned }
    filesByExtension { key count size }
  }
}
""".strip()


def read_proc_memory_kib(pid):
    """Return (vm_rss_kib, vm_hwm_kib) from /proc/<pid>/status."""
    rss = 0
    hwm = 0
    status_path = Path(f"/proc/{pid}/status")
    if not status_path.exists():
        return rss, hwm
    for line in status_path.read_text().splitlines():
        if line.startswith("VmRSS:"):
            rss = int(line.split()[1])
        elif line.startswith("VmHWM:"):
            hwm = int(line.split()[1])
    return rss, hwm


def percentile_nearest_rank(values, pct):
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return ordered[idx]


def collect_host_and_build_info(binary_path):
    cpu_model = platform.processor() or "unknown"
    cpu_info = Path("/proc/cpuinfo")
    if cpu_info.exists():
        for line in cpu_info.read_text().splitlines():
            if line.startswith("model name"):
                cpu_model = line.split(":", 1)[1].strip()
                break

    def cmd_out(cmd):
        try:
            return subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL).strip()
        except Exception:
            return "unknown"

    repo_root = Path(__file__).resolve().parents[1]
    binary_stat = binary_path.stat()
    binary_sha = hashlib.sha256(binary_path.read_bytes()).hexdigest()
    return {
        "os": platform.platform(),
        "kernel": platform.release(),
        "arch": platform.machine(),
        "cpu_model": cpu_model,
        "online_cpus": os.cpu_count(),
        "python": platform.python_version(),
        "git_head": cmd_out(["git", "-C", str(repo_root), "rev-parse", "--short", "HEAD"]),
        "git_full": cmd_out(["git", "-C", str(repo_root), "rev-parse", "HEAD"]),
        "blood_version": cmd_out(["blood", "--version"]),
        "binary_path": str(binary_path),
        "binary_size_bytes": binary_stat.st_size,
        "binary_sha256": binary_sha,
        "binary_file_info": cmd_out(["file", "-b", str(binary_path)]),
    }


def populate_synthetic_library(root, file_count, seed):
    """Create a deterministic mixed synthetic library (60% base, 20% update, 20% DLC).

    Files are 0-byte placeholders sharded across 100 subdirectories so disk usage
    stays minimal (<50 MiB metadata even at 100k files) and directory creation is fast.
    """
    rng = random.Random(seed)
    lib = root / "library"
    lib.mkdir(parents=True, exist_ok=True)
    buckets = min(100, max(1, file_count // 100))
    for b in range(buckets):
        (lib / f"b{b:02d}").mkdir(exist_ok=True)

    # Watcher off, discovery off, TitleDB off (offline, deterministic benchmark).
    (root / "config").mkdir(exist_ok=True)
    (root / "config" / "settings.yaml").write_text(
        "library:\n"
        "  watcher:\n"
        "    enabled: false\n"
        "services:\n"
        "  discovery:\n"
        "    enabled: false\n"
    )
    (root / "app.toml").write_text(
        '[titledb]\n'
        'enabled = false\n'
        'region = "US"\n'
        'language = "en"\n'
    )

    counts = {"base": 0, "update": 0, "dlc": 0}
    target_family_tag = "FAM00001"
    target_family_hits = 0
    broad_word = ADJECTIVES[0]  # "Amber"
    broad_hits = 0
    gql_search_term = "01000000001"
    gql_search_hits = 0
    detail_title_id = None

    # Each 5-file family creates 3 base games (slots 0, 1, 2), 1 update for slot 0 (slot 3),
    # and 1 DLC for slot 0 (slot 4). Base high prefixes are spaced by 0x10 so DLC high+1
    # prefixes never collide with any other title ID.
    for i in range(file_count):
        family = i // 5
        slot = i % 5
        bucket_dir = lib / f"b{family % buckets:02d}"
        adj = ADJECTIVES[rng.randrange(len(ADJECTIVES))]
        noun = NOUNS[rng.randrange(len(NOUNS))]
        ext = "nsp" if (i % 7 != 0) else ("xci" if slot < 3 else "nsz")
        fam_tag = f"FAM{family:05d}"

        if slot < 3:
            title_seq = family * 3 + slot + 1
            base_high = 0x0100000000000 + title_seq * 0x10
            tid = f"{base_high:013X}000"
            ver = 0
            kind = "base"
            if family == 1 and slot == 0:
                detail_title_id = tid
            filename = f"{adj} {noun} {fam_tag} S{slot} [{tid}][v{ver}].{ext}"
        elif slot == 3:
            title_seq = family * 3 + 1
            base_high = 0x0100000000000 + title_seq * 0x10
            tid = f"{base_high:013X}800"
            ver = 65536
            kind = "update"
            filename = f"{adj} {noun} {fam_tag} Upd [{tid}][v{ver}].{ext}"
        else:
            title_seq = family * 3 + 1
            base_high = 0x0100000000000 + title_seq * 0x10
            tid = f"{base_high + 1:013X}001"
            ver = 0
            kind = "dlc"
            filename = f"{adj} {noun} {fam_tag} Dlc [{tid}][v{ver}].{ext}"

        counts[kind] += 1
        if fam_tag == target_family_tag:
            target_family_hits += 1
        if broad_word.lower() in filename.lower():
            broad_hits += 1
        if kind == "base" and gql_search_term.lower() in tid.lower():
            gql_search_hits += 1

        os.close(os.open(bucket_dir / filename, os.O_CREAT | os.O_WRONLY, 0o644))

    return {
        "seed": seed,
        "file_count": file_count,
        "buckets": buckets,
        "counts": counts,
        "titles_total": counts["base"] + counts["dlc"],
        "target_family_tag": target_family_tag,
        "target_family_hits": target_family_hits,
        "broad_word": broad_word,
        "broad_hits": broad_hits,
        "gql_search_term": gql_search_term,
        "gql_search_hits": gql_search_hits,
        "detail_title_id": detail_title_id,
    }


def check_rss_guard(pid, label):
    rss, hwm = read_proc_memory_kib(pid)
    if hwm >= MAX_RSS_KIB:
        raise MemoryError(
            f"Server VmHWM {hwm} KiB exceeded 2 GiB guard during {label}"
        )
    return rss, hwm


def bench_endpoint(request, pid, name, method, path, *, headers, body=None,
                   expected_status=200, trials=25, verify_fn=None,
                   check_stable_hash=True, heavy_trials=None):
    """Run 1 cold/verification call plus `trials` warm calls and verify results."""
    t0 = time.perf_counter_ns()
    cold_body, cold_headers = request(path, status=expected_status, method=method,
                                      headers=headers, body=body)
    cold_ms = (time.perf_counter_ns() - t0) / 1e6
    cold_sha = hashlib.sha256(cold_body).hexdigest()[:16]
    cold_len = len(cold_body)

    if verify_fn is not None:
        verify_fn(cold_body, cold_headers)

    rss, hwm = check_rss_guard(pid, f"{name} (cold)")

    eff_trials = trials
    if heavy_trials is not None and (cold_len > CACHE_LIMIT_BYTES or cold_ms > 250.0):
        eff_trials = heavy_trials

    samples = []
    for _ in range(eff_trials):
        start = time.perf_counter_ns()
        resp_body, _ = request(path, status=expected_status, method=method,
                               headers=headers, body=body)
        samples.append((time.perf_counter_ns() - start) / 1e6)
        if check_stable_hash:
            assert resp_body == cold_body, f"{name}: response bytes changed across warm trials"

    rss, hwm = check_rss_guard(pid, f"{name} (warm)")
    return {
        "name": name,
        "method": method,
        "path": path,
        "status": expected_status,
        "trials": eff_trials,
        "cold_ms": round(cold_ms, 2),
        "median_ms": round(statistics.median(samples), 2),
        "p95_ms": round(percentile_nearest_rank(samples, 95), 2),
        "min_ms": round(min(samples), 2),
        "max_ms": round(max(samples), 2),
        "bytes": cold_len,
        "cached_eligible": cold_len <= CACHE_LIMIT_BYTES,
        "sha256": cold_sha,
        "rss_kib": rss,
        "hwm_kib": hwm,
        "verified": True,
    }, cold_body, cold_headers


def run_suite(binary_path, file_count, seed, trials, heavy_trials,
              startup_timeout, request_timeout, graphql_probe_timeout,
              skip_graphql):
    smoke.BINARY = binary_path.resolve()
    json_headers = {**smoke.AUTH, "Content-Type": "application/json"}

    with tempfile.TemporaryDirectory(prefix=f"ownfoil-bench-{file_count}-") as work:
        root = Path(work)
        t_gen = time.perf_counter()
        meta = populate_synthetic_library(root, file_count, seed)
        gen_s = time.perf_counter() - t_gen

        procs = []
        t_start = time.perf_counter()
        with smoke.serve(
            root,
            public=False,
            binary=binary_path.resolve(),
            interval=86400,
            timeout=startup_timeout,
            extra_args=("--settings", "./config/settings.yaml", "-c", "./app.toml"),
            extra_env={
                "OWNFOIL_AUTO_REFRESH": "false",
                "OWNFOIL_FETCH_MEDIA": "false",
                "OWNFOIL_DISCOVERY": "false",
            },
            process=procs,
        ) as request:
            startup_s = time.perf_counter() - t_start
            proc, port = procs[0]
            health = json.loads(request("/health", headers={})[0])
            assert health["status"] == "ok" and health["catalog_files"] == file_count, health
            boot_rss, boot_hwm = check_rss_guard(proc.pid, "startup")

            # Use a request helper with explicit per-request timeout.
            def req(path, status=200, method="GET", headers=smoke.AUTH, body=None,
                    timeout=request_timeout):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
                try:
                    conn.request(method, path, body=body, headers=headers)
                    res = conn.getresponse()
                    data = res.read()
                    if status is None:
                        return res.status, data, res.headers
                    assert res.status == status, (path, status, res.status, data[:200])
                    return data, res.headers
                finally:
                    conn.close()

            results = []
            notes = []

            # 1. /api/catalog
            def verify_catalog(raw, hdrs):
                assert "application/json" in hdrs.get("Content-Type", "")
                doc = json.loads(raw)
                assert doc["success"] == "ok"
                assert doc["total"] == file_count
                assert len(doc["entries"]) == file_count
                assert len(doc["files"]) == file_count
                assert len(doc["sections"]) == 5

            r, _, _ = bench_endpoint(
                req, proc.pid, "catalog", "GET", "/api/catalog",
                headers=smoke.AUTH, trials=trials, heavy_trials=heavy_trials,
                verify_fn=verify_catalog,
            )
            results.append(r)

            # 2. /api/shop/sections (default limit=50, cache-eligible <= 8 MiB)
            def verify_sections(limit):
                def _check(raw, hdrs):
                    assert "application/json" in hdrs.get("Content-Type", "")
                    doc = json.loads(raw)
                    by_id = {s["id"]: s for s in doc["sections"]}
                    assert list(by_id.keys()) == ["new", "recommended", "updates", "dlc", "all"]
                    assert len(by_id["new"]["items"]) == min(limit, meta["counts"]["base"])
                    assert len(by_id["recommended"]["items"]) == min(limit, meta["counts"]["base"])
                    assert len(by_id["updates"]["items"]) == min(limit, meta["counts"]["update"])
                    assert len(by_id["dlc"]["items"]) == min(limit, meta["counts"]["dlc"])
                    assert by_id["all"]["total"] == file_count
                    assert len(by_id["all"]["items"]) == file_count
                return _check

            r, _, _ = bench_endpoint(
                req, proc.pid, "shop_sections_default", "GET", "/api/shop/sections",
                headers=smoke.AUTH, trials=trials, heavy_trials=heavy_trials,
                verify_fn=verify_sections(50),
            )
            results.append(r)

            # 3. /api/shop/sections?limit=20 (uncached non-default limit)
            r, _, _ = bench_endpoint(
                req, proc.pid, "shop_sections_limit20", "GET", "/api/shop/sections?limit=20",
                headers=smoke.AUTH, trials=trials, heavy_trials=heavy_trials,
                verify_fn=verify_sections(20),
            )
            results.append(r)

            # 4. /api/sections (metadata list)
            def verify_sections_list(raw, _hdrs):
                doc = json.loads(raw)
                assert [s["id"] for s in doc["sections"]] == ["new", "recommended", "updates", "dlc", "all"]

            r, _, _ = bench_endpoint(
                req, proc.pid, "sections_list", "GET", "/api/sections",
                headers=smoke.AUTH, trials=trials, heavy_trials=heavy_trials,
                verify_fn=verify_sections_list,
            )
            results.append(r)

            # 5. /api/sections/games (filtered base entries, uncached)
            def verify_sections_games(raw, _hdrs):
                doc = json.loads(raw)
                assert doc["total"] == meta["counts"]["base"]
                assert len(doc["entries"]) == meta["counts"]["base"]
                assert all(e["kind"] == "base" for e in doc["entries"][:25])

            r, _, _ = bench_endpoint(
                req, proc.pid, "sections_games", "GET", "/api/sections/games",
                headers=smoke.AUTH, trials=trials, heavy_trials=heavy_trials,
                verify_fn=verify_sections_games,
            )
            results.append(r)

            # 6. /api/titles
            def verify_titles(raw, _hdrs):
                doc = json.loads(raw)
                assert doc["total"] == meta["titles_total"], (doc["total"], meta["titles_total"])
                assert len(doc["games"]) == meta["titles_total"]

            r, _, _ = bench_endpoint(
                req, proc.pid, "titles", "GET", "/api/titles",
                headers=smoke.AUTH, trials=trials, heavy_trials=heavy_trials,
                verify_fn=verify_titles,
            )
            results.append(r)

            # 7. /api/search?q=<selective>
            q_sel = meta["target_family_tag"]

            def verify_search_sel(raw, _hdrs):
                doc = json.loads(raw)
                assert doc["query"] == q_sel
                assert len(doc["entries"]) == meta["target_family_hits"]
                assert len(doc["files"]) == meta["target_family_hits"]
                assert all(q_sel.lower() in e["name"].lower() for e in doc["entries"])

            r, _, _ = bench_endpoint(
                req, proc.pid, "search_selective", "GET", f"/api/search?q={q_sel}",
                headers=smoke.AUTH, trials=trials, heavy_trials=heavy_trials,
                verify_fn=verify_search_sel,
            )
            results.append(r)

            # 8. /api/search?q=<broad>
            q_broad = meta["broad_word"]

            def verify_search_broad(raw, _hdrs):
                doc = json.loads(raw)
                assert doc["query"] == q_broad
                assert len(doc["entries"]) == meta["broad_hits"]
                assert all(q_broad.lower() in e["name"].lower() for e in doc["entries"][:50])

            r, _, _ = bench_endpoint(
                req, proc.pid, "search_broad", "GET", f"/api/search?q={q_broad}",
                headers=smoke.AUTH, trials=trials, heavy_trials=heavy_trials,
                verify_fn=verify_search_broad,
            )
            results.append(r)

            # 9. Bounded GraphQL benchmarks (with feasibility probe on large catalogs)
            gql_feasible = not skip_graphql
            if skip_graphql:
                notes.append("GraphQL skipped via --skip-graphql")
            elif file_count >= 10_000:
                probe_payload = json.dumps({
                    "query": SPHAIRA_ALL_QUERY,
                    "variables": {"page": 1, "pageSize": 40},
                })
                t_probe = time.perf_counter_ns()
                try:
                    raw_probe, _ = req(
                        "/api/graphql", status=200, method="POST",
                        headers=json_headers, body=probe_payload,
                        timeout=graphql_probe_timeout,
                    )
                    probe_ms = (time.perf_counter_ns() - t_probe) / 1e6
                    probe_doc = json.loads(raw_probe)
                    assert "errors" not in probe_doc, probe_doc
                    assert probe_doc["data"]["apps"]["total"] == meta["counts"]["base"]
                    assert len(probe_doc["data"]["apps"]["items"]) == 40
                    p_rss, p_hwm = check_rss_guard(proc.pid, "graphql_probe")
                    notes.append(
                        f"GraphQL 100k bounded probe succeeded in {probe_ms:.1f} ms "
                        f"(RSS={p_rss} KiB, HWM={p_hwm} KiB)"
                    )
                    if probe_ms > 5000.0:
                        gql_feasible = False
                        notes.append(
                            f"Skipping repeated GraphQL trials at {file_count} files: "
                            f"single bounded query took {probe_ms:.1f} ms (>5000 ms budget)"
                        )
                        results.append({
                            "name": "gql_sphaira_all_probe_only",
                            "method": "POST",
                            "path": "/api/graphql",
                            "status": 200,
                            "trials": 0,
                            "cold_ms": round(probe_ms, 2),
                            "median_ms": None,
                            "p95_ms": None,
                            "min_ms": None,
                            "max_ms": None,
                            "bytes": len(raw_probe),
                            "cached_eligible": False,
                            "sha256": hashlib.sha256(raw_probe).hexdigest()[:16],
                            "rss_kib": p_rss,
                            "hwm_kib": p_hwm,
                            "verified": True,
                        })
                except Exception as exc:
                    probe_ms = (time.perf_counter_ns() - t_probe) / 1e6
                    p_rss, p_hwm = read_proc_memory_kib(proc.pid)
                    gql_feasible = False
                    notes.append(
                        f"GraphQL infeasible at {file_count} files within "
                        f"{graphql_probe_timeout}s probe ({type(exc).__name__}: {exc}; "
                        f"elapsed={probe_ms:.1f} ms, RSS={p_rss} KiB, HWM={p_hwm} KiB)"
                    )

            if gql_feasible:
                gql_trials = trials if file_count <= 2000 else min(heavy_trials, 5)

                # 9a. Sphaira paginated all_NAME (pageSize=40)
                all_payload = json.dumps({
                    "query": SPHAIRA_ALL_QUERY,
                    "variables": {"page": 1, "pageSize": 40},
                })

                def verify_gql_all(raw, hdrs):
                    doc = json.loads(raw)
                    assert "errors" not in doc, doc
                    apps = doc["data"]["apps"]
                    assert apps["total"] == meta["counts"]["base"]
                    assert len(apps["items"]) == min(40, meta["counts"]["base"])
                    assert hdrs.get("ETag")

                r, _, all_hdrs = bench_endpoint(
                    req, proc.pid, "gql_sphaira_all_p40", "POST", "/api/graphql",
                    headers=json_headers, body=all_payload,
                    trials=gql_trials, heavy_trials=heavy_trials,
                    verify_fn=verify_gql_all,
                )
                results.append(r)

                # 9b. GraphQL ETag 304 conditional check on the same query
                etag = all_hdrs["ETag"]
                r, _, _ = bench_endpoint(
                    req, proc.pid, "gql_sphaira_all_etag304", "POST", "/api/graphql",
                    headers={**json_headers, "If-None-Match": etag}, body=all_payload,
                    expected_status=304, trials=gql_trials, heavy_trials=heavy_trials,
                    verify_fn=lambda raw, _h: assert_empty(raw),
                )
                results.append(r)

                # 9c. Sphaira paginated search (matches appId/titleId prefix)
                search_payload = json.dumps({
                    "query": SPHAIRA_SEARCH_QUERY,
                    "variables": {"page": 1, "pageSize": 40, "search": meta["gql_search_term"]},
                })

                def verify_gql_search(raw, _hdrs):
                    doc = json.loads(raw)
                    assert "errors" not in doc, doc
                    apps = doc["data"]["apps"]
                    assert apps["total"] == meta["gql_search_hits"], (apps["total"], meta["gql_search_hits"])
                    assert len(apps["items"]) == min(40, meta["gql_search_hits"])
                    assert all(meta["gql_search_term"].lower() in it["appId"].lower() for it in apps["items"])

                r, _, _ = bench_endpoint(
                    req, proc.pid, "gql_sphaira_search_p40", "POST", "/api/graphql",
                    headers=json_headers, body=search_payload,
                    trials=gql_trials, heavy_trials=heavy_trials,
                    verify_fn=verify_gql_search,
                )
                results.append(r)

                # 9d. Sphaira TITLE_QUERY detail
                detail_payload = json.dumps({
                    "query": SPHAIRA_TITLE_DETAIL_QUERY,
                    "variables": {"id": meta["detail_title_id"]},
                })

                def verify_gql_detail(raw, _hdrs):
                    doc = json.loads(raw)
                    assert "errors" not in doc, doc
                    t = doc["data"]["title"]
                    assert t["titleId"] == meta["detail_title_id"]
                    assert t["ownership"] == {"haveBase": True, "upToDate": True, "complete": True}
                    assert len(t["base"]) == 1
                    assert len(t["updates"]) == 1 and t["updates"][0]["appVersion"] == 65536
                    assert len(t["dlc"]) == 1

                r, _, _ = bench_endpoint(
                    req, proc.pid, "gql_sphaira_title_detail", "POST", "/api/graphql",
                    headers=json_headers, body=detail_payload,
                    trials=gql_trials, heavy_trials=heavy_trials,
                    verify_fn=verify_gql_detail,
                )
                results.append(r)

                # 9e. Larger bounded multi-root GraphQL document
                large_payload = json.dumps({
                    "query": LARGE_MULTIROOT_QUERY,
                    "variables": {"titlePageSize": 50, "filePageSize": 100, "appPageSize": 50},
                })

                def verify_gql_large(raw, _hdrs):
                    doc = json.loads(raw)
                    assert "errors" not in doc, doc
                    d = doc["data"]
                    assert d["titles"]["total"] == meta["counts"]["base"]
                    assert len(d["titles"]["items"]) == min(50, meta["counts"]["base"])
                    assert d["updates"]["total"] == meta["counts"]["update"]
                    assert len(d["updates"]["items"]) == min(50, meta["counts"]["update"])
                    assert d["dlc"]["total"] == meta["counts"]["dlc"]
                    assert len(d["dlc"]["items"]) == min(50, meta["counts"]["dlc"])
                    assert d["files"]["total"] == file_count
                    assert len(d["files"]["items"]) == min(100, file_count)
                    assert d["stats"]["totalFiles"] == file_count
                    assert d["stats"]["ownedApps"] == file_count

                r, _, _ = bench_endpoint(
                    req, proc.pid, "gql_large_multiroot", "POST", "/api/graphql",
                    headers=json_headers, body=large_payload,
                    trials=gql_trials, heavy_trials=heavy_trials,
                    verify_fn=verify_gql_large,
                )
                results.append(r)

            final_rss, final_hwm = read_proc_memory_kib(proc.pid)

    return {
        "fixture": meta,
        "timings": {
            "fixture_gen_s": round(gen_s, 3),
            "server_startup_s": round(startup_s, 3),
        },
        "memory_kib": {
            "after_startup_rss": boot_rss,
            "after_startup_hwm": boot_hwm,
            "final_rss": final_rss,
            "peak_hwm": final_hwm,
        },
        "results": results,
        "notes": notes,
    }


def assert_empty(raw):
    assert raw == b"", f"expected empty 304 body, got {len(raw)} bytes"


def print_table(suite):
    fx = suite["fixture"]
    mem = suite["memory_kib"]
    print(
        f"\n=== Files: {fx['file_count']} (seed={fx['seed']}, "
        f"base={fx['counts']['base']}, update={fx['counts']['update']}, dlc={fx['counts']['dlc']}, "
        f"startup={suite['timings']['server_startup_s']}s, "
        f"peak VmHWM={mem['peak_hwm']} KiB / {mem['peak_hwm']/1024:.1f} MiB) ==="
    )
    print(
        f"{'Case':<26} {'N':>3} {'Cold ms':>9} {'Med ms':>9} {'p95 ms':>9} "
        f"{'Bytes':>10} {'HWM MiB':>8} {'SHA256':<16}"
    )
    for row in suite["results"]:
        med = f"{row['median_ms']:.2f}" if row["median_ms"] is not None else "n/a"
        p95 = f"{row['p95_ms']:.2f}" if row["p95_ms"] is not None else "n/a"
        print(
            f"{row['name']:<26} {row['trials']:>3} {row['cold_ms']:>9.2f} {med:>9} {p95:>9} "
            f"{row['bytes']:>10} {row['hwm_kib']/1024:>8.1f} {row['sha256']:<16}"
        )
    for note in suite["notes"]:
        print("  note:", note)


def main():
    parser = argparse.ArgumentParser(description="Benchmark Ownfoil HTTP and GraphQL responses.")
    parser.add_argument("binary", nargs="?", type=Path, default=smoke.BINARY)
    parser.add_argument("--files", type=int, nargs="+", default=[1000])
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--trials", type=int, default=25)
    parser.add_argument("--heavy-trials", type=int, default=5)
    parser.add_argument("--startup-timeout", type=float, default=180.0)
    parser.add_argument("--request-timeout", type=float, default=60.0)
    parser.add_argument("--graphql-probe-timeout", type=float, default=20.0)
    parser.add_argument("--skip-graphql", action="store_true")
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args()

    binary_path = args.binary.resolve()
    info = collect_host_and_build_info(binary_path)
    print(
        f"Binary: {info['binary_path']} (git {info['git_head']}, {info['blood_version']}, "
        f"{info['binary_size_bytes']} bytes, sha256={info['binary_sha256'][:16]})"
    )
    print(
        f"Host: {info['cpu_model']} ({info['online_cpus']} online CPUs, {info['arch']}), "
        f"{info['os']}, Python {info['python']}"
    )

    suites = []
    for count in args.files:
        suite = run_suite(
            binary_path,
            count,
            args.seed,
            args.trials,
            args.heavy_trials,
            args.startup_timeout,
            args.request_timeout,
            args.graphql_probe_timeout,
            args.skip_graphql,
        )
        suites.append(suite)
        print_table(suite)

    report = {"host_and_build": info, "suites": suites}
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2) + "\n")
        print(f"\nWrote JSON report to {args.json_out}")


if __name__ == "__main__":
    main()
