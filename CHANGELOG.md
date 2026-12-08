## v5.7 — cover watermarks, /verified_users day ranges, LinkGuard removed (2026-12-08)
- **Watermarks.** `/setwatermark` is a one-command, five-step wizard: send an
  image or a static sticker → position (Top-Left / Top-Right / Bottom-Left /
  Bottom-Right / Center / Custom X/Y) → size 1–100% of the cover width →
  opacity 25/50/75/100% or Custom 1–100 → preview on the newest published
  cover with **Save / Start Over / Cancel**. Every run inserts a NEW watermark;
  an existing one is never replaced. Presets anchor the watermark's matching
  corner 2% inside the cover edge; Custom X/Y is the watermark's top-left
  corner as a percentage of the cover, clamped so it cannot leave the picture.
  The wizard is admin-only, its state lives in MemoryStorage and expires after
  15 minutes; the shared `/cancel` ends it.
- **`/listwatermarks`** lists every watermark with its X/Y position, size and
  opacity, each with **👁 Preview** (rendered on the newest cover) and
  **🗑 Delete** (with an explicit confirmation).
- **Posting.** `publish_cover_to_mains()` now picks one random watermark per
  post before sending: 0 saved = post as-is, 1 = apply it, 2+ = random one.
  Pillow applies it to photo covers only — video covers, and the cover copy
  delivered in a user's DM, are never watermarked. Any download/render error
  fails open and posts the original cover. Watermarked sends keep the caption,
  buttons, `protect_content` and `has_spoiler` of the normal path, and the
  watermarked upload is not cached as the cover's `file_id`.
- Storage is dual-backend and auto-initialised: MongoDB collection
  `watermarks` (`_id` int from the `watermark_id` counter) and a libsql
  `watermarks` table, both storing
  `{file_id, position_x, position_y, size_pct, opacity, added_at}`. `Pillow`
  was added to requirements.txt.
- **`/verified_users 1d … 7d`.** `1d` lists the users who verified yesterday,
  `2d` the day before, up to `7d`; an optional page number follows
  (`/verified_users 2d 2`, 20 users per page). Days are IST calendar days
  (midnight–midnight), the same boundaries the v4.9 daily log already used,
  and the table columns match today's overview. The existing daily records are
  kept — nothing older than 7 days is deleted, it is just not addressable by
  this command. Today's overview and the per-user history are unchanged.
- **LinkGuard removed.** `/linkguard …`, `/lgobserve`, `/lghosts`, `/lgallow`
  and `/lgclear`, `app/handlers/linkguard_cmds.py`,
  `app/handlers/lgobserve_cmds.py`, `app/services/linkguard.py`, the whole
  `linkguard/` folder (worker, schemas, deployment notes, smoke script) and
  the two LinkGuard test files are deleted. The shortener gate lost its worker
  hop and again wraps the Telegram deep link with the active provider
  directly (v4.x behaviour); the ref-host push on provider edits is gone.
  Existing `linkguard_*` settings rows are ignored, not deleted. The Cloudflare
  Worker itself lives outside this repo and is now unused.
- **`/shortenerapi` removed.** `/addshortener` (v5.1, guided since v5.6)
  replaces it. The legacy `shortener_api` setting is still read as a
  last-resort provider when the registry is empty, so older deployments keep
  working — it is simply no longer editable.
- **`/help` reordered and completed.** General → Setup → Posting & queue →
  Watermarks → Content controls → Shortener gate → Moderation → MTProto
  userbot → Backups → /start customization → Diagnostics. The LinkGuard and
  `/shortenerapi` lines are gone; every registered command is now listed
  (including `/mystats`, `/migrate_mongo`, `/addadmin`, `/fsub_sync`,
  `/numberoftags`, `/setwatermark`, `/listwatermarks`). The bot command menus
  mirror the same change.
- **Deletions:** a ZIP cannot delete files on the server, so
  `DELETE_FILES_v57.txt` at the package root lists every path to remove. They
  must be deleted before Render redeploys — a leftover LinkGuard handler would
  import a service that no longer exists and the bot would not boot.
- No new environment variables, no manual DB migration, no credential change.
- 92 new cases (watermark geometry/opacity/storage/wizard/posting on local
  MongoDB + libsql, day-range tables and pagination, cleanup/help checks).
  Full suite: 426 passed with the same five pre-existing failures as pristine
  HEAD (380 passed there); the same numbers hold when this ZIP is extracted
  over a clean checkout and the files in DELETE_FILES_v57.txt are removed.
  `test_nhentai_api_key.py` is excluded from both runs (it targets another
  project).

