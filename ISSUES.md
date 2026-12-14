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

## 2026-12-14 — "open to outside" did nothing on Dell
- Version: 0d8f582 (before releases)
- What happened: no box, no link; cause: cloudflared was not installed.
- Status: fixed in the next release (error box with cause + fix; Dell installed cloudflared via winget)
