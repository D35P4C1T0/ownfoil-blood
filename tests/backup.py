"""Disposable backup, restore, interrupted jobs, key rotation, host binding, and rollback rehearsal.

Runs completely offline with discovery disabled and local synthetic data only,
against the existing ./ownfoil binary.
"""
import argparse
import base64
import concurrent.futures
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import statistics
import tarfile
import tempfile
import time

from smoke import BINARY, serve

TITLE_A = "0100000000001000"
TITLE_B = "0100000000002000"
FILE_A = f"Alpha [{TITLE_A}][v0].nsp"
FILE_B = f"Beta [{TITLE_B}][v0].nsp"

# Synthetic dummy key values for rehearsal only (never real console keys).
DUMMY_KEYS_V1 = b"master_key_00 = 00112233445566778899aabbccddeeff\n"
DUMMY_KEYS_V2 = (
    b"master_key_00 = 112233445566778899aabbccddeeff00\n"
    b"master_key_01 = aabbccddeeff00112233445566778899\n"
)
DUMMY_KEYS_V2_NORM = (
    b"# normalized equivalent of v2\r\n"
    b"MASTER_KEY_00 = 112233445566778899AABBCCDDEEFF00\r\n"
    b"MASTER_KEY_01 = AABBCCDDEEFF00112233445566778899\r\n"
)
DUMMY_KEYS_V3 = (
    b"master_key_00 = ffeeddccbbaa99887766554433221100\n"
    b"master_key_01 = 99887766554433221100ffeeddccbbaa\n"
)

DUMMY_SECRETS = (
    "00112233445566778899",
    "112233445566778899aa",
    "aabbccddeeff00112233",
    "ffeeddccbbaa99887766",
    "legacy-cert-secret",
    "legacy-tf-hauth-secret",
    "legacy-cf-hauth-secret",
)

OFFLINE_ENV = {
    "OWNFOIL_PUBLIC": None,
    "OWNFOIL_DISCOVERY": "false",
    "OWNFOIL_AUTO_REFRESH": "false",
    "OWNFOIL_FETCH_MEDIA": "false",
}


def basic_auth(user, password):
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    return sha256_bytes(Path(path).read_bytes())


def scrypt_hash(password, salt="backupsalt"):
    # Low-cost synthetic scrypt parameters for fast local rehearsal.
    digest = hashlib.scrypt(
        password.encode(), salt=salt.encode(), n=1024, r=8, p=1, dklen=64
    ).hex()
    return f"scrypt:1024:8:1${salt}${digest}"


def build_multipart(boundary, filename, payload):
    return b"".join([
        f"--{boundary}\r\n".encode(),
        (
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: text/plain\r\n\r\n"
        ).encode(),
        payload,
        f"\r\n--{boundary}--\r\n".encode(),
    ])


def post_json(request, path, body, headers, status=200):
    hdrs = {**headers, "Content-Type": "application/json"}
    raw, res_hdrs = request(path, status=status, method="POST", headers=hdrs, body=json.dumps(body))
    return json.loads(raw) if raw else {}, res_hdrs


def delete_json(request, path, body, headers, status=200):
    hdrs = {**headers, "Content-Type": "application/json"}
    raw, res_hdrs = request(path, status=status, method="DELETE", headers=hdrs, body=json.dumps(body))
    return json.loads(raw) if raw else {}, res_hdrs


def upload_keys(request, headers, payload, filename="prod.keys", status=200):
    boundary = "----OwnfoilBackupKeyRotationBoundary"
    body = build_multipart(boundary, filename, payload)
    hdrs = {**headers, "Content-Type": f"multipart/form-data; boundary={boundary}"}
    raw, res_hdrs = request("/api/upload", status=status, method="POST", headers=hdrs, body=body)
    return json.loads(raw) if raw else {}, raw, res_hdrs


