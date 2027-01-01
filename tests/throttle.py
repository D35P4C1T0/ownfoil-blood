"""End-to-end HTTP acceptance checks for per-user failed Basic auth throttling."""
import argparse
import base64
import json
from pathlib import Path
import tempfile
import time

from smoke import BINARY, serve

OFFLINE_ENV = {
    "OWNFOIL_PUBLIC": None,
    "OWNFOIL_DISCOVERY": "false",
    "OWNFOIL_AUTO_REFRESH": "false",
    "OWNFOIL_FETCH_MEDIA": "false",
}


def basic_auth(user, password):
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def cookie_pair(headers):
    return headers["Set-Cookie"].split(";")[0]


def run(root, binary=BINARY):
    (root / "library").mkdir(exist_ok=True)
    users_file = root / "data/blood-users.json"
    json_hdr = {"Content-Type": "application/json"}
    form_hdr = {"Content-Type": "application/x-www-form-urlencoded"}

    with serve(
        root,
        binary=binary,
        bootstrap=True,
        interval=3600,
        extra_env=OFFLINE_ENV,
    ) as get:
        # 1. Bootstrap local admin + two local scrypt shoppers.
        boot = json.loads(
            get(
                "/api/user/signup",
                200,
                "POST",
                json_hdr,
                json.dumps(dict(user="localadmin", password="adminpassword", admin_access=True)),
            )[0]
        )
        assert boot["success"], boot
        admin_auth = basic_auth("localadmin", "adminpassword")
        for spec in (
            dict(user="shopper", password="shopperpassword", admin_access=False, shop_access=True, backup_access=False),
            dict(user="shopper2", password="shopper2password", admin_access=False, shop_access=True, backup_access=False),
        ):
            res = json.loads(
                get("/api/user/signup", 200, "POST", {**json_hdr, **admin_auth}, json.dumps(spec))[0]
            )
            assert res["success"], res

        shopper_ok = basic_auth("shopper", "shopperpassword")
        shopper2_ok = basic_auth("shopper2", "shopper2password")

        # 2. Per-user failed Basic auth burst for cold-cache scrypt user ignores spoofed IPs.
        for i in range(5):
            hdrs = {
                **basic_auth("shopper", f"wrong-{i}"),
                "X-Forwarded-For": f"203.0.113.{i}",
                "X-Real-IP": f"198.51.100.{i}",
                "Forwarded": f"for=192.0.2.{i}",
            }
            _, h = get("/api/catalog", 401, headers=hdrs)
            assert h.get("WWW-Authenticate", "").startswith("Basic "), h

        _, limit_hdrs = get(
            "/api/catalog",
            429,
            headers={**basic_auth("shopper", "wrong-5"), "X-Forwarded-For": "192.0.2.99"},
        )
        assert int(limit_hdrs["Retry-After"]) >= 1, limit_hdrs
        assert limit_hdrs.get("Cache-Control") == "no-store", limit_hdrs

        # Worker routes and normal admin dispatch share the exhausted bucket.
        blocked = {**json_hdr, **basic_auth("shopper", "wrong-6")}
        get("/api/library/scan", 429, "POST", blocked, "{}")
        get("/api/settings", 429, headers=blocked)
        get("/api/graphql", 429, headers=blocked)

        # 3. No global lockout across users: localadmin and cold-cache shopper2 still succeed.
        get("/api/catalog", 200, headers=admin_auth)
        get("/api/catalog", 200, headers=shopper2_ok)

        # 4. Warm-cache valid Basic auth for shopper2 is NOT locked out while shopper2 is under attack.
        for i in range(5):
            get(
                "/api/catalog",
                401,
                headers={**basic_auth("shopper2", f"attack-{i}"), "X-Forwarded-For": f"198.51.100.{20 + i}"},
            )
        _, s2_limit = get("/api/catalog", 429, headers=basic_auth("shopper2", "attack-5"))
        assert int(s2_limit["Retry-After"]) >= 1, s2_limit
        # Legitimate warm-cache shopper2 still gets 200 immediately; attacker still gets 429.
        get("/api/catalog", 200, headers=shopper2_ok)
        get("/api/catalog", 429, headers=basic_auth("shopper2", "attack-6"))

        # 5. Nonexistent usernames fail closed with 401 and do not trigger global lockouts.
        for i in range(12):
            get("/api/catalog", 401, headers=basic_auth(f"ghost_{i}", "bad"))
        get("/api/catalog", 200, headers=admin_auth)
        get("/api/catalog", 200, headers=shopper2_ok)

        # 6. Public health route ignores stray Basic auth even while shopper is throttled.
        get("/health", 200, headers=basic_auth("shopper", "wrong-health"))

        # 7. Browser session cookie bypasses Basic auth throttling.
        login_hdrs = get(
            "/login", 303, "POST", form_hdr, "username=shopper&password=shopperpassword"
        )[1]
        assert login_hdrs["Location"] == "/setup", login_hdrs
        get(
            "/api/catalog",
            200,
            headers={"Cookie": cookie_pair(login_hdrs), **basic_auth("shopper", "wrong-with-cookie")},
        )

        # 8. Cold-cache shopper recovers after Retry-After refill window (2s for 1 token at 0.5/s).
        time.sleep(2.1)
        get("/api/catalog", 200, headers=shopper_ok)

        # 9. Deleting a warm-cached user immediately revokes cached Basic auth.
        users = json.loads(get("/api/users", 200, headers=admin_auth)[0])
        by_name = {u["user"]: u for u in users}
        del_res = json.loads(
            get(
                "/api/user",
                200,
                "DELETE",
                {**json_hdr, **admin_auth},
                json.dumps(dict(user_id=by_name["shopper2"]["id"])),
            )[0]
        )
        assert del_res["success"], del_res
        get("/api/catalog", 401, headers=shopper2_ok)

        # 10. No plaintext credentials persisted on disk.
        disk = users_file.read_bytes()
        for secret in (b"adminpassword", b"shopperpassword", b"shopper2password"):
            assert secret not in disk


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Verify Basic auth scrypt throttling.")
    parser.add_argument("--binary", type=Path, default=BINARY, help="Path to ownfoil binary")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        run(Path(work), binary=args.binary)
    print("Basic auth throttle checks passed")
