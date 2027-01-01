"""Independent HTTP regression suite for bounded GraphQL app pages.

Exercises `tests/bench_responses.py::SPHAIRA_ALL_QUERY`, variants of grouped
owned BASE apps sorted by NAME (and other fields), tie-breaking and null
placement, multi-version BASE apps, multi-content PFS0 bundles, updates and
DLCs, orphan updates/DLCs, auth/role gating (private and public shops), cache
and ETag invalidation (overrides, library scans, settings, TitleDB refresh),
with and without TitleDB, plus optional parity checks against upstream mocked
fixtures when `.local/ownfoil-rs/ownfoil-rs/tests/fixtures` is present.

Usage:
    python3 tests/graph_pages.py [path/to/ownfoil]
    python3 tests/graph_pages.py --save-baseline /tmp/graph_pages_baseline.json
    python3 tests/graph_pages.py --compare-baseline /tmp/graph_pages_baseline.json
"""
import argparse
import base64
import difflib
import http.client
import json
import math
from pathlib import Path
import struct
import sys
import tempfile
import time
from urllib.parse import urlencode

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import bench_responses
import smoke

FIXTURE_PATH = TESTS_DIR / "fixtures" / "graph_pages.json"
UPSTREAM_FIXTURES_DIR = (
    TESTS_DIR.parent / ".local" / "ownfoil-rs" / "ownfoil-rs" / "tests" / "fixtures"
)

SPHAIRA_ALL_QUERY = bench_responses.SPHAIRA_ALL_QUERY
SPHAIRA_SEARCH_QUERY = bench_responses.SPHAIRA_SEARCH_QUERY
SPHAIRA_TITLE_DETAIL_QUERY = bench_responses.SPHAIRA_TITLE_DETAIL_QUERY

