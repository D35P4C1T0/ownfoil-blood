"""First-admin creation, persistence permissions, browser login, roles, CSRF, rate limits, and last-admin protection."""
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import urlencode

from smoke import serve


def _cookie_pair(headers):
    return headers["Set-Cookie"].split(";")[0]


def run(root):
    (root / "library").mkdir()
    signup = "/api/user/signup"
    headers = {"Content-Type": "application/json"}
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    users_file = root / "data/blood-users.json"

    # 1. Bootstrap hardening, CSRF checks, validation, and 0600 persistence permissions.
    payload = json.dumps(dict(user="operator", password="fixture", admin_access=True))
    with serve(root, bootstrap=True) as get:
        assert b"first administrator" in get("/login", headers={})[0]
        get(signup, 403, "POST", {**headers, "Origin": "https://invalid.example"}, payload)
        get(signup, 403, "POST", {**headers, "Referer": "https://invalid.example/bootstrap"}, payload)
        get(signup, 403, "POST", {**headers, "Sec-Fetch-Site": "cross-site"}, payload)
        get(signup, 403, "POST", {"Content-Type": "text/plain"}, payload)

        non_admin = json.dumps(dict(user="guest", password="fixture", admin_access=False, shop_access=True))
        assert not json.loads(get(signup, 200, "POST", headers, non_admin)[0])["success"]

        bad_pw = json.dumps(dict(user="operator", password="bad@password", admin_access=True))
        assert not json.loads(get(signup, 200, "POST", headers, bad_pw)[0])["success"]

        boot_reply = json.loads(get(signup, 200, "POST", headers, payload)[0])
        assert boot_reply["success"] and boot_reply.get("location") == "/settings"
        get(signup, 401, "POST", headers, payload)
        assert b"fixture" not in users_file.read_bytes()
        assert (users_file.stat().st_mode & 0o777) == 0o600

    # 2. Restart tightens overly permissive blood-users.json back to 0600; test login, CSRF, next, remember, roles, logout.
    os.chmod(users_file, 0o644)
    assert (users_file.stat().st_mode & 0o777) == 0o644

    with serve(root, bootstrap=True) as get:
        assert (users_file.stat().st_mode & 0o777) == 0o600
        assert b"Admin login" in get("/login", headers={})[0]

        # Cross-origin login attempts rejected without setting a cookie.
        for bad_hdrs in (
            {**form, "Origin": "https://evil.example"},
            {**form, "Referer": "https://evil.example/login"},
            {**form, "Sec-Fetch-Site": "cross-site"},
        ):
            _, h = get("/login", 403, "POST", bad_hdrs, "username=operator&password=fixture")
            assert "Set-Cookie" not in h

        # Failed login preserves safe local next and drops non-local next.
        err_h = get("/login", 303, "POST", form, urlencode(dict(username="operator", password="bad", next="/setup")))[1]
        assert "error=1" in err_h["Location"] and "next=%2Fsetup" in err_h["Location"]
        assert "Set-Cookie" not in err_h

        # Valid login via /admin/login with non-local next falls back to /admin; remember sets Max-Age.
        reply = get("/admin/login", 303, "POST", form,
                    urlencode(dict(user="operator", password="fixture", next="//evil.example", remember="on")))[1]
        assert reply["Location"] == "/admin", reply
        cookie = reply["Set-Cookie"]
        assert all(attr in cookie for attr in ("HttpOnly", "SameSite=Lax", "Secure", "Max-Age=86400"))
        logged_in = {"Cookie": _cookie_pair(reply)}

        # Safe local next honored; omitted remember omits Max-Age.
        reply2 = get("/login", 303, "POST", form,
                     urlencode(dict(username="operator", password="fixture", next="/setup")))[1]
        assert reply2["Location"] == "/setup", reply2
        assert "Max-Age=" not in reply2["Set-Cookie"]

        get("/api/catalog", headers=logged_in)
        admin = {**headers, **logged_in}
        get("/api/users", 401, headers={})
        users = json.loads(get("/api/users", headers=logged_in)[0])
        assert users[0]["user"] == "operator" and "password_hash" not in users[0]

        # Last-admin protection: sole local admin cannot be deleted.
        deletion = json.dumps(dict(user_id=users[0]["id"]))
        assert not json.loads(get("/api/user", 200, "DELETE", admin, deletion)[0])["success"]

        # Create shopper, backup-only, disabled, and second admin accounts.
        for spec in (
            dict(user="guest", password="fixture2", admin_access=False, shop_access=True, backup_access=False),
            dict(user="backer", password="fixture3", admin_access=False, shop_access=False, backup_access=True),
            dict(user="disabled", password="fixture4", admin_access=False, shop_access=False, backup_access=False),
            dict(user="operator2", password="fixture5", admin_access=True),
        ):
            assert json.loads(get(signup, 200, "POST", admin, json.dumps(spec))[0])["success"]
        assert (users_file.stat().st_mode & 0o777) == 0o600

        # Role-specific login redirects and route enforcement (403 for authenticated non-admins on admin APIs).
        guest_login = get("/login", 303, "POST", form, "username=guest&password=fixture2")[1]
        assert guest_login["Location"] == "/setup"
        guest_cookie = {"Cookie": _cookie_pair(guest_login)}
        get("/api/catalog", 200, headers=guest_cookie)
        get("/api/users", 403, headers=guest_cookie)
        get(signup, 403, "POST", {**headers, **guest_cookie}, json.dumps(dict(user="nope", password="pw", admin_access=False)))
        get("/api/user", 403, "DELETE", {**headers, **guest_cookie}, deletion)

        backer_login = get("/login", 303, "POST", form, "username=backer&password=fixture3")[1]
        assert backer_login["Location"] == "/profile"
        backer_cookie = {"Cookie": _cookie_pair(backer_login)}
        get("/api/saves/list", 200, headers=backer_cookie)
        get("/api/catalog", 403, headers=backer_cookie)
        get("/api/users", 403, headers=backer_cookie)

        disabled_login = get("/login", 303, "POST", form, "username=disabled&password=fixture4")[1]
        disabled_cookie = {"Cookie": _cookie_pair(disabled_login)}
        get("/api/catalog", 403, headers=disabled_cookie)
        get("/api/saves/list", 403, headers=disabled_cookie)
        get("/api/users", 403, headers=disabled_cookie)

        # Second admin can be deleted and its active session is immediately revoked.
        op2_login = get("/login", 303, "POST", form, "username=operator2&password=fixture5")[1]
        op2_cookie = {"Cookie": _cookie_pair(op2_login)}
        get("/api/users", 200, headers=op2_cookie)

        users = json.loads(get("/api/users", headers=logged_in)[0])
        by_name = {u["user"]: u for u in users}
        assert len(users) == 5 and not by_name["guest"]["admin_access"]

        for name in ("guest", "backer", "disabled", "operator2"):
            assert json.loads(get("/api/user", 200, "DELETE", admin, json.dumps(dict(user_id=by_name[name]["id"])))[0])["success"]
        get("/api/users", 401, headers=op2_cookie)
        assert (users_file.stat().st_mode & 0o777) == 0o600

        # Sole remaining local admin still protected after deletions.
        assert not json.loads(get("/api/user", 200, "DELETE", admin, json.dumps(dict(user_id=by_name["operator"]["id"])))[0])["success"]

        # Cross-origin logout rejected (session remains active); same-origin logout clears cookie and session.
        get("/logout", 403, headers={**logged_in, "Origin": "https://evil.example"})
        get("/api/catalog", 200, headers=logged_in)
        out_h = get("/logout", 303, headers=logged_in)[1]
        assert "Max-Age=0" in out_h["Set-Cookie"] and "Secure" in out_h["Set-Cookie"]
        get("/api/catalog", 401, headers=logged_in)

        # Rate limiting: 5 failed logins exhaust per-user failure bucket despite spoofed X-Forwarded-For.
        for i in range(5):
            hdrs = {**form, "X-Forwarded-For": f"203.0.113.{i}", "X-Real-IP": f"198.51.100.{i}"}
            get("/login", 303, "POST", hdrs, "username=operator&password=wrong")
        _, limit_h = get("/login", 429, "POST", {**form, "X-Forwarded-For": "192.0.2.55"}, "username=operator&password=fixture")
        assert int(limit_h["Retry-After"]) >= 1
        time.sleep(2.1)
        recovered = get("/login", 303, "POST", form, "username=operator&password=fixture")[1]
        assert recovered["Location"] == "/admin"

    # 3. Short session TTL (OWNFOIL_SESSION_TTL_SECONDS=1) expires sessions and matches Max-Age.
    with serve(root, bootstrap=True, extra_env={"OWNFOIL_SESSION_TTL_SECONDS": "1"}) as get:
        short_h = get("/login", 303, "POST", form, "username=operator&password=fixture&remember=on")[1]
        assert "Max-Age=1" in short_h["Set-Cookie"]
        short_cookie = {"Cookie": _cookie_pair(short_h)}
        get("/api/catalog", 200, headers=short_cookie)
        time.sleep(1.15)
        get("/api/catalog", 401, headers=short_cookie)

    # 4. Insecure cookie mode omits Secure on login & logout cookies.
    with serve(root, bootstrap=True, extra_env={"OWNFOIL_INSECURE_ADMIN_COOKIE": "true"}) as get:
        insec_h = get("/login", 303, "POST", form, "username=operator&password=fixture")[1]
        assert "Secure" not in insec_h["Set-Cookie"]
        out_h = get("/logout", 303, headers={"Cookie": _cookie_pair(insec_h)})[1]
        assert "Secure" not in out_h["Set-Cookie"]

    # 5. Last-admin protection with imported non-admin (auth.toml) vs imported admin (env).
    auth_toml = root / "nonadmin-auth.toml"
    auth_toml.write_text('[[users]]\nusername = "imported_guest"\npassword = "gpw"\nadmin_access = false\nshop_access = true\n')
    with serve(root, bootstrap=True, extra_args=("--auth-file", str(auth_toml))) as get:
        login_h = get("/login", 303, "POST", form, "username=operator&password=fixture")[1]
        admin = {**headers, "Cookie": _cookie_pair(login_h)}
        users = json.loads(get("/api/users", headers={"Cookie": _cookie_pair(login_h)})[0])
        by_name = {u["user"]: u for u in users}
        assert by_name["imported_guest"]["id"] >= 4294967296
        assert not json.loads(get("/api/user", 200, "DELETE", admin, json.dumps(dict(user_id=by_name["operator"]["id"])))[0])["success"]

    # With an imported admin present, imported admin cannot be deleted, but local admin can be deleted.
    with serve(root, bootstrap=False, extra_env={"USER_ADMIN_NAME": "envadmin", "USER_ADMIN_PASSWORD": "envpw"}) as get:
        login_h = get("/login", 303, "POST", form, "username=envadmin&password=envpw")[1]
        admin = {**headers, "Cookie": _cookie_pair(login_h)}
        users = json.loads(get("/api/users", headers={"Cookie": _cookie_pair(login_h)})[0])
        by_name = {u["user"]: u for u in users}
        assert by_name["envadmin"]["id"] >= 4294967296
        assert not json.loads(get("/api/user", 200, "DELETE", admin, json.dumps(dict(user_id=by_name["envadmin"]["id"])))[0])["success"]
        assert json.loads(get("/api/user", 200, "DELETE", admin, json.dumps(dict(user_id=by_name["operator"]["id"])))[0])["success"]
        assert (users_file.stat().st_mode & 0o777) == 0o600


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        run(Path(work))
    print("Account checks passed")
