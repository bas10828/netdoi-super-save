# Netdoi super Save — notes

User rule: notes/memory about this program live in this folder (not in the global memory dir).

## Which machine am I on? (read first)
- **This PC** (user `This PC`, `config.json` has `"dev_machine": true`) = the only DEV machine: code changes, tests, releases.
- **Dell** = TEST machine. Do NOT change code or CLAUDE.md there. Only report problems in `ISSUES.md` (newest first, template at the top), then push just that file:
  `git checkout main` → `git pull --ff-only` → edit ISSUES.md → `git add ISSUES.md` → `git commit -m "Issue: <title>"` → `git push origin main`.
  Afterwards the tray update button still works (a newer release tag moves the machine to it).
- On the dev machine: `git pull` before starting work, read ISSUES.md for open problems, mark them "fixed in vX.Y.Z" when released.

### Message to Claude on Dell (from the dev machine, 2026-12-14) — do this once
1. Dell is now the TEST machine. Do not edit code, tests or CLAUDE.md here, and do not push anything except ISSUES.md.
2. Get v1.0.0: tray > "อัปเดตโปรแกรม" (old updater ff-pulls main). If no yes/no box appears: in the app folder run `git stash` (keeps any local edits) then `git pull --ff-only`, then double-click setup.bat.
3. Check: tray line reads "เวอร์ชัน v1.0.0 · ล่าสุดแล้ว"; pressing the update button answers with a box.
4. Test on Dell and report each problem in ISSUES.md (template at its top), then push only that file (steps above):
   - outside link: "copy ลิงก์ส่งให้คนข้างนอก (วางใน LINE ได้)" → open from a phone on 4G/LINE → upload a big file (>100 MB) and a photo; download one back
   - error boxes: anything that pops up, copy its text
   - phone on the same Wi-Fi: browse, upload, text panel, screen capture
5. Later releases arrive through the tray button ("อัปเดตเป็น vX.Y.Z"). After the button has moved Dell to a tag, HEAD is detached: run `git checkout main` + `git pull --ff-only` before writing ISSUES.md.

## What it is
- Python stdlib HTTP server + pystray tray icon: `netdoi_super_save.pyw`, run by `pythonw.exe` (Python 3.12). Web UI in `web/` (index.html, app.js, app.css, login.html, manifest.webmanifest) — part of the app, served from disk per request (UI edits need no restart; .pyw edits do).
- Phone (Android, same Wi-Fi) opens `http://<PC LAN IP>:8765` (tray → แสดง QR code) → PIN → file manager for the shared folder.
- Autostart: `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Netdoi super Save.lnk`.
- Moved here from `D:\THEKKBox\si\claude\netdoi-super-save` on 2026-11-27.

## Config (`config.json`)
- `pin`, `port` (8765), `secret` (HMAC key for session cookie), `share_dir` (default `C:\Users\Dell\Desktop\Netdoi Share`).
- Reloaded on each request when mtime changes: new PIN works without restart, old cookies invalid. Port change needs restart.

