"""Management writes only happen after an explicit apply, on temporary data."""
from pathlib import Path
import tempfile

from administration import change, read, wait_for, ROOTS, SETTINGS
from smoke import AUTH, serve

MANAGE = SETTINGS + "/library/management"
PREVIEW = "/api/library/organize/preview"
APPLY = "/api/library/organize/apply"


def run(root):
    lib = root / "library"
    lib.mkdir()
    original = lib / "Sample [0100000000000000][v0].nsp"
    original.write_bytes(b"fixture")
    moved = lib / "Sorted" / original.name
    with serve(root, interval=3600) as get:
        item, = read(get, "/api/catalog")["entries"]
        change(get, MANAGE, {"compression": {"level": 99}}, success=False)
        change(get, MANAGE, {"organizer": {"enabled": True, "templates": {
            "base": "Sorted/{titleName} [{appId}][v{appVersion}]"}}})
        change(get, MANAGE, {"verification": {"depth": "signature"}})
        preview = change(get, PREVIEW, {})
        assert preview["moves"] == [{"source": original.name, "destination": "Sorted/" + original.name}], preview
        get(APPLY, 400, "POST", {**AUTH, "Content-Type": "application/json"}, "{}")
        assert original.exists() and not moved.exists()
        report = change(get, APPLY, {"confirm": True})
        assert report["moves"] == preview["moves"], report
        assert moved.read_bytes() == b"fixture" and not original.exists()
        assert get("/api/get_game/" + item["id"])[0] == b"fixture"
        change(get, MANAGE, {"organizer": {"enabled": False}, "delete_older_updates": True})
        old = lib / "Sample [0100000000000800][v65536].nsp"
        new = lib / "Sample [0100000000000800][v131072].nsp"
        old.write_bytes(b"old")
        new.write_bytes(b"new")
        get(APPLY, 409, "POST", {**AUTH, "Content-Type": "application/json"}, '{"confirm":true}')
        assert old.exists() and new.exists()
        assert change(get, APPLY, {"confirm": True, "confirm_delete": True})["deleted_updates"] == 1
        assert not old.exists() and new.read_bytes() == b"new"
        (root / "second").mkdir()
        change(get, ROOTS, {"path": "second"})
    with serve(root, interval=3600) as get:
        assert read(get, SETTINGS)["library"]["management"]["verification"]["depth"] == "signature"
        # Polling cannot account for this within five seconds.
        (root / "second" / "event.xci").touch()
        wait_for(lambda: read(get, "/health")["catalog_files"] == 3)
        (root / "second" / "event.xci").unlink()
        wait_for(lambda: read(get, "/health")["catalog_files"] == 2)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        run(Path(work))
    print("Organizer preview, explicit apply, cleanup, stable IDs and native watcher passed")
