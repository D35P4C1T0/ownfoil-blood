"""First-admin creation, persistence, browser login and session invalidation."""
import json
from pathlib import Path
import tempfile

from smoke import serve


def run(root):
    (root / "library").mkdir()
    signup = "/api/user/signup"
    headers = {"Content-Type": "application/json"}
    payload = json.dumps(dict(user="operator", password="fixture", admin_access=True))
    with serve(root, bootstrap=True) as get:
        assert b"first administrator" in get("/login", headers={})[0]
        get(signup, 403, "POST", {**headers, "Origin": "https://invalid.example"}, payload)
        assert json.loads(get(signup, 200, "POST", headers, payload)[0])["success"]
        get(signup, 401, "POST", headers, payload)
        assert b"fixture" not in (root / "data/blood-users.json").read_bytes()
    with serve(root, bootstrap=True) as get:
        assert b"Admin login" in get("/login", headers={})[0]
        form = {"Content-Type": "application/x-www-form-urlencoded"}
        assert "error=1" in get("/login", 303, "POST", form, "username=operator&password=bad")[1]["Location"]
        reply = get("/admin/login", 303, "POST", form, "username=operator&password=fixture")[1]
        assert reply["Location"] == "/admin", reply
        cookie = reply["Set-Cookie"]
        assert all(attr in cookie for attr in ("HttpOnly", "SameSite=Lax", "Secure"))
        logged_in = {"Cookie": cookie.split(";")[0]}
        get("/api/catalog", headers=logged_in)
        admin = {**headers, **logged_in}
        get("/api/users", 401, headers={})
        users = json.loads(get("/api/users", headers=logged_in)[0])
        assert users[0]["user"] == "operator" and "password_hash" not in users[0]
        deletion = json.dumps(dict(user_id=users[0]["id"]))
        assert not json.loads(get("/api/user", 200, "DELETE", admin, deletion)[0])["success"]
        guest = json.dumps(dict(user="guest", password="fixture2", admin_access=False, shop_access=True))
        assert json.loads(get(signup, 200, "POST", admin, guest)[0])["success"]
        users = json.loads(get("/api/users", headers=logged_in)[0])
        assert len(users) == 2 and not users[1]["admin_access"]
        deletion = json.dumps(dict(user_id=users[1]["id"]))
        assert json.loads(get("/api/user", 200, "DELETE", admin, deletion)[0])["success"]
        get("/logout", 303, headers=logged_in)
        get("/api/catalog", 401, headers=logged_in)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        run(Path(work))
    print("Account checks passed")
