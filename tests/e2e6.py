"""Tests for resumable (piece) upload, the guest upload counter, tunnel idle auto-off and new PINs.

In-process like e2e5 (LAN + guest listener on free loopback ports). Writes _e2e6_* files in
the share root and removes them. With --live it also checks the idle auto-off on a real tunnel.
"""
import http.client
import json
import os
import sys
import threading
import time
from importlib.machinery import SourceFileLoader
from pathlib import Path
from urllib.parse import urlencode

APP = Path(__file__).resolve().parent.parent
app = SourceFileLoader("nss_app", str(APP / "netdoi_super_save.pyw")).load_module()
failed = []


def check(label, ok, extra=""):
    print("PASS" if ok else "FAIL", label, extra)
    if not ok:
        failed.append(label)


def serve(guest):
    server = app.Server(("127.0.0.1", 0), app.Handler)
    server.guest = guest
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def request(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    c.request(method, path, body, headers or {})
    r = c.getresponse()
    data = r.read()
    c.close()
    return r, data


def jpost(port, path, data, auth):
    r, body = request(port, "POST", path, json.dumps(data), dict(auth, **{"Content-Type": "application/json"}))
    try:
        return r.status, json.loads(body)
    except ValueError:
        return r.status, body


def login(port, pin):
    r, _ = request(port, "POST", "/login", urlencode({"pin": pin}),
                   {"Content-Type": "application/x-www-form-urlencoded"})
    return {"Cookie": (r.getheader("Set-Cookie") or "").split(";")[0]}


def parts_in(folder):
    return [p for p in folder.iterdir() if p.name.startswith(app.PART_PREFIX)]


app.refresh_config()
lan, guest = serve(False), serve(True)
L, G = lan.server_address[1], guest.server_address[1]
share = app.Handler.share_dir
big = os.urandom(20 * 1024 * 1024 + 12345)
names = ["_e2e6_big.bin", "_e2e6_guest.bin", "_e2e6_cancel.bin"]
try:
    auth = login(L, app.Handler.config["pin"])
    size = len(big)
    start = {"dir": "", "name": names[0], "size": size, "key": "k1"}

    status, s = jpost(L, "/api/upload/start", start, auth)
    check("start", status == 200 and s["received"] == 0 and len(parts_in(share)) == 1, s)
    uid = s["id"]
    piece = 8 * 1024 * 1024
    r, d = request(L, "POST", f"/api/upload/piece?id={uid}&offset=0", big[:piece], auth)
    check("piece 1", r.status == 200 and json.loads(d)["received"] == piece)
    r, d = request(L, "POST", f"/api/upload/piece?id={uid}&offset=0", big[:piece], auth)
    check("wrong offset -> 409 with received", r.status == 409 and json.loads(d)["received"] == piece)
    status, d = jpost(L, "/api/upload/finish", {"id": uid}, auth)
    check("finish too early -> 409", status == 409)
    check("part file hidden from listing",
          not any(i["name"].startswith(".upload") for i in json.loads(request(L, "GET", "/api/list?path=", headers=auth)[1])["items"]))

    # page reloaded: same key gives the same upload and where it stopped
    status, s2 = jpost(L, "/api/upload/start", start, auth)
    check("resume with same key", status == 200 and s2["id"] == uid and s2["received"] == piece, s2)
    status, s3 = jpost(L, "/api/upload/start", dict(start, key="other"), auth)
    check("other key = new upload", status == 200 and s3["id"] != uid)
    jpost(L, "/api/upload/cancel", {"id": s3["id"]}, auth)

    r, _ = request(L, "POST", f"/api/upload/piece?id={uid}&offset={piece}", b"x" * (app.UPLOAD_PIECE_MAX + 1), auth)
    check("piece over max -> 400", r.status == 400)
    r, _ = request(L, "POST", f"/api/upload/piece?id={uid}&offset={size}", b"x", auth)
    check("piece past file end -> 400", r.status == 400)
    r, _ = request(L, "POST", f"/api/upload/piece?id=nope&offset=0", b"x", auth)
    check("unknown upload -> 404", r.status == 404)
    r, _ = request(L, "POST", f"/api/upload/piece?id={uid}&offset={piece}", b"x", {})
    check("piece without cookie -> 401", r.status == 401)

    offset = piece
    while offset < size:
        r, d = request(L, "POST", f"/api/upload/piece?id={uid}&offset={offset}", big[offset:offset + piece], auth)
        offset = json.loads(d)["received"]
    status, d = jpost(L, "/api/upload/finish", {"id": uid}, auth)
    check("finish", status == 200 and d["name"] == names[0], d)
    check("file content matches", (share / names[0]).read_bytes() == big)
    check("no part file left", not parts_in(share))
    status, d = jpost(L, "/api/upload/finish", {"id": uid}, auth)
    check("finish twice -> 404", status == 404)

    # same name again -> "(1)"
    status, s = jpost(L, "/api/upload/start", {"dir": "", "name": names[0], "size": 3, "key": "k2"}, auth)
    request(L, "POST", f"/api/upload/piece?id={s['id']}&offset=0", b"abc", auth)
    status, d = jpost(L, "/api/upload/finish", {"id": s["id"]}, auth)
    check("same name gets (1)", d.get("name") == "_e2e6_big (1).bin", d)
    names.append("_e2e6_big (1).bin")

    status, d = jpost(L, "/api/upload/start", {"dir": "../x", "name": "a.bin", "size": 1}, auth)
    check("traversal dir refused", status == 404)
    status, d = jpost(L, "/api/upload/start", {"dir": "", "name": "a.bin", "size": -1}, auth)
    check("negative size refused", status == 400)

    # cancel removes the part
    status, s = jpost(L, "/api/upload/start", {"dir": "", "name": names[2], "size": 10, "key": "k3"}, auth)
    request(L, "POST", f"/api/upload/piece?id={s['id']}&offset=0", b"12345", auth)
    jpost(L, "/api/upload/cancel", {"id": s["id"]}, auth)
    check("cancel removes part", not parts_in(share) and not (share / names[2]).exists())

    # guest: pieces work through the guest listener and are counted
    app.tunnel.pin = "11223344"
    app.tunnel.received = 0
    gauth = login(G, "11223344")
    before = app.tunnel.last_seen
    status, s = jpost(G, "/api/upload/start", {"dir": "", "name": names[1], "size": 5, "key": "g"}, gauth)
    request(G, "POST", f"/api/upload/piece?id={s['id']}&offset=0", b"guest", gauth)
    status, d = jpost(G, "/api/upload/finish", {"id": s["id"]}, gauth)
    check("guest piece upload", status == 200 and (share / names[1]).read_bytes() == b"guest")
    check("guest upload counted", app.tunnel.received == 1)
    check("guest request marks tunnel active", app.tunnel.last_seen > before)
    check("menu shows count", "ได้รับ 1 ไฟล์" in (setattr(app.tunnel, "status", "on") or app.tunnel.menu_text()))
    app.tunnel.status = "off"
    request(G, "POST", "/upload?dir=&name=" + names[1], b"again", dict(gauth))
    names.append("_e2e6_guest (1).bin")
    check("guest simple upload counted", app.tunnel.received == 2)
    request(L, "POST", "/upload?dir=&name=" + names[1], b"lan", auth)
    names.append("_e2e6_guest (2).bin")
    check("LAN upload not counted", app.tunnel.received == 2)

    pin = app.new_pin()
    check("new PIN is 8 digits", len(pin) == 8 and pin.isdigit())
finally:
    for name in names:
        (share / name).unlink(missing_ok=True)
    for part in parts_in(share):
        part.unlink()
    lan.shutdown()
    guest.shutdown()

if "--live" in sys.argv:
    app.Handler.config = dict(app.Handler.config, tunnel_port=8799)
    app.tunnel.start()
    deadline = time.time() + 60
    while time.time() < deadline and app.tunnel.status == "starting":
        time.sleep(0.5)
    check("live tunnel up", app.tunnel.status == "on", app.tunnel.error)
    app.tunnel.last_seen = time.monotonic() - 10 * 3600  # pretend nobody used it for hours
    deadline = time.time() + 40
    while time.time() < deadline and app.tunnel.status == "on":
        time.sleep(1)
    check("idle tunnel closes itself", app.tunnel.status == "off" and app.tunnel.proc is None, app.tunnel.status)
    check("menu says why it closed", "ปิดเองแล้ว" in app.tunnel.menu_text(), app.tunnel.menu_text())

print()
print("FAILED:", failed if failed else "none")
sys.exit(1 if failed else 0)
