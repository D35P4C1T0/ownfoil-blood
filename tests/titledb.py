"""End-to-end fixture tests for Milestone 4A TitleDB cache, parsing, legacy SQLite import, overrides, completeness, and atomic rollback."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BLOOD = Path(os.environ.get("BLOOD_BIN", Path.home() / ".blood" / "bin" / "blood"))

HARNESS_BLOOD = r'''namespace ownfoil

priv fn harness_cfg(data_dir: str, region_code: str, language: str, enabled: bool) -> Config {
    Config {
        data_dir: data_dir.clone()
        db_path: std.path.join(data_dir, "ownfoil.db")
        titledb_enabled: enabled
        titledb_region: region_code.clone()
        titledb_language: language.clone()
    }
}

priv fn harness_dump_db(db: TitleDb) -> str {
    let ids = db.records.keys()
    ids.sort_by { a, b => std.Ord.cmp(a, b) }
    let recs = std.bytes.Bytes.with_capacity(512)
    recs.push_byte(123u8)
    let first = true
    for id in ids {
        if db.records.get_cloned_str(id) is .Some(raw) {
            if !first { recs.push_byte(44u8) }
            first = false
            recs.push_str(std.json.encode(id))
            recs.push_byte(58u8)
            recs.push_str(raw)
        }
    }
    recs.push_byte(125u8)
    let recs_json = recs.to_str() ?? "{}"
    "{\"loaded_from\":${std.json.encode(db.loaded_from)},\"region\":${std.json.encode(db.region_code)},\"language\":${std.json.encode(db.language)},\"revision\":${db.revision},\"needs_initial_refresh\":${titledb_needs_initial_refresh(db)},\"fingerprint\":${std.json.encode(titledb_provider_fingerprint(db))},\"records\":${recs_json},\"versions\":${std.json.encode(db.versions)},\"cnmts\":${std.json.encode(db.cnmts)},\"languages\":${std.json.encode(db.languages)},\"regions\":${std.json.encode(db.regions)}}"
}

pub fn main() -> u8 fails { std.sys.IoError, std.Malformed } {
    provide { std.sys.Host } {
        let args = std.os.args()
        if args.len() < 2 {
            std.sys.Stdio.eprintln("usage: harness <cmd> <data_dir> ...")
            return 2
        }
        let cmd = args[0]
        let data_dir = args[1]
        let region_code = if args.len() >= 3 { args[2] } else { "US" }
        let language = if args.len() >= 4 { args[3] } else { "en" }
        let enabled = if args.len() >= 5 { args[4] != "false" } else { true }
        let cfg = harness_cfg(data_dir, region_code, language, enabled)

        match cmd {
            "load" => {
                let db = try { load_titledb(cfg)? } catch {
                    std.sys.IoError { .. } => {
                        std.sys.Stdio.eprintln("error: load_titledb failed")
                        return 1
                    }
                }
                std.sys.Stdio.write_out(harness_dump_db(db))?
                0
            }
            "import" => {
                if args.len() < 6 { return 2 }
                let raw = std.sys.Fs.read_text(args[5])?
                let db = try { import_titledb(cfg, raw)? } catch {
                    std.sys.IoError { .. } => {
                        std.sys.Stdio.eprintln("error: import_titledb failed")
                        return 1
                    }
                }
                std.sys.Stdio.write_out(harness_dump_db(db))?
                0
            }
            "override" => {
                if args.len() < 7 { return 2 }
                let db = try { load_titledb(cfg)? } catch {
                    std.sys.IoError { .. } => return 1
                }
                let id = args[5]
                let mode = args[6]
                let patch: Option<str> = if mode == "none" {
                    .None
                } else {
                    Option.Some(std.sys.Fs.read_text(mode)?)
                }
                let updated = try { override_title(cfg, db, id, patch)? } catch {
                    std.sys.IoError { .. } => {
                        std.sys.Stdio.eprintln("error: override_title failed")
                        return 1
                    }
                }
                std.sys.Stdio.write_out(harness_dump_db(updated))?
                0
            }
            "refresh" => {
                if args.len() < 6 { return 2 }
                let db = try { load_titledb(cfg)? } catch {
                    std.sys.IoError { .. } => return 1
                }
                let raw = std.sys.Fs.read_text(args[5])?
                let art: Option<TitleDbArtifactsRaw> = if args.len() >= 10 {
                    let vj: Option<str> = if args[6] == "-" { .None } else { Option.Some(std.sys.Fs.read_text(args[6])?) }
                    let vt: Option<str> = if args[7] == "-" { .None } else { Option.Some(std.sys.Fs.read_text(args[7])?) }
                    let cj: Option<str> = if args[8] == "-" { .None } else { Option.Some(std.sys.Fs.read_text(args[8])?) }
                    let lj: Option<str> = if args[9] == "-" { .None } else { Option.Some(std.sys.Fs.read_text(args[9])?) }
                    Option.Some(TitleDbArtifactsRaw {
                        versions_json: vj
                        versions_txt: vt
                        cnmts_json: cj
                        languages_json: lj
                    })
                } else {
                    .None
                }
                let updated = try { refresh_titledb(cfg, db, raw, art)? } catch {
                    std.sys.IoError { .. } => {
                        std.sys.Stdio.eprintln("error: refresh_titledb failed")
                        return 1
                    }
                }
                std.sys.Stdio.write_out(harness_dump_db(updated))?
                0
            }
            "completeness" => {
                if args.len() < 6 { return 2 }
                let db = try { load_titledb(cfg)? } catch {
                    std.sys.IoError { .. } => return 1
                }
                let games = scan([args[5].clone()])?
                let items = titledb_completeness_all(db, games.view_of())
                let summary = titledb_completeness_summary(db, games.view_of())
                let names = titledb_enrich_title_names(db, games.view_of())
                std.sys.Stdio.write_out("{\"items\":${std.json.encode(items)},\"summary\":${std.json.encode(summary)},\"names\":${std.json.encode(names)}}")?
                0
            }
            _ => 2
        }
    }
}
'''


def build_isolated_harness(tmp_root: Path) -> Path:
    pkg = tmp_root / "pkg"
    pkg.mkdir()
    for path in ROOT.iterdir():
        if path.is_file() and (path.suffix in (".blood", ".c") or path.name == "package.lock"):
            shutil.copy2(path, pkg / path.name)
    # Keep helpers in main.blood (like json/challenge) and swap only the `main` entry in the temp copy.
    main_src = (pkg / "main.blood").read_text()
    assert "pub fn main(" in main_src
    (pkg / "main.blood").write_text(main_src.replace("pub fn main(", "priv fn _original_main(", 1))
    (pkg / "titledb_harness.blood").write_text(HARNESS_BLOOD)
    out = tmp_root / "titledb_harness"
    db_dir = tmp_root / "blood-db"
    res = subprocess.run(
        [str(BLOOD), "--db", str(db_dir), "--frozen", "build", "-o", str(out)],
        cwd=pkg,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Failed to build isolated TitleDB harness:\n{res.stdout}\n{res.stderr}")
    return out


def run_harness(binary: Path, *args: str, expect_ok: bool = True):
    res = subprocess.run([str(binary), *args], capture_output=True, text=True, check=False)
    if expect_ok:
        assert res.returncode == 0, (args, res.returncode, res.stdout, res.stderr)
        return json.loads(res.stdout)
    assert res.returncode != 0, (args, res.returncode, res.stdout, res.stderr)
    return res.stderr


def test_offline_cache_and_region_scoping(binary: Path, work: Path):
    data = work / "case_offline" / "data"
    data.mkdir(parents=True)

    # Empty data dir loads cleanly with 0 records.
    empty = run_harness(binary, "load", str(data), "US", "en", "true")
    assert empty["records"] == {}
    assert empty["needs_initial_refresh"] is True

    # Write optional <data_dir>/titledb.json and artifact files.
    titledb_src = data / "titledb.json"
    src_payload = json.dumps({
        "70010000027982": {
            "id": "010067e01198a000",
            "name": "Biped",
            "icon_url": "/i/biped.jpg",
            "banner_url": "https://cdn.example/banner.jpg",
            "description": "Two-legged robot co-op",
            "category": '["Action","Puzzle"]',
        },
        "0100000000010000": {
            "name": "Super Odyssey",
            "publisher": "Nintendo",
        },
    })
    titledb_src.write_text(src_payload)
    tdb_sub = data / "titledb"
    tdb_sub.mkdir()
    (tdb_sub / "versions.json").write_text(json.dumps({
        "0100000000010000": {"0": "2017-10-27", "65536": "2018-02-21"},
    }))
    (tdb_sub / "versions.txt").write_text("# comment\n0100000000010000 131072\n")
    (tdb_sub / "cnmts.json").write_text(json.dumps({
        "0100000000010800": {
            "131072": {"titleType": 129, "otherApplicationId": "0100000000010000", "requiredSystemVersion": 65536}
        },
        "0100000000011001": {
            "0": {"titleType": 130, "otherApplicationId": "0100000000010000"}
        },
    }))
    (tdb_sub / "languages.json").write_text(json.dumps({
        "0100000000010000": ["ja", "en", "en"],
        "US": ["en", "es"],
    }))

    # Disabled mode skips base import.
    disabled = run_harness(binary, "load", str(data), "US", "en", "false")
    assert disabled["records"] == {}

    # Invalid region/language rejected.
    run_harness(binary, "load", str(data), "../../etc", "en", "true", expect_ok=False)

    # First enabled load imports from titledb.json + artifacts and writes separate Blood cache.
    loaded = run_harness(binary, "load", str(data), "US", "en", "true")
    assert loaded["loaded_from"] == "titledb_json"
    assert loaded["needs_initial_refresh"] is False
    assert titledb_src.read_text() == src_payload
    assert (data / "blood-titledb.json").exists()
    biped = loaded["records"]["010067E01198A000"]
    assert biped["titleId"] == "010067E01198A000"
    assert biped["name"] == "Biped"
    assert biped["iconUrl"] == "https://img-eshop.cdn.nintendo.net/i/biped.jpg"
    assert biped["bannerUrl"] == "https://cdn.example/banner.jpg"
    assert biped["category"] == ["Action", "Puzzle"]
    assert loaded["versions"]["0100000000010000"]["latest_version"] == 131072
    assert loaded["languages"]["0100000000010000"] == ["en", "ja"]
    assert loaded["regions"]["US"] == ["en", "es"]

    # Delete titledb.json; second load serves from offline Blood cache.
    titledb_src.unlink()
    cached = run_harness(binary, "load", str(data), "US", "en", "true")
    assert cached["loaded_from"] == "cache"
    assert set(cached["records"].keys()) == {"010067E01198A000", "0100000000010000"}

    # Region switch to EU/fr ignores US cache and loads regional titles.EU.fr.json.
    (tdb_sub / "titles.EU.fr.json").write_text(json.dumps({
        "0100000000020000": {"id": "0100000000020000", "name": "Jeu Europe"}
    }))
    eu = run_harness(binary, "load", str(data), "EU", "fr", "true")
    assert eu["loaded_from"] == "regional_json"
    assert list(eu["records"].keys()) == ["0100000000020000"]
    assert eu["records"]["0100000000020000"]["name"] == "Jeu Europe"


def test_legacy_rust_sqlite_import_wal_and_without_rowid(binary: Path, work: Path):
    data = work / "case_sqlite" / "data"
    tdb_dir = data / "titledb"
    tdb_dir.mkdir(parents=True)

    meta_path = tdb_dir / "metadata.sqlite"
    db = sqlite3.connect(meta_path)
    # Exact upstream Rust titledb.rs schema (including WITHOUT ROWID and WAL mode!).
    db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE titles (
            id TEXT PRIMARY KEY, icon_url TEXT, banner_url TEXT, name TEXT, record TEXT NOT NULL DEFAULT '{}'
        ) WITHOUT ROWID;
        CREATE TABLE extracted_titles (id TEXT PRIMARY KEY, record TEXT NOT NULL) WITHOUT ROWID;
        CREATE TABLE custom_titles (id TEXT PRIMARY KEY, record TEXT NOT NULL) WITHOUT ROWID;
        CREATE TABLE versions (
            title_id TEXT PRIMARY KEY, latest_version INTEGER, versions TEXT NOT NULL, release_dates TEXT NOT NULL DEFAULT '{}'
        ) WITHOUT ROWID;
        CREATE TABLE cnmts (
            app_id TEXT NOT NULL, title_id TEXT NOT NULL, title_type TEXT,
            base_title_id TEXT, version INTEGER, required_system_version INTEGER
        );
        CREATE INDEX cnmts_app_id ON cnmts(app_id);
        CREATE INDEX cnmts_base_title_id ON cnmts(base_title_id);
        CREATE TABLE languages (title_id TEXT PRIMARY KEY, languages TEXT NOT NULL) WITHOUT ROWID;
        CREATE TABLE regions (region TEXT PRIMARY KEY, languages TEXT NOT NULL) WITHOUT ROWID;
        CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
    """)
    db.execute("INSERT INTO metadata VALUES ('region', 'US'), ('language', 'en')")
    db.execute(
        "INSERT INTO titles VALUES (?, ?, ?, ?, ?)",
        (
            "0100000000010000",
            "https://cdn.example/icon.jpg",
            "https://cdn.example/banner.jpg",
            "Rust Cached Game",
            json.dumps({"id": "0100000000010000", "description": "Rich SQLite metadata", "publisher": "Rust Pub"}),
        ),
    )
    db.execute(
        "INSERT INTO extracted_titles VALUES (?, ?)",
        ("0100000000010000", json.dumps({"name": "Extracted Name", "intro": "From NACP"})),
    )
    db.execute(
        "INSERT INTO custom_titles VALUES (?, ?)",
        ("0100000000010000", json.dumps({"name": "Custom Rust Override", "publisher": None})),
    )
    db.execute(
        "INSERT INTO versions VALUES (?, ?, ?, ?)",
        ("0100000000010000", 196608, "[0,65536,196608]", '{"196608":"2024-06-01"}'),
    )
    db.execute(
        "INSERT INTO cnmts VALUES (?, ?, ?, ?, ?, ?)",
        ("0100000000011001", "0100000000011001", "DLC", "0100000000010000", 65536, 131072),
    )
    db.execute("INSERT INTO languages VALUES (?, ?)", ("0100000000010000", '["en","fr"]'))
    db.execute("INSERT INTO regions VALUES (?, ?)", ("US", '["en","fr"]'))
    db.commit()
    # Add another committed write while WAL remains active (not checkpointed).
    db.execute(
        "INSERT INTO titles VALUES (?, ?, ?, ?, ?)",
        ("0100000000030000", None, None, "WAL Title", '{"description":"Committed in WAL"}'),
    )
    db.commit()

    main_path = data / "ownfoil.db"
    main_db = sqlite3.connect(main_path)
    main_db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE title_overrides (title_id TEXT PRIMARY KEY, record TEXT NOT NULL);
        CREATE TABLE extracted_title_overrides (title_id TEXT PRIMARY KEY, record TEXT NOT NULL);
    """)
    main_db.execute(
        "INSERT INTO title_overrides VALUES (?, ?)",
        ("0100000000090000", json.dumps({"name": "Main DB Custom", "icon_url": "/api/media/c.png"})),
    )
    main_db.execute(
        "INSERT INTO extracted_title_overrides VALUES (?, ?)",
        ("0100000000080000", json.dumps({"name": "Main DB Extracted"})),
    )
    main_db.commit()

    meta_before = meta_path.read_bytes()
    main_before = main_path.read_bytes()

    loaded = run_harness(binary, "load", str(data), "US", "en", "true")
    assert loaded["loaded_from"] == "legacy_sqlite"
    assert set(loaded["records"].keys()) == {
        "0100000000010000",
        "0100000000030000",
        "0100000000080000",
        "0100000000090000",
    }
    rec1 = loaded["records"]["0100000000010000"]
    assert rec1["name"] == "Custom Rust Override"
    assert rec1["publisher"] == "Rust Pub"
    assert rec1["intro"] == "From NACP"
    assert rec1["description"] == "Rich SQLite metadata"
    assert rec1["source"] == "custom"
    assert loaded["records"]["0100000000030000"]["name"] == "WAL Title"
    assert loaded["records"]["0100000000090000"]["iconUrl"] == "/api/media/c.png"
    assert loaded["records"]["0100000000080000"]["source"] == "extract"
    assert loaded["versions"]["0100000000010000"]["latest_version"] == 196608
    assert loaded["cnmts"]["0100000000011001"][0]["base_title_id"] == "0100000000010000"
    assert loaded["languages"]["0100000000010000"] == ["en", "fr"]

    # Legacy SQLite files remain byte-for-byte identical.
    assert meta_path.read_bytes() == meta_before
    assert main_path.read_bytes() == main_before
    db.close()
    main_db.close()

    # Remove legacy SQLite files; Blood's separate cache serves everything offline.
    for p in list(tdb_dir.glob("metadata.sqlite*")) + list(data.glob("ownfoil.db*")):
        p.unlink()
    reloaded = run_harness(binary, "load", str(data), "US", "en", "true")
    assert reloaded["loaded_from"] == "cache"
    assert reloaded["records"]["0100000000010000"]["name"] == "Custom Rust Override"
    assert reloaded["records"]["0100000000030000"]["name"] == "WAL Title"


def test_legacy_old_schema_and_corrupt_sqlite_fail_closed(binary: Path, work: Path):
    data = work / "case_old_sql" / "data"
    tdb_dir = data / "titledb"
    tdb_dir.mkdir(parents=True)

    # Older metadata.sqlite without `record` or `release_dates` columns.
    meta_path = tdb_dir / "metadata.sqlite"
    with sqlite3.connect(meta_path) as db:
        db.executescript("""
            CREATE TABLE titles (id TEXT PRIMARY KEY, icon_url TEXT, banner_url TEXT, name TEXT);
            CREATE TABLE versions (title_id TEXT PRIMARY KEY, latest_version INTEGER, versions TEXT NOT NULL);
            INSERT INTO titles VALUES ('0100000000010000', 'https://cdn.example/i.png', NULL, 'Old Schema Title');
            INSERT INTO versions VALUES ('0100000000010000', 65536, '[0,65536]');
        """)
    # Older ownfoil.db with columnar `title_overrides` + `source`.
    with sqlite3.connect(data / "ownfoil.db") as db:
        db.executescript("""
            CREATE TABLE title_overrides (
                id TEXT PRIMARY KEY, source TEXT NOT NULL, name TEXT, icon_url TEXT,
                category TEXT, nca_key TEXT
            );
            INSERT INTO title_overrides VALUES (
                '0100000000070000', 'custom', 'Columnar Custom', '/api/media/x.png', '["RPG"]', 'cafebabe'
            );
        """)
    loaded = run_harness(binary, "load", str(data), "US", "en", "true")
    assert loaded["needs_initial_refresh"] is True
    assert loaded["records"]["0100000000010000"]["name"] == "Old Schema Title"
    col = loaded["records"]["0100000000070000"]
    assert col["name"] == "Columnar Custom"
    assert col["iconUrl"] == "/api/media/x.png"
    assert col["category"] == ["RPG"]
    assert col["key"] == "cafebabe"

    # Corrupt metadata.sqlite must fail closed with no cache written.
    bad_data = work / "case_bad_sql" / "data"
    (bad_data / "titledb").mkdir(parents=True)
    (bad_data / "titledb" / "metadata.sqlite").write_bytes(b"not a sqlite database")
    run_harness(binary, "load", str(bad_data), "US", "en", "true", expect_ok=False)
    assert not (bad_data / "blood-titledb.json").exists()


def test_overrides_atomic_refresh_rollback_and_completeness(binary: Path, work: Path):
    data = work / "case_ops" / "data"
    data.mkdir(parents=True)
    staging = work / "case_ops" / "staging"
    staging.mkdir(parents=True)

    # 1. Import initial JSON.
    v1_file = staging / "v1.json"
    v1_file.write_text(json.dumps({
        "0100000000010000": {
            "id": "0100000000010000",
            "name": "Alpha Base",
            "description": "Initial description",
            "iconUrl": "https://cdn.example/alpha.jpg",
        }
    }))
    imported = run_harness(binary, "import", str(data), "US", "en", "true", str(v1_file))
    assert imported["records"]["0100000000010000"]["name"] == "Alpha Base"
    cache_path = data / "blood-titledb.json"
    saved_cache = cache_path.read_bytes()

    # 2. Apply custom override, verify persistence & null preservation.
    patch_file = staging / "patch.json"
    patch_file.write_text(json.dumps({"name": "Alpha Custom", "description": None}))
    overridden = run_harness(binary, "override", str(data), "US", "en", "true", "0100000000010000", str(patch_file))
    assert overridden["records"]["0100000000010000"]["name"] == "Alpha Custom"
    assert overridden["records"]["0100000000010000"]["description"] == "Initial description"
    assert overridden["records"]["0100000000010000"]["source"] == "custom"

    # 3. Failed imports & failed refreshes leave blood-titledb.json untouched!
    bad_json = staging / "bad.json"
    bad_json.write_text("{broken")
    run_harness(binary, "import", str(data), "US", "en", "true", str(bad_json), expect_ok=False)
    assert cache_path.read_bytes() == saved_cache

    bad_entry = staging / "bad_entry.json"
    bad_entry.write_text('{"0100000000010000": 42}')
    run_harness(binary, "import", str(data), "US", "en", "true", str(bad_entry), expect_ok=False)
    assert cache_path.read_bytes() == saved_cache

    empty_json = staging / "empty.json"
    empty_json.write_text("{}")
    run_harness(binary, "refresh", str(data), "US", "en", "true", str(empty_json), expect_ok=False)
    assert cache_path.read_bytes() == saved_cache

    # Refresh with valid titles + invalid cnmts.json rolls back completely.
    v2_file = staging / "v2.json"
    v2_file.write_text(json.dumps({
        "0100000000010000": {
            "id": "0100000000010000",
            "name": "Alpha v2",
            "description": "Updated description",
        }
    }))
    run_harness(
        binary, "refresh", str(data), "US", "en", "true",
        str(v2_file), "-", "-", str(bad_json), "-",
        expect_ok=False,
    )
    assert cache_path.read_bytes() == saved_cache

    # 4. Valid atomic refresh with versions + CNMTs succeeds and preserves custom override!
    vers_file = staging / "versions.json"
    vers_file.write_text(json.dumps({"0100000000010000": [0, 65536, 131072]}))
    cnmts_file = staging / "cnmts.json"
    cnmts_file.write_text(json.dumps({
        "0100000000011001": {"0": {"titleType": 130, "otherApplicationId": "0100000000010000"}},
        "0100000000011002": {"0": {"titleType": 130, "otherApplicationId": "0100000000010000"}},
    }))
    refreshed = run_harness(
        binary, "refresh", str(data), "US", "en", "true",
        str(v2_file), str(vers_file), "-", str(cnmts_file), "-",
    )
    assert refreshed["records"]["0100000000010000"]["name"] == "Alpha Custom"
    assert refreshed["records"]["0100000000010000"]["description"] == "Updated description"

    # 5. Completeness against synthetic library files.
    lib = work / "case_ops" / "library"
    lib.mkdir()
    (lib / "Alpha [0100000000010000][v0].nsp").write_bytes(b"base")
    (lib / "Alpha [0100000000010800][v65536].nsp").write_bytes(b"upd1")
    (lib / "Alpha DLC1 [0100000000011001][v0].nsp").write_bytes(b"dlc1")
    comp1 = run_harness(binary, "completeness", str(data), "US", "en", "true", str(lib))
    item = comp1["items"][0]
    assert item["haveBase"] is True
    assert item["upToDate"] is False
    assert item["complete"] is False
    assert item["ownedUpdateVersion"] == 65536
    assert item["latestUpdateVersion"] == 131072
    assert item["missingDlcs"] == ["0100000000011002"]
    assert comp1["names"]["0100000000010000"] == "Alpha Custom"
    assert comp1["summary"] == {"total": 1, "owned": 1, "complete": 0, "upToDate": 0}

    # Add latest update and missing DLC -> both upToDate and complete!
    (lib / "Alpha [0100000000010800][v131072].nsp").write_bytes(b"upd2")
    (lib / "Alpha DLC2 [0100000000011002][v0].nsp").write_bytes(b"dlc2")
    comp2 = run_harness(binary, "completeness", str(data), "US", "en", "true", str(lib))
    assert comp2["items"][0]["upToDate"] is True
    assert comp2["items"][0]["complete"] is True
    assert comp2["items"][0]["missingDlcs"] == []
    assert comp2["summary"] == {"total": 1, "owned": 1, "complete": 1, "upToDate": 1}

    # 6. Remove custom override -> restores v2 provider name!
    restored = run_harness(binary, "override", str(data), "US", "en", "true", "0100000000010000", "none")
    assert restored["records"]["0100000000010000"]["name"] == "Alpha v2"
    assert restored["records"]["0100000000010000"]["source"] == "titledb"


def main():
    with tempfile.TemporaryDirectory(prefix="ownfoil-titledb-py-") as tmp:
        tmp_root = Path(tmp)
        binary = build_isolated_harness(tmp_root)
        test_offline_cache_and_region_scoping(binary, tmp_root)
        test_legacy_rust_sqlite_import_wal_and_without_rowid(binary, tmp_root)
        test_legacy_old_schema_and_corrupt_sqlite_fail_closed(binary, tmp_root)
        test_overrides_atomic_refresh_rollback_and_completeness(binary, tmp_root)
    print("TitleDB offline cache, legacy SQLite, overrides, completeness, and rollback checks passed")


if __name__ == "__main__":
    main()
