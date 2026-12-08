# Telegram File Bot

An **aiogram 3** (Python) Telegram bot that mirrors a private **Database Channel**
into one or more **Main Channels**, splitting content into **cover posts** and their
attached **PDFs**. Users tap **📥 Get File** on a Main-channel cover post to receive
the cover + its PDFs in a DM, where each PDF has **❤️ Save / 🗑 Remove** buttons.

## What's new in v5.7 — watermarks, day ranges, less baggage
- **Cover watermarks.** `/setwatermark`: send an image or a static sticker,
  pick a position (Top-Left / Top-Right / Bottom-Left / Bottom-Right / Center /
  Custom X/Y), a size (1–100% of the cover width), an opacity (25/50/75/100%
  or Custom) and confirm on a preview rendered over your newest cover.
  Every run adds a NEW watermark. `/listwatermarks` previews and deletes them.
  Posting applies one random watermark per post (0 = untouched); videos and
  the DM copy stay clean. Applied with Pillow (added to requirements.txt).
- **`/verified_users 1d … 7d`** — `1d` is yesterday, `2d` the day before …
  `7d`; optional page number (`/verified_users 2d 2`, 20 users/page). IST days,
  same table as today's overview. Today's view and per-user history unchanged.
- **LinkGuard is removed** — admin commands, bot-side client, the `linkguard/`
  Cloudflare folder and the worker hop in the shortener gate. The gate wraps
  the deep link with the active provider directly again. Old `linkguard_*`
  settings are ignored. See `DELETE_FILES_v57.txt`: those files must be
  deleted on your side, a ZIP cannot do it.
- **`/shortenerapi` is removed** — `/addshortener` replaces it; the legacy
  `shortener_api` setting is still read as a last resort.
- **`/help` reordered and completed** — every registered command is listed,
  grouped by area, and the bot menu matches.

## What's new in v5.6 — guided shortener setup
- `/addshortener` alone now asks **domain → API key → title** and builds the
  API template itself. No pipe separators to remember.
  `/addshortener vplink.in`, send the key, send a title — done.
- A full API endpoint works the same way at step 1, e.g.
  `https://shortner-security.onrender.com/api/shorten/compat`: the path is
  kept and `api=<key>&url=` is appended, so family-compatible protection
  services need no code change.
- One real test link is minted before saving. A bad key is reported with the
  provider's own message and nothing is saved; the key can be re-sent.
- The API key is never echoed back — only a masked form.
- The one-line form `/addshortener title | API | hosts` still works.
- No new env vars, no DB migration, no Worker change.

## What's new in v5.5 — verification insights and gifts
- `/verified_users`: today's overview with working native profile mentions or
  public username profile links (subject to Telegram client/privacy rules).
- `/verified_users 123456789`: a rich table of that user's recorded solves:
  **TIME (IST)** = sent DM time, **SOLVE** = seconds from sent DM to redemption,
  **TYPE** = provider used. Add a page number for older rows, 20 rows per page.
- `/gift 123456789 5 Enjoy`: add five tokens to a registered user's balance and
  send a gift notification. `/gift all 5 Enjoy` includes all registered users.
- `/giftstatus JOB_ID`: inspect the queued broadcast's persisted progress.
- An existing live wallet keeps its expiry; an empty/expired wallet uses the
  normal 4 AM IST reset rule. Gifts do not count as shortener solves.
- Per-solve history starts after deployment. Missing old metadata stays unknown.
  No Cloudflare worker or userbot change; new DB structures initialize themselves.

See `DEPLOYMENT-v55.txt` and `TEST_REPORT-v55.txt` in the changed-files package.

## What's new in v5.4 — provider controls
All shorteners are now removable, including the original vplink.

| Command | Purpose |
|---|---|
| `/shorteners` | List zero-based indices, names, ACTIVE/PAUSED state |
| `/pause vplink` | Stop using vplink for new verifications |
| `/resume vplink` | Include vplink in rotation again |
| `/delshortener vplink` | Remove vplink (or any provider by name/index) |
| `/addshortener name \| API \| hosts` | Add a standard shortener API template |

In the add command, replace the separators with `|`, for example:
`/addshortener arolinks | https://arolinks.com/api?api=YOUR_KEY&url= | links.arolinks.com`

