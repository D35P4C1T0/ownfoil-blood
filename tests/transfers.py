"""Linux acceptance gate for sparse multi-GiB transfers, ranges and disconnects."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
import tempfile
import time

from smoke import AUTH, serve

SIZE = (1 << 32) + 171
CHUNK = 1 << 20
LIMIT_KIB = 128 * 1024


def stream(port, path, start, end):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        headers = {} if end - start == SIZE else {"Range": f"bytes={start}-{end-1}"}
        conn.request("GET", "/download/large.nsp", headers=headers)
        response = conn.getresponse()
        assert response.status == (206 if headers else 200), response.status
        if headers:
            assert response.headers["Content-Range"] == f"bytes {start}-{end-1}/{SIZE}"
        with path.open("rb") as source:
            source.seek(start)
            remaining = end - start
            while remaining:
                n = min(CHUNK, remaining)
                block = response.read(n)
                assert len(block) == n and block == source.read(n), end - remaining
                remaining -= n
            assert not response.read(1)
    finally:
        conn.close()


def run(root):
    lib = root / "library"
    lib.mkdir()
    path = lib / "large.nsp"
    with path.open("wb") as file:
        file.truncate(SIZE)
        for offset in (0, 65530, (1 << 31) - 5, (1 << 32) - 8, SIZE - 16):
            file.seek(offset)
            file.write(offset.to_bytes(8, "little") + b"sentinel")
    server = []
    with serve(root, public=True, interval=3600, process=server) as get:
        proc, port = server[0]
        proc_dir = Path(f"/proc/{proc.pid}")
        assert int(get("/download/large.nsp", method="HEAD")[1]["Content-Length"]) == SIZE
        for _ in range(12):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/download/large.nsp")
            response = conn.getresponse()
            assert response.status == 200 and len(response.read(4096)) == 4096
            response.close()
            conn.close()
        with ThreadPoolExecutor(max_workers=4) as workers:
            jobs = [workers.submit(stream, port, path, 0, SIZE)]
            for offset in (0, 1 << 31, 1 << 32):
                jobs.append(workers.submit(stream, port, path, max(0, offset - 12345),
                                           min(SIZE, offset + 8 * CHUNK)))
            # Exercise snapshot publication while the large stream is in flight.
            (lib / "added.nsp").touch()
            reply = get("/api/library/scan", method="POST",
                        headers={**AUTH, "Content-Type": "application/json"}, body="{}")
            assert json.loads(reply[0])["success"]
            assert json.loads(get("/health")[0])["catalog_files"] == 2
            for job in jobs:
                job.result()
        for _ in range(50):
            if not any(p.resolve() == path for p in (proc_dir / "fd").iterdir()):
                break
            time.sleep(.02)
        else:
            raise AssertionError("Download descriptor still open")
        status = (proc_dir / "status").read_text().splitlines()
        peak = int(next(line for line in status if line.startswith("VmHWM:")).split()[1])
        assert peak < LIMIT_KIB, peak
        print(f"Verified {SIZE} bytes, 3 parallel ranges, 12 disconnects, peak RSS {peak} KiB")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        run(Path(work))