## v5.6 — guided shortener setup and family-compatible endpoints (2026-12-06)
- `/addshortener` with no arguments now asks three questions instead of
  demanding one pipe-separated line: **domain → API key → title**. The bot
  builds the `https://<host>/api?api=KEY&url=` template itself, because every
  family shortener speaks the same shape.
- Step 1 also accepts a **full API endpoint** (e.g.
  `https://shortner-security.onrender.com/api/shorten/compat`). Its path is
  kept as-is and only `api=<key>&url=` are added, so third-party protection
  services that expose the family-compatible route work without new code.
  Any other query parameters already on the pasted URL are preserved.
- The title is a human label (spaces allowed, 40 chars max) and is what
  `/shorteners` shows; duplicate titles are rejected case-insensitively.
- Before saving, one real test link is minted. A wrong key or a dead endpoint
  is reported with the provider's own error and **nothing is saved**; the bot
  stays on the API-key step so the key can simply be re-sent. The minted link's
  host is stored as a redirect host automatically (LinkGuard's finish2
  allowlist needs the host the short link actually lives on, which for a
  protection service is not the API host).
- The API key is never echoed: only a masked form (`d068****3e2a`) is printed,
  and `/shorteners` still shows hosts only. Keys are stored exactly as before
  (plaintext in the provider settings JSON — no storage change).
- The wizard runs in private chats only (admin-only) and holds its state in
  memory; a restart mid-setup just ends that setup. `/cancel` ends it cleanly,
  and an abandoned setup expires after 15 minutes so it never swallows a
  later DM.
- The one-line form `/addshortener title | API | hosts` still works, and
  provider names are now validated as titles (spaces allowed; empty, `|`,
  digits-only and >40 chars rejected).
- Response parsing is provider-neutral: JSON `{"status":"success",
  "shortenedUrl":…}`, plain-text URLs, and `{"status":"error","message":…}`
  all behave the same for vplink, arolinks and a compat service. A non-JSON
  answer now yields a clean error instead of a JSON parse traceback.
- No new environment variables, no DB migration, no Cloudflare Worker change.
- 58 new cases (local MongoDB + libsql, real local aiohttp shortener, real
  built templates and real probe requests, plus an HTML well-formedness check
  on every wizard message). Full suite: 378 passed with the same seven
  pre-existing failures as pristine HEAD (320 passed there); the same numbers
  hold when this ZIP is extracted over a clean checkout.
  `test_nhentai_api_key.py` excluded from both runs.

## v5.5 — profile links, individual verification history and token gifts (2026-11-09)
- Rich-table names now use documented username profile URLs or native
  RichTextTextMention nodes. Raw tg:// URLs are no longer used inside rich URL
  nodes. Plain-message fallback uses real HTML mention entities and safe chunks.
- /verified_users [user_id] [page] adds per-user rich TIME (IST), SOLVE and TYPE
  history, plus identity and current wallet balance. Overview remains compatible.
- Persist the actual provider and gate DM sent time on the verification token;
  record the pre-consume snapshot after successful atomic redemption. Removed
  post-consume token rereads and false solve increments in rescue callbacks.
- New audit history uses hashed event IDs, no raw tokens/API keys. Missing old
  sent times/types stay unknown; no fabricated history or elapsed times.
- /gift user_id|all N message adds tokens and sends a normal notification DM.
  Atomic, idempotent credit receipts; existing live expiry kept; empty/expired
  wallets use the existing 4 AM IST reset rule (including the minimum window).
- Broadcast jobs checkpoint after each user and resume after restart;
  /giftstatus job_id reports credit and alert failures separately. Alerts are
  rate limited and honor Telegram RetryAfter; blocked users still get credits.
- 50 new cases on local MongoDB and libsql pass. Focused suite: 132 passed.
  Full comparison: patched 320 passed/7 existing failures; pristine 270/7.

## v5.4 — removable and pausable shorteners (2026-11-09)
- All providers, including legacy vplink/provider 0, support removal.
- Admin-only /pause <name|index> and /resume <name|index>; /shorteners
  shows ACTIVE/PAUSED without disclosing API credentials.
- New gates and compatibility shortening use only active providers. Rotation
  skips paused providers and never falls back to a removed/paused vplink.
- Backward-compatible migration on the first admin edit to settings JSON
  shortener_registry_v2; explicit empty registries cannot resurrect legacy
  settings. No live database credentials or manual migrations required.
- Name-based cursors preserve rotation across index shifts; old integer
  cursors remain readable. A process-local lock serializes edits/advances.
- Last provider paused/removed: preserve existing fail-open behavior, show
  an explicit admin warning; downloads continue without a shortener gate.