## Features (v3 "file manager", 2026-11-27)
- Browse share_dir + subfolders (hash route `#/a/b`), breadcrumbs, folders first, list/grid view, sort (date/name/size), kind filter chips, recursive name search (`/api/search`, max 300 results / 4 s).
- Thumbnails (jpg/png/gif/webp/bmp/tif + PDF page 1) via Pillow/PyMuPDF, in-memory LRU 600, 2 concurrent.
- Preview: image (inline), video/audio (inline + HTTP Range/206 for seeking), PDF (server renders pages to JPEG via PyMuPDF — Android Chrome can't show PDF inline), text (UTF-8 → cp874 fallback, 512 KB cap), others = info card + download. Swipe/arrows between files.
- Select: tap thumbnail or long-press; selection bar shows count + size (+N โฟลเดอร์); 1 file = direct download, else zip. Folder row zip button + "โหลดทั้งโฟลเดอร์".
- Zip: POST `/api/zip` {dir, names} → token (15 min) → GET `/zip/<token>` streamed ZIP_STORED, UTF-8 names, locked files skipped.
- Upload to current folder, per-file progress, cancel. Same name → `name (1).ext`.
- Android back closes preview/selection first (history layers), then goes up a folder.
- Screen capture: labeled pill "ภาพจอคอม" in header → modal with big "บันทึกภาพจอคอม" + green "เก็บรูปลงโทรศัพท์" (user missed the icon-only version, 2026-11-27).
- Pause sharing (2026-11-27): tray checkbox "หยุดแชร์ชั่วคราว" → `config.json` `"paused": true` (survives restart; editable by hand). While paused every route except static files returns 503 (`web/paused.html` for `/`), incl. login and upload. Tray icon turns grey with red pause badge.
- Text / clipboard (2026-11-27): header pill "ข้อความ" → panel. Phone → PC: POST `/api/clips` stores + sets Windows clipboard (ctypes, CRLF) (+ tray notification only if enabled, see below). PC → phone: button "ดึงข้อความที่ copy ไว้ในคอม" (POST `/api/clips/pull`) or tray "ส่งข้อความที่ copy ไว้ไปโทรศัพท์". History = `clips.json` (last 50, gitignored, user data). Each message has a red "ลบ" button (POST `/api/clips/delete` {id}); header button "ลบทั้งหมด" (tap twice). Page copies via execCommand fallback (navigator.clipboard needs https). Panel polls every 3 s.
- WARNING: share_dir now holds the user's real files. `tests/e2e.py` deletes every file that appears in share root during its run — don't run it while the user is uploading.
- Delete / rename / new folder (2026-11-27): POST `/api/delete` {dir, names} → Recycle Bin via `SHFileOperationW` (FOF_ALLOWUNDO; FOF_WANTNUKEWARNING pops a dialog on the PC if an item is too big for the bin), per-item result `{deleted, failed}` (409 when nothing deleted; locked files fail). POST `/api/rename` {dir, name, new} (409 if target exists; case-only rename ok). POST `/api/mkdir` {dir, name}. New names via `new_name_or_none()` (no `/` `\`, safe_name, not hidden). Share root itself can never be deleted/renamed. UI: selection bar 2nd row = เปลี่ยนชื่อ (1 item) / ลบ (red) / โหลด; chip "โฟลเดอร์ใหม่" next to โหลดทั้งโฟลเดอร์; one `<dialog id=ask>` for confirm + name input (errors shown inside, dialog stays).
- Tray notifications OFF by default (user: too annoying, 2026-11-27). `notify()` only fires when config.json has `"notify": true`.

## Security rules (keep)
- Every path goes through `resolve_rel()`: rejects `..`, `.`, `\`, `:`, NUL, hidden names; `resolve()` must stay inside share_dir. Junctions/symlinks hidden from listing, walk, zip, search.
- Inline only for raster images/video/audio (`INLINE_TYPES`); html/svg/xml etc. always `attachment`. Inline responses get `CSP: sandbox`. Page CSP: script-src 'self'.
- All endpoints except `/`, `/login`, static files need the cookie.
- HTTP only (no TLS); current PIN is weak — user informed.
- Git: public repo https://github.com/bas10828/netdoi-super-save (branch main). `.gitignore` keeps config.json (PIN + secret), log, qr.png, backups, tests/pylib out. Never commit config.json or write the PIN into tracked files.

## Testing
- `tests/e2e.py` (upload/download/dedupe/names/PIN change, 28 checks) + `tests/e2e2.py` (browse, traversal, junction, range, inline policy, thumbs, PDF, cp874, zip, 401 on all endpoints, 71 checks) — both pass 2026-11-27. They run against the live app on 127.0.0.1 and clean up after themselves.
- `tests/e2e3.py` = clips + pause (17 checks, pass 2026-11-27). Overwrites the PC clipboard during the run and restores text only (an image on the clipboard is lost); restores config.json + clips.json. (Tray notifications only if `"notify": true`.)
- `tests/ui_flow.py` = real browser JS path in headless Chrome: file-picker upload into subfolder, row download (Thai name), select 2 → zip, new folder / rename (incl. duplicate-name error) / delete with cancel + confirm, screen capture, text panel; 27 checks pass 2026-11-27. Note: Runtime.evaluate keeps top-level `const` between calls — wrap snippets in `{}`. Uses `tests/pylib` (websocket-client, installed).
- `Server.handle_error` logs unexpected handler exceptions to the log file (pythonw has no stderr).
- `tests/ui_shots.py` = headless Chrome over CDP at 390 px, needs `websocket-client` (`pip install --target tests/pylib websocket-client==1.8.0`) and demo files in share `_demo_ui` (delete after). Claude-in-Chrome extension was not connected.
- `tests/e2e4.py` = delete/rename/mkdir API (41 checks: bad names, traversal, share root, locked file, junction to outside, 401). Deleted test items go to the PC Recycle Bin (tiny, `_e2e4*`).
- Always `compile()` before restart: pythonw hides syntax errors. Restart = kill pythonw with `netdoi_super_save` in cmdline, start the .lnk; check port 8765 + log.
- Backups: `.bak_20261127` (screenshot-only), `.bak_20261127b` (before file manager).
- Deps: Pillow 13, pystray, segno 1.6.6, PyMuPDF (user site-packages, imported lazily as `pymupdf`).

## Status (end of 2nd session 2026-11-27)
- 2026-11-27: pushed to GitHub up to the text-panel delete commit (user said "บันทึก push เลย"). Ask before each future push; never push config.json/clips.json.
- User is already using it for real (phone → PC photo uploads seen in share_dir).
- Backups: `.bak_20261127c` = before pause/clipboard, `.bak_20261127d` = before atomic writes.
- 2026-11-27 afternoon (after a power cut, no damage): config.json/clips.json now written via `write_text_atomic()` (tmp + fsync + os.replace); `*.tmp` gitignored. Pause/clipboard + this committed locally as `e5b1873`, later pushed. Then delete/rename/mkdir + notifications-off + per-message delete, pushed too. Backup `.bak_20261127e` = before delete/rename.
- Run tests with `C:\Users\Dell\AppData\Local\Programs\Python\Python312\python.exe` — plain `python` on PATH is the WindowsApps stub without pystray (e2e3 imports the .pyw).
- Share folder was empty at 16:30 (earlier phone photos gone — user moved them? not confirmed).
- Suggested but not chosen yet: resumable chunked upload for big videos, auto-clean old files, package as .exe (PyInstaller), stronger PIN (shown in tray). Offered: notify only for incoming phone text (not chosen). Skipped on purpose: video thumbnails (ffmpeg), HEIC, HTTPS.
- User feedback: icon-only buttons get missed — use labeled buttons for main actions. Tray toasts are annoying — keep them off. Wants to delete things (text messages one by one) — a list that only grows is a problem.
- User confirmed the clipboard behaviour they need: phone text is set once; next Ctrl+C on PC replaces it (the app never re-sets/locks the clipboard). Keep it that way.
- Tests can leave the test string `S/N ZAT309N118941…` on the PC clipboard; a later phone "pull" then stores it in clips.json (found + removed once, 2026-11-27).

## Setup (2026-11-28)
- `setup.bat` → `scripts\setup.ps1` (moved to scripts\ 2026-12-12: Explorer hides extensions, user double-clicked setup.ps1 → Notepad; `$AppDir` = parent of scripts). ASCII only: PowerShell 5.1 reads BOM-less files as ANSI). Python 3.12 (py -3.12 / known paths, else winget, else python.org 3.12.10 quiet per-user) → pip -r requirements.txt → firewall rule "Netdoi super Save" for pythonw, Private+Domain, via UAC (`-NoFirewall` skips) → warns if network is Public → Startup .lnk → kill + start app, waits for port.
- `uninstall.bat` → `scripts\uninstall.ps1`: stop app → remove Startup .lnk → remove firewall rule (UAC; `-NoFirewall`) → ask y/N: pip uninstall Pillow/pystray/segno/PyMuPDF, delete config/clips/qr/log/tmp (`-NoPrompt` = no to both). Never deletes share_dir, Python, app folder.
- Tested on this PC with `-NoFirewall` (setup pass; uninstall -NoPrompt then setup again pass). Firewall/UAC step and fresh-PC Python install not tested yet.
- Pushed to GitHub as `8bd979f` (user: "push เลย", 2026-11-28).
- Not tested: firewall/UAC step, "y" answers in uninstall, fresh PC without Python. PyMuPDF 2.0 pulls heavy deps (onnxruntime, numpy) — big first install.

## Install on "This PC" (2026-12-12)
- Ran setup.ps1 on this PC (user `This PC`, share `C:\Users\This PC\Desktop\Netdoi Share`). Found bug: fresh install with no config.json never started (`refresh_config()` returns on missing file → "cannot load config.json"). Fixed in `main()`: create config via `load_config()` first. This was why double-clicking setup.bat "didn't work" (it said finished but app never started). setup.ps1 now prints the log tail and fails if the port never opens. Tested double-click path (cmd /c setup.bat) with and without config.json: pass. uninstall.ps1: fixed `$local` list (one file → string, `+=` concatenated paths); tested `-NoFirewall` answering n/n, then setup.bat again: pass. Committed + pushed 2026-12-12.
- Firewall rule present (Private+Domain, this pythonw). Network "Cisco_test" = Private. LAN IPs 192.168.200.26 / 192.168.114.125.

## Cloudflare quick tunnel (built 2026-12-14)
- The user is the ONLY person who uses the app; the tunnel "guest" is the user too (2026-12-14). Declined guest-only-folder isolation. Do not propose multi-user / guest permission features.
- Tray checkbox "เปิดให้คนนอกเข้า (Cloudflare ชั่วคราว)" → `Tunnel.start()`: opens a 2nd listener `127.0.0.1:8766` (`config.json` `tunnel_port` optional, `Server.guest = True`) and runs `cloudflared tunnel --url http://127.0.0.1:8766 --no-autoupdate` (CREATE_NO_WINDOW). URL parsed from stderr (all lines go to the log), then QR (URL + PIN) opens. Tray shows status line, "QR ลิงก์คนนอก + PIN", "copy ลิงก์คนนอก + PIN". Never saved: off after restart. Stopped on exit.
- Guest = which socket the request came in on (not a header). Guest PIN = random 8 digits per tunnel start (memory only); guest cookie = HMAC(secret, "guest:"+pin), Secure, 1 day. LAN PIN/cookie never work on the tunnel and vice versa; stopping the tunnel ends all guest sessions.
- Guests: files only. `/capture` and `/api/clips*` → 403; page gets `<body class="guest">` (CSS hides ข้อความ/จอคอม). Login lock is global for guests: 10 wrong PINs → 10 min. Upload > 95 MB refused in the page (Cloudflare 100 MB limit). Pause covers the guest listener.
- cloudflared found via PATH or `C:\Program Files (x86)\cloudflared\cloudflared.exe` (installed on this PC). setup.ps1 does NOT install it yet (winget package is machine-wide → UAC).
- `tests/e2e5.py` (in-process, no live app needed; `--live` also runs a real tunnel and logs in through it): 34 checks pass 2026-12-14.
- Tray item "แสดง QR ให้คนข้างนอกเข้า (+ PIN)" always visible; starts the tunnel if off. User tested it for real 2026-12-14: works ("perfect").
- One-tap link (2026-12-14): `<url>/k/<guest pin>` logs a guest in (wrong PIN counts as a fail), then 303 to `/`. Guest cookie SameSite=Lax so the cookie survives the first redirect when opened from LINE. Tray "copy ลิงก์ส่งให้คนข้างนอก (วางใน LINE ได้)" always visible, starts the tunnel if off, copies a Thai line + link, menu status says copied. QR also encodes the one-tap link. e2e5 = 39 checks pass (live part uses port 8799).
- Auto-off (2026-12-14): `_idle_watch` closes the tunnel after 30 min without any guest request (never while a guest request is in progress: `Tunnel.busy()` counter, so long downloads are safe) (`config.json` `tunnel_idle_minutes`); menu then says "ปิดเองแล้ว (...)". Status line counts files received from guests ("ได้รับ N ไฟล์").
- Backup before this: `.bak_20261214` (.pyw + web/).
- Tests had hard-coded `D:\THEKKBox\...` paths → now relative to the test file (2026-12-14). `tests/pylib` installed on this PC. ui_flow "list refreshed after delete" can fail once on timing (Recycle Bin slow); rerun passes.

## Round 3 (2026-12-14): resumable upload, PIN, crumb row, setup
- Resumable upload: files > 8 MB go in 8 MB pieces (LAN and tunnel). POST `/api/upload/start` {dir,name,size,key} → {id, received} (same key = same session, resumes; key = dir|name|size|lastModified) → POST `/api/upload/piece?id&offset` (≤16 MB, offset must equal received else 409 {received}) → POST `/api/upload/finish` {id} (409 if short) / `/api/upload/cancel`. Sessions in memory, 24 h; app restart loses them (stale `.upload-*.part` removed at start) → page starts that file again. Page retries 20× with backoff, shows "หลุด กำลังลองใหม่", "ส่งต่อจากเดิม". The 95 MB guest limit in the page is gone. Small files still use the old `/upload`.
- PIN: tray shows LAN URL + PIN, item "สุ่ม PIN มือถือใหม่ (8 หลัก, ต้อง login ใหม่)" (`update_config()`). New installs get 8 digits. Current PIN unchanged until the user clicks.
- Crumb row wraps: path on its own line, folder buttons below (390 px).
- setup.ps1 step 3b: cloudflared via winget (optional, non-fatal, `-NoCloudflared`). Parse-checked in PS 5.1 + 7; winget install path not run (already installed here).
- Tests: `tests/e2e6.py` (pieces, resume, cancel, guest counter, 8-digit PIN; `--live` = 24 MB in 3 pieces through a real tunnel (1.6 s/piece, bytes match), busy tunnel stays open, idle auto-off) 32 pass with --live. Once cloudflared exited with code 1 at start (Cloudflare side, transient); app shows "tunnel หลุด กดเปิดใหม่". e2e.py / e2e3.py not run this session (e2e.py deletes new files in share root). ui_flow now also uploads a 20 MB file through the page (pieces) and waits for the Recycle Bin: 29 pass. e2e2 70, e2e4 41, e2e5 31 (+ live) pass.
- Backup before round 3: `.bak_20261214b` (.pyw + web/).
- Pushed to GitHub 2026-12-14 (up to `9b8aa1e`, user said "push เลย"). Still ask before each future push.

## Self-update = release channel (2026-12-14, user asked for "how world-class apps do it")
- User runs the app on several PCs; ALL are `git clone`s of the GitHub repo. This PC = dev machine: `config.json` `"dev_machine": true` (untracked) → tray "เครื่องพัฒนา (ไม่ใช้ปุ่มอัปเดต)", button explains.
- **Releases are annotated git tags `vX.Y.Z`; the tag message = Thai release note shown to the user.** Pushing main alone reaches NO other PC.
- **Release workflow (ask the user before each push and each release):**
  1. commit + test on this PC
  2. `git tag -a vX.Y.Z -m "<Thai notes, one change per line>"` (semver: patch = fix, minor = new feature)
  3. `git push origin main vX.Y.Z`
  4. other PCs: tray button "อัปเดตเป็น vX.Y.Z" (or wait for the 6-hourly check)
- Updater (`Updater` class): `git fetch --tags --force` → newest `v*` tag (`--sort=-v:refname`) → up to date if that tag is an ancestor of HEAD (never downgrades a machine that is ahead) → yes/no box with notes of every newer tag → stash edited tracked files silently ("netdoi auto-stash before vX", `git stash pop` recovers) → `git checkout --force --detach <tag>` → `compile()` + pip if requirements.txt changed → on failure checkout the old SHA and say "ใช้ตัวเดิมต่อ" → `restart_app(updated=True)` (stop tunnel, close LAN server, detached pythonw `--updated`, tray.stop; new process shows "อัปเดตเสร็จแล้ว ตอนนี้เป็นเวอร์ชัน ...").
- Every click ends in a box (latest / dev / no release / error / busy). Menu item reads "อัปเดตเป็น vX" when one exists. Version line uses `git describe --tags --always`.
- Other PCs end up on a detached HEAD: a manual `git pull` there fails ("not on a branch") — use the button, or `git checkout main` first.
- First-time bootstrap per other PC (old updater can't do tags): `git stash`, `git pull`, double-click setup.bat.
- Skipped on purpose (single user, git clones): .exe installer, code signing, staged rollout, moving config/clips to %APPDATA% (gitignored, never touched by updates).
- `tests/e2e7.py` (temp bare "GitHub" + clones: no release, untagged push not offered, notes for each newer tag, detached move, silent stash, syntax/pip rollback, ahead not downgraded, dev flag, no .git, real restart on 8777): 23 pass. Backups `.bak_20261214c` (before updater), `.bak_20261214e` (before tags).

## Tunnel errors (2026-12-14)
- User: on another PC "open to outside" did not work, and asked for visible errors. Unknown cause there (not seen). Seen here twice: cloudflared exits at start with `failed to parse quick Tunnel ID: invalid UUID length: 0` (Cloudflare side, transient).
- Now: cloudflared exiting before a URL is retried automatically (3 attempts, 3 s apart, menu "ลองครั้งที่ N"); a start with no URL after 45 s is killed. Every final failure pops a topmost MessageBox (`show_error`, own thread) with cause + fix (`TUNNEL_HELP`: missing → setup.bat / winget; port in use; timeout → network/firewall/antivirus; exit → cloudflared's last ERR line). Tray "ดู log (หาสาเหตุ error)" opens the log in Notepad.
- `find_cloudflared()` also searches `%LOCALAPPDATA%\Microsoft\WinGet\Packages\Cloudflare.cloudflared*` (winget install location; pythonw keeps its old PATH).
- 2026-12-14: the Dell PC (Claude Sonnet there) pushed `40c512b` = its own error box for the same problem (`Tunnel.on_error`). Merged here keeping this version (help texts, retry, timeout) plus its rule: a tunnel that drops after the URL was up only changes the menu line, no box. Cause on Dell was "cloudflared not installed"; Dell installed it via winget the same day.
- User decision 2026-12-14: **the Dell PC is the TEST machine** — it only receives releases via the tray button; the user will not commit/push from it again. "This PC" is the only dev machine. (Safety kept anyway: the updater refuses any machine whose HEAD has commits on no remote, besides the `dev_machine` flag.) Test new releases on Dell before relying on them elsewhere.
- `tests/e2e8.py` (fake cloudflared .bat: missing / failing / flaky-then-ok / hanging, + real start after error): 16 pass. Backup `.bak_20261214d`.

## Status (end of session 2026-12-14)
- **v1.0.0 released** (annotated tag on `de759d6`, Thai notes) and pushed with main `27990de` (user: "ได้"). This PC reads "เวอร์ชัน v1.0.0 · เครื่องพัฒนา".
- Dell: not yet on v1.0.0. Told the user to open Claude there and say: "git pull แล้วทำตาม Message to Claude on Dell ใน CLAUDE.md" (or press the tray button). Wait for ISSUES.md reports.
- Next session on this PC: `git pull` → read ISSUES.md → fix → ask → tag next release (v1.0.1 fix / v1.1.0 feature).
- Ideas not chosen yet: video thumbnails (ffmpeg), HEIC preview, auto-clean old share files. User still has the old 6-digit phone PIN (tray button makes an 8-digit one).
- Backups `*.bak_20261214*` + `web.bak_20261214*` can be deleted once v1.0.0 has run fine for a while (gitignored).

## Fixes from Dell's first test report (2026-12-14, for v1.0.1)
- New tunnel link failed for ~73 s on Dell. Cause: trycloudflare.com negative TTL = 60 s; a lookup in the 2–9 s before the name exists makes Windows/router/ISP cache "not found". Measured here: Cloudflare NS answer after 2.2–8.8 s. Fix: after cloudflared prints the URL the status stays "starting" (menu "ได้ลิงก์แล้ว รอให้ใช้ได้จริง") until `wait_for_dns()` gets an answer by raw UDP straight from kevin/marjory.ns.cloudflare.com (no cache touched); max `TUNNEL_DNS_SECONDS` 30, 5 s fixed wait if port 53 is blocked. Only then QR / copy link (`tunnel.link` is None until "on").
- cloudflared outliving the app: every cloudflared goes into a Windows job object with KILL_ON_JOB_CLOSE (`KillOnCloseJob`), so killing/crashing pythonw kills it too. e2e8 kills a child app hard and checks; negative control (job off) left it running.
- e2e7 failed on any clone with tags: fixture now deletes tags in its temp bare remote. e2e5/e2e6 live register `tunnel.stop` with atexit.
- Tests 2026-12-14: e2e5 --live 39, e2e6 --live 33, e2e7 25, e2e8 24 pass. Backup `.bak_20261214f`.

## Open
- Not yet tested on the real Android phone over Wi-Fi (a phone at 192.168.114.113 did send text at 11:31, so LAN access works).
- Video thumbnails: none (no ffmpeg). HEIC: no preview.
