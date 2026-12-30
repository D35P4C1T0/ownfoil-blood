"""Reconcile two independent libraries without mutating unrelated state."""
import json
from pathlib import Path
import tempfile

from smoke import AUTH, serve


def catalog(get):
    return {entry["name"]: entry["id"] for entry in json.loads(get("/api/catalog")[0])["entries"]}


def scan(get, folder=None, status=200):
    body = {} if folder is None else {"path": folder}
    reply, _ = get("/api/library/scan", status, "POST",
                   {**AUTH, "Content-Type": "application/json"}, json.dumps(body))
    if status == 200:
        assert json.loads(reply)["success"], reply


def run(root):
    one, two = root / "library", root / "more"
    one.mkdir()
    two.mkdir()
    options = dict(roots=("library", "more"), interval=3600)
    (one / "Alpha.nsp").write_bytes(b"first")
    (two / "Beta.nsz").write_bytes(b"second")
    with serve(root, **options) as get:
        initial = catalog(get)
        assert set(initial) == {"Alpha.nsp", "Beta.nsz"}
        first, second = initial["Alpha.nsp"], initial["Beta.nsz"]
        assert first != second
        (one / "Alpha.nsp").rename(one / "alpha.nsp")
        (two / "New.xcz").write_bytes(b"new")
        scan(get, "./library")
        assert catalog(get) == {"alpha.nsp": first, "Beta.nsz": second}
        scan(get, "more")
        updated = catalog(get)
        assert updated["New.xcz"] not in (first, second)
        (one / "Beta.nsz").write_bytes(b"other")
        scan(get)
        entries = json.loads(get("/api/catalog")[0])["entries"]
        duplicates = [e["id"] for e in entries if e["name"] == "Beta.nsz"]
        assert len(set(duplicates)) == 2 and second in duplicates
        assert {get("/api/get_game/" + i)[0] for i in duplicates} == {b"second", b"other"}
        (one / "Beta.nsz").unlink()
        scan(get)
        assert catalog(get) == updated
    with serve(root, **options) as get:
        assert catalog(get) == updated
        two.rename(root / "offline")
        scan(get)
        assert catalog(get) == {"alpha.nsp": first}
        (root / "offline").rename(two)
        scan(get)
        assert catalog(get) == updated
        (one / "alpha.nsp").rename(two / "Moved.nsp")
        scan(get)
        assert catalog(get)["Moved.nsp"] == first
        (two / "Moved.nsp").unlink()
        scan(get)
        get("/api/get_game/" + first, 404)
        (one / "Replacement.nsp").write_bytes(b"not the same game")
        scan(get)
        replacement = catalog(get)
        assert first not in replacement.values()
        index = root / "data/blood-files.json"
        saved = index.read_bytes()
        index.write_bytes(b"[{")
        (one / "Invisible.xci").touch()
        scan(get, status=500)
        assert index.read_bytes() == b"[{" and catalog(get) == replacement
        index.write_bytes(saved)
        (one / "Invisible.xci").unlink()
    with serve(root, **options) as get:
        assert catalog(get) == replacement
        get("/api/get_game/" + first, 404)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        run(Path(work))
    print("Selected roots, rename, duplicate names, offline root, stale IDs and rollback passed")
