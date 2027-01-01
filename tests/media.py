"""Loopback acceptance tests for offline media routes, ETag/304, HEAD, usage, and symlink/path safety."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import tempfile

from smoke import AUTH, BINARY, serve

TITLE_ID = "0100000000010000"


def make_baseline_jpeg(width: int, height: int) -> bytes:
    """Build a minimal standards-compliant 4:4:4 baseline JPEG (solid mid-gray) using stdlib only."""
    # Single-table quantization (all 16s).
    dqt = b"\xff\xdb" + struct.pack(">HB", 67, 0) + bytes([16] * 64)
    # Baseline SOF0: 8-bit, 3 components (Y, Cb, Cr) with 0x11 (4:4:4) sampling.
    sof0 = (
        b"\xff\xc0"
        + struct.pack(">HBHHB", 17, 8, height, width, 3)
        + bytes([1, 0x11, 0, 2, 0x11, 0, 3, 0x11, 0])
    )
    # Minimal DHT: DC table 0 has 1 symbol (0 -> code '0'); AC table 0 has 1 symbol (0x00 EOB -> code '0').
    dht_dc = b"\xff\xc4" + struct.pack(">HB", 20, 0x00) + bytes([1] + [0] * 15 + [0])
    dht_ac = b"\xff\xc4" + struct.pack(">HB", 20, 0x10) + bytes([1] + [0] * 15 + [0])
    # Start of Scan referencing DC 0 / AC 0 for all 3 components.
    sos = b"\xff\xda" + struct.pack(">HB", 12, 3) + bytes([1, 0, 2, 0, 3, 0, 0, 63, 0])
    mcu_count = ((width + 7) // 8) * ((height + 7) // 8)
    # Each component block needs 2 zero bits (DC diff=0, AC EOB=0) -> 6 zero bits per MCU.
    total_bits = mcu_count * 6
    full_bytes = total_bits // 8
    rem_bits = total_bits % 8
    scan = bytearray(full_bytes)
    if rem_bits:
        # Pad unused trailing bits with 1s (never 0xFF since rem_bits >= 1 leaves leading 0 bits).
        scan.append((1 << (8 - rem_bits)) - 1)
    return b"\xff\xd8" + dqt + sof0 + dht_dc + dht_ac + sos + bytes(scan) + b"\xff\xd9"


def jpeg_dimensions(data: bytes) -> tuple[int, int]:
    """Parse (width, height) from a JPEG SOF0/SOF2 frame header."""
    assert data[:2] == b"\xff\xd8", "Missing JPEG SOI"
    i = 2
    n = len(data)
    while i + 4 <= n:
        assert data[i] == 0xFF, f"Expected JPEG marker at {i}"
        while i < n and data[i] == 0xFF:
            i += 1
        if i >= n:
            break
        marker = data[i]
        i += 1
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            continue
        length = struct.unpack(">H", data[i : i + 2])[0]
        if marker in (0xC0, 0xC2):
            height, width = struct.unpack(">HH", data[i + 3 : i + 7])
            return width, height
        i += length
    raise AssertionError("Missing JPEG SOF marker")


def source_filename(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest() + ".jpg"


def seed_cached_artwork(root: Path, url: str) -> tuple[str, bytes, bytes]:
    fname = source_filename(url)
    orig_bytes = make_baseline_jpeg(800, 450)
    thumb_bytes = make_baseline_jpeg(320, 180)
    for size, payload in (("original", orig_bytes), ("thumb", thumb_bytes)):
        target_dir = root / "data" / "media" / "banner" / size
        target_dir.mkdir(parents=True, exist_ok=True)
        (target_dir / fname).write_bytes(payload)
    return fname, orig_bytes, thumb_bytes


def run(root: Path, binary=None):
    (root / "library").mkdir(exist_ok=True)
    banner_url = "https://example.test/banner.jpg"
    fname, orig_bytes, thumb_bytes = seed_cached_artwork(root, banner_url)

    # Plant an outside secret and a symlink inside the media cache to verify symlink containment.
    secret = root / "outside-secret.txt"
    secret.write_bytes(b"MEDIA_SYMLINK_SECRET")
    sym_fname = source_filename("https://example.test/symlink.jpg")
    sym_path = root / "data" / "media" / "banner" / "thumb" / sym_fname
    sym_path.symlink_to(secret)

    thumb_path = f"/api/media/{TITLE_ID}/banner/0/thumb/{fname}"
    sym_req_path = f"/api/media/{TITLE_ID}/banner/0/thumb/{sym_fname}"

    # 1. Private mode: auth gating, cached serving, ETag/304, HEAD, usage, traversal & symlink rejection.
    with serve(root, public=False, binary=binary, interval=3600) as request:
        # Unauthenticated requests fail closed with 401.
        request(thumb_path, status=401, headers={})
        request(f"/api/shop/icon/{TITLE_ID}.png", status=401, headers={})
        request(f"/api/shop/banner/{TITLE_ID}.png", status=401, headers={})
        request("/api/settings/local_media/usage", status=401, headers={})

        # Authenticated GET serves cached rendition with upstream headers.
        body, hdrs = request(thumb_path, status=200)
        assert body == thumb_bytes
        assert jpeg_dimensions(body) == (320, 180)
        assert hdrs.get("Content-Type") == "image/jpeg", hdrs
        assert hdrs.get("ETag") == f'"{fname}"', hdrs
        assert hdrs.get("Cache-Control") == "private, max-age=31536000, immutable", hdrs
        assert hdrs.get("Vary") == "Authorization, Cookie", hdrs

        # Conditional If-None-Match (exact and weak) returns 304 Not Modified with empty body.
        body_304, hdrs_304 = request(
            thumb_path,
            status=304,
            headers={**AUTH, "If-None-Match": f'"{fname}"'},
        )
        assert body_304 == b""
        assert hdrs_304.get("ETag") == f'"{fname}"', hdrs_304
        assert hdrs_304.get("Vary") == "Authorization, Cookie", hdrs_304

        body_304w, _ = request(
            thumb_path,
            status=304,
            headers={**AUTH, "If-None-Match": f'W/"{fname}"'},
        )
        assert body_304w == b""

        # HEAD returns Content-Length without body.
        head_body, head_hdrs = request(thumb_path, status=200, method="HEAD")
        assert head_body == b""
        assert int(head_hdrs["Content-Length"]) == len(thumb_bytes)
        assert head_hdrs.get("ETag") == f'"{fname}"'

        # Symlink target inside cache is refused with 404 and never leaks outside file.
        sym_body, _ = request(sym_req_path, status=404)
        assert b"MEDIA_SYMLINK_SECRET" not in sym_body

        # Traversal paths are rejected fail-closed (400 by HTTP router or 404 by handler).
        for trav_path in (
            f"/api/media/{TITLE_ID}/banner/0/thumb/../../../../outside-secret.txt",
            f"/api/media/{TITLE_ID}/banner/0/thumb/%2e%2e%2foutside-secret.txt",
        ):
            status, data, _ = request(trav_path, status=None)
            assert status in (400, 404), (trav_path, status, data[:80])
            assert b"MEDIA_SYMLINK_SECRET" not in data

        # Bad kind/size/position, uppercase/short hash, and uncached offline hash return 404.
        missing_fname = source_filename("https://example.test/not-cached.jpg")
        for bad_path in (
            f"/api/media/{TITLE_ID}/evil/0/thumb/{fname}",
            f"/api/media/{TITLE_ID}/banner/0/huge/{fname}",
            f"/api/media/{TITLE_ID}/banner/notnum/thumb/{fname}",
            f"/api/media/{TITLE_ID}/banner/0/thumb/short.jpg",
            f"/api/media/{TITLE_ID}/banner/0/thumb/{fname.upper()}",
            f"/api/media/{TITLE_ID}/banner/0/thumb/{missing_fname}",
        ):
            status, data, _ = request(bad_path, status=None)
            assert status == 404, (bad_path, status, data[:80])
            assert b"MEDIA_SYMLINK_SECRET" not in data

        # Usage endpoint returns exact media.rs schema and excludes the planted symlink.
        usage_raw, usage_hdrs = request("/api/settings/local_media/usage", status=200)
        assert usage_hdrs.get("Cache-Control") == "private, no-store", usage_hdrs
        usage = json.loads(usage_raw)
        assert set(usage.keys()) == {"icon", "banner", "screenshot"}, usage
        for kind in ("icon", "banner", "screenshot"):
            assert set(usage[kind].keys()) == {"original", "thumb", "client", "screen"}, usage[kind]
        assert usage["banner"]["original"] == {"files": 1, "bytes": len(orig_bytes)}, usage
        assert usage["banner"]["thumb"] == {"files": 1, "bytes": len(thumb_bytes)}, usage
        assert usage["banner"]["client"] == {"files": 0, "bytes": 0}, usage
        assert usage["banner"]["screen"] == {"files": 0, "bytes": 0}, usage
        assert usage["icon"]["original"] == {"files": 0, "bytes": 0}, usage

        # Shop icon/banner fallback endpoints return SVG placeholder when unenriched.
        for route in (f"/api/shop/icon/{TITLE_ID}.png", f"/api/shop/banner/{TITLE_ID}.png"):
            svg, svg_hdrs = request(route, status=200)
            assert svg_hdrs.get("Content-Type") == "image/svg+xml", svg_hdrs
            assert svg.startswith(b"<svg "), svg[:60]
            h_body, h_hdrs = request(route, status=200, method="HEAD")
            assert h_body == b""
            assert int(h_hdrs["Content-Length"]) == len(svg)

    # 2. Public shop mode: artwork routes allow anonymous access, usage remains admin-only.
    with serve(root, public=True, binary=binary, interval=3600) as request:
        pub_body, _ = request(thumb_path, status=200, headers={})
        assert pub_body == thumb_bytes
        request("/api/settings/local_media/usage", status=401, headers={})
        request("/api/settings/local_media/usage", status=200, headers=AUTH)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", default=os.environ.get("OWNFOIL_BIN"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        run(Path(work), binary=args.binary or BINARY)
    print("Media acceptance tests passed")
