"""Setup commands: /start /help /whoami /addchannel /removechannel /listchannels
/setlog /setcursor /addadmin /removeadmin /listadmins /favs /rfavs —
plus deep-link Get-File redemption."""
from __future__ import annotations

import logging
import time

from aiogram import Bot, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from ..config import settings
from ..services import posting, repo
from ..utils import esc, parse_channel_id, parse_tme_link, to_int

log = logging.getLogger("setup_cmds")
router = Router(name="setup_cmds")


# ------------------------- guards -------------------------
async def _reject_non_admin(msg: Message) -> bool:
    uid = msg.from_user.id
    if (await repo.is_admin(uid)) or uid == settings.super_admin_id:
        return False
    await msg.reply("🚫 Admin only.")
    return True


async def _reject_non_super(msg: Message) -> bool:
    uid = msg.from_user.id
    if (await repo.is_super_admin(uid)) or uid == settings.super_admin_id:
        return False
    await msg.reply("🚫 Super-admin only.")
    return True


async def _bootstrap_super(uid: int) -> None:
    """Auto-add SUPER_ADMIN_ID from env on first contact."""
    if uid and uid == settings.super_admin_id and not (await repo.is_admin(uid)):
        await repo.add_admin(uid, is_super=True)


async def _track_user(msg: Message) -> None:
    """v2.7: remember who uses the bot so /favsall can show real names."""
    u = msg.from_user
    if not u:
        return
    try:
        await repo.upsert_directory_user(u.id, u.username, u.first_name)
    except Exception:
        pass


# ------------------------- /start -------------------------
@router.message(CommandStart(deep_link=True))
async def cmd_start_deep(msg: Message, bot: Bot, command) -> None:

    # v5.3: welcome bonus — brand-new users (checked BEFORE any tracking)
    try:
        from ..services import welcome as _wl
        await _wl.maybe_welcome(bot, msg.from_user.id)
    except Exception:
        pass
    # v3.4: record user identity + activity (first/last seen, active counters)
    try:
        await repo.track_user_seen(msg.from_user.id,
                                   getattr(msg.from_user, 'username', None),
                                   getattr(msg.from_user, 'first_name', None))
    except Exception:
        pass
    await _bootstrap_super(msg.from_user.id)
    await _track_user(msg)
    args = (command.args or "").strip()
    if args.startswith("verify_"):
        # v4.4: anti-bypass timing check + strike system on redemption.
        from ..services import shortener as _sh
        tok = args[len("verify_"):]
        status, data = await _sh.consume_token_timed(tok, msg.from_user.id)
        if status == "bypass":
            # v4.8: INSTANT BAN — no 3-strike wait. First bypass = ban.
            from ..services import richlists as _rl
            elapsed = float(data.get("elapsed", 0.0))
            await repo.ban_user(msg.from_user.id,
                                f"instant ban: bypass ({elapsed:.1f}s)")
            tpl = await _rl.get_ban_message()
            try:
                await msg.reply(_rl.render_ban_message(tpl, elapsed,
                                                       msg.from_user.id),
                                parse_mode="HTML",
                                disable_web_page_preview=True)
            except Exception:
                await msg.reply("🚫 You have been banned for bypassing "
                                "the shortener.")
            try:
                u = await repo.get_directory_user(msg.from_user.id)
                uname = (f"@{u.get('username')}" if u.get("username")
                         else (u.get("first_name") or "-"))
                await bot.send_message(
                    settings.super_admin_id,
                    f"🚨 <b>User {msg.from_user.id} auto-banned</b> for "
                    f"bypassing the shortener (instant).\n"
                    f"Username: {esc(uname)}\n"
                    f"Elapsed: {elapsed:.1f}s\n"
                    f"<i>/unban {msg.from_user.id} to reverse</i>",
                    parse_mode="HTML")
            except Exception:
                pass
            return
        if status != "ok":
            await msg.reply("❌ Not verified yet — please finish the short link first, then tap the ✅ button. Tap 📥 Get File again if it expired.")
            return
        code = data
        # v5.5: the redemption service logged its pre-consume snapshot.
        await msg.reply(await _sh.get_verify_text(), parse_mode="HTML")
        await _sh.delete_gate_now(bot, msg.from_user.id)  # v4.3.7: clean chat
        cover = await repo.get_post_by_code(code)
        if cover and cover.get("kind") == "cover":
            await posting.deliver_to_user(bot, msg.from_user.id, cover)
        return
    if args.startswith("get_"):
        code = args[4:]
        cover = await repo.get_post_by_code(code)
        if not cover or cover.get("kind") != "cover":
            await msg.reply("❌ Unknown or invalid code.")
            return
        await msg.reply(f"📥 Delivering <b>#{cover.get('post_number') or '?'}</b>…",
                        parse_mode="HTML")
        res = await posting.deliver_to_user(bot, msg.from_user.id, cover)
        if not res.get("ok"):
            await msg.reply(f"❌ Delivery failed: <code>{esc(res.get('error',''))}</code>",
                            parse_mode="HTML")
        else:
            await msg.reply(f"✅ Delivered {res.get('delivered')} / {res.get('total')} files.")
        return
    await cmd_start_plain(msg)


