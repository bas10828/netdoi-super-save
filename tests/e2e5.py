"""Tests for the Cloudflare tunnel guest listener (files only, own PIN, global lockout).

Runs the handler in-process: one LAN listener and one guest listener on free loopback
ports, so the live app is not needed. Pausing briefly writes config.json (restored).
With --live it also starts a real cloudflared quick tunnel and logs in through it.
"""
import atexit
import http.client
import json
import sys
import threading
import time
import urllib.request
from importlib.machinery import SourceFileLoader
from pathlib import Path
from urllib.parse import quote, urlencode

APP = Path(__file__).resolve().parent.parent
app = SourceFileLoader("nss_app", str(APP / "netdoi_super_save.pyw")).load_module()
CONFIG = APP / "config.json"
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
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    c.request(method, path, body, headers or {})
    r = c.getresponse()
    data = r.read()
    c.close()
    return r, data


def login(port, pin):
    r, _ = request(port, "POST", "/login", urlencode({"pin": pin}),
                   {"Content-Type": "application/x-www-form-urlencoded"})
    cookie = r.getheader("Set-Cookie")
    return r, ({"Cookie": cookie.split(";")[0]} if cookie else {}), cookie or ""


app.refresh_config()
config = app.Handler.config
lan = serve(False)
guest = serve(True)
L, G = lan.server_address[1], guest.server_address[1]
config_backup = CONFIG.read_bytes()
test_file = app.Handler.share_dir / "_e2e5_upload.txt"
try:
    # ---- no tunnel PIN yet: nobody gets in as a guest
    app.tunnel.pin = None
    r, _, _ = login(G, config["pin"])
    check("guest login refused while tunnel is off", r.status == 401)

    app.tunnel.pin = "12345678"
    r, _, _ = login(G, config["pin"])
    check("LAN PIN refused on guest listener", r.status == 401)
    r, gauth, gcookie = login(G, "12345678")
    check("guest PIN works", r.status == 303 and bool(gauth))
    check("guest cookie is Secure", "Secure" in gcookie)
    r, _, _ = login(L, "12345678")
    check("guest PIN refused on LAN", r.status == 401)
    r, lauth, _ = login(L, config["pin"])
    check("LAN login still works", r.status == 303)

    r, _ = request(L, "GET", "/api/list", headers=gauth)
    check("guest cookie refused on LAN", r.status == 401)
    r, _ = request(G, "GET", "/api/list", headers=lauth)
    check("LAN cookie refused on guest listener", r.status == 401)

    # ---- guest gets files, not screen or text
    r, data = request(G, "GET", "/api/list", headers=gauth)
    check("guest can list files", r.status == 200 and "items" in json.loads(data))
    r, data = request(G, "GET", "/", headers=gauth)
    check("guest page has guest class", r.status == 200 and b'<body class="guest">' in data)
    r, data = request(L, "GET", "/", headers=lauth)
    check("LAN page has no guest class", r.status == 200 and b'class="guest"' not in data)
    jhead = dict(gauth, **{"Content-Type": "application/json"})
    for method, path, body in [("POST", "/capture", None), ("GET", "/api/clips", None),
                               ("POST", "/api/clips", json.dumps({"text": "x"})),
                               ("POST", "/api/clips/pull", None), ("POST", "/api/clips/clear", None),
                               ("POST", "/api/clips/delete", json.dumps({"id": "x"}))]:
        r, _ = request(G, method, path, body, jhead)
        check(f"guest {method} {path} -> 403", r.status == 403, r.status)
    r, _ = request(L, "GET", "/api/clips", headers=lauth)
    check("LAN still has text panel", r.status == 200)
    r, _ = request(G, "GET", "/api/clips", headers={})
    check("no cookie on guest -> 401", r.status == 401)

    payload = "hello from tunnel ไทย".encode()
    r, data = request(G, "POST", "/upload?dir=&name=" + quote(test_file.name), payload,
                      dict(gauth, **{"Content-Type": "application/octet-stream"}))
    check("guest upload", r.status == 200 and test_file.read_bytes() == payload, data[:80])
    r, data = request(G, "GET", "/files/" + quote(test_file.name), headers=gauth)
    check("guest download", r.status == 200 and data == payload)

    # ---- one-tap link /k/<pin>
    r, _ = request(G, "GET", "/k/" + app.tunnel.pin)
    cookie = r.getheader("Set-Cookie") or ""
    check("one-tap link logs in", r.status == 303 and r.getheader("Location") == "/" and "SameSite=Lax" in cookie)
    r, _ = request(G, "GET", "/api/list", headers={"Cookie": cookie.split(";")[0]})
    check("one-tap cookie works", r.status == 200)
    app.guest_fails[:] = [0, 0.0]
    r, _ = request(G, "GET", "/k/99999999")
    check("one-tap link with wrong PIN refused + counted", r.status == 401 and app.guest_fails[0] == 1)
    app.guest_fails[:] = [0, 0.0]
    r, _ = request(L, "GET", "/k/" + config["pin"])
    check("no one-tap link on LAN", r.status == 401)

    # ---- new tunnel PIN ends old guest sessions
    app.tunnel.pin = "87654321"
    r, _ = request(G, "GET", "/api/list", headers=gauth)
    check("old guest cookie dead after new tunnel PIN", r.status == 401)

    # ---- global lockout: wrong PINs from different addresses add up
    app.guest_fails[:] = [0, 0.0]
    statuses = []
    for n in range(app.GUEST_MAX_FAILS):
        r, _ = request(G, "POST", "/login", urlencode({"pin": "0000000"}),
                       {"Content-Type": "application/x-www-form-urlencoded",
                        "Cf-Connecting-IP": f"203.0.113.{n}"})
        statuses.append(r.status)
    check("wrong guest PINs -> 401", all(s == 401 for s in statuses), statuses)
    r, _, _ = login(G, "87654321")
    check("guest login locked for everyone after too many fails", r.status == 429)
    r, _, _ = login(L, config["pin"])
    check("LAN login not affected by guest lock", r.status == 303)
    app.guest_fails[:] = [0, 0.0]

    # ---- pause covers the guest listener too
    r, gauth, _ = login(G, "87654321")
    app.set_paused(True)
    r, _ = request(G, "GET", "/api/list", headers=gauth)
    check("paused -> 503 on guest listener", r.status == 503)
    r, _, _ = login(G, "87654321")
    check("paused -> guest login 503", r.status == 503)
