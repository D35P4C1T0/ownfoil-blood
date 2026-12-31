"""Receive a real job change and revoke a live administrator connection."""
import json
from pathlib import Path
import tempfile

from administration import change, TASKS
from realtime import ws_connect, ws_read_frame
from smoke import serve


def run(root, expire):
    (root / "library").mkdir()
    server = []
    with serve(root, interval=3600, process=server,
               extra_env={"OWNFOIL_SESSION_TTL_SECONDS": "2" if expire else "300"}) as get:
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        session = get("/login", 303, "POST", headers, "username=operator&password=fixture")[1]
        cookie = {"Cookie": session["Set-Cookie"].split(";")[0]}
        sock, buf, status, _, _ = ws_connect(server[0][1], "/api/ws?topics=tasks", headers=cookie)
        with sock:
            assert status == 101
            initial = json.loads(ws_read_frame(sock, buf)[3])
            assert initial == {"topic": "tasks", "type": "snapshot", "data": []}
            job = change(get, TASKS + "/scan", {})["id"]
            action = "add"
            while True:
                event = json.loads(ws_read_frame(sock, buf)[3])
                assert event["topic"] == "tasks" and event["type"] == action, event
                assert event["data"]["id"] == job
                if event["data"]["status"] == "completed":
                    break
                action = "update"
            if not expire:
                get("/logout", 303, headers=cookie)
            sock.settimeout(5)
            _, opcode, _, data = ws_read_frame(sock, buf)
            assert opcode == 8 and int.from_bytes(data[:2], "big") == 1008


if __name__ == "__main__":
    for expire in (False, True):
        with tempfile.TemporaryDirectory() as work:
            run(Path(work), expire)
    print("WebSocket scan events and session revocation passed")
