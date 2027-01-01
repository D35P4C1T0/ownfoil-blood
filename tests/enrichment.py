"""Authenticated refresh, atomic publication, cache invalidation and offline restart."""
from pathlib import Path
import json
import subprocess
import tempfile
import zipfile

from administration import change, read, wait_for, GUEST
from smoke import AUTH, serve

ID = "0100000000010000"
PATH = "/api/titledb/" + ID
REFRESH = "/api/settings/titledb/refresh"
POST = {**AUTH, "Content-Type": "application/json"}


def titles(name):
    return json.dumps({ID: {"id": ID, "name": name, "publisher": "Fixture",
                            "iconUrl": "https://example.org/icon.jpg"}})


def refresh(get, expected):
    job = change(get, REFRESH, {})["id"]
    def finished():
        tasks = read(get, "/api/activity")["tasks"]
        return any(t["id"] == job and t["status"] == expected for t in tasks)
    wait_for(finished)


def graph(get, query, variables=None, headers=POST):
    body = json.dumps({"query":query,"variables":variables or {}})
    return json.loads(get("/api/graphql", 200, "POST", headers, body)[0])


def check(root):
    lib = root / "library"
    lib.mkdir()
    (lib / f"Test [{ID}][v0].nsp").write_bytes(b"fixture")
    data = root / "data"
    data.mkdir()
    source = data / "titledb.json"
    cache = data / "blood-titledb.json"
    source.write_text(titles("First"))
    with serve(root, interval=3600, extra_env={"USER_GUEST_NAME":"guest", "USER_GUEST_PASSWORD":"guestpass"}) as get:
        get(PATH, 401, headers={})
        get("/api/graphql", 401, headers={})
        get("/api/activity", 403, headers=GUEST)
        for endpoint in (PATH, REFRESH):
            get(endpoint, 403, "POST", {**GUEST, "Content-Type":"application/json"}, "{}")
            get(endpoint, 403, "POST", {**POST,"Origin":"https://other.invalid"}, "{}")
        assert read(get, PATH)["name"] == "First"
        assert read(get, "/api/titles")["games"][0]["name"] == "First"
        assert read(get, "/api/shop/sections")["sections"][0]["items"][0]["iconUrl"].endswith("icon.jpg")
        change(get, PATH, {"name":"My title"})
        assert read(get, "/api/titles")["games"][0]["name"] == "My title"
        assert read(get, PATH)["publisher"] == "Fixture"
        moves = change(get, "/api/library/organize/preview", {"organizer":{"enabled":True}})["moves"]
        assert "My title" in str(moves), moves
        source.write_text(titles("Second"))
        (data / "versions.json").write_text(json.dumps({ID: {"versions":[65536]}}))
        refresh(get, "completed")
        assert read(get, PATH)["name"] == "My title"
        change(get, PATH, {}, "DELETE")
        row = read(get, "/api/titles")["games"][0]
        assert row["name"] == "Second" and not row["has_latest_version"], row
        query = "query($id:ID!){title(titleId:$id){name availableVersions{version}}}"
        variables = {"id":ID}
        title = graph(get, query, variables)["data"]["title"]
        assert title == {"name":"Second","availableVersions":[{"version":65536}]}, title
        mutation = "mutation($id:ID!,$raw:String!){edit:setTitleOverride(titleId:$id,record:$raw){titleId name}}"
        patch = {**variables, "raw":json.dumps({"name":"Graph edit"})}
        denied = graph(get, mutation, patch, {**GUEST,"Content-Type":"application/json"})
        assert denied.get("errors") and read(get, PATH)["name"] == "Second"
        reply = graph(get, mutation, patch)
        assert reply["data"]["edit"] == {"titleId":ID, "name":"Graph edit"}, reply
        assert read(get, "/api/titles")["games"][0]["name"] == "Graph edit"
        deleted = graph(get, "mutation($id:ID!){deleteTitleOverride(titleId:$id)}", variables)
        assert deleted["data"]["deleteTitleOverride"] is True, deleted
        assert read(get, PATH)["name"] == "Second"
        job = graph(get, "mutation{scanLibrary{id status}}")["data"]["scanLibrary"]
        wait_for(lambda: any(str(t["id"]) == job["id"] and t["status"] == "completed"
                             for t in read(get, "/api/activity")["tasks"]))
        stable = cache.read_bytes()
        for corrupt in ("{", "{}", "[]"):
            source.write_text(corrupt)
            refresh(get, "failed")
            assert cache.read_bytes() == stable and read(get, PATH)["name"] == "Second"
        source.unlink()
        with zipfile.ZipFile(data / "titledb.zip", "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("titles.US.en.json", titles("ZIP"))
        refresh(get, "completed")
        assert read(get, PATH)["name"] == "ZIP"
        (data / "titledb.zip").unlink()
        compressed = subprocess.check_output(["node", "-e",
            "process.stdout.write(require('node:zlib').zstdCompressSync(require('node:fs').readFileSync(0)))"],
            input=titles("Zstandard").encode())
        (data / "titledb.json.zst").write_bytes(compressed)
        refresh(get, "completed")
        (data / "titledb.json.zst").unlink()
        change(get, "/api/settings/titles", {"region":"../bad","language":"en"}, success=False)
        change(get, "/api/settings/local_media", {"enabled":False})
        change(get, "/api/settings/shop", {"host":"shop.test"})
        headers = {**AUTH, **dict.fromkeys("Theme Uid Version Revision Language Uauth".split(), "1"), "Host":"shop.test", "User-Agent":"cyberfoil", "Hauth":"sample"}
        assert json.loads(get("/", headers=headers)[0])["referrer"] == "http://shop.test"
        assert "error" in json.loads(get("/", headers={**headers, "Hauth":"wrong"})[0])
    with serve(root, interval=3600) as get:
        assert read(get, PATH)["name"] == "Zstandard"
        assert not read(get, "/api/settings")["local_media"]["enabled"]
        assert "error" in json.loads(get("/", headers={**headers, "Host":"incorrect.test"})[0])
    source.write_text(titles("Scheduled"))
    (data / "blood-tasks.json").unlink()
    with serve(root, interval=3600, extra_env={"OWNFOIL_AUTO_REFRESH":"true"}) as get:
        wait_for(lambda: read(get, PATH)["name"] == "Scheduled")
        assert read(get, "/api/activity")["tasks"][-1]["status"] == "completed"


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        check(Path(work))
    print("Enrichment, role checks, rollback, offline restart, scheduling and referrer checks passed")
