# Problems found on the test machine

Written on the TEST machine (Dell). Code is fixed only on the dev machine ("This PC").
Newest first. One entry per problem:

```
## YYYY-MM-DD HH:MM — short title
- Version: (tray line "เวอร์ชัน ...")
- What I did:
- What happened (exact error text / box text):
- Log lines (tray > ดู log, last lines):
- Status: open
```

The dev machine changes "Status: open" to "fixed in vX.Y.Z" when a release fixes it.

## 2026-12-14 12:05 — tests/e2e7.py fails on any clone once a release tag exists
- Version: v1.0.0
- What I did: ran `python tests/e2e7.py`.
- What happened: `FAIL no tags -> nothing to do ล่าสุดแล้ว`, then `RuntimeError: ... fatal: tag 'v1.0.0' already exists`. The test assumes the cloned repo has no tags. On a `git clone --no-tags` copy all checks pass, so the updater itself looks fine.
- Status: fixed in v1.0.1 (test fixture deletes the temp remote's tags)

## 2026-12-14 12:05 — new tunnel address took 73 s to resolve on Dell; live tests give up too early
- Version: v1.0.0
- What I did: ran `e2e5.py --live` and `e2e6.py --live`, then timed one new quick tunnel from Dell.
- What happened: `FAIL login page through tunnel` / `FAIL live one-tap cookie`, `getaddrinfo failed`. The new hostname answered after 73 s (one sample, polled every 3 s from the moment the tunnel was up; Windows caches "not found" DNS answers, which may inflate it). With the DNS retry raised from 20 to 60 tries (temporary copy) both pass: 39/39 and 33/33.
- To check: the app shows the QR / copies the link as soon as cloudflared prints the URL, so a link opened right away may fail. Measured only from this PC. In the app log the first guest login from a public IP came 96 s after "tunnel up"; the log does not show whether earlier tries failed.
- Status: fixed in v1.0.1 (cause: 60 s negative DNS cache after an early lookup; the app now shows the link only after Cloudflare's nameservers answer)

## 2026-12-14 12:05 — a failed live test leaves cloudflared running
- Version: v1.0.0
- What I did: the two failing live runs above.
- What happened: the test raised before `app.tunnel.stop()`, so two `cloudflared.exe ... --url http://127.0.0.1:8799` processes stayed after Python exited. Stopped by hand.
- To check (not tested): the app itself may leave cloudflared running the same way if pythonw is killed or crashes while the tunnel is open.
- Status: fixed in v1.0.1 (cloudflared runs in a kill-on-close job object; live tests stop the tunnel at exit)

## 2026-12-14 — "open to outside" did nothing on Dell
- Version: 0d8f582 (before releases)
- What happened: no box, no link; cause: cloudflared was not installed.
- Status: fixed in v1.0.0 (error box with cause + fix; Dell installed cloudflared via winget)
