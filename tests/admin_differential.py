"""Compare the common session, settings and library contracts with Rust."""
import json
from pathlib import Path
import tempfile

from differential import RUST
from smoke import BINARY, serve


def capture(root, binary):
    (root / "library").mkdir(parents=True)
    (root / "config").mkdir()
    (root / "auth.toml").write_text('username="operator"\npassword="fixture"\n')
    (root / "auth.toml").chmod(0o600)
    (root / "app.toml").write_text('[titledb]\nenabled=false\nregion="US"\nlanguage="en"\n')
    (root / "config/settings.yaml").write_text(
        "server:\n  uid: 12345678-1234-4321-8123-123456789012\n"
        "services:\n  discovery:\n    enabled: false\n"
        "shop:\n  name: Fixture\n  public: false\n  motd: Welcome\n")
    result = {}
    with serve(root, bootstrap=True, binary=binary, interval=60, timeout=60,
               extra_args=("-c", "./app.toml", "--settings", "./config/settings.yaml",
                           "--auth-file", "./auth.toml"), extra_env={"RUST_LOG": "error"}) as get:
        for path in ("/api/settings", "/api/users", "/api/catalog", "/api/settings/library/paths"):
            result["anonymous " + path] = get(path, None, headers={})[0]
        for path in ("/admin", "/admin/settings", "/profile", "/admin/tasks", "/admin/stats"):
            code, _, headers = get(path, None, headers={"Accept": "text/html"})
            result["redirect " + path] = (code, headers.get("Location"))
        form = {"Content-Type": "application/x-www-form-urlencoded"}
        code, _, headers = get("/login", None, "POST", form, "username=operator&password=fixture")
        result["login"] = (code, headers.get("Location"))
        session = {"Cookie": headers["Set-Cookie"].split(";")[0]}
        for path in ("/admin", "/admin/settings", "/profile", "/admin/tasks", "/admin/stats"):
            result["session " + path] = get(path, None, headers=session)[0]
        post = {**session, "Content-Type": "application/json"}
        for path, body in (("shop", {"name": "New", "host": "https://example.org", "motd": "Hi"}),
                           ("services", {"discovery": {"enabled": False}}),
                           ("library/watcher", {"enabled": False, "polling_interval": 11}),
                           ("library/paths", {"path": "missing"})):
            status, data, _ = get("/api/settings/" + path, None, "POST", post, json.dumps(body))
            result[path] = (status, json.loads(data)["success"])
        result["origin"] = get("/api/settings/shop", None, "POST",
                               {**post, "Origin": "https://external.example"}, "{}")[0]
        settings = json.loads(get("/api/settings", headers=session)[0])
        for key in ("name", "motd", "host", "public"):
            result["shop." + key] = settings["shop"][key]
        result["watcher"] = settings["library"]["watcher"]
        result["discovery"] = settings["services"]["discovery"]
        result["paths"] = json.loads(get("/api/settings/library/paths", headers=session)[0])
        result["logout"] = get("/logout", None, headers=session)[0]
        result["logged out"] = get("/api/settings", None, headers=session)[0]
    return result


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        rust = capture(Path(work) / "rust", RUST)
        blood = capture(Path(work) / "blood", BINARY)
    differences = {k: (v, blood[k]) for k, v in rust.items() if blood[k] != v}
    assert not differences, differences
    print(f"{len(rust)} session, access and settings checks matched Rust")
