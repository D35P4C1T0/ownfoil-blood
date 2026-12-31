"""Authenticated changes, live discovery, restart and asynchronous scan lifecycle."""
import base64
import json
from pathlib import Path
import tempfile
import time

from discovery import assert_no_udp_reply, ensure_udp_port_free, udp_discover
from smoke import AUTH, serve

SETTINGS = "/api/settings"
ROOTS = SETTINGS + "/library/paths"
WATCH = SETTINGS + "/library/watcher"
SHOP = SETTINGS + "/shop"
SERVICES = SETTINGS + "/services"
TASKS = "/api/tasks"
GUEST = {"Authorization": "Basic " + base64.b64encode(b"guest:guestpass").decode()}
ENV = {"OWNFOIL_PUBLIC": None, "OWNFOIL_DISCOVERY": None,
       "USER_GUEST_NAME": "guest", "USER_GUEST_PASSWORD": "guestpass"}


def read(get, path):
    return json.loads(get(path)[0])


def change(get, path, body, method="POST", success=True):
    response = get(path, 200, method, {**AUTH, "Content-Type": "application/json"}, json.dumps(body))
    result = json.loads(response[0])
    assert result["success"] == success, (path, result)
    return result


def wait_for(predicate):
    for _ in range(100):
        if predicate():
            return
        time.sleep(.05)
    raise AssertionError("Server did not reach expected state")


def check_roles(get, public):
    get("/api/catalog", 200 if public else 401, headers={})
    get("/api/catalog", headers=GUEST)
    for path in (SETTINGS, ROOTS, TASKS, "/api/users", "/api/ws", "/ws/realtime",
                 "/api/settings/titledb/progress", "/admin/stats", "/admin/tasks"):
        get(path, 401, headers={})
        get(path, 403, headers=GUEST)
    for path in (SHOP, SERVICES, WATCH, ROOTS, SETTINGS + "/library/management",
                 "/api/library/scan", "/api/library/organize/preview",
                 "/api/library/organize/apply", TASKS + "/scan", TASKS + "/1/cancel",
                 "/api/upload"):
        for headers, status in (({}, 401), (GUEST, 403)):
            get(path, status, "POST", {**headers, "Content-Type": "application/json"}, "{}")
    get(ROOTS, 403, "DELETE", {**GUEST, "Content-Type": "application/json"}, "{}")
    for path in ("/admin", "/profile", "/settings", "/admin/settings"):
        get(path, 303, headers={"Accept": "text/html"})


def run(root):
    ensure_udp_port_free()
    lib = root / "library"
    lib.mkdir()
    more = root / "other"
    more.mkdir()
    (more / "one.nsp").touch()
    (root / "config").mkdir()
    yaml = root / "config/settings.yaml"
    original = b"services:\n  discovery:\n    enabled: false\nunknown:\n  value: retain\n"
    yaml.write_bytes(original)
    with serve(root, extra_env=ENV, interval=3600) as get:
        check_roles(get, False)
        assert not json.loads(get("/api/profile", headers=GUEST)[0])["admin_access"]
        get(SHOP, 403, "POST", {**AUTH, "Origin": "https://example.com"}, "{}")
        get(SHOP, 415, "POST", AUTH, "{}")
        assert not read(get, SETTINGS)["services"]["discovery"]["enabled"]
        change(get, SHOP, {"name": "Test ☃", "host": "https://example.org", "public": True,
                           "clients": {"sphaira": {"enabled": False}, "tinfoil": {"clientCertKey": "secret"}}})
        change(get, SHOP, {"motd": "Welcome!"})
        settings = read(get, SETTINGS)
        assert not settings["shop"]["clients"]["sphaira"]["enabled"]
        assert "secret" not in json.dumps(settings)
        hs = json.loads(get("/", method="OPTIONS", headers={})[0])
        assert (hs["name"], hs["remote"], hs["motd"]) == ("Test ☃", "example.org", "Welcome!")
        check_roles(get, True)
        change(get, SERVICES, {"discovery": {"enabled": True}})
        assert udp_discover()["name"] == "Test ☃"
        change(get, SERVICES, {"discovery": {"enabled": False}})
        time.sleep(.25)
        assert_no_udp_reply(b"OWNFOIL_DISCOVER")
        change(get, WATCH, {"polling_interval": 0}, success=False)
        change(get, WATCH, {"enabled": False, "polling_interval": 1})
        change(get, ROOTS, {"path": "missing"}, success=False)
        change(get, ROOTS, {"path": "./library"}, success=False)
        change(get, ROOTS, {"path": "other"})
        assert read(get, "/health")["catalog_files"] == 1
        change(get, ROOTS, {"path": "library"}, "DELETE")
        change(get, ROOTS, {"path": "other"}, "DELETE", False)
        assert read(get, ROOTS)["paths"] == ["other"]
        (more / "two.xci").touch()
        time.sleep(1.3)
        assert read(get, "/health")["catalog_files"] == 1
        ids = [change(get, TASKS + "/scan", {})["id"] for _ in range(2)]
        cancel = TASKS + "/" + str(ids[1]) + "/cancel"
        change(get, cancel, {})
        wait_for(lambda: read(get, TASKS)["tasks"][0]["status"] == "completed")
        assert read(get, TASKS)["tasks"][1]["status"] == "cancelled"
        assert read(get, "/health")["catalog_files"] == 2
        get(cancel, 409, "POST", {**AUTH, "Content-Type": "application/json"}, "{}")
        change(get, WATCH, {"enabled": True})
        (more / "three.xcz").touch()
        wait_for(lambda: read(get, "/health")["catalog_files"] == 3)
        saved = read(get, SETTINGS)
    assert yaml.read_bytes() == original
    assert b"secret" not in (root / "data/blood-settings.json").read_bytes()
    with serve(root, extra_env=ENV, roots=()) as get:
        assert read(get, SETTINGS) == saved
        assert read(get, TASKS)["tasks"][1]["status"] == "cancelled"
        assert read(get, "/health")["catalog_files"] == 3
        get("/api/catalog", headers={})


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        run(Path(work))
    print("Live administration, role checks, watcher, cancellation and restart passed")
