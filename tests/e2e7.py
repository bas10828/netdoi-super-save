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
    # The real repo has release tags; the test starts from "no release yet".
    for tag in git(remote, "tag", "-l").split():
        git(remote, "tag", "-d", tag)
    git(TMP, "clone", "-q", str(remote), str(clone))
    git(TMP, "clone", "-q", str(remote), str(dev))
    good_pyw = (APP / "netdoi_super_save.pyw").read_text(encoding="utf-8")
    app = SourceFileLoader("nss_app", str(APP / "netdoi_super_save.pyw")).load_module()
    up = app.Updater(clone, dev=False)

    def release(tag, note, files=None):
        if files:
            push_change(f"Test: {tag}", files)
        git(dev, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "tag", "-a", tag, "-m", note)
        git(dev, "push", "-q", "origin", tag)
        return git(dev, "rev-parse", tag + "^{commit}")

    def head():
        return git(clone, "rev-parse", "HEAD")

    # ---- no release yet
    check("no tags -> nothing to do", up.check() is False and up.status == "ยังไม่มีเวอร์ชันที่ปล่อย", up.status)

    # ---- first release on the commit this clone already has
    release("v1.0.0", "เวอร์ชันแรก")
    check("same commit as release -> latest", up.check() is False and up.status == "ล่าสุดแล้ว", up.status)
    check("version shows tag", up.version == "v1.0.0", up.version)

    # ---- pushes to main without a tag reach nobody
    push_change("Test: work in progress", {"README.md": "wip\n", "netdoi_super_save.pyw": good_pyw})
    check("untagged push not offered", up.check() is False and up.status == "ล่าสุดแล้ว", up.status)

    # ---- a release is offered with its note, then applied (detached on the tag)
    target = release("v1.1.0", "เพิ่มปุ่มใหม่\nแก้ error ตอนเปิดลิงก์คนนอก")
    check("new release offered", up.check() is True and up.latest == "v1.1.0", (up.latest, up.status))
    check("release note shown", up.notes and up.notes[0][0] == "v1.1.0" and "เพิ่มปุ่มใหม่" in up.notes[0][1], up.notes)
    check("button names the version", up.button_text() == "อัปเดตเป็น v1.1.0")
    up.apply()
    check("moved to the release", head() == target and up.version == "v1.1.0", up.version)
    check("latest after update", up.check() is False and up.status == "ล่าสุดแล้ว")

    # ---- two releases at once: both notes, newest first
    release("v1.1.1", "แก้บั๊กเล็ก", {"README.md": "1.1.1\n"})
    target = release("v1.2.0", "ของใหม่ 1.2", {"README.md": "1.2.0\n"})
    up.check()
    check("notes for every newer release", [t for t, _ in up.notes] == ["v1.2.0", "v1.1.1"], up.notes)

    # ---- edited program file: stashed silently, update goes ahead
    (clone / "README.md").write_text("local edit\n", encoding="utf-8")
    (clone / "notes-local.txt").write_text("untracked is fine", encoding="utf-8")
    check("edited file still offered", up.check() is True and up.edited == ["README.md"], up.edited)
    up.apply()
    check("edited file -> updated anyway", head() == target)
    check("edit kept in git stash", "auto-stash before v1.2.0" in git(clone, "stash", "list"))
    check("untracked file kept", (clone / "notes-local.txt").exists())

    # ---- broken release -> roll back
    before = head()
    release("v1.3.0", "พัง", {"netdoi_super_save.pyw": good_pyw + "\ndef oops(:\n"})
    up.check()
    try:
        up.apply()
        raised = False
    except app.UpdateError:
        raised = True
    check("syntax error -> rollback", raised and head() == before and "ใช้ตัวเดิมต่อ" in up.status, up.status)
    check("rolled-back file is the old one", "def oops(" not in (clone / "netdoi_super_save.pyw").read_text(encoding="utf-8"))

    # ---- requirements: changed and installable -> pip runs; impossible -> roll back
    reqs = (APP / "requirements.txt").read_text(encoding="utf-8")
    target = release("v1.3.1", "แก้", {"netdoi_super_save.pyw": good_pyw, "requirements.txt": reqs + "# touched\n"})
    up.check()
    up.apply(python_exe=sys.executable)
    check("requirements change installs", head() == target)
    before = head()
    release("v1.3.2", "package พัง", {"requirements.txt": reqs + "netdoi-no-such-package-xyz==9.9.9\n"})
    up.check()
    try:
        up.apply(python_exe=sys.executable)
        raised = False
    except app.UpdateError:
        raised = True
    check("pip failure -> rollback", raised and head() == before)

    # ---- a machine ahead of the newest release is never moved back
    release("v1.3.3", "ok", {"requirements.txt": reqs})
    push_change("Test: newer than any release", {"README.md": "ahead\n"})
    git(clone, "fetch", "-q", "origin")
    git(clone, "checkout", "-q", "--force", "origin/main")
    check("ahead of release -> not downgraded", up.check() is False and up.status == "ล่าสุดแล้ว", up.status)

    # ---- unpushed work on this machine (another dev PC) is never moved away from
    release("v1.3.4", "ok", {"README.md": "1.3.4\n"})
    (clone / "mine.txt").write_text("x", encoding="utf-8")
    git(clone, "add", "mine.txt")
    git(clone, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "my work")
    mine = head()
    check("unpushed commit -> refuse", up.check() is False and up.unpushed == 1 and "ยังไม่ push" in up.status, up.status)
    check("unpushed commit untouched", head() == mine)

    # ---- the dev machine never updates
    dev_up = app.Updater(clone, dev=True)
    check("dev machine -> no update", dev_up.check() is False and "เครื่องพัฒนา" in dev_up.status, dev_up.status)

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
