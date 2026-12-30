"""UDP discovery, native OPTIONS handshake, /api/setup, and Sphaira path parity tests."""
import contextlib
import json
from pathlib import Path
import socket
import sys
import tempfile
import http.client
from urllib.parse import quote

from smoke import AUTH, BINARY as DEFAULT_BINARY, serve as start_server

DISCOVERY_PORT = 8465
SPHAIRA_HEADERS = {"User-Agent": "sphaira/1.0.8"}


def ensure_udp_port_free():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.bind(("127.0.0.1", DISCOVERY_PORT))
        except OSError as exc:
            raise RuntimeError(
                f"UDP port 127.0.0.1:{DISCOVERY_PORT} is already in use; cannot run discovery test"
            ) from exc


@contextlib.contextmanager
def serve(binary, root, public=False, discovery=True, extra_env=None):
    env = {"OWNFOIL_DISCOVERY": None if discovery is None else str(discovery).lower()}
    env.update(extra_env or {})
    server = []
    with start_server(root, public, binary=binary, extra_env=env, process=server) as request:
        yield server[0][1], request


def udp_discover(probe=b"OWNFOIL_DISCOVER", attempts=20, timeout=0.15):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.bind(("127.0.0.1", 0))
        client.settimeout(timeout)
        for _ in range(attempts):
            client.sendto(probe, ("127.0.0.1", DISCOVERY_PORT))
            try:
                data, sender = client.recvfrom(2048)
                assert sender == ("127.0.0.1", DISCOVERY_PORT), sender
                return json.loads(data.decode("utf-8"))
            except socket.timeout:
                continue
    raise AssertionError(f"UDP discovery on 127.0.0.1:{DISCOVERY_PORT} did not reply to {probe!r}")


def assert_no_udp_reply(probe, wait_seconds=0.3):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.bind(("127.0.0.1", 0))
        client.settimeout(wait_seconds)
        client.sendto(probe, ("127.0.0.1", DISCOVERY_PORT))
        try:
            data, sender = client.recvfrom(2048)
        except socket.timeout:
            return
        raise AssertionError(f"Unexpected UDP reply from {sender} for {probe!r}: {data!r}")


