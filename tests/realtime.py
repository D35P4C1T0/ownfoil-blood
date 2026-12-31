"""Loopback acceptance tests for WebSocket (/ws/realtime, /api/ws) and SSE (/api/settings/titledb/progress)."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import tempfile

from smoke import AUTH, BINARY, serve

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def ws_accept_for(key: str) -> str:
    digest = hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def ws_encode_frame(opcode: int, payload: bytes, *, masked: bool = True) -> bytes:
    header = bytearray([0x80 | (opcode & 0x0F)])
    mask_bit = 0x80 if masked else 0x00
    n = len(payload)
    if n < 126:
        header.append(mask_bit | n)
    elif n <= 0xFFFF:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", n))
    if not masked:
        return bytes(header) + payload
    key = b"\x37\xfa\x21\x3d"
    header.extend(key)
    masked_payload = bytes(b ^ key[i & 3] for i, b in enumerate(payload))
    return bytes(header) + masked_payload


def read_exact(sock: socket.socket, buf: bytearray, n: int) -> bytes:
    while len(buf) < n:
        chunk = sock.recv(4096)
        if not chunk:
            raise EOFError("unexpected EOF reading websocket frame")
        buf.extend(chunk)
    out = bytes(buf[:n])
    del buf[:n]
    return out


def ws_read_frame(sock: socket.socket, buf: bytearray):
    b0, b1 = read_exact(sock, buf, 2)
    fin = bool(b0 & 0x80)
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    length = b1 & 0x7F
    if length == 126:
        length = struct.unpack("!H", read_exact(sock, buf, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", read_exact(sock, buf, 8))[0]
    mask_key = read_exact(sock, buf, 4) if masked else None
    payload = read_exact(sock, buf, length)
    if mask_key is not None:
        payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    return fin, opcode, masked, payload


def ws_connect(port: int, path: str, headers=None):
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    hdrs = {
        "Host": f"127.0.0.1:{port}",
        "Connection": "Upgrade",
        "Upgrade": "websocket",
        "Sec-WebSocket-Version": "13",
        "Sec-WebSocket-Key": key,
        **(headers or {}),
    }
    raw = f"GET {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
    sock.sendall(raw.encode("ascii"))
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf.extend(chunk)
    idx = buf.index(b"\r\n\r\n")
    head = bytes(buf[:idx]).decode("latin1")
    del buf[: idx + 4]
    lines = head.split("\r\n")
    status = int(lines[0].split(" ", 2)[1])
    resp_headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            resp_headers[k.strip().lower()] = v.strip()
    return sock, buf, status, resp_headers, key


def run(root, binary=None):
    (root / "library").mkdir()
    server = []
    with serve(root, binary=binary, interval=3600, process=server) as request:
        _proc, port = server[0]

        # 1. Auth and origin checks on WS and SSE endpoints.
        for path in ("/ws/realtime", "/api/ws", "/api/settings/titledb/progress"):
            request(path, status=401, headers={})
            request(path, status=403, headers={**AUTH, "Origin": "https://evil.example"})

        # 2. Invalid WebSocket handshakes rejected cleanly with 400.
        request("/ws/realtime", status=400, headers=AUTH)
        _, hdrs = request(
            "/ws/realtime",
            status=400,
            headers={
                **AUTH,
                "Connection": "Upgrade",
                "Upgrade": "websocket",
                "Sec-WebSocket-Version": "12",
                "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
            },
        )
        assert hdrs.get("Sec-WebSocket-Version") == "13", hdrs

        # 3. Live WebSocket /ws/realtime?topics=tasks,workers: snapshot + ping/pong + close.
        sock, buf, status, hdrs, key = ws_connect(
            port,
            "/ws/realtime?topics=tasks,workers",
            headers={**AUTH, "Origin": f"http://127.0.0.1:{port}"},
        )
        try:
            assert status == 101, (status, hdrs)
            assert hdrs.get("upgrade", "").lower() == "websocket"
            assert hdrs.get("sec-websocket-accept") == ws_accept_for(key)

            fin1, op1, masked1, pay1 = ws_read_frame(sock, buf)
            assert fin1 and op1 == 0x1 and not masked1
            ev1 = json.loads(pay1.decode("utf-8"))
            assert ev1["topic"] == "tasks" and ev1["type"] == "snapshot" and isinstance(ev1["data"], list)

            fin2, op2, masked2, pay2 = ws_read_frame(sock, buf)
            assert fin2 and op2 == 0x1 and not masked2
            ev2 = json.loads(pay2.decode("utf-8"))
            assert ev2["topic"] == "workers" and ev2["type"] == "snapshot" and isinstance(ev2["data"], list)

            # Client PING -> server PONG echoing payload.
            sock.sendall(ws_encode_frame(0x9, b"ownfoil-ping", masked=True))
            fin_p, op_p, masked_p, pay_p = ws_read_frame(sock, buf)
            assert fin_p and op_p == 0xA and not masked_p and pay_p == b"ownfoil-ping"

            # Clean client CLOSE(1000).
            sock.sendall(ws_encode_frame(0x8, struct.pack("!H", 1000), masked=True))
            fin_c, op_c, masked_c, _ = ws_read_frame(sock, buf)
            assert fin_c and op_c == 0x8 and not masked_c
        finally:
            sock.close()

        # 4. Alias /api/ws?topics=tasks + unmasked client frame rejection (Close 1002).
        sock, buf, status, hdrs, key = ws_connect(port, "/api/ws?topics=tasks", headers=AUTH)
        try:
            assert status == 101
            assert hdrs.get("sec-websocket-accept") == ws_accept_for(key)
            _, op_s, _, pay_s = ws_read_frame(sock, buf)
            assert op_s == 0x1 and json.loads(pay_s.decode("utf-8"))["topic"] == "tasks"
            sock.sendall(ws_encode_frame(0x1, b"unmasked", masked=False))
            _, op_err, _, pay_err = ws_read_frame(sock, buf)
            assert op_err == 0x8 and struct.unpack("!H", pay_err[:2])[0] == 1002
        finally:
            sock.close()

        # 5. Live SSE /api/settings/titledb/progress + live task broadcast to both WS and SSE.
        ws_live, ws_buf, ws_status, _, _ = ws_connect(port, "/ws/realtime?topics=tasks", headers=AUTH)
        sse = socket.create_connection(("127.0.0.1", port), timeout=5)
        try:
            assert ws_status == 101
            _, op0, _, pay0 = ws_read_frame(ws_live, ws_buf)
            assert op0 == 0x1 and json.loads(pay0.decode("utf-8"))["type"] == "snapshot"

            req = (
                "GET /api/settings/titledb/progress HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                f"Authorization: {AUTH['Authorization']}\r\n"
                "Accept: text/event-stream\r\n\r\n"
            )
            sse.sendall(req.encode("ascii"))
            raw = bytearray()
            needle = b"data: [titledb] connected, listening for progress...\n\n"
            while needle not in raw:
                chunk = sse.recv(4096)
                if not chunk:
                    break
                raw.extend(chunk)
            text = raw.decode("utf-8", "replace")
            assert "200 OK" in text, text[:200]
            assert "content-type: text/event-stream" in text.lower(), text[:200]
            assert "cache-control: no-cache" in text.lower(), text[:200]
            assert "data: [titledb] connected, listening for progress...\n\n" in text, text

            # Trigger a background scan task and confirm both WS and SSE receive live updates.
            scan_raw, _ = request(
                "/api/tasks/scan",
                status=200,
                method="POST",
                headers={**AUTH, "Content-Type": "application/json"},
                body=b"{}",
            )
            task_id = json.loads(scan_raw)["id"]

            _, op_add, _, pay_add = ws_read_frame(ws_live, ws_buf)
            assert op_add == 0x1
            ev_add = json.loads(pay_add.decode("utf-8"))
            assert ev_add["topic"] == "tasks" and ev_add["type"] == "add"
            assert ev_add["data"]["id"] == task_id, ev_add

            sse_needle = f'"id":{task_id}'.encode("ascii")
            while sse_needle not in raw:
                chunk = sse.recv(4096)
                if not chunk:
                    break
                raw.extend(chunk)
            assert sse_needle in raw, raw.decode("utf-8", "replace")
        finally:
            ws_live.close()
            sse.close()


        # 6. Session-cookie WebSocket disconnects with Close 1008 on /logout.
        code, _, login_hdrs = request(
            "/login",
            status=None,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            body=b"username=operator&password=fixture",
        )
        assert code == 303 and "Set-Cookie" in login_hdrs, (code, login_hdrs)
        session_cookie = login_hdrs["Set-Cookie"].split(";")[0]
        ws_sess, sess_buf, sess_status, _, _ = ws_connect(
            port,
            "/ws/realtime?topics=tasks",
            headers={"Cookie": session_cookie, "Origin": f"http://127.0.0.1:{port}"},
        )
        try:
            assert sess_status == 101, sess_status
            _, op_s0, _, _ = ws_read_frame(ws_sess, sess_buf)
            assert op_s0 == 0x1
            request("/logout", status=303, headers={"Cookie": session_cookie})
            _, op_rev, _, pay_rev = ws_read_frame(ws_sess, sess_buf)
            assert op_rev == 0x8 and struct.unpack("!H", pay_rev[:2])[0] == 1008, (op_rev, pay_rev)
        finally:
            ws_sess.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", default=os.environ.get("OWNFOIL_BIN"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        run(Path(work), binary=args.binary or BINARY)
    print("Realtime acceptance tests passed")