@router.message(CommandStart())
async def cmd_start_plain(msg: Message) -> None:

    # v3.4: record user identity + activity (first/last seen, active counters)
    try:
        await repo.track_user_seen(msg.from_user.id,
                                   getattr(msg.from_user, 'username', None),
                                   getattr(msg.from_user, 'first_name', None))
    except Exception:
        pass
    await _bootstrap_super(msg.from_user.id)
    await _track_user(msg)
    await _send_start_message(msg)


# ---------------- customizable /start (v4.2) ----------------
_DEFAULT_START_TEXT = (
    "👋 <b>Welcome!</b>\n\n"
    "Tap 📥 <b>Get File #N</b> on any post in the main channel to receive it here.\n"
    "Use /help to see what you can do.")


async def _send_start_message(msg: Message) -> None:
    """Render /start from the admin-configured settings:
    start_text (HTML, <blockquote> allowed), start_photo_id (cover image),
    start_buttons ([[label, url], …]). Falls back to the default text."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    text = ((await repo.get_setting("start_text")) or "").strip() or _DEFAULT_START_TEXT
    photo = ((await repo.get_setting("start_photo_id")) or "").strip()
    rows = []
    for pair in (await repo.get_setting_json("start_buttons", [])) or []:
        try:
            label, url = str(pair[0])[:60], str(pair[1])
        except Exception:
            continue
        if label and url:
            rows.append([InlineKeyboardButton(text=label, url=url)])
    kb = InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
    if photo:
        try:
            await msg.answer_photo(photo=photo, caption=text,
                                   parse_mode="HTML", reply_markup=kb)
            return
        except Exception:
            pass  # stale file_id → fall back to plain text below
    await msg.answer(text, parse_mode="HTML", reply_markup=kb)


@router.message(Command("setstart"))
async def cmd_setstart(msg: Message) -> None:
    """Set custom /start text. HTML allowed: <b> <i> <blockquote> <a href>.
    '/setstart off' restores the default welcome text."""
    if await _reject_non_admin(msg):
        return
    text = (msg.text or "").partition(" ")[2].strip()
    if not text:
        cur = ((await repo.get_setting("start_text")) or "").strip()
        await msg.reply(
            "Current /start text:\n"
            + (f"<code>{esc(cur)}</code>" if cur else "<i>(default)</i>")
            + "\n\nUsage: <code>/setstart &lt;html text&gt;</code> · "
              "<code>/setstart off</code> resets.",
            parse_mode="HTML")
        return
    if text.lower() == "off":
        await repo.set_setting("start_text", None)
        await msg.reply("✅ /start text reset to default.")
        return
    await repo.set_setting("start_text", text)
    await msg.reply("✅ /start text updated — preview with /previewstart.")


@router.message(Command("setstartphoto"))
async def cmd_setstartphoto(msg: Message) -> None:
    """Reply to a photo with /setstartphoto to make it the /start cover image.
    '/setstartphoto off' removes the image."""
    if await _reject_non_admin(msg):
        return
    arg = (msg.text or "").partition(" ")[2].strip().lower()
    if arg == "off":
        await repo.set_setting("start_photo_id", None)
        await msg.reply("✅ /start cover image removed.")
        return
    rp = msg.reply_to_message
    if not rp or not getattr(rp, "photo", None):
        await msg.reply("Reply to a <b>photo</b> with <code>/setstartphoto</code> "
                        "(or <code>/setstartphoto off</code> to clear).",
                        parse_mode="HTML")
        return
    await repo.set_setting("start_photo_id", rp.photo[-1].file_id)
    await msg.reply("✅ /start cover image set — preview with /previewstart.")


@router.message(Command("setstartbtn"))
async def cmd_setstartbtn(msg: Message) -> None:
    """Add ONE button under /start: /setstartbtn Label | https://url
    Run it again to add more buttons (each on its own row)."""
    if await _reject_non_admin(msg):
        return
    args = (msg.text or "").partition(" ")[2]
    if "|" not in args:
        await msg.reply("Usage: <code>/setstartbtn Button Label | https://t.me/…</code>",
                        parse_mode="HTML")
        return
    label, url = (p.strip() for p in args.split("|", 1))
    if not label or not url.startswith(("http://", "https://", "tg://")):
        await msg.reply("❌ Need a label and a link: <code>Label | https://…</code>",
                        parse_mode="HTML")
        return
    rows = (await repo.get_setting_json("start_buttons", [])) or []
    rows.append([label[:60], url])
    await repo.set_setting_json("start_buttons", rows)
    await msg.reply(f"✅ Button added ({len(rows)} total) — /previewstart to see it.")


@router.message(Command("clearstartbtns"))
async def cmd_clearstartbtns(msg: Message) -> None:
    """Remove ALL custom /start buttons."""
    if await _reject_non_admin(msg):
        return
    await repo.set_setting_json("start_buttons", [])
    await msg.reply("✅ All /start buttons removed.")


@router.message(Command("previewstart"))
async def cmd_previewstart(msg: Message) -> None:
    """Preview exactly what a user sees when they type /start."""
    if await _reject_non_admin(msg):
        return
    await _send_start_message(msg)


# ------------------------- /mystats (v4.2) -------------------------
@router.message(Command("mystats"))
async def cmd_mystats(msg: Message) -> None:
    """Personal stats: favorites, this week's fetches + rank, similar pref."""
    uid = int(msg.from_user.id)
    try:
        favs = await repo.list_favorites(uid)
    except Exception:
        favs = []
    try:
        rank, week_cnt = await repo.fetch_rank_week(uid)
    except Exception:
        rank, week_cnt = 0, 0
    try:
        sim_on = await repo.get_similar_pref(uid)
    except Exception:
        sim_on = True
    rank_txt = f"#{rank}" if rank else "— (no fetches yet)"
    await msg.reply(
        f"📊 <b>Your Stats</b>\n\n"
        f"❤️ Saved favorites: <b>{len(favs)}</b>\n"
        f"📥 Files this week: <b>{week_cnt}</b>\n"
        f"🏆 Weekly rank: <b>{rank_txt}</b>\n"
        f"📚 Similar recommendations: <b>{'ON ✅' if sim_on else 'OFF ❌'}</b>\n\n"
        f"<i>Weekly counters reset Monday 1:00 AM IST</i>",
        parse_mode="HTML")