def wait_for(predicate, timeout=10.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError("Timed out waiting for expected server state")


def assert_no_secrets(text):
    low = text.lower()
    for secret in DUMMY_SECRETS:
        assert secret not in low, f"Secret fragment leaked: {secret}"


def create_legacy_fixture(root):
    """Build a synthetic legacy ownfoil-rs volume (settings.yaml, ownfoil.db, titledb.json, library)."""
    lib = root / "library"
    extra = root / "extra"
    cfg_dir = root / "config"
    data_dir = root / "data"
    lib.mkdir(parents=True)
    extra.mkdir(parents=True)
    cfg_dir.mkdir(parents=True)
    data_dir.mkdir(parents=True)

    (lib / FILE_A).write_bytes(b"synthetic-alpha-payload-0001")
    (lib / FILE_B).write_bytes(b"synthetic-beta-payload-0002")

    # Legacy YAML with supported keys + unmigrated legacy keys to verify caveats.
    settings_yaml = cfg_dir / "settings.yaml"
    settings_yaml.write_text(
        "server:\n"
        "  uid: legacy-uid-123456\n"
        "library:\n"
        "  paths:\n"
        "    - library\n"
        "  watcher:\n"
        "    enabled: true\n"
        "    polling_interval: 15\n"
        "shop:\n"
        "  name: Legacy Shop\n"
        "  host: legacy.local\n"
        "  public: false\n"
        "  motd: Legacy MOTD\n"
        "  encrypt: false\n"
        "  clients:\n"
        "    tinfoil:\n"
        "      enabled: true\n"
        "      encrypt: true\n"
        "      hauth:\n"
        "        legacy.local: legacy-tf-hauth-secret\n"
        "      clientCertKey: legacy-cert-secret\n"
        "    cyberfoil:\n"
        "      enabled: true\n"
        "      hauth:\n"
        "        legacy.local: legacy-cf-hauth-secret\n"
        "    sphaira:\n"
        "      enabled: true\n"
        "titles:\n"
        "  region: US\n"
        "  language: en\n"
        "local_media:\n"
        "  enabled: false\n"
        "services:\n"
        "  discovery:\n"
        "    enabled: false\n"
        "unknown:\n"
        "  value: retain\n",
        encoding="utf-8",
    )

    # Local offline TitleDB feed.
    (data_dir / "titledb.json").write_text(
        json.dumps({
            TITLE_A: {
                "id": TITLE_A,
                "name": "Alpha Chronicle",
                "publisher": "Synthetic Studio",
            },
            TITLE_B: {
                "id": TITLE_B,
                "name": "Beta Quest",
                "publisher": "Synthetic Studio",
            },
        }),
        encoding="utf-8",
    )

    # Legacy SQLite DB with files (IDs 101, 102), scrypt users, and legacy tasks.
    db_path = data_dir / "ownfoil.db"
    db = sqlite3.connect(db_path)
    db.executescript(
        """
        CREATE TABLE libraries(id INTEGER PRIMARY KEY, path TEXT);
        INSERT INTO libraries VALUES (1, 'library');

        CREATE TABLE files(id INTEGER PRIMARY KEY, library_id INTEGER, path TEXT);
        INSERT INTO files VALUES (101, 1, 'Alpha [0100000000001000][v0].nsp');
        INSERT INTO files VALUES (102, 1, 'Beta [0100000000002000][v0].nsp');

        CREATE TABLE users(
            username TEXT,
            password_hash TEXT,
            can_admin INTEGER,
            can_download INTEGER,
            can_upload INTEGER,
            enabled INTEGER
        );

        CREATE TABLE tasks(
            id INTEGER PRIMARY KEY,
            task_name TEXT,
            status TEXT,
            completion_pct INTEGER,
            error_message TEXT,
            created_at INTEGER,
            started_at INTEGER,
            completed_at INTEGER,
            run_after INTEGER,
            parent_id INTEGER,
            worker_id INTEGER,
            cancel_requested INTEGER,
            input_json TEXT
        );
        """
    )
    db.execute(
        "INSERT INTO users VALUES ('legacyadmin', ?, 1, 1, 1, 1)",
        (scrypt_hash("adminpass", "saltadmin"),),
    )
    db.execute(
        "INSERT INTO users VALUES ('legacyreader', ?, 0, 1, 0, 1)",
        (scrypt_hash("readerpass", "saltreader"),),
    )
    db.execute(
        "INSERT INTO users VALUES ('legacydisabled', ?, 1, 1, 1, 0)",
        (scrypt_hash("disabledpass", "saltdisabled"),),
    )
    # Legacy tasks covering completed, running->interrupted, pending+cancel->cancelled,
    # pending format job->interrupted, and pending scan->queued (resumes automatically).
    db.executescript(
        """
        INSERT INTO tasks VALUES
          (1, 'startup', 'completed', 100, NULL, 1700000000, 1700000001, 1700000005, NULL, NULL, NULL, 0, NULL),
          (2, 'update_titledb', 'running', 50, NULL, 1700000100, 1700000101, NULL, NULL, NULL, 7, 0, NULL),
          (3, 'scan_libraries', 'pending', 0, NULL, 1700000200, NULL, NULL, NULL, NULL, NULL, 1, NULL),
          (4, 'compress_file', 'pending', 0, NULL, 1700000300, NULL, NULL, NULL, NULL, NULL, 0, '{"file_id":101}'),
          (5, 'scan_libraries', 'pending', 0, NULL, 1700000400, NULL, NULL, NULL, NULL, NULL, 0, NULL);
        """
    )
    db.commit()
    db.close()

    return {
        "settings_yaml_sha": sha256_file(settings_yaml),
        "ownfoil_db_sha": sha256_file(db_path),
    }


def make_cold_backup(src_root, archive_path):
    """Create a tar.gz cold backup preserving POSIX permissions and return a file manifest."""
    manifest = {}
    with tarfile.open(archive_path, "w:gz") as tar:
        for rel_dir in ("library", "extra", "config", "data"):
            target = src_root / rel_dir
            if target.exists():
                tar.add(target, arcname=rel_dir)
                for p in sorted(target.rglob("*")):
                    if p.is_file():
                        rel = p.relative_to(src_root).as_posix()
                        manifest[rel] = {
                            "sha256": sha256_file(p),
                            "mode": stat.S_IMODE(p.stat().st_mode),
                            "size": p.stat().st_size,
                        }
    return manifest


def extract_backup(archive_path, dst_root):
    dst_root.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive_path, "r:gz") as tar:
        # Safe extraction: reject absolute paths, traversal, and links.
        for member in tar.getmembers():
            if member.name.startswith("/") or ".." in Path(member.name).parts:
                raise AssertionError(f"Unsafe archive path: {member.name}")
            if member.issym() or member.islnk():
                raise AssertionError(f"Unexpected link in archive: {member.name}")
        if hasattr(tarfile, "data_filter"):
            tar.extractall(dst_root, filter="data")
        else:
            tar.extractall(dst_root)


