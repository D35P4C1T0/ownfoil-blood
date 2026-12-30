"""Loopback acceptance tests against a built ownfoil binary, with synthetic data."""
import base64
import concurrent.futures
import contextlib
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
from urllib.parse import quote

BINARY = Path(__file__).resolve().parents[1] / "ownfoil"
AUTH = {"Authorization": "Basic " + base64.b64encode(b"operator:fixture").decode()}


@contextlib.contextmanager
def serve(root, public=False, bootstrap=False, *, binary=None, roots=("library",),
          interval=1, timeout=10, extra_args=(), extra_env=None, process=None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("OWNFOIL_", "AEROFOIL_", "USER_ADMIN_", "USER_GUEST_"))}
    env.update(USER_ADMIN_NAME="operator", USER_ADMIN_PASSWORD="fixture",
               OWNFOIL_PUBLIC=str(public).lower(), OWNFOIL_DISCOVERY="false")
    if bootstrap:
        del env["USER_ADMIN_NAME"], env["USER_ADMIN_PASSWORD"]
    for key, value in (extra_env or {}).items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    args = [binary or BINARY, "--bind", f"127.0.0.1:{port}",
            "--scan-interval-seconds", str(interval), *extra_args]
    for folder in roots:
        args.extend(["-l", folder])
    p = subprocess.Popen(args, env=env, cwd=root)
    if process is not None:
        process.append((p, port))

    def request(path, status=200, method="GET", headers=AUTH, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=headers)
            res = conn.getresponse()
            data = res.read()
            if status is None:
                return res.status, data, res.headers
            assert res.status == status, (path, status, res.status, data[:150])
            return data, res.headers
        finally:
            conn.close()

    try:
        for _ in range(int(timeout / .03)):
            if p.poll() is not None:
                raise RuntimeError("Server exited during startup")
            try:
                request("/health")
                break
            except ConnectionRefusedError:
                time.sleep(0.03)
        else:
            raise TimeoutError("Server did not start")
        yield request
    finally:
        p.terminate()
        p.wait(timeout=5)


def run(root):
    lib = root / "library"
    (lib / "nested").mkdir(parents=True)
    name = "nested/Test Game [0100000000000000][v0].nsp"
    data = bytes(range(256)) * 1025
    (lib / name).write_bytes(data)
    (lib / "unlisted.txt").write_text("private")
    (lib / "alias.nsp").symlink_to(lib / "unlisted.txt")
    with serve(root) as get:
        assert json.loads(get("/health", headers={})[0])["catalog_files"] == 1
        get("/", 401, headers={})
        get("/api/catalog", 401, headers={"Authorization": "Basic bad"})
        assert b"Library" in get("/", headers={**AUTH, "Accept": "text/html"})[0]
        assert b"Client setup" in get("/setup")[0]
        uid = json.loads(get("/", method="OPTIONS")[0])["uid"]
        entry, = json.loads(get("/api/catalog")[0])["entries"]
        assert entry["kind"] == "base"
        url = entry["url"].split("#")[0]
        assert get(url)[0] == data
        assert get("/download/" + quote(name))[0] == data
        assert get("/" + quote(name), headers={**AUTH, "User-Agent": "sphaira/1.0.8"})[0] == data
        assert int(get(url, method="HEAD")[1]["Content-Length"]) == len(data)
        assert get(url, 206, headers={**AUTH, "Range": "bytes=3-9"})[0] == data[3:10]
        get(url, 416, headers={**AUTH, "Range": "bytes=999999-"})
        get("/download/%2e%2e/unlisted.txt", 404)
        get("/download/unlisted.txt", 404)
        get("/download/alias.nsp", 404)
        assert json.loads(get("/api/search?q=test+game")[0])["entries"] == [entry]
        assert json.loads(get("/api/title/0100000000000000/versions")[0])["files"][0]["id"] == int(entry["id"])
        for path in ("titles", "shop/sections", "sections", "sections/games", "setup"):
            json.loads(get("/api/" + path)[0])
        headers = dict.fromkeys("Theme Uid Version Revision Language Hauth Uauth".split(), "1")
        wire, h = get("/", headers={**AUTH, **headers})
        assert h["Content-Type"] == "application/octet-stream" and wire[:8] == b"TINFOIL\xfd"
        assert len(wire) == 272 + (int.from_bytes(wire[264:272], "little") // 16 + 1) * 16
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            def check_range(i):
                assert get(url, 206, headers={**AUTH, "Range": f"bytes={i}-"})[0] == data[i:]
            list(pool.map(check_range, range(16)))
        scan = "/api/library/scan"
        post = {**AUTH, "Content-Type": "application/json"}
        get(scan, 401, "POST", {}, "{}")
        get(scan, 403, "POST", {**post, "Origin": "https://example.org"}, "{}")
        preview = json.loads(get("/api/library/organize/preview", 200, "POST", post, "{}")[0])
        assert preview["moves"] == [{"source": name, "destination": name.replace("nested", "Test Game")}]
        assert not json.loads(get(scan, 200, "POST", post, '{"path":"unknown"}')[0])["success"]
        caches = ["/api/catalog", "/api/titles", "/api/shop/sections"]
        before = {path: get(path)[0] for path in caches}
        (lib / "AAA [0100000000002000][v0].xci").write_bytes(b"second")
        get(scan, 200, "POST", post, "{}")
        assert json.loads(get("/health")[0])["catalog_files"] == 2
        for path in caches:
            assert get(path)[0] != before[path], path
        assert get(url)[0] == data
    with serve(root, True) as get:
        assert get(url, headers={})[0] == data
        assert json.loads(get("/", method="OPTIONS")[0])["uid"] == uid
        get("/api/library/scan", 401, "POST", {}, "{}")
        (lib / name).unlink()
        for _ in range(40):
            if json.loads(get("/health")[0])["catalog_files"] == 1:
                break
            time.sleep(0.1)
        get(url, 404)
        assert json.loads(get("/health")[0])["catalog_files"] == 1


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        run(Path(work))
    print("HTTP smoke tests passed")