SPHAIRA_ALL_DESC_QUERY = """
query SphairaAllDesc($page: Int!, $pageSize: Int!) {
  apps(
    owned: true
    appType: [BASE]
    groupByAppId: true
    orderBy: { field: NAME, direction: DESC }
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

APPS_FLEX_QUERY = """
query AppsFlex(
  $owned: Boolean
  $appType: [AppType!]
  $groupByAppId: Boolean!
  $filter: AppFilter
  $search: String
  $complete: Boolean
  $upToDate: Boolean
  $orderField: OrderField!
  $direction: OrderDirection!
  $page: Int!
  $pageSize: Int!
) {
  apps(
    owned: $owned
    appType: $appType
    groupByAppId: $groupByAppId
    filter: $filter
    search: $search
    complete: $complete
    upToDate: $upToDate
    orderBy: { field: $orderField, direction: $direction }
    page: $page
    pageSize: $pageSize
  ) {
    total
    items {
      id
      appId
      titleId
      appType
      appVersion
      owned
      downloadUrl
      downloadSize
      downloadExtension
      latestOwnedVersion { version owned releaseDate displayVersion }
      versions { version owned releaseDate }
      titledb {
        titleId
        name
        publisher
        source
        icon(size: THUMB) { url local }
        banner(size: THUMB) { url local }
      }
      title {
        titleId
        name
        ownership { haveBase upToDate complete }
      }
    }
  }
}
""".strip()

APPS_WITH_FILES_QUERY = """
query AppsWithFiles($page: Int!, $pageSize: Int!, $appIds: [String!]) {
  apps(
    owned: true
    appType: [BASE]
    groupByAppId: true
    filter: { appId: { in: $appIds } }
    orderBy: { field: NAME, direction: ASC }
    page: $page
    pageSize: $pageSize
  ) {
    total
    items {
      appId
      appVersion
      downloadUrl
      downloadSize
      downloadExtension
      files { id filename size extension multicontent }
    }
  }
}
""".strip()

MULTIROOT_PAGED_QUERY = """
query MultiRootPaged($detailId: ID!) {
  ascP1: apps(
    owned: true
    appType: [BASE]
    groupByAppId: true
    orderBy: { field: NAME, direction: ASC }
    page: 1
    pageSize: 7
  ) {
    total
    items {
      appId
      downloadUrl
      downloadSize
      downloadExtension
      latestOwnedVersion { version }
      titledb { titleId name icon(size: THUMB) { url local } }
    }
  }
  descP2: apps(
    owned: true
    appType: [BASE]
    groupByAppId: true
    orderBy: { field: NAME, direction: DESC }
    page: 2
    pageSize: 7
  ) {
    total
    items {
      appId
      downloadUrl
      downloadSize
      downloadExtension
      latestOwnedVersion { version }
      titledb { titleId name icon(size: THUMB) { url local } }
    }
  }
  updP1: apps(
    owned: true
    appType: [UPDATE]
    groupByAppId: true
    orderBy: { field: NAME, direction: ASC }
    page: 1
    pageSize: 5
  ) {
    total
    items { appId titleId appVersion downloadSize }
  }
  detail: title(titleId: $detailId) {
    titleId
    name
    ownership { haveBase upToDate complete }
    base: apps(owned: true, appType: [BASE]) { appId appVersion downloadUrl downloadSize }
    updates: apps(owned: true, appType: [UPDATE]) { appId appVersion }
    dlc: apps(owned: true, appType: [DLC]) { appId appVersion }
  }
  stats {
    totalFiles
    totalTitles
    ownedTitles
    ownedApps
  }
}
""".strip()

ROLE_CHECK_QUERY = """
query RoleCheck($page: Int!, $pageSize: Int!) {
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
      downloadUrl
      downloadSize
      files { id filename }
    }
  }
  files(page: 1, pageSize: 5) {
    total
  }
}
""".strip()


def basic_auth(username, password):
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def build_pfs0(members):
    """Build a minimal valid PFS0 container whose member names carry Switch IDs."""
    return _build_fs0(b"PFS0", members, hashed=False)


def _build_fs0(magic, members, *, hashed):
    names = bytearray()
    table = bytearray()
    data = bytearray()
    for idx, member in enumerate(members):
        name = member["name"]
        payload = member.get("payload")
        if payload is None:
            size = int(member["size"])
            payload = bytes(((idx * 31 + i) & 0xFF) for i in range(size))
        table.extend(struct.pack("<QQII", len(data), len(payload), len(names), 0))
        if hashed:
            table.extend(b"\x00" * 40)
        data.extend(payload)
        names.extend(name.encode("utf-8") + b"\0")
    header = struct.pack("<4sIII", magic, len(members), len(names), 0)
    return header + bytes(table) + bytes(names) + bytes(data)


def build_xci(members, target_size=None):
    """Build a minimal valid XCI (HEAD + HFS0 root + secure partition) with optional exact size."""
    secure = _build_fs0(b"HFS0", members, hashed=True)
    root_hfs0 = _build_fs0(b"HFS0", [{"name": "secure", "payload": secure}], hashed=True)
    head = bytearray(512)
    head[256:260] = b"HEAD"
    struct.pack_into("<Q", head, 304, 512)
    raw = bytes(head) + root_hfs0
    if target_size is not None and len(raw) < target_size:
        raw += b"\x00" * (target_size - len(raw))
    return raw


def opaque_bytes(rel_path, size):
    """Generate deterministic non-PFS0 bytes of exact `size` for synthetic files."""
    seed = sum(ord(ch) for ch in rel_path) & 0xFF
    if size <= 0:
        return b""
    # Ensure leading bytes are never PFS0/HFS0/HEAD magic.
    prefix = bytes([(seed | 0x80) & 0xFF])
    if size == 1:
        return prefix
    pattern = bytes(((seed + i) % 251) for i in range(min(size - 1, 64)))
    repeats, rem = divmod(size - 1, len(pattern))
    return prefix + pattern * repeats + pattern[:rem]


def materialize_fixture(root, fixture, *, with_titledb):
    """Write the 120-file fixture library, config, and optional TitleDB artifacts."""
    lib = root / "library"
    lib.mkdir(parents=True, exist_ok=True)
    file_bytes = {}
    for entry in fixture["files"]:
        rel = entry["path"]
        dest = lib / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if "pfs_members" in entry:
            raw = build_pfs0(entry["pfs_members"])
        else:
            raw = opaque_bytes(rel, int(entry["size"]))
        dest.write_bytes(raw)
        file_bytes[rel] = raw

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
        "[titledb]\n"
        f"enabled = {'true' if with_titledb else 'false'}\n"
        'region = "US"\n'
        'language = "en"\n'
    )
    (root / "auth.toml").write_text(
        '[[users]]\n'
        'username = "adminonly"\n'
        'password = "fixture3"\n'
        'admin_access = true\n'
        'shop_access = false\n'
    )
    (root / "auth.toml").chmod(0o600)

    if with_titledb:
        data_dir = root / "data"
        tdb_dir = data_dir / "titledb"
        tdb_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "titledb.json").write_text(
            json.dumps(fixture["titledb"], ensure_ascii=False)
        )
        (tdb_dir / "versions.json").write_text(json.dumps(fixture["versions_json"]))
        (tdb_dir / "cnmts.json").write_text(json.dumps(fixture["cnmts_json"]))

    return {"file_bytes": file_bytes}


def make_requester(port, timeout=30.0):
    def req(path, status=200, method="GET", headers=smoke.AUTH, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=headers)
            res = conn.getresponse()
            data = res.read()
            if status is None:
                return res.status, data, res.headers
            assert res.status == status, (path, status, res.status, data[:300])
            return data, res.headers
        finally:
            conn.close()
    return req


def gql_post(req, query, variables=None, *, headers=None, status=200, extra_headers=None):
    payload = {"query": query}
    if variables is not None:
        payload["variables"] = variables
    hdrs = {**(smoke.AUTH if headers is None else headers), "Content-Type": "application/json"}
    if extra_headers:
        hdrs.update(extra_headers)
    raw, resp_headers = req("/api/graphql", status=status, method="POST", headers=hdrs, body=json.dumps(payload))
    if not raw:
        return None, resp_headers
    parsed = json.loads(raw)
    if status == 200:
        assert "errors" not in parsed, (query[:120], variables, parsed)
    return parsed, resp_headers


def gql_get(req, query, variables=None, *, headers=None, status=200, extra_headers=None):
    params = {"query": query}
    if variables is not None:
        params["variables"] = json.dumps(variables)
    hdrs = dict(smoke.AUTH if headers is None else headers)
    if extra_headers:
        hdrs.update(extra_headers)
    raw, resp_headers = req("/api/graphql?" + urlencode(params), status=status, method="GET", headers=hdrs)
    if not raw:
        return None, resp_headers
    parsed = json.loads(raw)
    if status == 200:
        assert "errors" not in parsed, (query[:120], variables, parsed)
    return parsed, resp_headers


def api_json(req, path, body=None, *, method=None, headers=None):
    eff_method = method or ("GET" if body is None else "POST")
    hdrs = dict(smoke.AUTH if headers is None else headers)
    raw_body = None
    if body is not None:
        hdrs["Content-Type"] = "application/json"
        raw_body = json.dumps(body)
    raw, resp_headers = req(path, status=200, method=eff_method, headers=hdrs, body=raw_body)
    return json.loads(raw), resp_headers


def wait_for(predicate, *, timeout=15.0, label="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {label}")


def assert_pages_match_whole(req, label, query, base_vars, page_sizes=(5, 7, 13, 40),
                             *, field="apps", check_get_and_etag=False, check_clamping=False):
    """Compare concatenated small pages against a single whole-collection query."""
    whole_vars = {**base_vars, "page": 1, "pageSize": 500}
    whole_doc, whole_hdrs = gql_post(req, query, whole_vars)
    whole_conn = whole_doc["data"][field]
    total = whole_conn["total"]
    whole_items = whole_conn["items"]
    assert len(whole_items) == total, (label, len(whole_items), total)

    for ps in page_sizes:
        collected = []
        pages = max(1, math.ceil(total / ps))
        for page in range(1, pages + 1):
            p_vars = {**base_vars, "page": page, "pageSize": ps}
            p_doc, p_hdrs = gql_post(req, query, p_vars)
            conn = p_doc["data"][field]
            assert conn["total"] == total, (label, ps, page, conn["total"], total)
            expected_slice = whole_items[(page - 1) * ps : page * ps]
            assert conn["items"] == expected_slice, (
                f"{label} pageSize={ps} page={page} mismatch:\n"
                f"  got      = {[x.get('appId') for x in conn['items']]}\n"
                f"  expected = {[x.get('appId') for x in expected_slice]}"
            )
            collected.extend(conn["items"])
            if check_get_and_etag and page == 1 and ps == page_sizes[0]:
                etag = p_hdrs.get("ETag")
                assert etag and etag.startswith('"') and etag.endswith('"'), (label, etag)
                gql_post(req, query, p_vars, status=304, extra_headers={"If-None-Match": etag})
                get_doc, get_hdrs = gql_get(req, query, p_vars)
                assert get_doc == p_doc, (label, "GET/POST body mismatch")
                assert get_hdrs.get("ETag") == etag, (label, "GET/POST ETag mismatch")
                gql_get(req, query, p_vars, status=304, extra_headers={"If-None-Match": etag})
        assert collected == whole_items, (label, ps, "concatenated items != whole items")

        # Out-of-range page must return empty list with unchanged total.
        past_doc, _ = gql_post(req, query, {**base_vars, "page": pages + 5, "pageSize": ps})
        assert past_doc["data"][field] == {"total": total, "items": []}, (label, ps, past_doc)

    if check_clamping and total > 0:
        # page <= 0 clamps to page 1; pageSize <= 0 clamps to 1; pageSize > 1000 clamps to 1000.
        p1, _ = gql_post(req, query, {**base_vars, "page": 1, "pageSize": 5})
        for bad_page in (0, -3):
            clamped, _ = gql_post(req, query, {**base_vars, "page": bad_page, "pageSize": 5})
            assert clamped == p1, (label, bad_page)
        ps0, _ = gql_post(req, query, {**base_vars, "page": 1, "pageSize": 0})
        assert ps0["data"][field]["total"] == total
        assert ps0["data"][field]["items"] == whole_items[:1], (label, "pageSize=0 clamp")
        ps_big, _ = gql_post(req, query, {**base_vars, "page": 1, "pageSize": 5000})
        assert ps_big["data"][field]["items"] == whole_items, (label, "pageSize=5000 clamp")

        # Sample single-item pages (pageSize=1) at start, middle, tie clusters, boundary, end.
        sample_pages = sorted({
            1,
            min(2, total),
            max(1, total // 4),
            max(1, total // 2),
            max(1, total - 6),
            max(1, total - 5),
            total,
        })
        for sp in sample_pages:
            one_doc, _ = gql_post(req, query, {**base_vars, "page": sp, "pageSize": 1})
            assert one_doc["data"][field]["total"] == total
            assert one_doc["data"][field]["items"] == [whole_items[sp - 1]], (label, "pageSize=1", sp)

    return whole_conn, whole_hdrs


def expected_owned_base_order(fixture, *, with_titledb, desc=False):
    """Independent Python oracle for grouped owned BASE appId ordering by NAME."""
    owned_bases = set()
    for entry in fixture["files"]:
        if "pfs_members" in entry:
            names = [m["name"] for m in entry["pfs_members"]]
        else:
            names = [entry["path"]]
        for raw in names:
            # Extract [16-hex] title ID
            start = raw.find("[")
            while start != -1:
                end = raw.find("]", start + 1)
                if end != -1 and end - start - 1 == 16:
                    tid = raw[start + 1 : end].upper()
                    if all(c in "0123456789ABCDEF" for c in tid) and tid.endswith("000"):
                        owned_bases.add(tid)
                        break
                start = raw.find("[", start + 1)

    tdb = fixture["titledb"] if with_titledb else {}
    named = []
    unnamed = []
    for app_id in owned_bases:
        rec = tdb.get(app_id)
        name = rec.get("name") if rec else None
        if name is None:
            unnamed.append(app_id)
        else:
            named.append((name.lower(), app_id))

    if not desc:
        named.sort(key=lambda pair: (pair[0], pair[1]))
    else:
        # Sort by name DESC, tie-break by appId ASC (matches gd_cmp_keyed).
        # Group by lower-cased name, reverse groups, keep appId ASC within each group.
        by_name = {}
        for lname, app_id in named:
            by_name.setdefault(lname, []).append(app_id)
        ordered_named = []
        for lname in sorted(by_name.keys(), reverse=True):
            for app_id in sorted(by_name[lname]):
                ordered_named.append((lname, app_id))
        named = ordered_named

    # Nulls ALWAYS sort last (not reversed by DESC), tie-broken by appId ASC.
    unnamed.sort()
    return [app_id for _, app_id in named] + unnamed


def verify_mode(binary, fixture, *, with_titledb):
    """Run the full 120-file GraphQL paging, oracle, auth, and invalidation suite."""
    mode_name = "with_titledb" if with_titledb else "without_titledb"
    exp = fixture["expected"]
    captured = {}

    with tempfile.TemporaryDirectory(prefix=f"ownfoil-gpages-{mode_name}-") as work:
        root = Path(work)
        mat = materialize_fixture(root, fixture, with_titledb=with_titledb)
        file_bytes = mat["file_bytes"]

        procs = []
        with smoke.serve(
            root,
            public=False,
            binary=binary,
            interval=86400,
            timeout=60,
            extra_args=("--settings", "./config/settings.yaml", "-c", "./app.toml", "--auth-file", "./auth.toml"),
            extra_env={
                "OWNFOIL_AUTO_REFRESH": "false",
                "OWNFOIL_FETCH_MEDIA": "false",
                "OWNFOIL_DISCOVERY": "false",
            },
            process=procs,
        ):
            _, port = procs[0]
            req = make_requester(port)

            health = json.loads(req("/health", headers={})[0])
            assert health["status"] == "ok" and health["catalog_files"] == exp["total_files"], health

            # Create shop-only user for role gating checks.
            signup, _ = api_json(
                req,
                "/api/user/signup",
                {
                    "user": "shopper",
                    "password": "fixture2",
                    "admin_access": False,
                    "shop_access": True,
                    "backup_access": False,
                },
            )
            assert signup["success"], signup
            shop_hdr = basic_auth("shopper", "fixture2")
            adminonly_hdr = basic_auth("adminonly", "fixture3")

            # 1. Core SPHAIRA_ALL_QUERY (grouped owned BASE, NAME ASC)
            whole_asc, _ = assert_pages_match_whole(
                req,
                f"{mode_name}:SPHAIRA_ALL_QUERY",
                SPHAIRA_ALL_QUERY,
                {},
                page_sizes=(5, 7, 13, 40),
                check_get_and_etag=True,
                check_clamping=True,
            )
            assert whole_asc["total"] == exp["owned_base_groups"], (whole_asc["total"], exp["owned_base_groups"])
            got_asc_ids = [item["appId"] for item in whole_asc["items"]]
            oracle_asc_ids = expected_owned_base_order(fixture, with_titledb=with_titledb, desc=False)
            assert got_asc_ids == oracle_asc_ids, (
                f"{mode_name} NAME ASC order diverged from oracle"
            )
            captured["sphaira_all_asc"] = whole_asc

            # 2. SPHAIRA_ALL_DESC_QUERY (grouped owned BASE, NAME DESC — ties stay appId ASC, nulls stay LAST!)
            whole_desc, _ = assert_pages_match_whole(
                req,
                f"{mode_name}:SPHAIRA_ALL_DESC",
                SPHAIRA_ALL_DESC_QUERY,
                {},
                page_sizes=(5, 7, 13, 40),
                check_get_and_etag=True,
                check_clamping=True,
            )
            assert whole_desc["total"] == exp["owned_base_groups"]
            got_desc_ids = [item["appId"] for item in whole_desc["items"]]
            oracle_desc_ids = expected_owned_base_order(fixture, with_titledb=with_titledb, desc=True)
            assert got_desc_ids == oracle_desc_ids, (
                f"{mode_name} NAME DESC order diverged from oracle"
            )
            # Explicitly check tie clusters & null placement!
            if with_titledb:
                for cluster_name, cluster_ids in exp["tie_clusters"].items():
                    asc_pos = [got_asc_ids.index(cid) for cid in cluster_ids]
                    desc_pos = [got_desc_ids.index(cid) for cid in cluster_ids]
                    assert asc_pos == list(range(asc_pos[0], asc_pos[0] + len(cluster_ids))), (
                        cluster_name, "ASC tie cluster not contiguous in appId ASC order", asc_pos
                    )
                    assert desc_pos == list(range(desc_pos[0], desc_pos[0] + len(cluster_ids))), (
                        cluster_name, "DESC tie cluster must keep appId ASC order", desc_pos
                    )
                unrec = exp["unrecognized_ids"]
                assert got_asc_ids[-len(unrec):] == unrec, (mode_name, "ASC null tail mismatch")
                assert got_desc_ids[-len(unrec):] == unrec, (mode_name, "DESC null tail mismatch")
            else:
                # Without TitleDB every title has name=null, so ASC and DESC MUST be identical appId ASC!
                assert got_asc_ids == got_desc_ids == sorted(got_asc_ids)
            captured["sphaira_all_desc"] = whole_desc

            # 3. Verify orphans are excluded from owned:true BASE, included in owned:false BASE.
            asc_by_id = {item["appId"]: item for item in whole_asc["items"]}
            for orphan_id in exp["orphan_ids"]:
                assert orphan_id not in asc_by_id, f"Orphan {orphan_id} leaked into owned BASE"

            # 4. Verify versions, updates, multi-content, compressed preference, icons, and live downloads.
            mv_a = asc_by_id[exp["multiver_alpha_id"]]
            assert mv_a["downloadSize"] == 1800 and mv_a["downloadExtension"] == "nsz", mv_a
            assert mv_a["latestOwnedVersion"] == {"version": 131072}, mv_a

            mv_b = asc_by_id[exp["multiver_beta_id"]]
            assert mv_b["downloadSize"] == 2600 and mv_b["downloadExtension"] == "xci", mv_b
            assert mv_b["latestOwnedVersion"] is None, mv_b

            b_dual = asc_by_id[exp["bundle_dual_id"]]
            assert b_dual["downloadSize"] == 4444 and b_dual["downloadExtension"] == "nsp", b_dual
            assert b_dual["latestOwnedVersion"] == {"version": 131072}, b_dual
            dual_single_bytes = file_bytes[f"bundles/Bundle Dual Single [{exp['bundle_dual_id']}][v0].nsp"]
            assert req(b_dual["downloadUrl"])[0] == dual_single_bytes

            b_only = asc_by_id[exp["bundle_only_id"]]
            bundle_only_bytes = file_bytes["bundles/Bundle Only Pack.nsp"]
            assert b_only["downloadSize"] == len(bundle_only_bytes) and b_only["downloadExtension"] == "nsp", b_only
            assert b_only["latestOwnedVersion"] == {"version": 196608}, b_only
            assert req(b_only["downloadUrl"])[0] == bundle_only_bytes

            comp = asc_by_id[exp["compressed_pref_id"]]
            assert comp["downloadSize"] == 3333 and comp["downloadExtension"] == "nsz", comp

            # Tie cluster latestOwnedVersion checks (single update, multi-update picks max, no update -> null).
            echo_ids = exp["tie_clusters"]["echo twin"]
            assert asc_by_id[echo_ids[0]]["latestOwnedVersion"] == {"version": 65536}
            assert asc_by_id[echo_ids[1]]["latestOwnedVersion"] == {"version": 131072}
            assert asc_by_id[echo_ids[2]]["latestOwnedVersion"] is None

            # Icon local/remote checks.
            if with_titledb:
                # Echo Twin 0 has .jpg -> local=True under /api/media/.../icon/0/thumb/
                icon0 = asc_by_id[echo_ids[0]]["titledb"]["icon"]
                assert icon0 is not None and icon0["local"] is True
                assert icon0["url"].startswith(f"/api/media/{echo_ids[0]}/icon/0/thumb/"), icon0
                # Cobalt 4 has .png -> remote-only (local=False)
                cob0 = exp["tie_clusters"]["cobalt horizon"][0]
                icon_png = asc_by_id[cob0]["titledb"]["icon"]
                assert icon_png == {
                    "url": f"https://cdn.example.invalid/icons/{cob0}.png",
                    "local": False,
                }, icon_png
                # Unrecognized title has titledb.titleId == appId and icon is None.
                unrec0 = exp["unrecognized_ids"][0]
                assert asc_by_id[unrec0]["titledb"] == {"titleId": unrec0, "icon": None}
            else:
                for item in whole_asc["items"]:
                    assert item["titledb"] == {"titleId": item["appId"], "icon": None}, item

            # 5. Variants of grouped/ungrouped queries (small pages vs whole query!)
            flex_base = {
                "owned": True,
                "appType": ["BASE"],
                "groupByAppId": True,
                "filter": None,
                "search": None,
                "complete": None,
                "upToDate": None,
                "orderField": "NAME",
                "direction": "ASC",
            }
            variant_specs = [
                ("flex_name_asc", flex_base, (7, 13)),
                ("flex_name_desc", {**flex_base, "direction": "DESC"}, (7, 13)),
                ("flex_id_asc", {**flex_base, "orderField": "ID", "direction": "ASC"}, (13,)),
                ("flex_id_desc", {**flex_base, "orderField": "ID", "direction": "DESC"}, (13,)),
                ("flex_release_date_desc", {**flex_base, "orderField": "RELEASE_DATE", "direction": "DESC"}, (13,)),
                ("flex_version_desc", {**flex_base, "orderField": "VERSION", "direction": "DESC"}, (13,)),
                ("flex_not_in_empty", {**flex_base, "filter": {"appId": {"notIn": []}}}, (13,)),
                (
                    "flex_not_in_subset",
                    {
                        **flex_base,
                        "filter": {
                            "appId": {
                                "notIn": [
                                    echo_ids[1],
                                    exp["multiver_alpha_id"],
                                    exp["bundle_dual_id"],
                                    exp["unrecognized_ids"][0],
                                ]
                            }
                        },
                    },
                    (7, 13),
                ),
                ("flex_in_empty", {**flex_base, "filter": {"appId": {"in": []}}}, (13,)),
                (
                    "flex_in_subset",
                    {
                        **flex_base,
                        "filter": {
                            "appId": {
                                "in": [
                                    *echo_ids,
                                    exp["bundle_dual_id"],
                                    exp["bundle_only_id"],
                                    exp["multiver_alpha_id"],
                                    exp["unrecognized_ids"][0],
                                    exp["unrecognized_ids"][2],
                                ]
                            }
                        },
                    },
                    (3, 5),
                ),
                ("flex_search_id_prefix", {**flex_base, "search": "010000000001"}, (5,)),
                ("flex_ungrouped_base", {**flex_base, "groupByAppId": False}, (11, 25)),
                ("flex_unowned_base", {**flex_base, "owned": False}, (2,)),
                ("flex_all_owned_and_unowned_base", {**flex_base, "owned": None}, (11,)),
                ("flex_updates_grouped_name_asc", {**flex_base, "appType": ["UPDATE"]}, (5, 11)),
                ("flex_updates_grouped_name_desc", {**flex_base, "appType": ["UPDATE"], "direction": "DESC"}, (5,)),
                ("flex_dlc_grouped_name_asc", {**flex_base, "appType": ["DLC"]}, (5,)),
                ("flex_base_and_update_grouped", {**flex_base, "appType": ["BASE", "UPDATE"]}, (13,)),
            ]
            if with_titledb:
                variant_specs.extend([
                    ("flex_search_name_echo", {**flex_base, "search": "echo twin"}, (2,)),
                    ("flex_search_name_cobalt", {**flex_base, "search": "COBALT"}, (2,)),
                    ("flex_search_name_unicode", {**flex_base, "search": "café"}, (2,)),
                    ("flex_complete_true", {**flex_base, "complete": True}, (13,)),
                    ("flex_complete_false", {**flex_base, "complete": False}, (1, 2)),
                    ("flex_uptodate_true", {**flex_base, "upToDate": True}, (13,)),
                    ("flex_uptodate_false", {**flex_base, "upToDate": False}, (1, 2)),
                    ("flex_incomplete_and_outdated", {**flex_base, "complete": False, "upToDate": False}, (1,)),
                ])

            variant_results = {}
            for vname, vvars, psizes in variant_specs:
                conn, _ = assert_pages_match_whole(
                    req, f"{mode_name}:{vname}", APPS_FLEX_QUERY, vvars, page_sizes=psizes
                )
                variant_results[vname] = conn

            assert variant_results["flex_not_in_subset"]["total"] == exp["owned_base_groups"] - 4
            assert variant_results["flex_in_subset"]["total"] == 8
            assert variant_results["flex_ungrouped_base"]["total"] == exp["owned_base_rows"]
            assert variant_results["flex_unowned_base"]["total"] == exp["unowned_base_groups"]
            assert [i["appId"] for i in variant_results["flex_unowned_base"]["items"]] == (
                sorted(exp["orphan_ids"]) if not with_titledb else [exp["orphan_ids"][1], exp["orphan_ids"][0], exp["orphan_ids"][2]]
            )
            assert variant_results["flex_all_owned_and_unowned_base"]["total"] == (
                exp["owned_base_groups"] + exp["unowned_base_groups"]
            )
            # Check releaseDate propagation on latestOwnedVersion & versions when TitleDB is enabled.
            mv_a_rich = next(i for i in variant_results["flex_name_asc"]["items"] if i["appId"] == exp["multiver_alpha_id"])
            assert mv_a_rich["appVersion"] == 65536
            if with_titledb:
                assert mv_a_rich["latestOwnedVersion"]["releaseDate"] == "2023-09-15", mv_a_rich
                assert variant_results["flex_search_name_echo"]["total"] == 3
                assert variant_results["flex_search_name_cobalt"]["total"] == 3
                assert variant_results["flex_search_name_unicode"]["total"] == 1
                assert variant_results["flex_complete_false"]["total"] == exp["incomplete_owned_base"]
                assert {i["appId"] for i in variant_results["flex_complete_false"]["items"]} == {
                    exp["incomplete_id"], exp["both_missing_id"]
                }
                assert variant_results["flex_uptodate_false"]["total"] == exp["outdated_owned_base"]
                assert {i["appId"] for i in variant_results["flex_uptodate_false"]["items"]} == {
                    exp["outdated_id"], exp["both_missing_id"]
                }
                assert [i["appId"] for i in variant_results["flex_incomplete_and_outdated"]["items"]] == [
                    exp["both_missing_id"]
                ]

            captured["flex_name_asc_p1"] = {
                "total": variant_results["flex_name_asc"]["total"],
                "items": variant_results["flex_name_asc"]["items"][:10],
            }
            captured["flex_updates_total"] = variant_results["flex_updates_grouped_name_asc"]["total"]
            captured["flex_dlc_total"] = variant_results["flex_dlc_grouped_name_asc"]["total"]

            # 6. Sphaira search & title detail queries from bench_responses.py
            assert_pages_match_whole(
                req, f"{mode_name}:SPHAIRA_SEARCH", SPHAIRA_SEARCH_QUERY,
                {"search": "010000000001"}, page_sizes=(3, 5),
            )
            detail_doc, _ = gql_post(req, SPHAIRA_TITLE_DETAIL_QUERY, {"id": exp["bundle_dual_id"]})
            detail_t = detail_doc["data"]["title"]
            assert detail_t["titleId"] == exp["bundle_dual_id"]
            assert detail_t["ownership"] == {"haveBase": True, "upToDate": True, "complete": True}
            assert len(detail_t["base"]) == 1 and detail_t["base"][0]["downloadSize"] == 4444
            assert sorted(u["appVersion"] for u in detail_t["updates"]) == [65536, 131072]
            assert len(detail_t["dlc"]) == 1

            # 7. Multi-root aliased GraphQL query matches individual queries!
            mr_doc, _ = gql_post(req, MULTIROOT_PAGED_QUERY, {"detailId": exp["bundle_only_id"]})
            mr = mr_doc["data"]
            assert mr["ascP1"]["total"] == exp["owned_base_groups"]
            assert [i["appId"] for i in mr["ascP1"]["items"]] == got_asc_ids[:7]
            assert mr["descP2"]["total"] == exp["owned_base_groups"]
            assert [i["appId"] for i in mr["descP2"]["items"]] == got_desc_ids[7:14]
            assert mr["updP1"]["total"] == variant_results["flex_updates_grouped_name_asc"]["total"]
            assert mr["updP1"]["items"] == [
                {k: it[k] for k in ("appId", "titleId", "appVersion", "downloadSize")}
                for it in variant_results["flex_updates_grouped_name_asc"]["items"][:5]
            ]
            assert mr["detail"]["titleId"] == exp["bundle_only_id"]
            assert mr["stats"]["totalFiles"] == exp["total_files"]
            assert mr["stats"]["ownedTitles"] == exp["owned_base_groups"]
            captured["multiroot"] = mr

            # 7b. AST variants: fragment spread, inline fragment, @include/@skip, filter:{owned:true,appType:BASE},
            # and raw application/graphql POST must all match SPHAIRA_ALL_QUERY page 1 & page 2 identically.
            frag_query = """
            fragment BasePageFields on App {
              appId
              appType
              owned
              downloadUrl
              downloadSize
              downloadExtension
              latestOwnedVersion { version }
              titledb { titleId icon(size: THUMB) { url local } }
            }
            query SphairaAllFrag($page: Int!, $pageSize: Int!, $yes: Boolean!, $no: Boolean!) {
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
                  ...BasePageFields @include(if: $yes)
                  ... on App @skip(if: $no) { appId }
                }
              }
            }
            """.strip()
            for pg in (1, 2):
                ref_p, _ = gql_post(req, SPHAIRA_ALL_QUERY, {"page": pg, "pageSize": 7})
                frag_p, _ = gql_post(req, frag_query, {"page": pg, "pageSize": 7, "yes": True, "no": False})
                assert frag_p == ref_p, (mode_name, "fragment/directive mismatch", pg)

            filter_equiv_q = """
            query FilterEquiv($page: Int!, $pageSize: Int!) {
              apps(
                filter: { owned: true, appType: BASE }
                groupByAppId: true
                orderBy: { field: NAME, direction: ASC }
                page: $page
                pageSize: $pageSize
              ) {
                total
                items {
                  appId appType owned downloadUrl downloadSize downloadExtension
                  latestOwnedVersion { version }
                  titledb { titleId icon(size: THUMB) { url local } }
                }
              }
            }
            """.strip()
            assert_pages_match_whole(req, f"{mode_name}:filter_equiv", filter_equiv_q, {}, page_sizes=(7, 13))
            fe_whole, _ = gql_post(req, filter_equiv_q, {"page": 1, "pageSize": 500})
            assert fe_whole["data"]["apps"] == whole_asc, (mode_name, "filter:{owned,appType} != args")

            raw_gql_body = (
                "{ apps(owned: true, appType: [BASE], groupByAppId: true, "
                "orderBy: { field: NAME, direction: ASC }, page: 1, pageSize: 7) { "
                "total items { appId appType owned downloadUrl downloadSize downloadExtension "
                "latestOwnedVersion { version } titledb { titleId icon(size: THUMB) { url local } } } } }"
            )
            raw_resp, _ = req(
                "/api/graphql", status=200, method="POST",
                headers={**smoke.AUTH, "Content-Type": "application/graphql"},
                body=raw_gql_body,
            )
            assert json.loads(raw_resp)["data"]["apps"] == {
                "total": whole_asc["total"],
                "items": whole_asc["items"][:7],
            }, (mode_name, "application/graphql POST mismatch")

            # 8. Auth & role gating (private shop)
            req("/api/graphql", 401, "POST", {"Content-Type": "application/json"},
                json.dumps({"query": SPHAIRA_ALL_QUERY, "variables": {"page": 1, "pageSize": 5}}))
            req("/api/graphql", 401, "GET", {})

            # Shop-only user gets identical SPHAIRA_ALL_QUERY pages as operator.
            op_p1, _ = gql_post(req, SPHAIRA_ALL_QUERY, {"page": 1, "pageSize": 13}, headers=smoke.AUTH)
            sh_p1, _ = gql_post(req, SPHAIRA_ALL_QUERY, {"page": 1, "pageSize": 13}, headers=shop_hdr)
            assert sh_p1 == op_p1, f"{mode_name}: shopper vs operator page mismatch"

            # Shop-only sees App.files == None and files.total == 0; operator sees files.
            op_rc, _ = gql_post(req, ROLE_CHECK_QUERY, {"page": 1, "pageSize": 5}, headers=smoke.AUTH)
            sh_rc, _ = gql_post(req, ROLE_CHECK_QUERY, {"page": 1, "pageSize": 5}, headers=shop_hdr)
            ad_rc, _ = gql_post(req, ROLE_CHECK_QUERY, {"page": 1, "pageSize": 5}, headers=adminonly_hdr)
            assert op_rc["data"]["apps"]["total"] == exp["owned_base_groups"]
            assert op_rc["data"]["files"]["total"] == exp["total_files"]
            assert all(isinstance(it["files"], list) and len(it["files"]) >= 1 for it in op_rc["data"]["apps"]["items"])
            assert sh_rc["data"]["apps"]["total"] == exp["owned_base_groups"]
            assert sh_rc["data"]["files"]["total"] == 0
            assert all(it["files"] is None for it in sh_rc["data"]["apps"]["items"])
            assert ad_rc["data"]["apps"] == {"total": 0, "items": []}
            assert ad_rc["data"]["files"]["total"] == exp["total_files"]

            # Verify admin App.files backlink count on Bundle Dual (both physical copies linked).
            dual_files_doc, _ = gql_post(
                req, APPS_WITH_FILES_QUERY,
                {"page": 1, "pageSize": 5, "appIds": [exp["bundle_dual_id"]]},
                headers=smoke.AUTH,
            )
            dual_files = dual_files_doc["data"]["apps"]["items"][0]["files"]
            assert len(dual_files) == 2 and sorted(f["multicontent"] for f in dual_files) == [False, True], dual_files

            # 9. Invalidation matrix!
            base_p1, base_p1_hdrs = gql_post(req, SPHAIRA_ALL_QUERY, {"page": 1, "pageSize": 10})
            etag0 = base_p1_hdrs["ETag"]
            gql_post(req, SPHAIRA_ALL_QUERY, {"page": 1, "pageSize": 10}, status=304, extra_headers={"If-None-Match": etag0})

            # 9a. Settings invalidation: deduplication.prefer_multicontent = true -> Bundle Dual flips to PFS0!
            bundle_dual_bytes = file_bytes["bundles/Bundle Dual Multi.nsp"]
            dual_before, dual_before_hdrs = gql_post(
                req, APPS_WITH_FILES_QUERY,
                {"page": 1, "pageSize": 5, "appIds": [exp["bundle_dual_id"]]},
            )
            dual_etag = dual_before_hdrs["ETag"]
            assert dual_before["data"]["apps"]["items"][0]["downloadSize"] == 4444
            res_mgmt, _ = api_json(
                req, "/api/settings/library/management",
                {"deduplication": {"prefer_multicontent": True}},
            )
            assert res_mgmt["success"], res_mgmt
            dual_after, dual_after_hdrs = gql_post(
                req, APPS_WITH_FILES_QUERY,
                {"page": 1, "pageSize": 5, "appIds": [exp["bundle_dual_id"]]},
                status=200,
                extra_headers={"If-None-Match": dual_etag},
            )
            assert dual_after_hdrs["ETag"] != dual_etag
            dual_item = dual_after["data"]["apps"]["items"][0]
            assert dual_item["downloadSize"] == len(bundle_dual_bytes), dual_item
            assert req(dual_item["downloadUrl"])[0] == bundle_dual_bytes
            # Ensure whole SPHAIRA_ALL_QUERY pages reflect the new downloadSize consistently.
            assert_pages_match_whole(req, f"{mode_name}:after_prefer_multi", SPHAIRA_ALL_QUERY, {}, page_sizes=(13,))
            # Restore prefer_multicontent = false
            res_mgmt2, _ = api_json(
                req, "/api/settings/library/management",
                {"deduplication": {"prefer_multicontent": False}},
            )
            assert res_mgmt2["success"]
            dual_restored, _ = gql_post(
                req, APPS_WITH_FILES_QUERY,
                {"page": 1, "pageSize": 5, "appIds": [exp["bundle_dual_id"]]},
            )
            assert dual_restored["data"]["apps"]["items"][0]["downloadSize"] == 4444

            if with_titledb:
                # 9b. Settings invalidation: local_media = false flips .jpg icons to local=False
                p1_before_lm, lm_hdrs = gql_post(req, SPHAIRA_ALL_QUERY, {"page": 1, "pageSize": 10})
                lm_etag = lm_hdrs["ETag"]
                assert any((it["titledb"]["icon"] or {}).get("local") is True for it in p1_before_lm["data"]["apps"]["items"])
                res_lm, _ = api_json(req, "/api/settings/local_media", {"enabled": False})
                assert res_lm["success"]
                p1_after_lm, lm_after_hdrs = gql_post(
                    req, SPHAIRA_ALL_QUERY, {"page": 1, "pageSize": 10},
                    status=200, extra_headers={"If-None-Match": lm_etag},
                )
                assert lm_after_hdrs["ETag"] != lm_etag
                assert all(
                    (it["titledb"]["icon"] is None or it["titledb"]["icon"]["local"] is False)
                    for it in p1_after_lm["data"]["apps"]["items"]
                )
                assert_pages_match_whole(req, f"{mode_name}:after_local_media_off", SPHAIRA_ALL_QUERY, {}, page_sizes=(13,))
                api_json(req, "/api/settings/local_media", {"enabled": True})

                # 9c. Title override invalidation (setTitleOverride & deleteTitleOverride)
                # Move the last named title ("Zéphyr Spire") to the very front via "000 Aardvark Override".
                target_override_id = got_asc_ids[-len(exp["unrecognized_ids"]) - 1]
                assert got_asc_ids[0] != target_override_id
                set_mut = (
                    "mutation($id:ID!,$rec:String!){"
                    "setTitleOverride(titleId:$id,record:$rec){titleId name}}"
                )
                ov_res, _ = gql_post(
                    req, set_mut,
                    {"id": target_override_id, "rec": json.dumps({"name": "000 Aardvark Override"})},
                )
                assert ov_res["data"]["setTitleOverride"]["name"] == "000 Aardvark Override"
                p1_ov, p1_ov_hdrs = gql_post(
                    req, SPHAIRA_ALL_QUERY, {"page": 1, "pageSize": 10},
                    status=200, extra_headers={"If-None-Match": etag0},
                )
                assert p1_ov_hdrs["ETag"] != etag0
                assert p1_ov["data"]["apps"]["items"][0]["appId"] == target_override_id
                assert_pages_match_whole(req, f"{mode_name}:after_override", SPHAIRA_ALL_QUERY, {}, page_sizes=(7, 13))

                del_res, _ = gql_post(
                    req,
                    "mutation($id:ID!){deleteTitleOverride(titleId:$id)}",
                    {"id": target_override_id},
                )
                assert del_res["data"]["deleteTitleOverride"] is True
                p1_reverted, _ = gql_post(req, SPHAIRA_ALL_QUERY, {"page": 1, "pageSize": 10})
                assert p1_reverted == base_p1, "deleteTitleOverride did not restore page 1"

                # 9d. TitleDB refresh invalidation: give previously-unrecognized title a real name!
                unrec_target = exp["unrecognized_ids"][0]
                updated_tdb = dict(fixture["titledb"])
                updated_tdb[unrec_target] = {
                    "id": unrec_target,
                    "name": "0001 Refreshed Title",
                    "publisher": "Refresh Studio",
                    "iconUrl": f"https://cdn.example.invalid/icons/{unrec_target}.jpg",
                }
                (root / "data" / "titledb.json").write_text(json.dumps(updated_tdb, ensure_ascii=False))
                job_id = api_json(req, "/api/settings/titledb/refresh", {})[0]["id"]
                wait_for(
                    lambda: any(
                        t["id"] == job_id and t["status"] == "completed"
                        for t in api_json(req, "/api/activity")[0]["tasks"]
                    ),
                    label="TitleDB refresh completion",
                )
                p1_ref, p1_ref_hdrs = gql_post(
                    req, SPHAIRA_ALL_QUERY, {"page": 1, "pageSize": 10},
                    status=200, extra_headers={"If-None-Match": etag0},
                )
                assert p1_ref_hdrs["ETag"] != etag0
                assert p1_ref["data"]["apps"]["items"][0]["appId"] == unrec_target
                assert p1_ref["data"]["apps"]["items"][0]["titledb"]["icon"]["local"] is True
                whole_ref, _ = assert_pages_match_whole(
                    req, f"{mode_name}:after_titledb_refresh", SPHAIRA_ALL_QUERY, {}, page_sizes=(7, 13)
                )
                # Remaining 5 unrecognized titles stay at the tail!
                assert [i["appId"] for i in whole_ref["items"][-5:]] == exp["unrecognized_ids"][1:]

            # 9e. Library scan invalidation: add 2 BASE games + newer UPDATE for Echo Twin 0, delete Echo Twin 2!
            pre_scan_p1, pre_scan_hdrs = gql_post(req, SPHAIRA_ALL_QUERY, {"page": 1, "pageSize": 10})
            pre_scan_etag = pre_scan_hdrs["ETag"]
            new_base_1 = "0100000000900000"
            new_base_2 = "0100000000910000"
            echo0_upd = echo_ids[0][:-3] + "800"
            (root / "library" / "scan_add").mkdir(exist_ok=True)
            (root / "library" / "scan_add" / f"New Scan 1 [{new_base_1}][v0].nsp").write_bytes(b"N1" * 600)
            (root / "library" / "scan_add" / f"New Scan 2 [{new_base_2}][v0].xci").write_bytes(b"N2" * 700)
            (root / "library" / "scan_add" / f"Echo0 Newer Upd [{echo0_upd}][v262144].nsp").write_bytes(b"U2" * 200)
            (root / "library" / "ties" / f"Echo Twin 2 [{echo_ids[2]}][v0].nsz").unlink()

            scan_res, _ = api_json(req, "/api/library/scan", {})
            assert scan_res["success"], scan_res
            expected_after_scan = exp["owned_base_groups"] + 1  # +2 added, -1 deleted
            post_scan_p1, post_scan_hdrs = gql_post(
                req, SPHAIRA_ALL_QUERY, {"page": 1, "pageSize": 10},
                status=200, extra_headers={"If-None-Match": pre_scan_etag},
            )
            assert post_scan_hdrs["ETag"] != pre_scan_etag
            assert post_scan_p1["data"]["apps"]["total"] == expected_after_scan

            whole_scan, _ = assert_pages_match_whole(
                req, f"{mode_name}:after_library_scan", SPHAIRA_ALL_QUERY, {}, page_sizes=(7, 13, 40)
            )
            assert whole_scan["total"] == expected_after_scan
            scan_by_id = {i["appId"]: i for i in whole_scan["items"]}
            assert new_base_1 in scan_by_id and new_base_2 in scan_by_id
            assert echo_ids[2] not in scan_by_id
            assert scan_by_id[echo_ids[0]]["latestOwnedVersion"] == {"version": 262144}

        # 10. Public shop check on the same mutated library (unauthenticated reads allowed, admin fields gated).
        pub_procs = []
        with smoke.serve(
            root,
            public=True,
            binary=binary,
            interval=86400,
            timeout=60,
            extra_args=("--settings", "./config/settings.yaml", "-c", "./app.toml"),
            extra_env={
                "OWNFOIL_AUTO_REFRESH": "false",
                "OWNFOIL_FETCH_MEDIA": "false",
                "OWNFOIL_DISCOVERY": "false",
            },
            process=pub_procs,
        ):
            _, pub_port = pub_procs[0]
            pub_req = make_requester(pub_port)
            pub_p1, _ = gql_post(pub_req, SPHAIRA_ALL_QUERY, {"page": 1, "pageSize": 13}, headers={})
            aut_p1, _ = gql_post(pub_req, SPHAIRA_ALL_QUERY, {"page": 1, "pageSize": 13}, headers=smoke.AUTH)
            assert pub_p1 == aut_p1, f"{mode_name}: public unauth page != authenticated page"
            pub_rc, _ = gql_post(pub_req, ROLE_CHECK_QUERY, {"page": 1, "pageSize": 5}, headers={})
            assert pub_rc["data"]["apps"]["total"] == expected_after_scan
            assert pub_rc["data"]["files"]["total"] == 0
            assert all(it["files"] is None for it in pub_rc["data"]["apps"]["items"])

    return captured


def _remap_upstream_id(val):
    """Map upstream SQL-mock non-standard IDs to standard Switch 000/800/+1 001 IDs."""
    if isinstance(val, str):
        return (
            val.replace("0100000000AAAAA0", "0100000000AAA000")
            .replace("0100000000AA1001", "0100000000AAB001")
        )
    if isinstance(val, list):
        return [_remap_upstream_id(v) for v in val]
    if isinstance(val, dict):
        return {_remap_upstream_id(k): _remap_upstream_id(v) for k, v in val.items()}
    return val


def _strip_sql_mock_fields(obj):
    """Normalize SQL-mock-only fields (displayVersion, downloadUrl token) for parity comparison."""
    if isinstance(obj, list):
        return [_strip_sql_mock_fields(x) for x in obj]
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == "displayVersion":
                continue
            if k == "downloadUrl" and isinstance(v, str):
                out[k] = "<url>"
            elif k == "latestOwnedVersion":
                # Upstream fixture selects `{ displayVersion }`; verify nullness/presence.
                out[k] = None if v is None else "<present>"
            else:
                out[k] = _strip_sql_mock_fields(v)
        return out
    return obj


def verify_upstream_fixtures(binary):
    """Compare `./ownfoil` against upstream mocked fixtures when present locally."""
    p250_path = UPSTREAM_FIXTURES_DIR / "sphaira_250_parity.json"
    native_path = UPSTREAM_FIXTURES_DIR / "sphaira_native.json"
    if not p250_path.exists() or not native_path.exists():
        return {"skipped": True, "reason": f"upstream fixtures not found under {UPSTREAM_FIXTURES_DIR}"}

    p250 = json.loads(p250_path.read_text())
    native = json.loads(native_path.read_text())

    with tempfile.TemporaryDirectory(prefix="ownfoil-gpages-upstream-") as work:
        root = Path(work)
        lib = root / "library"
        lib.mkdir(parents=True, exist_ok=True)
        # Materialize the owned apps from sphaira_250_parity.json with remapped valid Switch IDs.
        apps_by_id = {a["id"]: a for a in p250["apps"]}
        for f in p250["files"]:
            linked = [apps_by_id[aid] for aid in f["apps"]]
            if len(linked) == 1:
                app = linked[0]
                if not app["owned"]:
                    continue
                aid = _remap_upstream_id(app["app_id"])
                ver = int(app["app_version"])
                stem = Path(f["filename"]).stem
                ext = f["extension"]
                fname = f"{stem} [{aid}][v{ver}].{ext}"
                (lib / fname).write_bytes(opaque_bytes(fname, int(f["size"])))
            else:
                members = []
                for app in linked:
                    aid = _remap_upstream_id(app["app_id"])
                    ver = int(app["app_version"])
                    members.append({"name": f"part [{aid}][v{ver}].nca", "size": 128})
                if f["extension"].lower() in ("xci", "xcz"):
                    (lib / f["filename"]).write_bytes(build_xci(members, target_size=int(f["size"])))
                else:
                    (lib / f["filename"]).write_bytes(build_pfs0(members))

        data_dir = root / "data"
        tdb_dir = data_dir / "titledb"
        tdb_dir.mkdir(parents=True, exist_ok=True)
        remapped_meta = _remap_upstream_id(p250["metadata"])
        (data_dir / "titledb.json").write_text(json.dumps(remapped_meta))
        # Seed known update versions & DLCs from the unowned rows in p250.
        (tdb_dir / "versions.json").write_text(json.dumps({
            "0100000000AAA000": {"0": "2025-01-01", "65536": "2025-02-01", "131072": "2025-03-01", "262144": "2025-04-01"}
        }))
        (tdb_dir / "cnmts.json").write_text(json.dumps({
            "0100000000AAB001": {"0": {"titleType": 130, "otherApplicationId": "0100000000AAA000"}}
        }))

        (root / "config").mkdir(exist_ok=True)
        (root / "config" / "settings.yaml").write_text(
            "library:\n  watcher:\n    enabled: false\n"
            "services:\n  discovery:\n    enabled: false\n"
        )
        (root / "app.toml").write_text('[titledb]\nenabled = true\nregion = "US"\nlanguage = "en"\n')

        procs = []
        with smoke.serve(
            root,
            public=False,
            binary=binary,
            interval=86400,
            timeout=60,
            extra_args=("--settings", "./config/settings.yaml", "-c", "./app.toml"),
            extra_env={
                "OWNFOIL_AUTO_REFRESH": "false",
                "OWNFOIL_FETCH_MEDIA": "false",
                "OWNFOIL_DISCOVERY": "false",
            },
            process=procs,
        ):
            _, port = procs[0]
            req = make_requester(port)

            checked_250 = 0
            # Compare all NAME-sorted, TITLE_QUERY, and UPDATES_QUERY cases from sphaira_250_parity.json.
            # (ADDED_AT / RELEASE_DATE rely on SQL-mock timestamps absent from filesystem scans.)
            comparable_names = {
                "all_NAME", "new_NAME", "updates_NAME", "dlc_NAME",
                "search_NAME", "TITLE_QUERY", "UPDATES_QUERY",
            }
            cur_prefer_mc = False
            for case in p250["cases"]:
                if case["name"] not in comparable_names:
                    continue
                want_prefer_mc = bool(case.get("prefer_multicontent", False))
                if want_prefer_mc != cur_prefer_mc:
                    res, _ = api_json(
                        req, "/api/settings/library/management",
                        {"deduplication": {"prefer_multicontent": want_prefer_mc}},
                    )
                    assert res["success"], res
                    cur_prefer_mc = want_prefer_mc
                vars_mapped = _remap_upstream_id(case.get("variables") or {})
                expected_data = _strip_sql_mock_fields(_remap_upstream_id(case["data"]))
                doc, _ = gql_post(req, case["query"], vars_mapped)
                actual_data = _strip_sql_mock_fields(doc["data"])
                if case["name"] == "TITLE_QUERY":
                    # `availableVersions` in upstream SQL mock came from unseeded titledb; compare core fields.
                    expected_data["title"].pop("availableVersions", None)
                    actual_data["title"].pop("availableVersions", None)
                assert actual_data == expected_data, (case["name"], vars_mapped, actual_data, expected_data)
                checked_250 += 1
            if cur_prefer_mc:
                api_json(req, "/api/settings/library/management", {"deduplication": {"prefer_multicontent": False}})

            # Also replay every query in sphaira_native.json with pageSize=1 vs pageSize=40 consistency.
            checked_native = 0
            for case in native["cases"]:
                vars_mapped = _remap_upstream_id(case.get("variables") or {})
                doc, _ = gql_post(req, case["query"], vars_mapped)
                assert "data" in doc, (case["name"], doc)
                if "apps" in doc["data"]:
                    assert_pages_match_whole(
                        req,
                        f"upstream_native:{case['name']}",
                        case["query"],
                        vars_mapped,
                        page_sizes=(1, 2),
                    )
                checked_native += 1

    return {
        "skipped": False,
        "sphaira_250_parity_cases": checked_250,
        "sphaira_native_cases": checked_native,
    }


def main():
    parser = argparse.ArgumentParser(description="HTTP regression suite for bounded GraphQL app pages.")
    parser.add_argument("binary", nargs="?", type=Path, default=smoke.BINARY)
    parser.add_argument("--fixture", type=Path, default=FIXTURE_PATH)
    parser.add_argument("--save-baseline", type=Path, help="Save captured baseline snapshot JSON to path.")
    parser.add_argument("--compare-baseline", type=Path, help="Compare current run against saved baseline JSON.")
    args = parser.parse_args()

    binary = args.binary.resolve()
    assert binary.exists(), f"Binary not found: {binary}"
    fixture = json.loads(args.fixture.read_text())

    t0 = time.monotonic()
    without_tdb = verify_mode(binary, fixture, with_titledb=False)
    t1 = time.monotonic()
    with_tdb = verify_mode(binary, fixture, with_titledb=True)
    t2 = time.monotonic()
    upstream = verify_upstream_fixtures(binary)
    t3 = time.monotonic()

    snapshot = {
        "fixture_version": fixture["version"],
        "without_titledb": without_tdb,
        "with_titledb": with_tdb,
    }

    if args.save_baseline:
        args.save_baseline.parent.mkdir(parents=True, exist_ok=True)
        args.save_baseline.write_text(json.dumps(snapshot, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
        print(f"Saved baseline snapshot to {args.save_baseline}")

    if args.compare_baseline:
        expected = json.loads(args.compare_baseline.read_text())
        if snapshot != expected:
            diff = "".join(difflib.unified_diff(
                json.dumps(expected, indent=2, sort_keys=True, ensure_ascii=False).splitlines(keepends=True),
                json.dumps(snapshot, indent=2, sort_keys=True, ensure_ascii=False).splitlines(keepends=True),
                fromfile=str(args.compare_baseline),
                tofile="current",
                n=2,
            ))
            print("Baseline comparison FAILED:\n" + diff[:4000], file=sys.stderr)
            raise SystemExit(1)
        print(f"Baseline comparison matched {args.compare_baseline} identically.")

    up_msg = (
        f"upstream skipped ({upstream['reason']})"
        if upstream["skipped"]
        else f"upstream parity: {upstream['sphaira_250_parity_cases']} sphaira_250 cases + {upstream['sphaira_native_cases']} sphaira_native cases"
    )
    print(
        f"GraphQL paging regression suite passed in {t3 - t0:.2f}s "
        f"(without_titledb={t1 - t0:.2f}s, with_titledb={t2 - t1:.2f}s, "
        f"upstream={t3 - t2:.2f}s; {up_msg})"
    )


if __name__ == "__main__":
    main()