def check_legacy_untouched(root, legacy_hashes):
    assert sha256_file(root / "config" / "settings.yaml") == legacy_hashes["settings_yaml_sha"]
    assert sha256_file(root / "data" / "ownfoil.db") == legacy_hashes["ownfoil_db_sha"]


def rehearse_uid_generation_and_backup(work, binary):
    """Verify fallback data/blood-uid generation when settings.yaml omits server.uid."""
    src = work / "uid-src"
    (src / "library").mkdir(parents=True)
    (src / "library" / FILE_A).write_bytes(b"uid-fixture")
    with serve(src, binary=binary, bootstrap=True, roots=("library",), interval=3600, extra_env=OFFLINE_ENV) as req:
        # Fresh volume without ownfoil.db allows first-admin bootstrap.
        res, _ = post_json(
            req,
            "/api/user/signup",
            {"user": "bootadmin", "password": "bootpassword", "admin_access": True},
            headers={},
        )
        assert res["success"] is True, res
        auth = basic_auth("bootadmin", "bootpassword")
        uid1 = json.loads(req("/", method="OPTIONS", headers=auth)[0])["uid"]
        assert uid1 and (src / "data" / "blood-uid").read_text().strip() == uid1

    # Restore data/blood-uid + data/blood-users.json into a clean directory and verify identity & login survive.
    archive = work / "uid-backup.tar.gz"
    make_cold_backup(src, archive)
    dst = work / "uid-restored"
    extract_backup(archive, dst)
    with serve(dst, binary=binary, bootstrap=True, roots=("library",), interval=3600, extra_env=OFFLINE_ENV) as req:
        auth = basic_auth("bootadmin", "bootpassword")
        uid2 = json.loads(req("/", method="OPTIONS", headers=auth)[0])["uid"]
        assert uid2 == uid1, (uid1, uid2)
        # Bootstrap must remain closed after restore.
        req("/api/user/signup", status=401, method="POST", headers={"Content-Type": "application/json"},
            body=json.dumps({"user": "intruder", "password": "pw", "admin_access": True}))


def rehearse_organizer_conflict_caveat(work, binary):
    """Verify organizer journal recovery preserves both files if source and destination both exist."""
    org_root = work / "org-conflict"
    lib = org_root / "library"
    lib.mkdir(parents=True)
    src_file = lib / FILE_A
    dst_file = lib / "Sorted" / FILE_A
    dst_file.parent.mkdir(parents=True)
    src_file.write_bytes(b"source-copy")
    dst_file.write_bytes(b"destination-copy")
    journal = lib / ".ownfoil-organizer-journal.json"
    journal.write_text(json.dumps({"source": FILE_A, "destination": f"Sorted/{FILE_A}"}))

    with serve(org_root, binary=binary, interval=3600, extra_env=OFFLINE_ENV) as req:
        auth = basic_auth("operator", "fixture")
        # Enable organizer so apply triggers journal recovery check.
        res, _ = post_json(req, "/api/settings/library/management", {"organizer": {"enabled": True}}, auth)
        assert res["success"] is True, res
        # Apply must fail (500) rather than clobber either conflicting copy, leaving journal intact.
        req(
            "/api/library/organize/apply",
            status=500,
            method="POST",
            headers={**auth, "Content-Type": "application/json"},
            body=json.dumps({"confirm": True}),
        )
        assert src_file.read_bytes() == b"source-copy"
        assert dst_file.read_bytes() == b"destination-copy"
        assert journal.exists()


def rehearse_basic_auth_load(restored_root, binary):
    """Measure concurrent Basic auth load and contrast with form /login throttling."""
    admin_hdr = basic_auth("localadmin", "localadminpw")
    shopper_hdr = basic_auth("shopper", "shopperpw")
    legacy_hdr = basic_auth("legacyreader", "readerpass")
    bad_hdr = basic_auth("shopper", "wrongpassword")

    server_info = []
    with serve(
        restored_root,
        binary=binary,
        roots=(),
        bootstrap=True,
        interval=3600,
        extra_env=OFFLINE_ENV,
        process=server_info,
    ) as req:
        _proc, port = server_info[0]
        hdr_cycle = [admin_hdr, shopper_hdr, legacy_hdr]

        def one_get(hdrs):
            t0 = time.perf_counter()
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                conn.request("GET", "/api/catalog", headers=hdrs)
                res = conn.getresponse()
                body = res.read()
                return res.status, len(body), (time.perf_counter() - t0) * 1000.0
            finally:
                conn.close()

        # Concurrent valid Basic auth burst (4 workers x 10 = 40 requests across scrypt accounts).
        t_start = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(one_get, hdr_cycle[i % len(hdr_cycle)]) for i in range(40)]
            valid_results = [f.result() for f in futs]
        elapsed_s = time.perf_counter() - t_start

        assert all(status == 200 for status, _, _ in valid_results), valid_results
        latencies = sorted(ms for _, _, ms in valid_results)
        median_ms = statistics.median(latencies)
        p95_ms = latencies[int(len(latencies) * 0.95) - 1]
        rps = len(valid_results) / elapsed_s

        # Concurrent failures share a per-user bucket independent of form login.
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            bad_results = list(pool.map(one_get, [bad_hdr] * 12))
        bad_statuses = [status for status, _, _ in bad_results]
        assert sorted(bad_statuses) == [401] * 5 + [429] * 7, bad_statuses
        req("/api/catalog", status=200, headers=shopper_hdr)

        # Contrast: browser form /login enforces 5-failure rate limit -> 6th returns 429 + Retry-After.
        form_hdr = {"Content-Type": "application/x-www-form-urlencoded"}
        for _ in range(5):
            req("/login", status=303, method="POST", headers=form_hdr, body="username=shopper&password=bad")
        _, limit_hdrs = req(
            "/login", status=429, method="POST", headers=form_hdr, body="username=shopper&password=shopperpw"
        )
        assert int(limit_hdrs["Retry-After"]) >= 1

        return {
            "valid_requests": len(valid_results),
            "concurrency": 4,
            "elapsed_ms": round(elapsed_s * 1000.0, 1),
            "rps": round(rps, 1),
            "median_ms": round(median_ms, 2),
            "p95_ms": round(p95_ms, 2),
            "invalid_basic_statuses": "5x401, 7x429",
            "form_login_6th_status": f"429 (Retry-After={limit_hdrs['Retry-After']})",
        }


