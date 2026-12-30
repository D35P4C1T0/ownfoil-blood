"""Measure warm loopback requests on a temporary deterministic library."""
import argparse
import hashlib
from pathlib import Path
import statistics
import tempfile
import time

import smoke

parser = argparse.ArgumentParser()
parser.add_argument("binary", type=Path)
parser.add_argument("--files", type=int, default=1000)
args = parser.parse_args()
smoke.BINARY = args.binary.resolve()
with tempfile.TemporaryDirectory() as work:
    root = Path(work)
    lib = root / "library"
    lib.mkdir()
    for i in range(args.files):
        (lib / f"Test {i:06d} [{0x0100000000000000 + i * 8192:016X}][v0].nsp").touch()
    with smoke.serve(root, public=True) as request:
        for path in ("/api/catalog", "/api/shop/sections", "/api/titles", "/api/search?q=0002"):
            expected = request(path, headers={})[0]
            samples = []
            for _ in range(25):
                start = time.perf_counter_ns()
                body = request(path, headers={})[0]
                samples.append((time.perf_counter_ns() - start) / 1e6)
                assert body == expected
            print(path, hashlib.sha256(body).hexdigest()[:16],
                  "median %.2f ms p95 %.2f ms" % (statistics.median(samples), sorted(samples)[23]))
