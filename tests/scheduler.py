"""Loopback acceptance tests for scheduled jobs, legacy task history migration, and worker activity."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from administration import TASKS, change, read, wait_for
from realtime import ws_connect, ws_read_frame
from smoke import AUTH, BINARY, serve


def seed_legacy_db(root: Path) -> bytes:
    """Create a legacy SQLite database with libraries, files, users, and historical tasks."""
    (root / "data").mkdir(parents=True, exist_ok=True)
    db_path = root / "data" / "ownfoil.db"
    password = "scrypt:1024:8:1$fixture$" + hashlib.scrypt(
        b"test", salt=b"fixture", n=1024, r=8, p=1, dklen=64
    ).hex()
    db = sqlite3.connect(db_path)
    db.executescript(
        """
        CREATE TABLE libraries(id INTEGER PRIMARY KEY, path TEXT);
        INSERT INTO libraries VALUES (1, 'library');
        CREATE TABLE files(id INTEGER PRIMARY KEY, library_id INTEGER, path TEXT);
        INSERT INTO files VALUES (10, 1, 'Demo [0100000000000000][v0].nsp');
        CREATE TABLE users(
            username TEXT, password_hash TEXT,
            can_admin INTEGER, can_download INTEGER, can_upload INTEGER, enabled INTEGER
        );
        CREATE TABLE tasks(
            id INTEGER PRIMARY KEY,
            parent_id INTEGER,
            task_name TEXT,
            status TEXT,
            completion_pct INTEGER,
            input_json TEXT,
            output_json TEXT,
            exit_code INTEGER,
            error_message TEXT,
            run_after TEXT,
            created_at TEXT,
            started_at TEXT,
            completed_at TEXT,
            worker_id INTEGER,
            cancel_requested INTEGER
        );
        INSERT INTO tasks VALUES (
            7, NULL, 'update_titledb', 'completed', 100, '{}', '{}', 0, NULL, NULL,
            '2026-09-15T08:00:00Z', '2026-09-15T08:00:01Z', '2026-09-15T08:05:00Z', 1, 0
        );
        INSERT INTO tasks VALUES (
            8, NULL, 'verify_file', 'pending', 0, '{}', NULL, NULL, NULL,
            '2026-09-16 10:00:00', '2026-09-15 10:00:00', NULL, NULL, NULL, 0
        );
        INSERT INTO tasks VALUES (
            9, NULL, 'scan_library', 'running', 40, '{}', NULL, NULL, NULL, NULL,
            '2026-09-15T11:00:00Z', '2026-09-15T11:00:05Z', NULL, 1, 0
        );
        INSERT INTO tasks VALUES (
            10, NULL, 'update_titledb', 'failed', 25, '{}', NULL, 1, 'offline cache only', NULL,
            '2026-09-15T12:00:00Z', '2026-09-15T12:00:01Z', '2026-09-15T12:00:10Z', 1, 0
        );
        """
    )
    db.execute("INSERT INTO users VALUES ('reader', ?, 0, 1, 0, 1)", (password,))
    db.commit()
    db.close()
    return db_path.read_bytes()


def test_legacy_task_migration_and_worker_activity(root: Path, binary: Path):
    lib = root / "library"
    lib.mkdir()
    (lib / "Demo [0100000000000000][v0].nsp").write_bytes(b"fixture-base")
    original_db = seed_legacy_db(root)

    server = []
    with serve(root, binary=binary, interval=3600, process=server) as get:
        # 1. Verify legacy tasks migrated without modifying ownfoil.db.
        payload = read(get, TASKS)
        assert isinstance(payload.get("tasks"), list), payload
        assert isinstance(payload.get("workers"), list) and len(payload["workers"]) >= 1, payload

        by_id = {t["id"]: t for t in payload["tasks"]}
        assert set(by_id.keys()) == {7, 8, 9, 10}, by_id
        assert by_id[7]["name"] == "titledb_refresh" and by_id[7]["status"] == "completed"
        assert by_id[8]["name"] == "verify_file" and by_id[8]["status"] == "interrupted"
        assert by_id[9]["name"] == "scan_library" and by_id[9]["status"] == "interrupted"
        assert by_id[10]["name"] == "titledb_refresh" and by_id[10]["status"] == "failed"
        assert by_id[10]["errorMessage"] == "offline cache only"

        # 2. Verify no automatic TitleDB refresh was queued when auto_refresh is off.
        time.sleep(0.4)
        after_wait = read(get, TASKS)
        assert len(after_wait["tasks"]) == 4, after_wait["tasks"]

        # 3. Verify WebSocket delivers both tasks and workers snapshots.
        _proc, port = server[0]
        sock, buf, status, _, _ = ws_connect(
            port,
            "/ws/realtime?topics=tasks,workers",
            headers={**AUTH, "Origin": f"http://127.0.0.1:{port}"},
        )
        try:
            assert status == 101
            ev_tasks = json.loads(ws_read_frame(sock, buf)[3])
            ev_workers = json.loads(ws_read_frame(sock, buf)[3])
            assert ev_tasks["topic"] == "tasks" and ev_tasks["type"] == "snapshot"
            assert len(ev_tasks["data"]) == 4
            assert ev_workers["topic"] == "workers" and ev_workers["type"] == "snapshot"
            assert len(ev_workers["data"]) >= 1
            assert ev_workers["data"][0]["id"] == 1
            assert ev_workers["data"][0]["taskId"] is None
        finally:
            sock.close()

        # 4. Queue a scan job and ensure its ID continues after migrated legacy IDs (> 10).
        job_id = change(get, TASKS + "/scan", {})["id"]
        assert job_id == 11, job_id
        wait_for(lambda: {t["id"]: t["status"] for t in read(get, TASKS)["tasks"]}.get(job_id) == "completed")

        # 5. If stats are attached to /api/tasks (Lead wiring), validate shape.
        latest = read(get, TASKS)
        if "stats" in latest:
            stats = latest["stats"]
            assert stats["totalFiles"] == 1, stats
            assert stats["identifiedFiles"] == 1, stats
            assert stats["scheduler"]["autoRefresh"] is False, stats

    # ownfoil.db must remain byte-identical after startup and shutdown.
    assert (root / "data" / "ownfoil.db").read_bytes() == original_db

    # 6. Restart must be idempotent (no duplicate legacy rows).
    with serve(root, binary=binary, interval=3600) as get:
        reloaded = read(get, TASKS)
        ids = [t["id"] for t in reloaded["tasks"]]
        assert ids == [7, 8, 9, 10, 11], ids
    assert (root / "data" / "ownfoil.db").read_bytes() == original_db


def test_durable_titledb_refresh_restart_and_cancel(root: Path, binary: Path):
    lib = root / "library"
    lib.mkdir()
    data = root / "data"
    data.mkdir()

    # Seed a persisted blood-tasks.json with one running and one queued titledb_refresh job.
    tasks_file = data / "blood-tasks.json"
    tasks_file.write_text(
        json.dumps(
            {
                "next_id": 4,
                "tasks": [
                    {"id": 1, "name": "titledb_refresh", "status": "running", "started_at": 1700000000},
                    {"id": 2, "name": "titledb_refresh", "status": "queued", "run_after": 4102444800},
                    {"id": 3, "name": "scan_library", "status": "completed", "completion_pct": 100},
                ],
            }
        )
    )

    with serve(root, binary=binary, interval=3600) as get:
        payload = read(get, TASKS)
        by_id = {t["id"]: t for t in payload["tasks"]}
        assert by_id[1]["name"] == "titledb_refresh"
        assert by_id[1]["status"] == "interrupted"
        assert by_id[2]["name"] == "titledb_refresh"
        assert by_id[2]["status"] == "queued"
        assert by_id[3]["name"] == "scan_library"
        assert by_id[3]["status"] == "completed"

        # Cancelling the queued future-scheduled titledb_refresh persists across restart.
        change(get, f"{TASKS}/2/cancel", {})
        assert {t["id"]: t["status"] for t in read(get, TASKS)["tasks"]}[2] == "cancelled"

    with serve(root, binary=binary, interval=3600) as get:
        by_id = {t["id"]: t for t in read(get, TASKS)["tasks"]}
        assert by_id[1]["status"] == "interrupted"
        assert by_id[2]["status"] == "cancelled"
        assert by_id[3]["status"] == "completed"


def run(root: Path, binary=BINARY):
    binary = Path(binary)
    mig_dir = root / "migration"
    mig_dir.mkdir()
    test_legacy_task_migration_and_worker_activity(mig_dir, binary)

    refresh_dir = root / "refresh"
    refresh_dir.mkdir()
    test_durable_titledb_refresh_restart_and_cancel(refresh_dir, binary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", default=os.environ.get("OWNFOIL_BIN"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        run(Path(work), binary=args.binary or BINARY)
    print("Scheduler, legacy task migration, and worker activity tests passed")