finally:
    CONFIG.write_bytes(config_backup)
    app.refresh_config()
    test_file.unlink(missing_ok=True)
    lan.shutdown()
    guest.shutdown()

if "--live" in sys.argv:
    # Real cloudflared on a spare port, so it runs even while the live app has its tunnel open.
    app.Handler.config = dict(app.Handler.config, tunnel_port=8799)
    app.tunnel.start()
    atexit.register(app.tunnel.stop)  # a crash below must not leave cloudflared running
    deadline = time.time() + 90  # URL, then the app waits for its DNS before calling it up
    while time.time() < deadline and app.tunnel.status == "starting":
        time.sleep(0.5)
    check("live tunnel got a URL", app.tunnel.status == "on", app.tunnel.url or app.tunnel.error)
    if app.tunnel.url:
        print("   ", app.tunnel.url)
        ok = False
        t_first = time.time()
        for _ in range(30):  # should work at once now; retries only cover a slow resolver
            try:
                with urllib.request.urlopen(app.tunnel.url + "/", timeout=15) as resp:
                    ok = resp.status == 200 and "ใส่ PIN" in resp.read().decode("utf-8")
                break
            except Exception as e:
                last = e
                time.sleep(3)
        check("login page through tunnel", ok, f"{time.time() - t_first:.1f} s")
        opener = urllib.request.build_opener()
        req = urllib.request.Request(app.tunnel.url + "/login", urlencode({"pin": app.tunnel.pin}).encode(),
                                     method="POST")

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a):
                return None

        try:
            urllib.request.build_opener(NoRedirect).open(req, timeout=15)
            cookie = ""
        except urllib.error.HTTPError as e:
            cookie = (e.headers.get("Set-Cookie") or "").split(";")[0]
        check("guest login through tunnel", bool(cookie))
        try:
            urllib.request.build_opener(NoRedirect).open(app.tunnel.link, timeout=15)
            link_cookie = ""
        except urllib.error.HTTPError as e:
            link_cookie = (e.headers.get("Set-Cookie") or "").split(";")[0]
        check("one-tap link through tunnel", bool(link_cookie))
        for path, method, want in [("/api/list", "GET", 200), ("/api/clips", "GET", 403), ("/capture", "POST", 403)]:
            req = urllib.request.Request(app.tunnel.url + path, method=method, headers={"Cookie": cookie},
                                         data=b"" if method == "POST" else None)
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    status = resp.status
            except urllib.error.HTTPError as e:
                status = e.code
            check(f"through tunnel {path} -> {want}", status == want, status)
    app.tunnel.stop()
    check("tunnel stopped", app.tunnel.proc is None and app.tunnel.server is None)

print()
print("FAILED:", failed if failed else "none")
sys.exit(1 if failed else 0)
