"""Cancel a running scan before publication and check failed-state recovery."""
import json
from pathlib import Path
import tempfile
import time

from administration import change, read, TASKS, WATCH
from smoke import serve


def run(root):
    lib = root / "library"
    lib.mkdir()
    first = lib / "original.nsp"
    first.touch()
    data = root / "data"
    with serve(root, interval=3600) as get:
        change(get, WATCH, {"enabled": False})
        index = data / "blood-files.json"
        before = index.read_bytes()
        for i in range(12000):
            (lib / f"game-{i}.nsp").hardlink_to(first)
        job = change(get, TASKS + "/scan", {})["id"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            status = read(get, TASKS)["tasks"][-1]["status"]
            if status == "running":
                break
            assert status == "queued", status
            time.sleep(.002)
        else:
            raise TimeoutError("Job was never claimed")
        change(get, f"{TASKS}/{job}/cancel", {})
        time.sleep(.5)
        assert read(get, TASKS)["tasks"][-1]["status"] == "cancelled"
        assert read(get, "/health")["catalog_files"] == 1
        assert index.read_bytes() == before
    for p in lib.glob("game-*.nsp"):
        p.unlink()
    tasks = data / "blood-tasks.json"
    log = json.loads(tasks.read_bytes())
    log["tasks"][0]["status"] = "running"
    tasks.write_text(json.dumps(log))
    with serve(root) as get:
        assert read(get, TASKS)["tasks"][0]["status"] == "interrupted"
        assert change(get, TASKS + "/scan", {})["id"] > job


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        run(Path(work))
    print("Running scan cancellation and restart recovery passed")