Only active providers rotate. Paused settings survive restart; removal is
persistent. Existing configuration is read automatically and migrated on the
first admin change. Existing wallets are not changed. If none are active,
shortener checks fail open (downloads continue); admins receive a warning.
Already-issued links are not revoked. See `DEPLOYMENT-v54.txt` and
`TEST_REPORT-v54.txt` in the update package. No Cloudflare worker change.

## What's new in v5.2 — colored post buttons
- The main-channel button is now green **⬇️ DOWNLOAD #N** (Bot API `style:
  "success"`). Requires `aiogram>=3.31` (requirements.txt updated).
- Add extra buttons next to it: `/addbuttontopost BACKUP - https://t.me/… - red`.
  The first extra sits BESIDE Download (two half-width buttons); further
  extras stack full-width below. Colors: red · green · blue.
- Admin: `/addbuttontopost` · `/removebuttonfrompost <i>` ·
  `/listpostbuttons` · `/clearpostbuttons`.

## What's new in v5.1 — multi-shortener rotation
- Add more paid shorteners (arolinks, gplinks, …) alongside vplink:
  `/addshortener arolinks | https://arolinks.com/api?api=KEY&url= | links.arolinks.com`.
- Users **rotate**: solve vplink → next gate shows arolinks → next the 3rd
  shortener → wraps back to vplink. The pointer lives per-user in the DB and
  advances on each solve; the 4 AM IST wallet reset does NOT reset it.
- Adding/removing a shortener auto-pushes all its hosts to the LinkGuard
  finish2 referer allowlist. Every failure path still fails open to vplink.
- Admin: `/shorteners` · `/addshortener` · `/delshortener <index|name>`.

## v5.0 — LinkGuard "Three-Door" link security (removed in v5.7)
- Self-hosted **Cloudflare Workers + D1** gate (free tier) in front of the paid
  shortener: every gate button leads to a **Turnstile landing page** (Door 1),
  an **HMAC entry token** (Door 3a), the shortener, and a **guarded exit**
  (Door 3b) back to the bot deep link. Mid-flow URL copying, timer replay and
  direct deep-link hits no longer work.
- **Fail-open everywhere**: worker down/off/unconfigured → the gate behaves
  exactly as v4.x. No new pip deps, no DB migration.
- Admin: `/linkguard` status · on|off · setup · refhosts · addrefhost ·
  delrefhost · revoke · honeypot · decoys · logs · health.
- New `linkguard/` folder: `worker.js`, `schema-fresh.sql`, `DEPLOYMENT.md`,
  `smoke.mjs`. Deploy steps: `linkguard/DEPLOYMENT.md`.

## What's new in v4.3.5
- Shortener flow simplified to the proven pattern: VPLINK wraps the Telegram
  deep-link itself (`t.me/bot?start=verify_TOKEN`) — "GET LINK" opens the bot
  directly. No Render landing page. Tokens stay user-bound + single-use in
  MongoDB (TTL 15 min), so a shared link verifies only its owner.

## What's new in v4.3 — VPLINK shortener gate
- Optional verification gate before file delivery: unverified users get a
  "🔓 Verify & Unlock" button wrapping a per-user VPLINK short link; finishing
  it redirects to Render `/verify` → deep-links back to the bot → one-time
  token (user-bound, 30-min expiry) unlocks for N hours (default 6) and the
  originally tapped file auto-delivers.
- Admins configure everything live: `/shortener on|off|status` ·
  `/shortenerapi` · `/setverifytime` · `/shortenermsg` · `/shortenerbotmsg` ·
  `/verifymsg` · `/shortenerbtn <label> | <url>` · `/clearshortenerbtns`.
- Admins + super-admin bypass the gate; shortener runs before the fsub gate.

## What's new in v4.2
- Parallel file delivery (batches of 3) — multi-file packs arrive ~3x faster.
- 🔄 Refresh on Similar Doujinshi + 60s auto-delete of that card.
- Fsub membership cache (15 min, passes only).
- Customizable /start: `/setstart`, `/setstartphoto`, `/setstartbtn`,
  `/clearstartbtns`, `/previewstart`.
- `/mystats`; `/debug` shows RAM (process + container cgroup).

## What's new in v4.2
- **Parallel file delivery** — attached PDFs now go out in flood-safe batches of 3
  instead of strictly one-by-one; multi-file packs arrive ~3x faster.
- **🔄 Refresh on Similar Doujinshi** — re-rolls the recommendation pool (edits the
  card in place; falls back to replace if too old). The card **auto-deletes after 60s**
  unless the user taps Refresh.
