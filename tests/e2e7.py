"""Tests for the tray "update" button: git fast-forward, refusals, rollback, and restart.

Everything happens in a temp folder: a bare "GitHub" repo cloned from this repo, an app
clone that gets updated, and a dev clone that pushes new commits. The live app and this
repo are not touched. The restart test starts a copy of the app on port 8777 and kills it.
"""
import json
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from importlib.machinery import SourceFileLoader
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="nss_update_"))
failed = []


def check(label, ok, extra=""):
    print("PASS" if ok else "FAIL", label, extra)
    if not ok:
        failed.append(label)


def git(cwd, *args):
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(f"git {args}: {done.stderr}")
    return done.stdout.strip()


def push_change(message, files):
    for name, text in files.items():
        (dev / name).write_text(text, encoding="utf-8")
    git(dev, "add", "-A")
    git(dev, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", message)
    git(dev, "push", "-q", "origin", "HEAD:main")
    return git(dev, "rev-parse", "HEAD")


def port_open(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def listening_pid(port):
    out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True).stdout
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(f":{port}") and parts[3] == "LISTENING":
            return int(parts[4])
    return None


remote, clone, dev = TMP / "remote.git", TMP / "app", TMP / "dev"
try:
    git(TMP, "clone", "-q", "--bare", "-b", "main", str(APP), str(remote))
    git(TMP, "clone", "-q", str(remote), str(clone))
    git(TMP, "clone", "-q", str(remote), str(dev))
    good_pyw = (APP / "netdoi_super_save.pyw").read_text(encoding="utf-8")
    app = SourceFileLoader("nss_app", str(APP / "netdoi_super_save.pyw")).load_module()
    up = app.Updater(clone)

    # ---- nothing new
    check("up to date -> no update", up.check() is False and up.status == "ล่าสุดแล้ว", up.status)
    check("version is short sha", re.fullmatch(r"[0-9a-f]{7,}", up.version or "") is not None, up.version)

    # ---- one new commit: check lists it, apply fast-forwards
    head = push_change("Test: new idea", {"README.md": "updated\n", "netdoi_super_save.pyw": good_pyw})
    check("new commit found", up.check() is True and up.behind == 1 and up.subjects == ["Test: new idea"],
          (up.behind, up.subjects))
    up.apply()
    check("fast-forwarded to GitHub", git(clone, "rev-parse", "HEAD") == head)
    check("status after update", "อัปเดตแล้ว" in up.status, up.status)
    check("latest after update", up.check() is False and up.status == "ล่าสุดแล้ว")

    # ---- dev machine: edited tracked file or local commit -> refuse
    push_change("Test: second", {"README.md": "second\n"})
    (clone / "README.md").write_text("local edit\n", encoding="utf-8")
    check("edited tracked file -> no direct update", up.check() is False and "ถูกแก้" in up.status
          and up.edited == ["README.md"] and up.ahead == 0, (up.status, up.edited))
    up.stash_edits()
    check("stash clears the edit", up.check() is True and up.edited == [])
    check("edit kept in git stash", "auto-stash" in git(clone, "stash", "list"))
    git(clone, "stash", "pop")
    check("stash pop brings it back", (clone / "README.md").read_text(encoding="utf-8") == "local edit\n")
    git(clone, "checkout", "--", "README.md")
    (clone / "notes-local.txt").write_text("untracked is fine", encoding="utf-8")
    check("untracked file does not block", up.check() is True)
    (clone / "local.txt").write_text("x", encoding="utf-8")
    git(clone, "add", "local.txt")
    git(clone, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "local work")
    check("local commit -> refuse", up.check() is False and "ยังไม่ push" in up.status and up.ahead == 1, up.status)
    git(clone, "reset", "-q", "--hard", "HEAD~1")
    up.check()
    up.apply()
    check("untracked file kept after update", (clone / "notes-local.txt").exists())

    # ---- broken new version -> roll back
    before = git(clone, "rev-parse", "HEAD")
    push_change("Test: broken", {"netdoi_super_save.pyw": good_pyw + "\ndef oops(:\n"})
    check("broken version offered", up.check() is True)
    try:
        up.apply()
        raised = False
    except app.UpdateError:
        raised = True
    check("syntax error -> rollback", raised and git(clone, "rev-parse", "HEAD") == before
          and "ใช้ตัวเดิมต่อ" in up.status, up.status)
    check("rolled-back file is the old one", "def oops(" not in (clone / "netdoi_super_save.pyw").read_text(encoding="utf-8"))

    # ---- requirements: changed and installable -> pip runs; impossible -> roll back
    reqs = (APP / "requirements.txt").read_text(encoding="utf-8")
    push_change("Test: fix + reqs", {"netdoi_super_save.pyw": good_pyw, "requirements.txt": reqs + "# touched\n"})
    up.check()
    up.apply(python_exe=sys.executable)
    check("requirements change installs", git(clone, "rev-parse", "HEAD") == git(dev, "rev-parse", "HEAD"))
    before = git(clone, "rev-parse", "HEAD")
    push_change("Test: bad package", {"requirements.txt": reqs + "netdoi-no-such-package-xyz==9.9.9\n"})
    up.check()
    try:
        up.apply(python_exe=sys.executable)
        raised = False
    except app.UpdateError:
        raised = True
    check("pip failure -> rollback", raised and git(clone, "rev-parse", "HEAD") == before)

    # ---- not a git clone
    plain = TMP / "plain"
    plain.mkdir()
    plain_updater = app.Updater(plain)
    check("no .git -> clear message", plain_updater.check() is False and "git clone" in plain_updater.status,
          plain_updater.status)

    # ---- restart: old copy frees the port, new copy starts and listens
    if port_open(8777):
        check("port 8777 free for restart test", False)
    else:
        copy = TMP / "restart"
        (copy / "web").mkdir(parents=True)
        shutil.copy(APP / "netdoi_super_save.pyw", copy / "netdoi_super_save.pyw")
        (copy / "config.json").write_text(json.dumps({"port": 8777, "share_dir": str(TMP / "share")}), encoding="utf-8")
        mod = SourceFileLoader("nss_restart", str(copy / "netdoi_super_save.pyw")).load_module()
        mod.refresh_config()
        server = mod.Server(("0.0.0.0", 8777), mod.Handler)
        import threading
        threading.Thread(target=server.serve_forever, daemon=True).start()
        mod.main_server = server
        old_pid = listening_pid(8777)
        mod.restart_app()
        new_pid = None
        for _ in range(60):
            time.sleep(0.5)
            new_pid = listening_pid(8777)
            if new_pid and new_pid != old_pid:
                break
        check("restart: new process listens on the port", bool(new_pid) and new_pid != old_pid, (old_pid, new_pid))
        log = (copy / "netdoi_super_save.log")
        check("restart: new copy logged start", log.exists() and "listening on port 8777" in log.read_text(encoding="utf-8"))
        if new_pid and new_pid != old_pid:
            subprocess.run(["taskkill", "/PID", str(new_pid), "/F"], capture_output=True)
finally:
    time.sleep(1)
    shutil.rmtree(TMP, ignore_errors=True)

print()
print("FAILED:", failed if failed else "none")
sys.exit(1 if failed else 0)
