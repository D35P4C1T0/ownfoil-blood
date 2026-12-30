"""Prove ID and credential import from disposable SQLite snapshots."""
import base64
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile

from smoke import serve


def run(root, old):
    (root / "library").mkdir()
    (root / "data").mkdir()
    (root / "library" / "Example.nsp").write_bytes(b"fixture")
    path = root / "data" / "ownfoil.db"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE libraries(id INTEGER PRIMARY KEY, path TEXT);
        INSERT INTO libraries VALUES (2, 'library');
    """)
    password = "scrypt:1024:8:1$fixture$" + hashlib.scrypt(
        b"test", salt=b"fixture", n=1024, r=8, p=1, dklen=64).hex()
    if old:
        db.executescript("""
            CREATE TABLE files(id INTEGER PRIMARY KEY,library_id INTEGER,filepath TEXT,filename TEXT);
            INSERT INTO files VALUES (93,2,'library/Example.nsp','Example.nsp');
            CREATE TABLE users(user TEXT,password TEXT,admin_access INTEGER,shop_access INTEGER,backup_access INTEGER);
        """)
        db.execute("INSERT INTO users VALUES ('reader',?,0,1,0)", (password,))
    else:
        db.executescript("""
            CREATE TABLE files(id INTEGER PRIMARY KEY,library_id INTEGER,path TEXT);
            INSERT INTO files VALUES (93,2,'Example.nsp');
            CREATE TABLE users(username TEXT,password_hash TEXT,can_admin INTEGER,can_download INTEGER,can_upload INTEGER,enabled INTEGER);
        """)
        db.execute("INSERT INTO users VALUES ('reader',?,0,1,0,1)", (password,))
        db.execute("INSERT INTO users VALUES ('backup',?,0,0,1,1)", (password,))
        db.execute("INSERT INTO users VALUES ('disabled',?,1,1,1,0)", (password,))
    db.commit()
    # Keep an active WAL reader/writer open across both starts.
    assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    db.execute("UPDATE files SET id=94")
    db.commit()
    original = path.read_bytes()
    for _ in range(2):
        with serve(root) as get:
            def credentials(name):
                return {"Authorization": "Basic " + base64.b64encode((name + ":test").encode()).decode()}
            items = json.loads(get("/api/catalog", headers=credentials("reader"))[0])
            assert items["entries"][0]["id"] == "94"
            assert get("/api/get_game/94")[0] == b"fixture"
            get("/api/catalog", 401, headers=credentials("disabled"))
            if not old:
                get("/", 403, "OPTIONS", credentials("backup"))
            get("/api/library/scan", 401, "POST", credentials("reader"), "{}")
        assert original == path.read_bytes()
    db.close()
    if not old:
        index = root / "data/blood-files.json"
        index.unlink()
        with sqlite3.connect(path) as bad:
            bad.execute("INSERT INTO files VALUES (95,2,'./Example.nsp')")
        original = path.read_bytes()
        try:
            with serve(root):
                raise AssertionError("accepted duplicate normalized paths")
        except RuntimeError as err:
            assert "exited during startup" in str(err)
        assert not index.exists() and path.read_bytes() == original


if __name__ == "__main__":
    for old in (False, True):
        with tempfile.TemporaryDirectory() as work:
            run(Path(work), old)
    print("Legacy import checks passed")
