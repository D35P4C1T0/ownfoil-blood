"""Replay upstream query documents against two clean, offline HTTP servers.

Use synthetic files and the pinned Rust server's live SQLite state, including
its generated IDs, tokens, roles and completed startup task history. The
upstream SQL mocks are separate from this migration comparison.
"""
import argparse
import sqlite3
import hashlib
import json
from pathlib import Path
import tempfile
import time

from differential import RUST
from smoke import AUTH, BINARY, serve

FIXTURES = RUST.parents[2] / "ownfoil-rs/tests/fixtures"
SUITES = ("graphql_parity", "sphaira_250_parity", "sphaira_native")
JSON = {"Content-Type": "application/json"}


def capture(binary, seed):
    results = {}
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        (root / "library").mkdir()
        for filename, size in (("Alpha [0100000000010000][v0].nsp", 3000),
                               ("Alpha [0100000000010800][v65536].nsp", 1000),
                               ("Beta Game [0100000000020000][v0].xci", 2000)):
            (root / "library" / filename).write_bytes(bytes(size))
        (root / "auth.toml").write_text('username="operator"\npassword="fixture"\n')
        (root / "auth.toml").chmod(0o600)
        (root / "app.toml").write_text('[titledb]\nenabled=false\nregion="US"\nlanguage="en"\n')
        opts = dict(bootstrap=True, interval=3600, timeout=180,
                    extra_args=("-c", "./app.toml", "--auth-file", "./auth.toml"),
                    extra_env={"RUST_LOG": "error"})
        db = root / "data/ownfoil.db"
        if not seed.exists():
            with serve(root, binary=RUST, **opts) as get:
                assert len(json.loads(get("/api/catalog")[0])["entries"]) == 3
            # Signup grants admins all roles in both servers. Use the supported
            # SQLite importer to exercise a genuinely restricted administrator.
            password = "scrypt:1024:8:1$fixture$" + hashlib.scrypt(
                b"fixture2", salt=b"fixture", n=1024, r=8, p=1, dklen=64).hex()
            with sqlite3.connect(db) as source, sqlite3.connect(seed) as target:
                source.executemany("INSERT INTO users(username,password_hash,can_admin,can_download) VALUES(?,?,?,?)",
                                   [("manager",password,1,0), ("shopper",password,0,1)])
                source.commit()
                source.backup(target)
            source.close()
            target.close()
        else:
            db.parent.mkdir()
            db.write_bytes(seed.read_bytes())
        with serve(root, binary=binary, **opts) as get:
            roles = {(True, True): AUTH}
            for admin, shop in ((True, False), (False, True)):
                name = "manager" if admin else "shopper"
                login = get("/login", 303, "POST", {"Content-Type": "application/x-www-form-urlencoded"},
                            f"username={name}&password=fixture2")[1]
                roles[admin, shop] = {"Cookie": login["Set-Cookie"].split(";")[0]}
            if binary == RUST:
                # The reference server enqueues scan tasks during startup. Compare
                # against the database that actually produced its query results.
                with sqlite3.connect(db) as source, sqlite3.connect(seed) as target:
                    for _ in range(100):
                        statuses = source.execute("SELECT status FROM tasks").fetchall()
                        if statuses and all(s == "completed" for (s,) in statuses):
                            break
                        time.sleep(.1)
                    else:
                        raise AssertionError(statuses)
                    source.backup(target)
                source.close()
                target.close()
            for suite in SUITES:
                results[suite] = []
                for case in json.loads((FIXTURES / (suite + ".json")).read_text())["cases"]:
                    headers = roles[case.get("admin", False), case.get("shop", True)]
                    body = {k: case[k] for k in ("query", "variables", "operationName") if k in case}
                    if binary == RUST:
                        time.sleep(.052)  # Upstream allows 20 requests per second.
                    status, raw, h = get("/api/graphql", None, "POST", {**JSON, **headers}, json.dumps(body))
                    mime = h.get_content_type()
                    assert status < 500 and status != 429, (case["query"], status, raw[:200])
                    results[suite].append([status, mime, json.loads(raw) if mime == "application/json" else raw.decode()])
            # Exercise the actual install links, including authenticated ranges.
            title = results["sphaira_native"][15][2]["data"]["title"]
            for key, size in (("base", 3000), ("updates", 1000)):
                url = title[key][0]["downloadUrl"]
                assert get(url, headers=AUTH)[0] == bytes(size)
                assert get(url, 206, headers={**AUTH, "Range":"bytes=1-7"})[0] == bytes(7)
                get(url, 401, headers={})
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--save", type=Path)
    parser.add_argument("--rust-only", action="store_true")
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    work = tempfile.TemporaryDirectory()
    seed = Path(work.name) / "seed.db"
    if args.reference:
        seed.write_bytes(args.reference.with_name("seed.db").read_bytes())
    rust = json.loads(args.reference.read_text()) if args.reference else capture(RUST, seed)
    if args.save:
        args.save.mkdir(exist_ok=True, parents=True)
        (args.save / "seed.db").write_bytes(seed.read_bytes())
        (args.save / "rust.json").write_text(json.dumps(rust, indent=2))
    if args.rust_only:
        raise SystemExit(0)
    blood = capture(BINARY, seed)
    work.cleanup()
    if args.save:
        (args.save / "blood.json").write_text(json.dumps(blood, indent=2))
    failed = False
    for suite, expected in rust.items():
        diff = [i for i, (a, b) in enumerate(zip(expected, blood[suite], strict=True)) if a != b]
        print(suite, len(expected) - len(diff), "/", len(expected), "matched. Differing indices", diff)
        failed |= bool(diff)
    raise SystemExit(failed)