- **Fsub membership cache (15 min)** — verified members skip the per-channel
  `get_chat_member` API calls on repeat deliveries. Only passes are cached, so
  Join → 🔄 Retry still works instantly.
- **Customizable /start** — admins set the welcome text (HTML incl. `<blockquote>`),
  a cover photo, and URL buttons: `/setstart`, `/setstartphoto`, `/setstartbtn`,
  `/clearstartbtns`, `/previewstart`.
- **`/mystats`** — favorites count, this week's fetches + rank, similar-pref state.
- **`/debug` RAM section** — process RSS + Render container cgroup usage/limit.

## ⚠️ Critical: historical posts must be back-filled

The Telegram **Bot API cannot read old channel messages**. It only sees `channel_post`
updates for messages posted **after** the bot became admin. This means:

- `/setcursor <chan> <link>` only tells the bot *from which future message-id to
  start capturing*. It does NOT retroactively pull 1000 old posts.
- To ingest old posts, use **`/import <from> <to>`** in the bot's DM. The bot forwards
  each old message to your DM briefly, classifies it (cover vs PDF), stores it, then
  deletes the forwarded copy from your DM.
- For very large history (>500), split into ranges: `/import 1 500`, `/import 501 1000`, etc.
- Bot must be **admin** in the Database Channel for forward/copy to work.

## Stack
- Python 3.12 / 3.13 · aiogram 3.13.1 · aiohttp · pymongo (MongoDB Atlas) · libsql (Turso, dormant fallback) · telethon (userbot)
- Webhook mode (Render) with an in-process IST scheduler

## What the bot does
1. Watches registered **database** channels.
2. **Cover** (photo/video/text/non-PDF doc) starts a group and gets `#N` (line 2 below title). Numbering is **permanent**.
3. **PDFs** between one cover and the next belong to that cover.
4. Main-channel cover caption:
   ```
   <title>
   #N
   <rest>
   <postcaption extra>   (if /postcaption is set)
   ```
   with a single **📥 Get File #N** button.
5. DM delivery = cover + each PDF (PDFs get ❤️ Save / 🗑 Remove + `filecaption` extra).
6. `/protect 1` forces `protect_content` on ALL sends.

## Commands

`/help` in the bot is the authoritative list (v5.7 lists every registered
command, grouped). The main ones:

**Users:** `/start /help /whoami /favs /rfavs /mystats /leaderboard
/similar on|off /browse`

**Admin:** `/addchannel /removechannel /listchannels /setlog /setcursor`,
`/queue /queueinfo /peek /setschedule /dripnow /repost /deletepost`,
`/setwatermark /listwatermarks`, `/shortener /shorteners /addshortener`,
`/verified_users [1d–7d] [page]`, `/gift /giftstatus`, `/backup*`,
`/fsub*`, `/setstart*`, `/debug /stats`.

## Deployment (Render free tier)

### 1. Create Turso database
```bash
turso db create telegram-bot
turso db tokens create telegram-bot        # -> TURSO_AUTH_TOKEN
turso db show telegram-bot --url           # -> TURSO_DATABASE_URL (libsql://…)
```

### 2. Push to GitHub (private)
Do NOT commit `.env`.

### 3. Deploy on Render
- New → **Web Service** → connect the repo
- Build: `pip install -r requirements.txt`
- Start: `python -m app.main`
- Health: `/health`
- Plan: **Free**

### 4. Env vars
`BOT_TOKEN`, `BASE_WEBHOOK_URL` (https://your-bot.onrender.com), `WEBHOOK_SECRET`,
`TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`, `START_MESSAGE_ID` (0), `SUPER_ADMIN_ID`.

### 5. Keep alive
Ping `/health` every ~10 min (cron-job.org / UptimeRobot).

### 6. First-run workflow (in bot DM)
```
/start                                              # become super-admin
/addchannel -1002298797194 database
/addchannel -1003796521529 main
/import 1 200                                       # backfill FIRST 200 old posts
/queueinfo                                          # should now show pending covers
/setschedule 07:00,19:00 15                         # IST slots
/dripnow                                            # test one immediate post
```

Then, for ongoing new posts sent to the DB channel, the webhook auto-captures them.
Use `/setcursor <db_chat_id> <link>` if you want to skip forward.

## Local run
```bash
pip install -r requirements.txt
cp .env.example .env      # fill it in
python -m app.main        # polling if BASE_WEBHOOK_URL empty
```
