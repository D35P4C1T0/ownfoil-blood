"""Plaintext PFS0/NCZ interoperability and durable format jobs on disposable libraries."""
import argparse
import json
from pathlib import Path
import struct
import subprocess
import tempfile

from administration import change, read, wait_for, TASKS, WATCH
from enrichment import graph
from smoke import serve
from organize import APPLY, MANAGE

BASE = "0100AAAA00000000"
UPDATE = "0100AAAA00000800"


def plaintext(seed):
    # Same section layout as the upstream plaintext NCZ fixture.
    size = 0x24000
    data = bytearray(size)
    data[0x200:0x204] = b"NCA3"
    struct.pack_into("<Q", data, 0x208, size)
    struct.pack_into("<II", data, 0x240, 0x20, size // 512)
    data[0x400:0x405] = bytes([2, 0, 1, 2, 1])
    data[0x4000:] = bytes((i // 79 + seed) % 251 for i in range(size - 0x4000))
    return bytes(data)


def pfs(entries):
    names, table, data = bytearray(), bytearray(), bytearray()
    for name, payload in entries:
        table.extend(struct.pack("<QQII", len(data), len(payload), len(names), 0))
        data.extend(payload)
        names.extend(name.encode() + b"\0")
    return struct.pack("<4sIII", b"PFS0", len(entries), len(names), 0) + table + names + data


def reference_ncz(nca):
    frame = subprocess.check_output(["node", "-e",
        "process.stdout.write(require('node:zlib').zstdCompressSync(require('node:fs').readFileSync(0)))"],
        input=nca[0x4000:])
    table = struct.pack("<8sQQQQ40x", b"NCZSECTN", 1, 0x4000, len(nca) - 0x4000, 1)
    return nca[:0x4000] + table + frame


def decode(data):
    magic, count, size, _ = struct.unpack_from("<4sIII", data)
    assert magic == b"PFS0"
    names = 16 + 24 * count
    for i in range(count):
        start, length, off, _ = struct.unpack_from("<QQII", data, 16 + i * 24)
        name = data[names + off:names + size].split(b"\0")[0].decode()
        start += names + size
        member = data[start:start + length]
        assert len(member) == length
        if name.endswith(".ncz"):
            assert struct.unpack_from("<8sQQQQ", member, 0x4000) == (
                b"NCZSECTN", 1, 0x4000, 0x20000, 1)
            raw = subprocess.check_output(["node", "-e",
                "process.stdout.write(require('node:zlib').zstdDecompressSync(require('node:fs').readFileSync(0)))"],
                input=member[0x4050:])
            name = name[:-3] + "nca"
            member = member[:0x4000] + raw
        yield name, member


def job(get, operation, status="completed"):
    result = graph(get, 'mutation{job:' + operation + '{id status}}')
    assert "errors" not in result, result
    task_id = result["data"]["job"]["id"]
    def task():
        return next(t for t in read(get, TASKS)["tasks"] if str(t["id"]) == task_id)
    wait_for(lambda: task()["status"] not in ("queued", "running"))
    assert task()["status"] == status, task()
    return task()


def files(get):
    result = graph(get, "{files{items{id filename apps{appId appVersion}}}}")
    assert "errors" not in result, result
    return {f["filename"]: f for f in result["data"]["files"]["items"]}


def run(root, rust):
    lib = root / "library"
    folder = lib / "nested"
    folder.mkdir(parents=True)
    (root / "second").mkdir()
    src = folder / "Bundle.nsp"
    dest = src.with_suffix(".nsz")
    entries = [(f"Base [{BASE}][v0].nca", plaintext(0)),
               (f"Update [{UPDATE}][v3].nca", plaintext(1)), ("notes.txt", b"fixture")]
    original = pfs(entries)
    src.write_bytes(original)
    reference = None
    if rust:
        from format_reference import build
        reference = build(root)
    with serve(root, roots=("library", "second"), interval=3600) as get:
        change(get, WATCH, {"enabled": False})
        initial = files(get)
        assert list(initial) == [src.name], initial
        bundle = initial[src.name]
        fid = bundle["id"]
        assert {(a["appId"], int(a["appVersion"])) for a in bundle["apps"]} == {(BASE, 0), (UPDATE, 3)}, bundle
        assert read(get, "/api/search?q=" + UPDATE)["entries"][0]["id"] == fid
        assert len(read(get, "/multi")["files"]) == 1
        assert not read(get, "/base")["files"]
        assert read(get, "/api/sections/base")["entries"][0]["id"] == fid
        assert read(get, "/api/titles")["games"][0]["owned"]
        assert "errors" in graph(get, 'mutation{verifyFile(fileId:"99999"){id}}')
        assert "errors" in graph(get, 'mutation{scanLibrary(path:"../"){id}}')
        verify = f'verifyFile(fileId:"{fid}")'
        job(get, verify)
        compress = f'compressFile(fileId:"{fid}")'
        (root / "second" / "later.nsp").touch()
        bad = folder / "bad.nsp"
        bad.write_bytes(original[:-1])
        job(get, 'scanLibrary(path:"library")')
        scanned = files(get)
        assert "later.nsp" not in scanned and bad.name in scanned, scanned
        job(get, f'compressFile(fileId:"{scanned[bad.name]["id"]}")', "failed")
        assert not bad.with_suffix(".nsz").exists()
        # Existing symlinks and regular files are never replaced.
        dest.symlink_to(bad)
        job(get, compress, "failed")
        assert dest.is_symlink() and bad.read_bytes() == original[:-1]
        dest.unlink()
        job(get, compress)
        assert src.read_bytes() == original and dest.stat().st_size < len(original)
        packed = dest.read_bytes()
        assert list(decode(packed)) == entries
        if reference:
            restored = root / "rust.nsp"
            subprocess.run([reference, dest, restored], check=True)
            assert restored.read_bytes() == original
            assert subprocess.run([reference, bad, root / "bad-output"], capture_output=True).returncode
        zid = files(get)[dest.name]["id"]
        decompress = f'decompressFile(fileId:"{zid}")'
        job(get, decompress, "failed")
        assert src.read_bytes() == original
        src.unlink()
        job(get, decompress)
        assert src.read_bytes() == original and dest.read_bytes() == packed
        assert not list(folder.glob(".ownfoil-*.tmp"))
        assert "source_stamp" not in json.dumps(read(get, TASKS))
        # The live cleanup path must exclude both corrupt and ambiguous replacements.
        change(get, MANAGE, {"organizer": {"enabled": False}, "delete_older_updates": True})
        old = folder / f"Old [{UPDATE}][v1].nsp"
        old.write_bytes(b"opaque")
        corrupt = folder / f"Corrupt [{UPDATE}][v5].nsp"
        corrupt.write_bytes(original[:-1])
        ambiguous = folder / f"Mismatch [{UPDATE}][v8].nsp"
        ambiguous.write_bytes(pfs([entries[1]]))
        report = change(get, APPLY, {"confirm": True, "confirm_delete": True})
        assert report["deleted_updates"] == 0 and old.read_bytes() == b"opaque", report
        assert corrupt.exists() and ambiguous.exists()
    # Replay a queued conversion after a same-size source replacement. The
    # ID survives the restart, but the original file stamp must no longer match.
    log_path = root / "data/blood-tasks.json"
    log = json.loads(log_path.read_bytes())
    pending = dict(log["tasks"][-1], status="queued", id=log["next_id"],
                   completion_pct=0, completed_at=None, started_at=None)
    log["next_id"] += 1
    log["tasks"].append(pending)
    log_path.write_text(json.dumps(log))
    src.unlink()
    replacement = folder / "replacement.tmp"
    replacement.write_bytes(packed)
    replacement.replace(dest)
    with serve(root, roots=("library", "second")) as get:
        assert files(get)[dest.name]["id"] == zid
        wait_for(lambda: read(get, TASKS)["tasks"][-1]["status"] == "failed")
        assert not src.exists() and dest.read_bytes() == packed

        independent = folder / "Reference.nsz"
        name, payload = entries[0]
        independent.write_bytes(pfs([(name[:-3] + "ncz", reference_ncz(payload))]))
        job(get, 'scanLibrary(path:"library")')
        reference_id = files(get)[independent.name]["id"]
        job(get, f'decompressFile(fileId:"{reference_id}")')
        assert independent.with_suffix(".nsp").read_bytes() == pfs([entries[0]])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--rust", action="store_true", help="also decode with pinned upstream Rust modules")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        run(Path(work), args.rust)
    print("Archive jobs, scoped scans, corruption checks and plaintext round trips passed")
