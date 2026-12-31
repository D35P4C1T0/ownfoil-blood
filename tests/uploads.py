"""Loopback acceptance tests for POST /api/upload containment, limits, and key validation."""
import argparse
import http.client
import json
import os
from pathlib import Path
import stat
import tempfile

from smoke import AUTH, BINARY, serve

MAX_KEYS_BYTES = 1024 * 1024
MAX_BODY_BYTES = 2 * 1024 * 1024


def build_multipart(boundary, parts):
    chunks = []
    for name, filename, data in parts:
        chunks.append(f"--{boundary}\r\n".encode())
        if filename is not None:
            chunks.append(
                f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                f"Content-Type: text/plain\r\n\r\n".encode()
            )
        else:
            chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        chunks.append(data)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks)


def post_multipart(request, boundary, parts, *, headers=AUTH, status=200):
    body = build_multipart(boundary, parts)
    hdrs = {**headers, "Content-Type": f"multipart/form-data; boundary={boundary}"}
    return request("/api/upload", status=status, method="POST", headers=hdrs, body=body)


def run(root, binary=None):
    (root / "library").mkdir()
    server = []
    with serve(root, binary=binary, interval=3600, process=server) as request:
        _proc, port = server[0]
        boundary = "----OwnfoilUploadAcceptanceBoundary"
        valid_keys = b"master_key_00 = 00112233445566778899aabbccddeeff\n"

        # 1. Auth and same-origin enforcement.
        post_multipart(request, boundary, [("file", "prod.keys", valid_keys)], headers={}, status=401)
        post_multipart(
            request,
            boundary,
            [("file", "prod.keys", valid_keys)],
            headers={**AUTH, "Origin": "https://evil.example"},
            status=403,
        )

        # 2. Valid upload with extra form field creates config/keys.txt with mode 0600 and no temp leftovers.
        raw, hdrs = post_multipart(
            request,
            boundary,
            [("note", None, b"ignored"), ("file", "prod.keys", valid_keys)],
            headers={**AUTH, "Origin": f"http://127.0.0.1:{port}"},
            status=200,
        )
        assert hdrs.get("Cache-Control") == "private, no-store", hdrs
        data = json.loads(raw)
        assert data["success"] is True and data["errors"] == [], data
        assert data["data"]["valid_keys"] is True
        assert data["data"]["corrupt_keys"] == []
        assert "master_key_00" not in data["data"]["missing_keys"]
        assert "00112233445566778899" not in raw.decode("utf-8", "replace")

        keys_path = root / "config" / "keys.txt"
        assert keys_path.read_bytes() == valid_keys
        if os.name == "posix":
            mode = stat.S_IMODE(keys_path.stat().st_mode)
            assert mode == 0o600, oct(mode)
        assert [p.name for p in (root / "config").iterdir()] == ["keys.txt"]

        # 3. Corrupt key upload returns success:true with valid_keys:false (upstream parity).
        raw, _ = post_multipart(
            request,
            boundary,
            [("file", "keys.txt", b"master_key_00 = invalid\nmaster_key_01 = zz\n")],
            status=200,
        )
        data = json.loads(raw)
        assert data["success"] is True
        assert data["data"]["valid_keys"] is False
        assert data["data"]["corrupt_keys"] == ["master_key_00", "master_key_01"]
        assert keys_path.read_bytes() == b"master_key_00 = invalid\nmaster_key_01 = zz\n"

        # 4. Unsupported extensions and traversal filenames are rejected without modifying disk.
        for bad_name in ("keys.nsp", ".txt", ".keys", "../escape.txt", "nested/keys.txt"):
            raw, _ = post_multipart(request, boundary, [("file", bad_name, valid_keys)], status=200)
            data = json.loads(raw)
            assert data == {
                "success": False,
                "errors": ["Unsupported keys file extension"],
                "data": {},
            }, (bad_name, data)
        assert not (root / "escape.txt").exists()
        assert keys_path.read_bytes() == b"master_key_00 = invalid\nmaster_key_01 = zz\n"

        # 5. Missing file field & empty file field.
        raw, _ = post_multipart(request, boundary, [("other", "keys.txt", valid_keys)], status=200)
        assert json.loads(raw) == {
            "success": False,
            "errors": ["Missing multipart file field"],
            "data": {},
        }
        raw, _ = post_multipart(request, boundary, [("file", "keys.txt", b"")], status=200)
        assert json.loads(raw) == {
            "success": False,
            "errors": ["Keys file is empty or too large"],
            "data": {},
        }

        # 6. Exact 1 MiB file succeeds; 1 MiB + 1 byte returns upstream soft error; >2 MiB returns 413.
        exact_1m = valid_keys + b"#" * (MAX_KEYS_BYTES - len(valid_keys))
        assert len(exact_1m) == MAX_KEYS_BYTES
        raw, _ = post_multipart(request, boundary, [("file", "prod.keys", exact_1m)], status=200)
        data = json.loads(raw)
        assert data["success"] is True and data["data"]["valid_keys"] is True
        assert keys_path.stat().st_size == MAX_KEYS_BYTES

        over_1m = b"#" * (MAX_KEYS_BYTES + 1)
        raw, _ = post_multipart(request, boundary, [("file", "prod.keys", over_1m)], status=200)
        assert json.loads(raw) == {
            "success": False,
            "errors": ["Keys file is empty or too large"],
            "data": {},
        }
        assert keys_path.stat().st_size == MAX_KEYS_BYTES

        huge_hdrs = {**AUTH, "Content-Type": f"multipart/form-data; boundary={boundary}"}
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.putrequest("POST", "/api/upload")
            for k, v in huge_hdrs.items():
                conn.putheader(k, v)
            conn.putheader("Content-Length", str(MAX_BODY_BYTES + 128))
            conn.endheaders()
            try:
                conn.send(b"x" * (MAX_BODY_BYTES + 128))
            except (BrokenPipeError, ConnectionResetError):
                pass
            res = conn.getresponse()
            res.read()
            assert res.status == 413, res.status
        finally:
            conn.close()

        # 7. Malformed Content-Type and truncated multipart body return 400 and keep keys.txt intact.
        request(
            "/api/upload",
            status=400,
            method="POST",
            headers={**AUTH, "Content-Type": "application/json"},
            body=b"{}",
        )
        truncated = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="keys.txt"\r\n\r\n'
            "master_key_00 = 00"
        ).encode()
        request(
            "/api/upload",
            status=400,
            method="POST",
            headers={**AUTH, "Content-Type": f"multipart/form-data; boundary={boundary}"},
            body=truncated,
        )
        assert keys_path.stat().st_size == MAX_KEYS_BYTES

        # 8. Symlink containment: refuse overwriting a symlink at config/keys.txt.
        outside = root / "outside-secret.txt"
        outside.write_bytes(b"KEEP_ME")
        keys_path.unlink()
        keys_path.symlink_to(outside)
        post_multipart(request, boundary, [("file", "prod.keys", valid_keys)], status=500)
        assert outside.read_bytes() == b"KEEP_ME"
        assert [p.name for p in (root / "config").iterdir()] == ["keys.txt"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", default=os.environ.get("OWNFOIL_BIN"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        run(Path(work), binary=args.binary or BINARY)
    print("Upload acceptance tests passed")