def run(work, binary=BINARY):
    live = work / "live"
    legacy_hashes = create_legacy_fixture(live)
    legacy_admin = basic_auth("legacyadmin", "adminpass")
    legacy_reader = basic_auth("legacyreader", "readerpass")
    legacy_disabled = basic_auth("legacydisabled", "disabledpass")

    # ------------------------------------------------------------------
    # Phase 1: Legacy import, settings caveats, accounts, host/Hauth,
    #          TitleDB cache/overrides, and dummy key rotation.
    # ------------------------------------------------------------------
    with serve(live, binary=binary, roots=(), bootstrap=True, interval=3600, extra_env=OFFLINE_ENV) as req:
        # Legacy files & IDs preserved.
        catalog = json.loads(req("/api/catalog", headers=legacy_reader)[0])
        by_name = {e["name"]: e for e in catalog["entries"]}
        assert by_name[FILE_A]["id"] == "101" and by_name[FILE_B]["id"] == "102", by_name
        assert req("/api/get_game/101", headers=legacy_reader)[0] == b"synthetic-alpha-payload-0001"

        # Legacy users: disabled rejected, reader cannot hit admin API.
        req("/api/catalog", status=401, headers=legacy_disabled)
        req("/api/settings", status=403, headers=legacy_reader)

        # Legacy YAML loaded + verify migration caveats empirically.
        settings_raw, _ = req("/api/settings", headers=legacy_admin)
        assert_no_secrets(settings_raw.decode())
        settings0 = json.loads(settings_raw)
        assert settings0["server"]["uid"] == "legacy-uid-123456"
        assert settings0["shop"]["name"] == "Legacy Shop"
        assert settings0["shop"]["host"] == "legacy.local"
        assert settings0["shop"]["motd"] == "Legacy MOTD"
        assert settings0["shop"]["clients"]["tinfoil"]["encrypt"] is True
        assert settings0["services"]["discovery"]["enabled"] is False
        # YAML `local_media.enabled: false` is now honored from settings.yaml until overridden in Blood.
        assert settings0["local_media"]["enabled"] is False, settings0["local_media"]

        # Legacy per-client YAML host Hauth enforcement on legacy.local before switching shop.host.
        cf_base = {"User-Agent": "cyberfoil", "Theme": "dark", "Uid": "u1", "Version": "18.0", "Revision": "1", "Language": "en", "Uauth": "1"}
        tf_base = {"Theme": "1", "Uid": "1", "Version": "1", "Revision": "1", "Language": "1", "Uauth": "1"}
        cf_legacy_wrong = json.loads(req("/", headers={**legacy_admin, **cf_base, "Host": "legacy.local", "Hauth": "legacy-tf-hauth-secret"})[0])
        assert "Incorrect Hauth" in cf_legacy_wrong.get("error", ""), cf_legacy_wrong
        assert_no_secrets(json.dumps(cf_legacy_wrong))
        cf_legacy_ok = json.loads(req(
            "/",
            headers={**legacy_reader, **cf_base, "Host": "legacy.local", "Hauth": "legacy-cf-hauth-secret", "X-Forwarded-Proto": "https"},
        )[0])
        assert cf_legacy_ok.get("referrer") == "https://legacy.local", cf_legacy_ok
        assert not (live / "data" / f"blood-cyberfoil-{sha256_bytes(b'legacy.local')}.hauth").exists()
        tf_legacy_wrong = json.loads(req("/", headers={**legacy_admin, **tf_base, "Host": "legacy.local", "Hauth": "legacy-cf-hauth-secret"})[0])
        assert "Incorrect Hauth" in tf_legacy_wrong.get("error", ""), tf_legacy_wrong
        tf_legacy_wire, tf_legacy_hdrs = req("/", headers={**legacy_reader, **tf_base, "Host": "legacy.local", "Hauth": "legacy-tf-hauth-secret"})
        assert tf_legacy_hdrs["Content-Type"] == "application/octet-stream" and tf_legacy_wire[:8] == b"TINFOIL\xfd"

        # Legacy SQLite tasks migrated with expected status transitions; queued legacy scan completes.
        wait_for(lambda: any(
            t["id"] == 5 and t["status"] == "completed"
            for t in json.loads(req("/api/tasks", headers=legacy_admin)[0])["tasks"]
        ))
        migrated_tasks = {t["id"]: t for t in json.loads(req("/api/tasks", headers=legacy_admin)[0])["tasks"]}
        assert migrated_tasks[1]["status"] == "completed", migrated_tasks[1]
        assert migrated_tasks[2]["status"] == "interrupted" and migrated_tasks[2]["workerId"] is None, migrated_tasks[2]
        assert migrated_tasks[3]["status"] == "cancelled", migrated_tasks[3]
        assert migrated_tasks[4]["status"] == "interrupted", migrated_tasks[4]
        assert migrated_tasks[5]["status"] == "completed", migrated_tasks[5]

        # Local account persistence (blood-users.json, mode 0600, no plaintext secrets).
        for spec in (
            {"user": "localadmin", "password": "localadminpw", "admin_access": True, "shop_access": True, "backup_access": True},
            {"user": "shopper", "password": "shopperpw", "admin_access": False, "shop_access": True, "backup_access": False},
            {"user": "backer", "password": "backerpw", "admin_access": False, "shop_access": False, "backup_access": True},
        ):
            res, _ = post_json(req, "/api/user/signup", spec, legacy_admin)
            assert res["success"] is True, res

        users_file = live / "data" / "blood-users.json"
        assert stat.S_IMODE(users_file.stat().st_mode) == 0o600
        users_raw = users_file.read_text()
        assert "localadminpw" not in users_raw and "shopperpw" not in users_raw and "backerpw" not in users_raw

        local_admin = basic_auth("localadmin", "localadminpw")
        shopper = basic_auth("shopper", "shopperpw")
        backer = basic_auth("backer", "backerpw")
        req("/api/catalog", status=200, headers=shopper)
        req("/api/users", status=403, headers=shopper)
        req("/api/saves/list", status=200, headers=backer)
        req("/api/catalog", status=403, headers=backer)

        # Persist settings changes to blood-settings.json (leaving legacy settings.yaml untouched).
        assert post_json(
            req,
            "/api/settings/shop",
            {
                "name": "Rehearsal Shop",
                "host": "https://shop.local",
                "motd": "Backup Ready",
                "public": False,
                "clients": {"tinfoil": {"enabled": True, "encrypt": True}, "cyberfoil": {"enabled": True}, "sphaira": {"enabled": True}},
            },
            local_admin,
        )[0]["success"] is True
        assert post_json(req, "/api/settings/library/paths", {"path": "extra"}, local_admin)[0]["success"] is True
        assert post_json(req, "/api/settings/library/watcher", {"enabled": False, "polling_interval": 25}, local_admin)[0]["success"] is True
        # Override YAML local_media.enabled: false to true in blood-settings.json to prove Blood override precedence.
        assert post_json(req, "/api/settings/local_media", {"enabled": True}, local_admin)[0]["success"] is True
        assert post_json(req, "/api/settings/titles", {"region": "EU", "language": "fr"}, local_admin)[0]["success"] is True
        assert post_json(
            req,
            "/api/settings/library/management",
            {"verification": {"depth": "signature"}},
            local_admin,
        )[0]["success"] is True

        # Offline TitleDB refresh + custom override.
        ref_res, _ = post_json(req, "/api/settings/titledb/refresh", {}, local_admin)
        ref_id = ref_res["id"]
        wait_for(lambda: any(
            t["id"] == ref_id and t["status"] == "completed"
            for t in json.loads(req("/api/tasks", headers=local_admin)[0])["tasks"]
        ))
        assert post_json(
            req,
            f"/api/titledb/{TITLE_A}",
            {"name": "Alpha Custom Override"},
            local_admin,
        )[0]["success"] is True
        assert json.loads(req(f"/api/titledb/{TITLE_A}", headers=shopper)[0])["name"] == "Alpha Custom Override"

        # Host-scoped Blood Hauth binding on new host shop.local (legacy.local YAML Hauth does not carry over).
        # Wrong host rejected.
        wrong_host = json.loads(req("/", headers={**local_admin, **cf_base, "Host": "wrong.local", "Hauth": "dummy-hauth-1"})[0])
        assert "Incorrect URL referrer detected" in wrong_host.get("error", ""), wrong_host
        # Non-admin shopper does NOT bind Hauth on first contact.
        unbound = json.loads(req("/", headers={**shopper, **cf_base, "Host": "shop.local", "Hauth": "dummy-hauth-1"})[0])
        assert "referrer" not in unbound and "error" not in unbound, unbound
        hauth_cf_path = live / "data" / f"blood-cyberfoil-{sha256_bytes(b'shop.local')}.hauth"
        assert not hauth_cf_path.exists()
        # Admin Basic auth binds Hauth and echoes referrer.
        bound = json.loads(req(
            "/",
            headers={**local_admin, **cf_base, "Host": "shop.local", "Hauth": "dummy-hauth-1", "X-Forwarded-Proto": "https"},
        )[0])
        assert bound.get("referrer") == "https://shop.local", bound
        assert hauth_cf_path.exists()
        hauth_saved = hauth_cf_path.read_text().strip()
        assert hauth_saved == sha256_bytes(b"dummy-hauth-1") and "dummy-hauth-1" not in hauth_saved
        # Wrong Hauth rejected after binding; matching Hauth accepted for shopper.
        wrong_hauth = json.loads(req("/", headers={**shopper, **cf_base, "Host": "shop.local", "Hauth": "wrong-hauth"})[0])
        assert "Incorrect Hauth" in wrong_hauth.get("error", ""), wrong_hauth
        ok_shopper = json.loads(req("/", headers={**shopper, **cf_base, "Host": "shop.local", "Hauth": "dummy-hauth-1"})[0])
        assert ok_shopper.get("referrer") == "http://shop.local", ok_shopper

        # Separate per-client Tinfoil Hauth binding (encrypted envelope).
        wire, hdrs = req("/", headers={**local_admin, **tf_base, "Host": "shop.local", "Hauth": "dummy-tf-hauth"})
        assert hdrs["Content-Type"] == "application/octet-stream" and wire[:8] == b"TINFOIL\xfd"
        hauth_tf_path = live / "data" / f"blood-tinfoil-{sha256_bytes(b'shop.local')}.hauth"
        assert hauth_tf_path.read_text().strip() == sha256_bytes(b"dummy-tf-hauth")

        # Dummy key upload v1 -> key rotation to v2 -> normalized duplicate does not re-queue.
        before_count = len(json.loads(req("/api/tasks", headers=local_admin)[0])["tasks"])
        up1, up1_raw, _ = upload_keys(req, local_admin, DUMMY_KEYS_V1)
        assert up1["success"] is True and up1["data"]["valid_keys"] is True
        assert_no_secrets(up1_raw.decode())
        assert stat.S_IMODE((live / "config" / "keys.txt").stat().st_mode) == 0o600
        wait_for(lambda: (
            len(json.loads(req("/api/tasks", headers=local_admin)[0])["tasks"]) == before_count + 1
            and json.loads(req("/api/tasks", headers=local_admin)[0])["tasks"][-1]["status"] == "completed"
        ))

        up2, up2_raw, _ = upload_keys(req, local_admin, DUMMY_KEYS_V2)
        assert up2["success"] is True and up2["data"]["valid_keys"] is True
        assert_no_secrets(up2_raw.decode())
        wait_for(lambda: (
            len(json.loads(req("/api/tasks", headers=local_admin)[0])["tasks"]) == before_count + 2
            and json.loads(req("/api/tasks", headers=local_admin)[0])["tasks"][-1]["status"] == "completed"
        ))
        tasks_after_v2 = json.loads(req("/api/tasks", headers=local_admin)[0])["tasks"]
        assert tasks_after_v2[-1]["trigger"] == "keys_upload"

        # Normalized equivalent of v2 leaves task queue unchanged.
        up2_same, _, _ = upload_keys(req, local_admin, DUMMY_KEYS_V2_NORM)
        assert up2_same["success"] is True and up2_same["data"]["valid_keys"] is True
        assert len(json.loads(req("/api/tasks", headers=local_admin)[0])["tasks"]) == before_count + 2

        # Snapshot expected state prior to backup.
        expected_settings = json.loads(req("/api/settings", headers=local_admin)[0])
        expected_tasks_count = len(tasks_after_v2)

    check_legacy_untouched(live, legacy_hashes)
    assert_no_secrets((live / "data" / "blood-settings.json").read_text())
    assert_no_secrets((live / "data" / "blood-tasks.json").read_text())

    # Verify OWNFOIL_PUBLIC env precedence does NOT overwrite blood-settings.json.
    settings_json_before_env = (live / "data" / "blood-settings.json").read_bytes()
    with serve(
        live,
        binary=binary,
        roots=(),
        bootstrap=True,
        interval=3600,
        extra_env={**OFFLINE_ENV, "OWNFOIL_PUBLIC": "true"},
    ) as req:
        req("/api/catalog", status=200, headers={})
        assert json.loads(req("/api/settings", headers=local_admin)[0])["shop"]["public"] is True
    assert (live / "data" / "blood-settings.json").read_bytes() == settings_json_before_env

    # Cold backup archive after clean stop.
    backup_archive = work / "ownfoil-cold-backup.tar.gz"
    manifest = make_cold_backup(live, backup_archive)
    required_files = {
        "config/keys.txt",
        "config/settings.yaml",
        "data/ownfoil.db",
        "data/titledb.json",
        "data/blood-files.json",
        "data/blood-users.json",
        "data/blood-settings.json",
        "data/blood-tasks.json",
        "data/blood-titledb.json",
        "data/blood-titledb-overrides.json",
        f"data/blood-cyberfoil-{sha256_bytes(b'shop.local')}.hauth",
        f"data/blood-tinfoil-{sha256_bytes(b'shop.local')}.hauth",
    }
    missing = required_files - set(manifest)
    assert not missing, f"Backup missing expected files: {sorted(missing)}"
    assert manifest["data/blood-users.json"]["mode"] == 0o600
    assert manifest["config/keys.txt"]["mode"] == 0o600

    # ------------------------------------------------------------------
    # Phase 2: Interrupted jobs recovery & orphan temp file rehearsal.
    # ------------------------------------------------------------------
    tasks_path = live / "data" / "blood-tasks.json"
    task_log = json.loads(tasks_path.read_text())
    next_id = task_log["next_id"]
    now_ts = max(int(time.time()), (task_log.get("last_refresh_at") or 0) + 10)
    task_log["tasks"].extend([
        {
            "id": next_id,
            "name": "scan_library",
            "status": "running",
            "completion_pct": 40,
            "started_at": now_ts - 3,
            "worker_id": 1,
            "trigger": "manual",
        },
        {
            "id": next_id + 1,
            "name": "titledb_refresh",
            "status": "running",
            "completion_pct": 60,
            "started_at": now_ts - 2,
            "worker_id": 1,
            "trigger": "manual",
        },
        {
            "id": next_id + 2,
            "name": "compress_file",
            "status": "running",
            "completion_pct": 25,
            "started_at": now_ts - 1,
            "worker_id": 1,
            "trigger": "manual",
            "library_input": json.dumps({"file_id": 101}),
        },
        {
            "id": next_id + 3,
            "name": "scan_library",
            "status": "queued",
            "completion_pct": 0,
            "created_at": now_ts,
            "trigger": "manual",
        },
    ])
    task_log["next_id"] = next_id + 4
    tasks_path.write_text(json.dumps(task_log))

    # Simulate an orphan temp file left by a mid-conversion crash.
    orphan_tmp = live / "library" / ".ownfoil-deadbeef00112233.tmp"
    orphan_tmp.write_bytes(b"partial-crash-output")

    with serve(live, binary=binary, roots=(), bootstrap=True, interval=3600, extra_env=OFFLINE_ENV) as req:
        wait_for(lambda: any(
            t["id"] == next_id + 3 and t["status"] == "completed"
            for t in json.loads(req("/api/tasks", headers=local_admin)[0])["tasks"]
        ))
        after_crash = {t["id"]: t for t in json.loads(req("/api/tasks", headers=local_admin)[0])["tasks"]}
        assert after_crash[next_id]["status"] == "interrupted" and after_crash[next_id]["workerId"] is None
        assert after_crash[next_id + 1]["status"] == "interrupted" and after_crash[next_id + 1]["workerId"] is None
        assert after_crash[next_id + 2]["status"] == "interrupted" and after_crash[next_id + 2]["workerId"] is None
        assert after_crash[next_id + 3]["status"] == "completed"

        # Orphan temp file is NOT indexed in catalog and remains for inspection.
        names = [e["name"] for e in json.loads(req("/api/catalog", headers=local_admin)[0])["entries"]]
        assert sorted(names) == [FILE_A, FILE_B], names
        assert orphan_tmp.exists()

    persisted_after_crash = json.loads(tasks_path.read_text())
    assert persisted_after_crash["last_refresh_ok"] is False
    assert persisted_after_crash["last_refresh_failed_at"] is not None

    # ------------------------------------------------------------------
    # Phase 3: Post-backup drift, fail-closed corruption, clean restore,
    #          in-place rollback, and legacy-only rollback verification.
    # ------------------------------------------------------------------
    with serve(live, binary=binary, roots=(), bootstrap=True, interval=3600, extra_env=OFFLINE_ENV) as req:
        # Mutate keys to v3, change shop name/motd, delete shopper, delete TitleDB override.
        assert upload_keys(req, local_admin, DUMMY_KEYS_V3)[0]["success"] is True
        assert post_json(req, "/api/settings/shop", {"name": "Drifted Shop", "motd": "Drifted"}, local_admin)[0]["success"] is True
        users_list = json.loads(req("/api/users", headers=local_admin)[0])
        shopper_id = next(u["id"] for u in users_list if u["user"] == "shopper")
        assert delete_json(req, "/api/user", {"user_id": shopper_id}, local_admin)[0]["success"] is True
        assert delete_json(req, f"/api/titledb/{TITLE_A}", {}, local_admin)[0]["success"] is True
        req("/api/catalog", status=401, headers=shopper)
    (live / "data" / f"blood-cyberfoil-{sha256_bytes(b'shop.local')}.hauth").unlink()

    # Fail-closed startup checks on corrupt blood-settings.json and blood-users.json.
    for corrupt_rel in ("data/blood-settings.json", "data/blood-users.json"):
        target = live / corrupt_rel
        saved_bytes = target.read_bytes()
        bad_bytes = b"{corrupt-json"
        target.write_bytes(bad_bytes)
        try:
            with serve(live, binary=binary, roots=(), bootstrap=True, interval=3600, extra_env=OFFLINE_ENV):
                raise AssertionError(f"Server started despite corrupt {corrupt_rel}")
        except RuntimeError as err:
            assert "exited during startup" in str(err)
        assert target.read_bytes() == bad_bytes
        target.write_bytes(saved_bytes)

    def verify_restored_volume(vol_root):
        check_legacy_untouched(vol_root, legacy_hashes)
        with serve(vol_root, binary=binary, roots=(), bootstrap=True, interval=3600, extra_env=OFFLINE_ENV) as req:
            # Permissions tightened back to 0600 on blood-users.json; keys.txt remains 0600 with v2.
            assert stat.S_IMODE((vol_root / "data" / "blood-users.json").stat().st_mode) == 0o600
            assert stat.S_IMODE((vol_root / "config" / "keys.txt").stat().st_mode) == 0o600
            assert (vol_root / "config" / "keys.txt").read_bytes() == DUMMY_KEYS_V2_NORM

            # Accounts restored (including deleted shopper and backup role).
            req("/api/catalog", status=401, headers={})
            req("/api/catalog", status=200, headers=shopper)
            req("/api/saves/list", status=200, headers=backer)
            req("/api/catalog", status=200, headers=legacy_reader)
            req("/api/catalog", status=401, headers=legacy_disabled)

            # File IDs & content restored.
            cat = json.loads(req("/api/catalog", headers=shopper)[0])
            by_name = {e["name"]: e for e in cat["entries"]}
            assert by_name[FILE_A]["id"] == "101" and by_name[FILE_B]["id"] == "102"
            assert req("/api/get_game/101", headers=shopper)[0] == b"synthetic-alpha-payload-0001"

            # Settings, UID, TitleDB override restored.
            cur_settings = json.loads(req("/api/settings", headers=local_admin)[0])
            assert cur_settings == expected_settings, (cur_settings, expected_settings)
            assert json.loads(req(f"/api/titledb/{TITLE_A}", headers=shopper)[0])["name"] == "Alpha Custom Override"

            # Hauth bindings restored (wrong rejected, bound accepted).
            wrong = json.loads(req("/", headers={**shopper, **cf_base, "Host": "shop.local", "Hauth": "wrong-hauth"})[0])
            assert "Incorrect Hauth" in wrong.get("error", ""), wrong
            ok = json.loads(req("/", headers={**shopper, **cf_base, "Host": "shop.local", "Hauth": "dummy-hauth-1"})[0])
            assert ok.get("referrer") == "http://shop.local", ok

            # Task history matches backup (no post-backup crash tasks).
            restored_tasks = json.loads(req("/api/tasks", headers=local_admin)[0])["tasks"]
            assert len(restored_tasks) == expected_tasks_count, (len(restored_tasks), expected_tasks_count)

    # Restore #1: Clean host directory restore (also deliberately test 0644 -> 0600 tightening).
    restored = work / "restored"
    extract_backup(backup_archive, restored)
    os.chmod(restored / "data" / "blood-users.json", 0o644)
    verify_restored_volume(restored)

    # Restore #2: In-place rollback over the mutated/drifted live directory.
    for stale in ("library", "extra", "config", "data"):
        shutil.rmtree(live / stale)
    extract_backup(backup_archive, live)
    verify_restored_volume(live)

    # Legacy rollback check: removing Blood state leaves untouched YAML/SQLite cleanly bootable
    # without Blood-only mutations (confirming one-way non-sync to Rust artifacts).
    legacy_only = work / "legacy-rollback"
    for rel in ("library", "config/settings.yaml", "data/ownfoil.db"):
        src_p = live / rel
        dst_p = legacy_only / rel
        if src_p.is_dir():
            shutil.copytree(src_p, dst_p)
        else:
            dst_p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_p, dst_p)
    check_legacy_untouched(legacy_only, legacy_hashes)
    with serve(legacy_only, binary=binary, roots=(), bootstrap=True, interval=3600, extra_env=OFFLINE_ENV) as req:
        # Blood-only local user is gone; legacy SQLite user, YAML shop name, local_media=false, and legacy Hauth are back.
        req("/api/catalog", status=401, headers=local_admin)
        req("/api/catalog", status=200, headers=legacy_reader)
        legacy_settings = json.loads(req("/api/settings", headers=legacy_admin)[0])
        assert legacy_settings["shop"]["name"] == "Legacy Shop"
        assert legacy_settings["local_media"]["enabled"] is False
        cf_rb_wrong = json.loads(req("/", headers={**legacy_reader, **cf_base, "Host": "legacy.local", "Hauth": "wrong-hauth"})[0])
        assert "Incorrect Hauth" in cf_rb_wrong.get("error", ""), cf_rb_wrong
        cf_rb_ok = json.loads(req("/", headers={**legacy_reader, **cf_base, "Host": "legacy.local", "Hauth": "legacy-cf-hauth-secret"})[0])
        assert cf_rb_ok.get("referrer") == "http://legacy.local", cf_rb_ok

    # ------------------------------------------------------------------
    # Phase 4: UID fallback, organizer conflict caveat, Basic auth load.
    # ------------------------------------------------------------------
    rehearse_uid_generation_and_backup(work, binary)
    rehearse_organizer_conflict_caveat(work, binary)
    load_stats = rehearse_basic_auth_load(restored, binary)
    return {
        "backup_files": len(manifest),
        "basic_auth_load": load_stats,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", default=os.environ.get("OWNFOIL_BIN"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ownfoil-backup-rehearsal-") as work:
        summary = run(Path(work), binary=Path(args.binary or BINARY).resolve())
    print("Backup, restore, interrupted jobs, key rotation, and rollback rehearsal passed")
    print(json.dumps(summary, indent=2, sort_keys=True))
