"""Tests for tunnel start errors: each failure shows the right help box and the tray says why.

Uses fake cloudflared .bat files (one that fails, one that never prints a URL); the error box
is captured instead of shown. In-process, the live app is not touched.
"""
import sys
import tempfile
import time
from importlib.machinery import SourceFileLoader
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
app = SourceFileLoader("nss_app", str(APP / "netdoi_super_save.pyw")).load_module()
TMP = Path(tempfile.mkdtemp(prefix="nss_tunnel_err_"))
failed = []
shown = []


def check(label, ok, extra=""):
    print("PASS" if ok else "FAIL", label, extra)
    if not ok:
        failed.append(label)


def wait_status(want, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline and app.tunnel.status != want:
        time.sleep(0.2)
    return app.tunnel.status == want


app.show_error = lambda text, title="": shown.append(text)
app.refresh_config()
app.Handler.config = dict(app.Handler.config, tunnel_port=8798)
app.TUNNEL_DNS_SECONDS = 2  # the fake URLs below never resolve

# ---- DNS check asks Cloudflare's nameservers directly
t0 = time.monotonic()
check("dns: unknown host -> gives up at the limit", app.wait_for_dns("nss-no-such-host-e2e8.trycloudflare.com", 3) is False
      and 2.5 < time.monotonic() - t0 < 12, round(time.monotonic() - t0, 1))
check("dns: existing name answers", app.wait_for_dns("trycloudflare.com", 5) is True)

# ---- cloudflared missing
real_find = app.find_cloudflared
app.find_cloudflared = lambda: None
app.tunnel.start()
check("missing -> error status", app.tunnel.status == "error" and "setup.bat" in app.tunnel.menu_text(),
      app.tunnel.menu_text())
check("missing -> box tells how to install", shown and "winget install Cloudflare.cloudflared" in shown[-1])
check("missing -> guest port closed", app.tunnel.server is None)

# ---- cloudflared fails right away: box shows its ERR line
fail_bat = TMP / "fail.bat"
fail_bat.write_text("@echo 2026-12-14T03:00:00Z ERR failed to request quick Tunnel: 429 Too Many Requests 1>&2\r\n"
                    "@exit /b 1\r\n", encoding="ascii")
app.find_cloudflared = lambda: str(fail_bat)
shown.clear()
app.tunnel.start()
check("exit -> error status after retries", wait_status("error", 30), app.tunnel.status)
time.sleep(0.5)
check("exit -> box has cloudflared's error", shown and "429 Too Many Requests" in shown[-1], shown[-1:] or "")
check("exit -> guest port closed", app.tunnel.server is None and app.tunnel.proc is None)
check("exit -> tried 3 times, one box", app.tunnel.attempt == app.TUNNEL_ATTEMPTS and len(shown) == 1,
      (app.tunnel.attempt, len(shown)))

# ---- fails once, then works: no box, tunnel comes up
flaky_bat = TMP / "flaky.bat"
flag = TMP / "flaky.flag"
flaky_bat.write_text(f'@if not exist "{flag}" (echo x> "{flag}" & echo 2026-12-14T03:00:00Z ERR failed to parse quick Tunnel ID 1>&2 & exit /b 1)\r\n'
                     "@echo https://fake-ok-test.trycloudflare.com 1>&2\r\n@ping -n 20 127.0.0.1 >nul\r\n", encoding="ascii")
app.find_cloudflared = lambda: str(flaky_bat)
shown.clear()
app.TUNNEL_DNS_SECONDS = 4
app.tunnel.start()
deadline = time.time() + 15
while time.time() < deadline and not app.tunnel.url:
    time.sleep(0.1)
check("url known but DNS not ready -> no link yet", app.tunnel.url and app.tunnel.status == "starting"
      and app.tunnel.link is None and "รอ" in app.tunnel.menu_text(), app.tunnel.menu_text())
check("flaky -> retried and up", wait_status("on", 20) and app.tunnel.attempt == 2, (app.tunnel.status, app.tunnel.attempt))
check("link once up", bool(app.tunnel.link))
app.TUNNEL_DNS_SECONDS = 2
check("flaky -> no box", not shown, shown)
app.tunnel.stop()

# ---- cloudflared never prints a URL: timeout
hang_bat = TMP / "hang.bat"
hang_bat.write_text("@ping -n 30 127.0.0.1 >nul\r\n", encoding="ascii")
app.find_cloudflared = lambda: str(hang_bat)
app.TUNNEL_START_SECONDS = 3
shown.clear()
app.tunnel.start()
check("hang -> starting first", app.tunnel.status == "starting")
check("hang -> timeout error", wait_status("error", 15), app.tunnel.status)
time.sleep(0.5)
check("hang -> box explains blocked network", shown and "45 วินาที" in shown[-1] or "firewall" in (shown[-1] if shown else ""))
check("hang -> only one box", len(shown) == 1, len(shown))
check("hang -> cleaned up", app.tunnel.server is None and app.tunnel.proc is None)

# ---- app process killed hard while the tunnel runs: cloudflared must not stay behind
child_py = TMP / "child.py"
child_py.write_text(
    "import sys, time\nfrom importlib.machinery import SourceFileLoader\n"
    f"app = SourceFileLoader('nss_child', {str(APP / 'netdoi_super_save.pyw')!r}).load_module()\n"
    "app.refresh_config()\napp.Handler.config = dict(app.Handler.config, tunnel_port=8797)\n"
    f"app.find_cloudflared = lambda: {str(hang_bat)!r}\napp.TUNNEL_START_SECONDS = 120\n"
    "app.tunnel.start()\nprint(app.tunnel.proc.pid, flush=True)\ntime.sleep(120)\n", encoding="utf-8")
hang_bat.write_text("@ping -n 120 127.0.0.1 >nul\r\n", encoding="ascii")
import subprocess
child = subprocess.Popen([sys.executable, str(child_py)], stdout=subprocess.PIPE, text=True)
fake_pid = int(child.stdout.readline())


def alive(pid):
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
    return str(pid) in out


check("child's fake cloudflared runs", alive(fake_pid))
child.kill()  # TerminateProcess: no cleanup code runs in the child
child.wait()
deadline = time.time() + 5
while time.time() < deadline and alive(fake_pid):
    time.sleep(0.2)
check("killed app -> its cloudflared is gone too", not alive(fake_pid), fake_pid)
if alive(fake_pid):
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(fake_pid)], capture_output=True)

# ---- after an error the next start works (real cloudflared if installed)
app.find_cloudflared = real_find
if real_find():
    shown.clear()
    app.TUNNEL_START_SECONDS = 45
    app.TUNNEL_DNS_SECONDS = 30
    app.tunnel.start()
    check("start after error works", wait_status("on", 90), app.tunnel.error)
    app.tunnel.stop()
    check("no box on success", not shown, shown)

print()
print("FAILED:", failed if failed else "none")
sys.exit(1 if failed else 0)
