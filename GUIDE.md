# Owner's Running Guide (v5.6)

## Colored post buttons (v5.2)
- The DOWNLOAD button is green automatically after this deploy.
- Add an extra button beside it:
  `/addbuttontopost BACKUP - https://t.me/yourbackupchannel - red`
  (first extra = beside DOWNLOAD; the next ones stack full-width below).
- Manage: `/listpostbuttons` · `/removebuttonfrompost <i>` · `/clearpostbuttons`.

## Shortener rotation (v5.1, guided setup in v5.6)
- `/shorteners` — list the rotation (index · title · ACTIVE/PAUSED · api host ·
  redirect hosts).
- Add one (v5.6): send `/addshortener` with **no arguments** and answer the
  three prompts:
  1. **domain** — `vplink.in`, `arolinks.com`, `liteshort.com`, … (adds `/api`)
     or the **full endpoint** if the service gives you one, e.g.
     `https://shortner-security.onrender.com/api/shorten/compat`
  2. **API key** — the token that service issued you (never echoed back)
  3. **title** — the label `/shorteners` shows, e.g. `Vplink Main`
  The bot then mints ONE real test link. If that fails, nothing is saved and
  you stay on the key step to re-send it (the provider's own error is shown).
  `/cancel` ends the setup at any point.
- Add one (one-line form, still supported):
  `/addshortener arolinks | https://arolinks.com/api?api=KEY&url= | links.arolinks.com`
  (3rd part = extra redirect hosts, comma/space separated).
- Why the endpoint step accepts a full URL: every family shortener answers
  `GET https://<host>/api?api=KEY&url=<dest>` with
  `{"status":"success","shortenedUrl":"…"}`. The bot builds exactly that
  from domain + key, and keeps an endpoint's path when you paste one, so a
  protection service exposing the family-compatible route (a LinkProtect-style
  `/api/shorten/compat?api=…&url=…`) is used like any other shortener.
- Remove one: `/delshortener 1` or `/delshortener arolinks`
  (every provider can be removed, including vplink).
- Pause / resume: `/pause <title|index>` · `/resume <title|index>`.
- Users cycle: solve → next shortener → … → wraps to the first active one. The
  pointer is per-user, DB-stored, and does NOT reset at the 4 AM token expiry.
- Add/remove auto-pushes all provider hosts to the worker allowlist; verify
  with `/linkguard refhosts`.
- Provider API keys are stored exactly as before (plaintext in the provider
  settings JSON); they are never shown by `/shorteners` or in the wizard.

## Daily / weekly checks
- `/linkguard health` — worker alive. If not, the gate silently fails open
  (users get the old direct-VPLINK flow), so nothing breaks — but fix it.
- `/linkguard logs 10` — scan for `finish_denied` bursts (scraper probes)
  and any `honeypot_hit` (someone is probing your slugs).

## When you add or change a shortener (vplink -> gplinks / arolinks / ...)
1. `/addshortener` — guided: domain → API key → title (v5.6). The test call
   also records the host the minted link lives on, which is what LinkGuard's
   finish2 needs; all provider hosts are pushed to the worker automatically.
   (The old `/shortenerapi <template ending in url=>` still edits vplink.)
2. If that shortener redirects from a DIFFERENT host again later, allow it:
   `/linkguard addrefhost links.arolinks.com`
3. `/linkguard refhosts` — confirm auto + manual + live lists agree.

## Monthly housekeeping
- Re-mint decoys: `/linkguard honeypot 10`.
- Prune old logs in the D1 console:
  `DELETE FROM logs WHERE created_at < strftime('%s','now') - 2592000;`

## If users report gate problems
1. `/linkguard off` — instant rollback to pre-v5 behaviour.
2. `/linkguard health`; check Turnstile keys + D1 binding in the worker.
3. Render logs for lines containing `linkguard`.

## Deploy ritual
- Drag-and-drop the changed files from the release zip (paths preserved),
  redeploy Render. Never commit `.env`.
