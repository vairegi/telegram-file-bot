# Owner's Running Guide (v5.7)

## Watermarks on cover posts (v5.7)
- Add one: `/setwatermark` → send an image or a static sticker → pick a
  position → send the size → pick the opacity → check the preview → **Save**.
  Every run adds a NEW watermark; nothing is ever replaced.
- Position buttons: Top-Left · Top-Right · Bottom-Left · Bottom-Right · Center
  (each sits 2% inside the edge) or Custom X/Y, which asks X then Y as a
  percentage of the cover's width/height. Size is 1–100% of the cover width;
  height follows the watermark's own shape. Opacity: 25 / 50 / 75 / 100% or
  Custom 1–100.
- The preview is rendered on your newest published cover photo, so you see the
  exact result before saving.
- `/listwatermarks` — every saved watermark with position, size and opacity,
  plus **👁 Preview** and **🗑 Delete** (delete asks for confirmation).
- Posting: no watermark = covers go out untouched; one watermark = it is
  applied; two or more = one is picked at random for each post. Applies to
  every published cover (the drip, `/dripnow`, `/repost`). Videos and the copy
  sent in a user's DM are never watermarked.
- Animated (.tgs) and video (.webm) stickers are rejected — send a static
  sticker or a normal image.
- If Pillow or Telegram fails on a post, the cover is posted unwatermarked
  instead of being lost. `Pillow` is now in requirements.txt.

## /verified_users day ranges (v5.7)
- `/verified_users` — today's overview (since midnight IST), unchanged.
- `/verified_users <user_id> [page]` — one user's solve history, unchanged.
- `/verified_users 1d` — the users who verified yesterday; `2d` = the day
  before, up to `7d`. Add a page number for long days:
  `/verified_users 1d 2` (20 users per page).
- Day boundaries are IST midnight, the same rule the daily log already used.
  Daily records are kept, so older days stay readable; the command accepts
  1d–7d only.

## Shortener rotation (v5.1, guided setup in v5.6)
- `/shorteners` — list the rotation (index · title · ACTIVE/PAUSED · api host ·
  redirect hosts).
- Add one: send `/addshortener` with **no arguments** and answer the prompts:
  1. **domain** — `vplink.in`, `arolinks.com`, `liteshort.com`, … (adds `/api`)
     or the **full endpoint** if the service gives you one, e.g.
     `https://shortner-security.onrender.com/api/shorten/compat`
  2. **API key** — the token that service issued you (never echoed back)
  3. **title** — the label `/shorteners` shows, e.g. `Vplink Main`
  The bot then mints ONE real test link. If that fails, nothing is saved and
  you stay on the key step to re-send it.
  `/cancel` ends the setup at any point.
- Add one (one-line form, still supported):
  `/addshortener arolinks | https://arolinks.com/api?api=KEY&url= | links.arolinks.com`
- Remove one: `/delshortener 1` or `/delshortener arolinks`
  (every provider can be removed, including vplink).
- Pause / resume: `/pause <title|index>` · `/resume <title|index>`.
- Users cycle: solve → next shortener → … → wraps to the first active one. The
  pointer is per-user, DB-stored, and does NOT reset at the 4 AM token expiry.
- Provider API keys are stored as before (plaintext in the provider settings
  JSON); they are never shown by `/shorteners` or in the wizard.

## Removed in v5.7
- **LinkGuard is gone**: `/linkguard …`, `/lgobserve`, `/lghosts`, `/lgallow`,
  `/lgclear`, the bot-side worker client, the `linkguard/` Cloudflare folder
  and the extra worker hop in the shortener gate. The gate now wraps the
  Telegram deep link with the active provider directly (v4.x behaviour).
  Old `linkguard_*` rows in the database are simply ignored — leave them.
  If the Cloudflare Worker is still deployed it does nothing for this bot;
  delete it from Cloudflare whenever convenient.
- **`/shortenerapi` is gone**: `/addshortener` replaces it. The old
  `shortener_api` setting is still read as a last-resort provider when the
  rotation registry is empty, so an older deployment keeps working — there is
  just no command to edit it any more.

## Daily / weekly checks
- `/listwatermarks` — the rotation exists and previews look right.
- `/verified_users 1d` — yesterday's numbers match what you saw live.
- `/shorteners` — every provider you expect is ACTIVE.
- Render logs: no repeated `watermark apply failed` or `shortener shorten
  failed` lines.

## If users report gate problems
1. `/shortener status` — is the gate ON, and is at least one provider ACTIVE?
2. `/shorteners` — pause a broken provider; the rotation skips it.
3. Render logs for lines containing `shortener`.
4. Last resort: `/shortener off` — instant rollback, files deliver without the
   gate.

## Deploy ritual (v5.7)
1. Extract the release zip over the repo with paths preserved — it contains
   only changed/new files.
2. **Delete the files listed in `DELETE_FILES_v57.txt`** (LinkGuard modules,
   the `linkguard/` folder and its two test files). If they stay, the bot will
   not start: the old handlers import a service that no longer exists.
3. Render redeploys automatically; `requirements.txt` now installs Pillow.
4. In the bot DM: `/start`, then `/setwatermark` once to confirm the wizard
   and the preview work, then `/verified_users 1d`.
5. Never commit `.env`.
