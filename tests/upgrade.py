"""Start Rust, start Blood twice on the same volume, then roll back to Rust."""
from pathlib import Path
import json
import tempfile

from differential import NAME, RUST
from smoke import BINARY, serve


def run(root):
    lib = root / "library"
    lib.mkdir()
    (lib / NAME).write_bytes(b"fixture")
    (root / "config").mkdir()
    settings = root / "config/settings.yaml"
    settings.write_text("services:\n  discovery:\n    enabled: false\n")
    (root / "app.toml").write_text('[titledb]\nenabled=false\nregion="US"\nlanguage="en"\n')
    opts = dict(extra_args=("-c", "./app.toml", "--settings", "./config/settings.yaml"),
                extra_env={"RUST_LOG": "error"}, interval=3600, timeout=90)
    with serve(root, binary=RUST, **opts) as get:
        expected = json.loads(get("/api/catalog")[0])["entries"]
        assert len(expected) == 1
        uid = json.loads(get("/", method="OPTIONS")[0])["uid"]

    db = root / "data/ownfoil.db"
    previous = {p: p.read_bytes() for p in (db, settings)}
    for binary in (BINARY, BINARY, RUST):
        # No CLI library or bootstrap overrides here. Use the actual serialized
        # settings, credential hash and assigned ID left by the Rust process.
        with serve(root, binary=binary, roots=(), bootstrap=True, **opts) as get:
            get("/api/catalog", 401, headers={})
            assert json.loads(get("/api/catalog")[0])["entries"] == expected
            assert json.loads(get("/", method="OPTIONS")[0])["uid"] == uid
            assert get("/api/get_game/" + expected[0]["id"])[0] == b"fixture"
        if binary == BINARY:
            for p, original in previous.items():
                assert p.read_bytes() == original, p


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        run(Path(work))
    print("Rust → Blood → Blood → Rust volume compatibility passed")
