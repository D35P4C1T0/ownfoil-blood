"""Compare the Blood server with pinned ownfoil-rs on disposable, offline libraries."""
import argparse
import difflib
import json
from pathlib import Path
import tempfile
from urllib.parse import quote

from smoke import BINARY, serve

RUST = BINARY.parent / ".local/ownfoil-rs/target/debug/ownfoil-rs"
NAME = "Test Game [0100000000000000][v0].nsp"
CASES = [
    "/health", "/robots.txt", "/favicon.ico", "/", "/shop", "/api/shop",
    "/api/catalog", "/api/index", "/index", "/titles", "/api/titles",
    "/api/search?q=test+game", "/api/search?q=absent", "/api/sections",
    "/api/sections/base", "/api/sections/updates", "/api/shop/sections?limit=1",
    "/api/title/0100000000000000/versions", "/api/title/0000000000000000/versions",
    "/base", "/dlc", "/update", "/multi",
]
DL = "/api/get_game/1"


def snapshot(binary, root):
    (root / "library").mkdir(parents=True)
    (root / "library" / NAME).write_bytes(bytes(range(128)))
    (root / "config").mkdir()
    (root / "config/settings.yaml").write_text(
        "server:\n  uid: 12345678-1234-4321-8123-123456789012\n"
        "services:\n  discovery:\n    enabled: false\n"
        "shop:\n  motd: Fixture\n  public: true\n")
    (root / "app.toml").write_text('[titledb]\nenabled=false\nregion="US"\nlanguage="en"\n')
    results = {}
    with serve(root, True, True, binary=binary, interval=3600,
               extra_args=("-c", "./app.toml", "--settings", "./config/settings.yaml"),
               extra_env={"RUST_LOG": "error", "OWNFOIL_SHOP_MOTD": "Fixture"}) as request:
        def capture(path, method="GET", headers=None):
            status, data, h = request(path, None, method, headers or {})
            key = " ".join([method, path, *(headers or {}).values()])
            mime = h.get_content_type()
            if data and mime == "application/json":
                body = json.loads(data)
            else:
                body = data.decode()
            result = dict(status=status, body=body)
            if data:
                result["type"] = mime
            if path == DL or "/download/" in path:
                for name in ("Accept-Ranges", "Content-Range", "Content-Length"):
                    if h.get(name):
                        result[name] = h[name]
            results[key] = result

        for path in CASES:
            capture(path)
        capture("/", "OPTIONS")
        capture("/", headers={"User-Agent": "sphaira/1.0.8"})
        for path in (DL, "/download/" + quote(NAME), "/api/download/" + quote(NAME)):
            capture(path)
        capture(DL, "HEAD")
        for value in ("bytes=4-9", "bytes=-5", "bytes=119-", "bytes=120-128",
                      "bytes=999-", "bytes=10-4", "bytes=1-2,4-5", "invalid"):
            capture(DL, headers={"Range": value})
        capture(DL, "HEAD", {"Range": "bytes=4-9"})
    return results


def formatted(value):
    return json.dumps(value, indent=2, sort_keys=True).splitlines(keepends=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--rust", type=Path, default=RUST)
    parser.add_argument("--blood", type=Path, default=BINARY)
    parser.add_argument("--save", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        rust = snapshot(args.rust.resolve(), Path(work) / "rust")
        blood = snapshot(args.blood.resolve(), Path(work) / "blood")
    if args.save:
        args.save.mkdir(parents=True, exist_ok=True)
        for name, result in (("rust", rust), ("blood", blood)):
            (args.save / (name + ".json")).write_text("".join(formatted(result)) + "\n")
    # Each implementation advertises its own package version.
    assert rust["OPTIONS /"]["body"].pop("version") == "0.4.2"
    assert blood["OPTIONS /"]["body"].pop("version") == "0.1.0"
    mismatches = [k for k in rust if rust[k] != blood[k]]
    print(f"{len(rust)-len(mismatches)}/{len(rust)} responses matched")
    for key in mismatches:
        print(key)
        print("".join(difflib.unified_diff(formatted(rust[key]), formatted(blood[key]),
                                           fromfile="Rust", tofile="Blood", n=0))[:1200])
    raise SystemExit(bool(mismatches))