def run(binary, root):
    ensure_udp_port_free()
    lib = root / "library"
    (lib / "Action & RPG").mkdir(parents=True)
    (lib / "DLC Pack").mkdir(parents=True)
    base_rel = "Action & RPG/Test Game [0100000000010000][v0].nsp"
    upd_rel = "Action & RPG/Test Update [0100000000010800][v65536].nsp"
    dlc_rel = "DLC Pack/Extra Content [0100000000011001][v0].nsp"
    base_bytes = b"BASE-CONTENT-PAYLOAD-0123456789"
    upd_bytes = b"UPDATE-CONTENT-PAYLOAD-9876543210"
    dlc_bytes = b"DLC-CONTENT-PAYLOAD"
    (lib / base_rel).write_bytes(base_bytes)
    (lib / upd_rel).write_bytes(upd_bytes)
    (lib / dlc_rel).write_bytes(dlc_bytes)
    (lib / "unlisted.txt").write_text("secret")

    # 1. Private shop + UDP discovery enabled.
    with serve(binary, root, public=False, discovery=True) as (port, req):
        reply = udp_discover(b"OWNFOIL_DISCOVER")
        assert reply["magic"] == "OWNFOIL", reply
        assert reply["port"] == port, reply
        assert reply["public"] is False, reply
        assert isinstance(reply["uid"], str) and len(reply["uid"]) > 0, reply
        assert isinstance(reply["name"], str) and len(reply["name"]) > 0, reply
        assert isinstance(reply["version"], str) and len(reply["version"]) > 0, reply
        assert isinstance(reply["remote"], str), reply

        # Whitespace-padded probe matches upstream trim_ascii().
        padded = udp_discover(b" OWNFOIL_DISCOVER\r\n")
        assert padded == reply

        # Unrelated and empty datagrams get no response.
        assert_no_udp_reply(b"unrelated broadcast")
        assert_no_udp_reply(b"")

        # Native OPTIONS / handshake auth & schema parity with UDP discovery.
        _, unauth_headers = req("/", 401, method="OPTIONS", headers={})
        assert unauth_headers.get("WWW-Authenticate", "").startswith("Basic "), unauth_headers
        req("/", 401, method="OPTIONS", headers={"Authorization": "Basic bad"})
        req("/base", 405, method="OPTIONS")

        hs_body, _ = req("/", 200, method="OPTIONS")
        hs = json.loads(hs_body)
        assert hs["protocol_version"] == 1, hs
        assert hs["uid"] == reply["uid"], (hs, reply)
        assert hs["name"] == reply["name"], (hs, reply)
        assert hs["version"] == reply["version"], (hs, reply)
        assert hs["remote"] == reply["remote"], (hs, reply)
        assert hs["public"] is False, hs
        assert isinstance(hs["motd"], str), hs
        assert hs["features"] == {
            "shop": True,
            "resumable_download": True,
            "dumps_upload": False,
            "save_backup": False,
            "resumable_upload": False,
        }, hs

        # /api/setup schema parity.
        req("/api/setup", 401, headers={})
        setup = json.loads(req("/api/setup")[0])
        assert setup["host"] == hs["remote"], setup
        assert setup["external_ip"] is None or isinstance(setup["external_ip"], str), setup
        assert setup["public"] is False, setup
        assert set(setup["clients"].keys()) == {"tinfoil", "cyberfoil", "sphaira"}, setup
        assert all(isinstance(v, bool) for v in setup["clients"].values()), setup
        assert setup["filters"] == ["base", "update", "dlc", "multi"], setup

        # Sphaira listing and path download parity.
        sph = {**AUTH, **SPHAIRA_HEADERS}
        root_html = req("/", headers=sph)[0].decode("utf-8")
        assert '<a href="Action &amp; RPG/"> </a>' in root_html, root_html
        assert '<a href="DLC Pack/"> </a>' in root_html, root_html

        base_dir = req("/base/" + quote("Action & RPG"), headers=sph)[0].decode("utf-8")
        assert "Test Game [0100000000010000][v0].nsp" in base_dir, base_dir
        assert "Test Update" not in base_dir, base_dir

        upd_dir = req("/update/" + quote("Action & RPG") + "/", headers=sph)[0].decode("utf-8")
        assert "Test Update [0100000000010800][v65536].nsp" in upd_dir, upd_dir
        assert "Test Game" not in upd_dir, upd_dir

        multi_dir = req("/multi", headers=sph)[0].decode("utf-8")
        assert "No content available" in multi_dir, multi_dir

        assert req("/base/" + quote(base_rel), headers=sph)[0] == base_bytes
        assert req("/" + quote(upd_rel), headers=sph)[0] == upd_bytes
        assert req("/dlc/" + quote(dlc_rel), headers=sph)[0] == dlc_bytes
        assert req("/base/" + quote(base_rel), 206, headers={**sph, "Range": "bytes=0-3"})[0] == base_bytes[:4]

        # Wrong filter prefix must not stream update under /base.
        wrong_filter = req("/base/" + quote(upd_rel), headers=sph)[0].decode("utf-8")
        assert "No content available" in wrong_filter, wrong_filter

        # Unlisted file and traversal must never serve secret content.
        unlisted = req("/unlisted.txt", headers=sph)[0].decode("utf-8")
        assert "No content available" in unlisted and "secret" not in unlisted, unlisted
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", "/%2e%2e/unlisted.txt", headers=sph)
            res = conn.getresponse()
            trav_data = res.read()
            assert res.status in (200, 400, 404), (res.status, trav_data[:200])
            assert b"secret" not in trav_data, trav_data
        finally:
            conn.close()

        uid = hs["uid"]

    # 2. Restart in public mode: UID persists and public flips to True in both UDP and OPTIONS /.
    with serve(binary, root, public=True, discovery=True) as (port, req):
        reply_pub = udp_discover(b"OWNFOIL_DISCOVER")
        assert reply_pub["uid"] == uid, (reply_pub, uid)
        assert reply_pub["port"] == port, reply_pub
        assert reply_pub["public"] is True, reply_pub

        hs_pub = json.loads(req("/", 200, method="OPTIONS", headers={})[0])
        assert hs_pub["uid"] == uid, hs_pub
        assert hs_pub["public"] is True, hs_pub

        setup_pub = json.loads(req("/api/setup", 200, headers={})[0])
        assert setup_pub["public"] is True, setup_pub

    # 3. Discovery disabled via OWNFOIL_DISCOVERY=false: OPTIONS / works, UDP gets no reply.
    with serve(binary, root, public=True, discovery=False) as (_, req):
        hs_disabled = json.loads(req("/", 200, method="OPTIONS", headers={})[0])
        assert hs_disabled["uid"] == uid, hs_disabled
        assert_no_udp_reply(b"OWNFOIL_DISCOVER", wait_seconds=0.35)


    (root / "config").mkdir(exist_ok=True)
    (root / "config/settings.yaml").write_text("""server:
  uid: local-id
shop:
  name: Test Shop
  host: example.org
  clients:
    sphaira:
      enabled: false
    tinfoil:
      enabled: false
    cyberfoil:
      enabled: false
services:
  discovery:
    enabled: false
""")
    with serve(binary, root, discovery=None) as (_, req):
        hs = json.loads(req("/", method="OPTIONS")[0])
        assert (hs["uid"], hs["name"], hs["remote"]) == ("local-id", "Test Shop", "example.org")
        assert_no_udp_reply(b"OWNFOIL_DISCOVER")
        assert not any(json.loads(req("/api/setup")[0])["clients"].values())
        native = dict.fromkeys("Theme Uid Version Revision Language Hauth Uauth".split(), "1")
        for headers in [native, {**native, "User-Agent": "cyberfoil"}, SPHAIRA_HEADERS]:
            assert b"client is disabled" in req("/", headers={**AUTH, **headers})[0]
    with serve(binary, root, extra_env={"OWNFOIL_UID": "env-id"}) as (_, req):
        assert udp_discover()["uid"] == json.loads(req("/", method="OPTIONS")[0])["uid"] == "env-id"


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else DEFAULT_BINARY
    with tempfile.TemporaryDirectory() as work:
        run(binary, Path(work))
    print("UDP discovery, handshake, setup, and Sphaira parity tests passed")