# ---------------- customizable /start (v4.2) ----------------
_DEFAULT_START_TEXT = (
    "👋 <b>Welcome!</b>\n\n"
    "Tap 📥 <b>Get File #N</b> on any post in the main channel to receive it here.\n"
    "Use /help to see what you can do.")


async def _send_start_message(msg: Message) -> None:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    text = ((await repo.get_setting("start_text")) or "").strip() or _DEFAULT_START_TEXT
    photo = ((await repo.get_setting("start_photo_id")) or "").strip()
    rows = []
    for pair in (await repo.get_setting_json("start_buttons", [])) or []:
        try:
            label, url = str(pair[0])[:60], str(pair[1])
        except Exception:
            continue
        if label and url:
            rows.append([InlineKeyboardButton(text=label, url=url)])
    kb = InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
    if photo:
        try:
            await msg.answer_photo(photo=photo, caption=text, parse_mode="HTML", reply_markup=kb)
            return
        except Exception:
            pass
    await msg.answer(text, parse_mode="HTML", reply_markup=kb)


@router.message(Command("setstart"))
async def cmd_setstart(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    text = (msg.text or "").partition(" ")[2].strip()
    if not text:
        cur = ((await repo.get_setting("start_text")) or "").strip()
        await msg.reply("Current /start text:\n" + (f"<code>{esc(cur)}</code>" if cur else "<i>(default)</i>") + "\n\nUsage: <code>/setstart &lt;html&gt;</code> · <code>/setstart off</code> resets.", parse_mode="HTML")
        return
    if text.lower() == "off":
        await repo.set_setting("start_text", None)
        await msg.reply("✅ /start text reset to default.")
        return
    await repo.set_setting("start_text", text)
    await msg.reply("✅ /start text updated — preview with /previewstart.")


@router.message(Command("setstartphoto"))
async def cmd_setstartphoto(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    arg = (msg.text or "").partition(" ")[2].strip().lower()
    if arg == "off":
        await repo.set_setting("start_photo_id", None)
        await msg.reply("✅ /start cover image removed.")
        return
    rp = msg.reply_to_message
    if not rp or not getattr(rp, "photo", None):
        await msg.reply("Reply to a <b>photo</b> with <code>/setstartphoto</code> (or <code>/setstartphoto off</code>).", parse_mode="HTML")
        return
    await repo.set_setting("start_photo_id", rp.photo[-1].file_id)
    await msg.reply("✅ /start cover image set — /previewstart to see it.")


@router.message(Command("setstartbtn"))
async def cmd_setstartbtn(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    args = (msg.text or "").partition(" ")[2]
    if "|" not in args:
        await msg.reply("Usage: <code>/setstartbtn Label | https://t.me/…</code>", parse_mode="HTML")
        return
    label, url = (x.strip() for x in args.split("|", 1))
    if not label or not url.startswith(("http://", "https://", "tg://")):
        await msg.reply("❌ Need a label and a link.", parse_mode="HTML")
        return
    rows = (await repo.get_setting_json("start_buttons", [])) or []
    rows.append([label[:60], url])
    await repo.set_setting_json("start_buttons", rows)
    await msg.reply(f"✅ Button added ({len(rows)} total).")


@router.message(Command("clearstartbtns"))
async def cmd_clearstartbtns(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    await repo.set_setting_json("start_buttons", [])
    await msg.reply("✅ All /start buttons removed.")


@router.message(Command("previewstart"))
async def cmd_previewstart(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    await _send_start_message(msg)


@router.message(Command("mystats"))
async def cmd_mystats(msg: Message) -> None:
    uid = int(msg.from_user.id)
    try:
        favs = await repo.list_favorites(uid)
    except Exception:
        favs = []
    try:
        rank, week_cnt = await repo.fetch_rank_week(uid)
    except Exception:
        rank, week_cnt = 0, 0
    try:
        sim_on = await repo.get_similar_pref(uid)
    except Exception:
        sim_on = True
    rank_txt = f"#{rank}" if rank else "— (no fetches yet)"
    await msg.reply(
        f"📊 <b>Your Stats</b>\n\n"
        f"❤️ Saved favorites: <b>{len(favs)}</b>\n"
        f"📥 Files this week: <b>{week_cnt}</b>\n"
        f"🏆 Weekly rank: <b>{rank_txt}</b>\n"
        f"📚 Similar recommendations: <b>{'ON ✅' if sim_on else 'OFF ❌'}</b>\n\n"
        f"<i>Weekly counters reset Monday 1:00 AM IST</i>",
        parse_mode="HTML")


# ------------------------- /help -------------------------
_USER_HELP = (
    "<b>┌─────────────────┐\n"
    "│  📖 HELP MENU  │\n"
    "└─────────────────┘</b>\n\n"
    "<b>👤 General</b>\n"
    "<blockquote>"
    "/start — welcome\n"
    "/help — this help\n"
    "/whoami — your id + role\n"
    "/favs — posts you saved ❤️\n"
    "/rfavs — remove saved files\n"
    "/mystats — your personal stats\n"
    "/leaderboard — weekly top fetchers (+ your rank)\n"
    "/similar on|off — similar-doujinshi recommendations\n"
    "/browse — browse the library by tags\n"
    "/cancel — stop a running wizard"
    "</blockquote>\n"
)

_ADMIN_HELP_1 = (
    "<b>┌─────────────────┐\n"
    "│  🛠 ADMIN MENU  │\n"
    "└─────────────────┘</b>\n\n"
    "<b>🏗 Setup</b>\n"
    "<blockquote>"
    "/addchannel &lt;id&gt; &lt;database|main|log|backup&gt;\n"
    "/removechannel &lt;id&gt;   /listchannels\n"
    "/setlog &lt;id&gt;   /setcursor &lt;chan&gt; &lt;t.me/c/link&gt;\n"
    "/addadmin &lt;id&gt;  /addsuperadmin &lt;id&gt;  /removeadmin &lt;id&gt;  /listadmins\n"
    "/add &lt;chat_id&gt; @user1 … — bulk-add members (userbot)\n"
    "/broadcast — reply to a post to send it to all users (keeps forward tag)\n"
    "/favsall — top savers leaderboard\n"
    "/migrate_mongo   /migrate_mongo_status — Turso → MongoDB migration"
    "</blockquote>\n\n"
    "<b>📚 Posting &amp; queue</b>\n"
    "<blockquote>"
    "/queue  /queueinfo  /peek [N]  /whereami  /find &lt;text&gt;\n"
    "/browse_pin #tag [section] — pin a tag in /browse\n"
    "/browse_unpin #tag [section] — unpin · /browse_pins — list pins\n"
    "/numberoftags N — tags per page in /browse (5-50)\n"
    "/dripnow [N]   /dripstop\n"
    "/setschedule 07:00,19:00 15   /scheduleoff\n"
    "/pauseposting  /resumeposting\n"
    "/skip #N   /skip &lt;link&gt;   /skip_range #A-#B\n"
    "/unskip #N   /jumpto #N   /queue_reset CONFIRM\n"
    "/repost #N   /preview #N   /deletepost #N"
    "</blockquote>\n\n"
    "<b>🎨 Watermarks (v5.7)</b>\n"
    "<blockquote>"
    "/setwatermark — guided: image/sticker → position → size → opacity → preview\n"
    "/listwatermarks — every saved watermark with Preview / Delete\n"
    "One watermark is picked at random for each cover post.\n"
    "Presets sit 2% inside the edge; Custom asks X then Y (percent of the cover)."
    "</blockquote>\n\n"
    "<b>🛡 Content controls</b>\n"
    "<blockquote>"
    "/spoiler &lt;1|0&gt;   /protect &lt;1|0&gt;\n"
    "/autodelete &lt;8h|2m|1day|off&gt;\n"
    "/fsub &lt;chat_id&gt; &lt;link&gt;   /fsublist   /fsubremove\n"
    "/fsub_sync &lt;chat_id&gt; — import pending join-requests\n"
    "/postcaption &lt;text&gt;   /filecaption &lt;text&gt;\n"
    "/addbuttontopost &lt;label&gt; - &lt;url&gt; [- red|green|blue] · "
    "/removebuttonfrompost &lt;i&gt; · /listpostbuttons · /clearpostbuttons"
    "</blockquote>\n\n"
    "<b>🔗 Shortener gate (v5.1, guided in v5.6)</b>\n"
    "<blockquote>"
    "/shortener on|off|status — toggle + inspect the gate\n"
    "/shorteners — rotation list (index · title · ACTIVE/PAUSED)\n"
    "/addshortener — guided: domain → API key → title (one full test link)\n"
    "/delshortener &lt;index|name&gt;   /pause &lt;name|index&gt;   /resume &lt;name|index&gt;\n"
    "/tokenpersolve N — tokens per solve (1 token = 1 post, default 11)\n"
    "/setverifytime &lt;hours&gt; — how long one verify unlocks (1–168)\n"
    "Tokens expire daily at 4:00 AM IST · /mystats shows your balance\n"
    "/shortenermsg &lt;text&gt; · /shortenerbotmsg &lt;text&gt; · /verifymsg &lt;text&gt;\n"
    "/shortenerbtn &lt;label&gt; | &lt;url&gt;   /clearshortenerbtns"
    "</blockquote>\n"
)

_ADMIN_HELP_2 = (
    "<b>🛠 ADMIN MENU — continued</b>\n\n"
    "<b>🚫 Moderation</b>\n"
    "<blockquote>"
    "/ban &lt;user_id&gt;   /unban &lt;user_id&gt;   /banlist\n"
    "/banmessage &lt;html&gt; — custom ban DM (supports HTML)\n"
    "/verified_users — today's overview\n"
    "/verified_users &lt;user_id&gt; [page] — one user's solve history\n"
    "/verified_users 1d…7d [page] — a past IST day (1d = yesterday)\n"
    "/gift &lt;user_id|all&gt; &lt;N&gt; &lt;message&gt; — add tokens + notify users\n"
    "/giftstatus &lt;job_id&gt; — credit/notification progress\n"
    "Anti-bypass: solving faster than 120s = INSTANT BAN (no warnings)"
    "</blockquote>\n\n"
    "<b>💻 MTProto userbot</b>\n"
    "<blockquote>"
    "/tgsetapi &lt;api_id&gt; &lt;api_hash&gt;\n"
    "/tglogin &lt;+phone&gt;   /tgcode &lt;code&gt;   /tgstatus\n"
    "/backfill_start &lt;chan&gt; [from_id]\n"
    "/backfill_resume &lt;chan&gt;   /backfill_stop   /backfill_status   /backfill_reset\n"
    "/massdlt &lt;chat_id&gt; &lt;start_link&gt; &lt;end_link&gt;   /massdlt_status   /massdlt_stop\n"
    "/forward &lt;dest_id[,dest2,…]&gt; &lt;start_link&gt; &lt;end_link&gt; — range forward (tag kept)\n"
    "/forward_status   /forward_stop   /forward_resume"
    "</blockquote>\n\n"
    "<b>💾 Backups</b>\n"
    "<blockquote>"
    "/addbackup &lt;id&gt;  /removebackup &lt;id&gt;  /listbackup\n"
    "/backup &lt;id&gt;  /backup10 &lt;id&gt;\n"
    "/resetbackup [id]  /undoresetbackup &lt;id&gt;  /dltbackup &lt;id&gt;\n"
    "/pausebackup  /resumebackup  /backupstatus"
    "</blockquote>\n\n"
    "<b>🎨 /start customization (v4.2)</b>\n"
    "<blockquote>"
    "/setstart &lt;html&gt; — welcome text (off = default)\n"
    "/setstartphoto — reply to a photo (off = clear)\n"
    "/setstartbtn &lt;label&gt; | &lt;url&gt; — add button\n"
    "/clearstartbtns — remove buttons\n"
    "/previewstart — preview what users see"
    "</blockquote>\n\n"
    "<b>🩺 Diagnostics</b>\n"
    "<blockquote>/debug (shows RAM)   /stats</blockquote>\n"
)

_ADMIN_HELP = _ADMIN_HELP_1 + _ADMIN_HELP_2


@router.message(Command("help"))
async def cmd_help(msg: Message) -> None:
    await _bootstrap_super(msg.from_user.id)
    uid = msg.from_user.id
    await msg.reply(_USER_HELP, parse_mode="HTML")
    if (await repo.is_admin(uid)) or uid == settings.super_admin_id:
        # Split in two: Telegram caps one message at 4096 UTF-16 units and the
        # complete admin list (v5.7) is longer than that.
        await msg.reply(_ADMIN_HELP_1, parse_mode="HTML")
        await msg.reply(_ADMIN_HELP_2, parse_mode="HTML")


# ------------------------- /whoami -------------------------
@router.message(Command("whoami"))
async def cmd_whoami(msg: Message) -> None:
    await _bootstrap_super(msg.from_user.id)
    uid = msg.from_user.id
    role = ("super-admin" if (await repo.is_super_admin(uid)) or uid == settings.super_admin_id
            else "admin" if (await repo.is_admin(uid))
            else "user")
    await msg.reply(f"👤 <code>{uid}</code>\nRole: <b>{role}</b>", parse_mode="HTML")


# ------------------------- channels -------------------------
_ROLE_ALIASES = {"database": "database", "db": "database",
                 "main": "main", "log": "log", "backup": "backup"}


@router.message(Command("addchannel"))
async def cmd_addchannel(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    parts = (msg.text or "").split()
    if len(parts) < 3:
        await msg.reply("Usage: <code>/addchannel &lt;chat_id&gt; "
                        "&lt;database|main|log|backup&gt;</code>",
                        parse_mode="HTML")
        return
    cid = parse_channel_id(parts[1])
    role = _ROLE_ALIASES.get(parts[2].lower())
    if not cid or not role:
        await msg.reply("❌ Bad chat id or role.")
        return
    title = None
    try:
        chat = await msg.bot.get_chat(cid)
        title = getattr(chat, "title", None)
    except Exception:
        pass
    await repo.add_channel(cid, role, title=title)
    await msg.reply(f"✅ Added <code>{cid}</code> as <b>{role}</b>"
                    + (f" ({esc(title)})" if title else ""),
                    parse_mode="HTML")


@router.message(Command("removechannel"))
async def cmd_removechannel(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    parts = (msg.text or "").split()
    if len(parts) < 2:
        await msg.reply("Usage: <code>/removechannel &lt;chat_id&gt;</code>",
                        parse_mode="HTML")
        return
    cid = parse_channel_id(parts[1])
    if not cid:
        await msg.reply("❌ Bad chat id.")
        return
    await repo.remove_channel(cid)
    await msg.reply(f"🗑 Removed <code>{cid}</code>.", parse_mode="HTML")


@router.message(Command("listchannels"))
async def cmd_listchannels(msg: Message, bot: Bot) -> None:
    """v2.5: each channel shows its TITLE as a clickable link to the channel.
    Titles are refreshed live via getChat and cached back to the DB."""
    if await _reject_non_admin(msg):
        return
    rows = await repo.list_all_channels()
    if not rows:
        await msg.reply("💤 No channels registered.")
        return
    lines = ["<b>Registered channels</b>"]
    for r in rows:
        cid = int(r["chat_id"])
        title = (r.get("title") or "").strip()
        # Lazily resolve titles via getChat once, cache in DB.
        if not title:
            try:
                chat = await bot.get_chat(cid)
                title = getattr(chat, "title", "") or ""
                if title:
                    await repo.update_channel_title(cid, title)
            except Exception:
                title = ""
        if not title:
            title = str(cid)
        # v2.6: prefer the channel's real invite link (bot is admin, so
        # export_chat_invite_link works). Cached in settings so we only call
        # the API once per channel. Falls back to t.me/c/<id> when the bot
        # lacks permission or the channel is public without a link.
        ck = f"invite:{cid}"
        link = await repo.get_setting(ck)
        if not link:
            try:
                link = await bot.export_chat_invite_link(cid)
                await repo.set_setting(ck, link)
            except Exception:
                uname_link = None
                try:
                    chat2 = await bot.get_chat(cid)
                    uname = getattr(chat2, "username", None)
                    if uname:
                        uname_link = f"https://t.me/{uname}"
                except Exception:
                    pass
                if uname_link:
                    link = uname_link
                    await repo.set_setting(ck, link)
                else:
                    bare = (str(cid).replace("-100", "", 1)
                            if str(cid).startswith("-100") else str(cid))
                    link = f"https://t.me/c/{bare}"
        lines.append(f'• <a href="{link}">{esc(title)}</a> '
                     f'<code>{cid}</code> — {r["role"]}')
    await msg.reply("\n".join(lines), parse_mode="HTML",
                    disable_web_page_preview=True)


@router.message(Command("setlog"))
async def cmd_setlog(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    parts = (msg.text or "").split()
    if len(parts) < 2:
        await msg.reply("Usage: <code>/setlog &lt;chat_id&gt;</code>", parse_mode="HTML")
        return
    cid = parse_channel_id(parts[1])
    if not cid:
        await msg.reply("❌ Bad chat id.")
        return
    # Remove any existing log channels first, then add the new one.
    existing = await repo.get_log_channel()
    if existing:
        await repo.remove_channel(int(existing["chat_id"]))
    await repo.add_channel(cid, "log", title=None)
    await msg.reply(f"✅ Log channel set to <code>{cid}</code>. "
                    f"Spoiler-forward trick will use this channel.",
                    parse_mode="HTML")


@router.message(Command("setcursor"))
async def cmd_setcursor(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    parts = (msg.text or "").split()
    if len(parts) < 3:
        await msg.reply("Usage: <code>/setcursor &lt;chat_id&gt; "
                        "&lt;t.me/c/link&gt;</code>", parse_mode="HTML")
        return
    cid = parse_channel_id(parts[1])
    link = parse_tme_link(parts[2])
    if not cid or not link:
        await msg.reply("❌ Bad chat id or link.")
        return
    _lcid, _uname, mid = link
    # Set cursor to mid-1 so next capture is mid.
    await repo.set_cursor(cid, max(0, int(mid) - 1))
    await msg.reply(f"✅ Cursor for <code>{cid}</code> set to "
                    f"<code>{mid - 1}</code>. Next capture: msg <b>{mid}</b>.",
                    parse_mode="HTML")


# ------------------------- admins -------------------------
@router.message(Command("addadmin"))
async def cmd_addadmin(msg: Message) -> None:
    if await _reject_non_super(msg):
        return
    parts = (msg.text or "").split()
    if len(parts) < 2:
        await msg.reply("Usage: <code>/addadmin &lt;user_id&gt;</code>", parse_mode="HTML")
        return
    uid = to_int(parts[1])
    if not uid:
        await msg.reply("❌ Bad user id.")
        return
    await repo.add_admin(int(uid), is_super=False)
    await msg.reply(f"✅ Added admin <code>{uid}</code>.", parse_mode="HTML")


@router.message(Command("addsuperadmin"))
async def cmd_addsuperadmin(msg: Message) -> None:
    if await _reject_non_super(msg):
        return
    parts = (msg.text or "").split()
    if len(parts) < 2:
        await msg.reply("Usage: <code>/addsuperadmin &lt;user_id&gt;</code>",
                        parse_mode="HTML")
        return
    uid = to_int(parts[1])
    if not uid:
        await msg.reply("❌ Bad user id.")
        return
    await repo.add_admin(int(uid), is_super=True)
    await msg.reply(f"⭐ Added super-admin <code>{uid}</code>.", parse_mode="HTML")


@router.message(Command("removeadmin"))
async def cmd_removeadmin(msg: Message) -> None:
    if await _reject_non_super(msg):
        return
    parts = (msg.text or "").split()
    if len(parts) < 2:
        await msg.reply("Usage: <code>/removeadmin &lt;user_id&gt;</code>", parse_mode="HTML")
        return
    uid = to_int(parts[1])
    if not uid:
        await msg.reply("❌ Bad user id.")
        return
    await repo.remove_admin(int(uid))
    await msg.reply(f"🗑 Removed admin <code>{uid}</code>.", parse_mode="HTML")


@router.message(Command("listadmins"))
async def cmd_listadmins(msg: Message, bot: Bot) -> None:
    """v2.6: username/first-name with an embedded profile link (tg://user?id=)."""
    if await _reject_non_admin(msg):
        return
    rows = await repo.list_admins()
    if not rows:
        await msg.reply("💤 No admins registered.")
        return
    lines = ["<b>Admins</b>"]
    for r in rows:
        uid = int(r["user_id"])
        tag = "⭐ super" if int(r.get("is_super") or 0) else "admin"
        name = ""
        try:
            chat = await bot.get_chat(uid)
            uname = getattr(chat, "username", None)
            fname = getattr(chat, "first_name", "") or ""
            name = f"@{uname}" if uname else (fname or str(uid))
        except Exception:
            name = str(uid)
        lines.append(f'• <a href="tg://user?id={uid}">{esc(name)}</a> — {tag}')
    await msg.reply("\n".join(lines), parse_mode="HTML")


# ------------------------- favorites -------------------------
@router.message(Command("favs"))
async def cmd_favs(msg: Message, bot: Bot) -> None:
    """List saved files with the cover TITLE as a clickable deep link.
    Tapping a title re-delivers that post's files (t.me/<bot>?start=get_<code>)."""
    await _bootstrap_super(msg.from_user.id)
    await _track_user(msg)
    rows = await repo.list_favorites(msg.from_user.id)
    if not rows:
        await msg.reply("💤 No saved files.")
        return
    from ..utils import first_line, clean_caption
    try:
        me = await bot.get_me()
        bot_name = me.username or ""
    except Exception:
        bot_name = ""
    lines = ["<b>❤️ Your saved files</b>"]
    for i, r in enumerate(rows[:50], start=1):
        title = first_line(clean_caption(r.get("caption")), 60) or "Untitled"
        code = r.get("code") or ""
        if bot_name and code:
            link = f"https://t.me/{bot_name}?start=get_{code}"
            lines.append(f'{i}. <a href="{link}">{esc(title)}</a>')
        else:
            lines.append(f"{i}. {esc(title)}")
    await msg.reply("\n".join(lines), parse_mode="HTML",
                    disable_web_page_preview=True)


@router.message(Command("rfavs"))
async def cmd_rfavs(msg: Message) -> None:
    await _bootstrap_super(msg.from_user.id)
    parts = (msg.text or "").split()
    if len(parts) < 2:
        await msg.reply("Usage: <code>/rfavs &lt;#N&gt;</code>\n"
                        "Removes the given post from your favorites.",
                        parse_mode="HTML")
        return
    from ..utils import parse_hash_number
    n = parse_hash_number(parts[1])
    if not n:
        await msg.reply("❌ Bad #N.")
        return
    row = await repo.get_post_by_number(int(n))
    if not row:
        await msg.reply(f"❌ No post #{n}.")
        return
    removed = await repo.remove_favorites_for_cover(
        msg.from_user.id, int(row["source_chat_id"]), int(row["source_message_id"]))
    await msg.reply(f"🗑 Removed #{n} from favorites ({removed} file(s)).")