- Paid-grant wallets, welcome tokens and LinkGuard worker code unchanged.
- 47 new real-storage/HTTP integration cases; 115 focused tests pass.
  Full suite: 270 passed, seven failures identical to pristine upstream.
  Cross-project test_nhentai_api_key.py excluded from both suite runs.

## v5.3 — new-user welcome bonus (2026-10-14)
- Brand-new users (never seen in the user directory) get a one-time grant of
  3 free tokens — same wallet as shortener grants, expiring at the next
  04:00 IST reset. While tokens remain, the shortener gate never fires.
- Geeky welcome DM with command cheatsheet (/browse, /favs, /whoami, /help),
  self-destructs after 10 minutes.
- One-time enforcement: checked before user tracking runs, plus a persistent
  welcome_bonus flag guards against double-grants. Fully fail-open.

## v5.1.0 — LinkGuard referer false-positive fix (2026-10-12)
- Worker: legit users were denied at /finish2 (bad_referer) when the shortener
  stripped the Referer header or exited via an unknown ad-network host.
- New env var ALLOW_EMPTY_REFERER=true lets empty-Referer arrivals through to
  the real anti-bypass checks (single-use HMAC grant, lg_s session, UA bind).
- New observe-mode host learning: /api/admin/observe, /observed_hosts,
  /ref_hosts_add, /observed_clear + ref_observed/lg_state D1 tables
  (migration: linkguard/schema-update-v510.sql).
- /finish2 now also consults the GLOBAL ref_hosts allowlist, so approving a
  learned host fixes even already-minted links.
- Bot: new admin commands /lgobserve on|off|status, /lghosts, /lgallow, /lgclear
  (app/handlers/lgobserve_cmds.py); client helpers in app/services/linkguard.py.

# v5.2 — colored post buttons

## What changed
  * Main-channel post button: "📥 Get File #N" -> green "⬇️ DOWNLOAD #N"
    (Bot API 10.3 `InlineKeyboardButton.style = "success"`).
  * `/addbuttontopost <label> - <url> [- red|green|blue]` adds an extra
    button: the FIRST extra sits beside DOWNLOAD (half width each), every
    further extra is a full-width row below.
  * `/removebuttonfrompost <i>` · `/listpostbuttons` · `/clearpostbuttons`.
  * requirements.txt: aiogram >= 3.31 (the `style` field did not exist in
    3.13.1; the builder falls back gracefully on older aiogram).

## Files
  app/services/posting.py   kb_main_get_file() rewrite + _mk_btn/_style_of.
  app/handlers/content_cmds.py  4 new commands.
  app/main.py · setup_cmds.py   menu + /help.
  requirements.txt          aiogram>=3.31,<4.
  tests/test_post_buttons_v52.py NEW.

## Deploy
  Drag-and-drop, then on Render the build installs aiogram 3.31
  automatically. Redeploy.

---

# v5.1 — multi-shortener rotation

## Model (owner spec)
  * Solve shortener A → get tokens → when you need a fresh solve you get
    shortener B, then C, then back to A (wrap). Pointer advances per solve
    and lives in the DB (settings JSON "shortener_rotation") — restart-proof.
  * Tokens expiring unused at 4 AM IST do NOT reset the pointer: the next
    solve still shows the NEXT shortener.
  * Provider 0 is always the legacy /shortenerapi base ("vplink"); extras via
    /addshortener. A missing/broken provider API falls back to vplink; a
    missing vplink API still fails open (delivery proceeds).
  * Also fixed: a duplicated LinkGuard line in /help (leftover from the v5.0
    upload); test mocks updated to the provider-aware make_short_url_for().

## Changes
  app/services/shortener.py   provider registry (get_providers /
                              all_provider_hosts), rotation pointer
                              (current_provider_index / advance_provider),
                              make_short_url_for(provider), send_gate picks
                              the user's provider; LinkGuard ref_hosts now
                              cover every provider; _mark_verified advances.
  app/handlers/shortener_cmds.py  /shorteners · /addshortener · /delshortener
                              (both push all provider hosts to the worker).
  app/handlers/linkguard_cmds.py  _derived_ref_hosts covers all providers.
  app/main.py · setup_cmds.py     menu + /help entries.
  tests/test_multishortener_v51.py NEW; test_v43_shortener.py and
  test_linkguard_v50.py mocks updated to make_short_url_for(api_base, url).

## Deploy
  Drag-and-drop the changed files, redeploy Render. No pip deps, no DB
  migration. Then: /addshortener arolinks | https://arolinks.com/api?api=KEY&url= | links.arolinks.com

---

