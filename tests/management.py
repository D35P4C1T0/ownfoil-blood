"""Loopback acceptance tests for library management preview templates, collisions, and change detection."""
import argparse
import json
from pathlib import Path
import tempfile
import time

from smoke import AUTH, BINARY, serve


def preview(get, body="{}", status=200, extra_headers=None):
    headers = {**AUTH, "Content-Type": "application/json", **(extra_headers or {})}
    payload = body if isinstance(body, str) else json.dumps(body)
    data, _ = get("/api/library/organize/preview", status, "POST", headers, payload)
    return json.loads(data) if status == 200 else data


def run(root, binary=BINARY):
    lib = root / "library"
    (lib / "inbox").mkdir(parents=True)
    (lib / "alt").mkdir(parents=True)
    (lib / "Hero").mkdir(parents=True)

    # 1. Dot-containing title (must preserve .nsp extension).
    dot_src = "inbox/Super Mario Bros. Wonder [010015100B514000][v0].nsp"
    (lib / dot_src).write_bytes(b"wonder")

    # 2. Collision pair: one already at target, two in inbox/alt targeting same destination.
    existing_hero = "Hero/Hero [0100000000000000][v0].nsp"
    hero_a = "inbox/Hero [0100000000000000][v0].nsp"
    hero_b = "alt/Hero [0100000000000000][v0].nsp"
    (lib / existing_hero).write_bytes(b"hero-primary")
    (lib / hero_a).write_bytes(b"hero-dup-1")
    (lib / hero_b).write_bytes(b"hero-dup-2")

    # 3. Update & DLC for template/placeholder checks.
    upd_src = "inbox/CON [0100000000000800][v131072].nsz"
    dlc_src = "inbox/A:B? [0100000000001001][v65536].xci"
    (lib / upd_src).write_bytes(b"upd")
    (lib / dlc_src).write_bytes(b"dlc")

    with serve(root, binary=binary, interval=3600) as get:
        # Auth & origin enforcement.
        get("/api/library/organize/preview", 401, "POST", {}, "{}")
        preview(get, "{}", status=403, extra_headers={"Origin": "https://evil.example"})

        # Default preview: dot-preserving extension + collision-aware numbering.
        res = preview(get, "{}")
        assert res["success"], res
        by_source = {m["source"]: m["destination"] for m in res["moves"]}
        assert by_source[dot_src] == (
            "Super Mario Bros. Wonder/Super Mario Bros. Wonder [010015100B514000][v0].nsp"
        ), by_source
        assert existing_hero not in by_source
        assert {by_source[hero_a], by_source[hero_b]} == {
            "Hero/Hero [0100000000000000][v0](2).nsp",
            "Hero/Hero [0100000000000000][v0](3).nsp",
        }, by_source

        # Empty body also succeeds.
        empty_res = preview(get, "")
        assert empty_res == res

        # Request-level template override + Windows sanitization + patchLevel placeholder.
        custom = preview(get, {
            "organizer": {
                "windows_compatible": True,
                "templates": {
                    "base": "Base/{titleName} [{appId}]",
                    "update": "Updates/{titleName}/p{patchLevel} [v{appVersion}]",
                    "dlc": "DLC/{appName} [{appId}]",
                },
            }
        })
        assert custom["success"], custom
        c_map = {m["source"]: m["destination"] for m in custom["moves"]}
        assert c_map[upd_src] == "Updates/_CON/p2 [v131072].nsz", c_map
        assert c_map[dlc_src] == "DLC/A_B_ [0100000000001001].xci", c_map

        # Escaping template produces zero moves (never leaks outside root).
        escaped = preview(get, {
            "organizer": {
                "templates": {
                    "base": "../escape/{titleId}",
                    "update": "../escape/{titleId}",
                    "dlc": "../escape/{titleId}",
                    "multi": "../escape/{titleId}",
                }
            }
        })
        assert escaped["success"] and escaped["moves"] == [], escaped

        # Malformed JSON and invalid management values return 400.
        preview(get, "{bad", status=400)
        preview(get, "[]", status=400)
        preview(get, {"compression": {"level": 99}}, status=400)

        # Optional check when lead has wired /api/settings/library/management:
        status_code, raw_mgmt, _ = get(
            "/api/settings/library/management",
            None,
            "POST",
            {**AUTH, "Content-Type": "application/json"},
            json.dumps({
                "organizer": {
                    "enabled": False,
                    "windows_compatible": True,
                    "templates": {
                        "base": "Saved/{titleId}",
                    },
                }
            }),
        )
        if status_code == 200 and json.loads(raw_mgmt).get("success"):
            saved_preview = preview(get, "{}")
            saved_map = {m["source"]: m["destination"] for m in saved_preview["moves"]}
            assert saved_map[dot_src] == "Saved/010015100B514000.nsp", saved_map

        # Optional check when lead has wired /api/library/organize/apply:
        apply_code, _, _ = get(
            "/api/library/organize/apply",
            None,
            "POST",
            {**AUTH, "Content-Type": "application/json"},
            json.dumps({"confirm": False}),
        )
        if apply_code == 400:
            # Enable organizer + remove_empty_folders + delete_older_updates, add older update,
            # then explicitly apply and verify moves, collision handling, and safe cleanup.
            older_upd = lib / "inbox/CON [0100000000000800][v65536].nsz"
            older_upd.write_bytes(b"old-upd")
            get(
                "/api/library/scan",
                200,
                "POST",
                {**AUTH, "Content-Type": "application/json"},
                "{}",
            )
            get(
                "/api/settings/library/management",
                200,
                "POST",
                {**AUTH, "Content-Type": "application/json"},
                json.dumps({
                    "delete_older_updates": True,
                    "organizer": {
                        "enabled": True,
                        "remove_empty_folders": True,
                        "windows_compatible": True,
                        "templates": {
                            "base": "{titleName}/{titleName} [{appId}][v{appVersion}]",
                            "update": "{titleName}/{titleName} [{appId}][v{appVersion}]",
                            "dlc": "{titleName}/{appName} [{appId}][v{appVersion}]",
                            "multi": "{titleName}/{titleName} [{titleId}]",
                        },
                    },
                }),
            )
            # Without confirm_delete, delete_older_updates requires explicit opt-in (409).
            get(
                "/api/library/organize/apply",
                409,
                "POST",
                {**AUTH, "Content-Type": "application/json"},
                json.dumps({"confirm": True}),
            )
            # Retry briefly if the background watcher scan holds the writer lock (409).
            applied = None
            for _ in range(30):
                code, raw_apply, _ = get(
                    "/api/library/organize/apply",
                    None,
                    "POST",
                    {**AUTH, "Content-Type": "application/json"},
                    json.dumps({"confirm": True, "confirm_delete": True}),
                )
                if code == 200:
                    applied = json.loads(raw_apply)
                    break
                assert code == 409, (code, raw_apply[:150])
                time.sleep(0.1)
            assert applied is not None and applied["success"], applied
            assert applied["deleted_updates"] == 1, applied
            assert (lib / "Super Mario Bros. Wonder/Super Mario Bros. Wonder [010015100B514000][v0].nsp").is_file()
            assert (lib / "Hero/Hero [0100000000000000][v0](2).nsp").is_file()
            assert (lib / "Hero/Hero [0100000000000000][v0](3).nsp").is_file()
            assert (lib / "_CON/_CON [0100000000000800][v131072].nsz").is_file()
            assert not (lib / "_CON/_CON [0100000000000800][v65536].nsz").exists()
            assert not (lib / "inbox").exists() and not (lib / "alt").exists()

        # Automatic change detection (watcher or periodic scan) picks up new and deleted files.
        before_count = json.loads(get("/health")[0])["catalog_files"]
        (lib / "inbox").mkdir(exist_ok=True)
        added = lib / "inbox/LiveAdded [0100000000004000][v0].nsp"
        added.write_bytes(b"live")
        for _ in range(50):
            if json.loads(get("/health")[0])["catalog_files"] == before_count + 1:
                break
            time.sleep(0.1)
        assert json.loads(get("/health")[0])["catalog_files"] == before_count + 1

        added.unlink()
        for _ in range(50):
            if json.loads(get("/health")[0])["catalog_files"] == before_count:
                break
            time.sleep(0.1)
        assert json.loads(get("/health")[0])["catalog_files"] == before_count


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, default=BINARY)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        run(Path(work), binary=args.binary)
    print("Library management and watcher checks passed")