# v5.0.1 — hotfix: Workers runtime has no crypto.timingSafeEqual
  Node-only API; in Workers every authenticated /api/admin/* call 500'd in
  ~1ms before any D1 write, so the bot silently fell back to plain
  shortener links. Replaced with a Workers-safe constant-time compare
  (timingSafeEq). Outer catch now reports the real error message.
  Diagnosed live: /api/health 200, wrong key 401, correct key 500.

# v5.0 — LinkGuard "Three-Door" link security

## What it stops
  * Copying the shortener URL mid-flow and replaying it after the timer.
  * Direct hits on the bot's verify deep links by scrapers.
  * Every hop is now HMAC-token + referer + single-use guarded and logged.

## Chain
  bot DM -> /<public_slug>  (Turnstile landing; server session + hidden nonce)
        -> /finish?t=       (DOOR 3a: own-host referer, HMAC, burn-before-redirect)
        -> VPLINK           (paid gate)
        -> /finish2?s=&t=   (DOOR 3b: grant token, allowlisted shortener referer, burn)
        -> t.me/<bot>?start=verify_<TOKEN>  (existing redemption, unchanged)

## Bot changes
  app/services/linkguard.py      NEW — fail-open client (mint/mint2/revoke/
                                 logs/decoys/ref_hosts/health).
  app/handlers/linkguard_cmds.py NEW — /linkguard admin surface.
  app/services/shortener.py      send_gate(): mint2 -> shorten(finish2) -> mint;
                                 button = public slug; deep link never exposed.
                                 ANY failure -> exact v4.x behaviour.
  app/handlers/shortener_cmds.py /shortenerapi re-pushes the referer host.
  app/main.py                    router + ADMIN_MENU entry.
  app/handlers/setup_cmds.py     /help entry.

## Worker (linkguard/)
  worker.js · schema-fresh.sql · DEPLOYMENT.md · smoke.mjs
  D1 tables: sessions, claims, grants, slugs, ref_hosts, rate_limits, logs.

## Deploy
  Worker per linkguard/DEPLOYMENT.md, then in bot DM:
      /linkguard setup <worker-url> <admin-key>
      /linkguard on
  No new pip deps, no DB migration. Fail-open everywhere.
  Tests: tests/test_linkguard_v50.py (crypto mirror + denial matrices + fail-open).

---

# v4.9 — Token wallet (replaces the 6-hour unlimited unlock)

## Model
  * Solve the shortener -> you get N tokens (default **11**, admin-tunable).
  * **1 post = 1 token** (a post with 3 attached PDFs still costs 1).
  * Tokens **expire at 4:00 AM IST** daily — unused ones are gone. A solve
    inside 60 min of 4 AM rolls the expiry to the NEXT 4 AM (no 2-minute
    window for anyone).
  * **0 tokens (or expired) -> the shortener appears again.** A user holding
    tokens never sees the shortener; they just get the file instantly.
  * Everyone starts fresh: the old verify_ttl_hours stamps are voided.

## Commands
  /tokenpersolve N      admin: tokens granted per solve (1-1000, default 11)
  /mystats              user: now a rich table incl. "🔑 Tokens" + per-solve
  /setverifytime        DEPRECATED — explains the token model instead
  /verified_users       table columns are now:
                        # · Name · Elapsed · File · Link Type · Count · Tokens left
                        - Name is a clickable profile link (tg://user?id=…)
                        - File = posts fetched today (was: Category, removed)
                        - Tokens left = today's remaining balance

## Implementation
  app/services/tokens.py   NEW — wallet (Mongo verified_users {tokens,
                           token_expiry}; Turso fallback = settings JSON
                           "token_wallets"). consume() is an atomic
                           find_one_and_update guarded by
                           token_expiry > now, so concurrent taps can't
                           overspend. Every call is failure-safe.
  app/services/shortener.py is_verified/has_tokens now mean "tokens left";
                           _mark_verified() grants the budget after a solve;
                           send_gate() shows the gate only at 0 tokens;
                           consume_for_post() spends 1 and returns the
                           "N tokens left · expire …" line.
  app/services/posting.py  after the gate passes: spend 1 token, log the
                           download, DM the remaining balance.
  app/handlers/token_cmds.py NEW — /mystats (rich) · /tokenpersolve ·
                           /setverifytime (deprecated). Registered BEFORE
                           setup_cmds/shortener_cmds so it shadows them
                           (same pattern as /banlist).
  app/services/richlists.py record_download() + the new column layout.
  app/main.py              router + /tokenpersolve menu entry.
  app/handlers/setup_cmds.py help text updated.

## Deploy
Drag-and-drop over the repo (same paths), redeploy on Render. No new pip
deps, no DB migration (the existing verified_users collection gains two
fields). Test: with a 0-token account tap Get File -> shortener appears;
solve -> 11 tokens; fetch a post -> DM says "10 tokens left · expire …";
after 11 posts -> shortener again. /mystats shows the balance.
