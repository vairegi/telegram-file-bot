"""v4.3: admin commands for the VPLINK shortener verification gate.

  /shortener on|off|status     toggle + inspect the gate
  /shortenerapi <url>          VPLINK api base (…?api=TOKEN&url=)
  /setverifytime <hours>       how long one verify unlocks (default 6, 1-168)
  /shortenermsg <text>         landing-page/overlay heading (clear = default)
  /shortenerbotmsg <text>      bot-DM gate text (clear = default)
  /verifymsg <text>            post-verification success text (clear = default)
  /shortenerbtn <label> | <url>   add a secondary button
  /clearshortenerbtns          remove ALL secondary buttons
"""
from __future__ import annotations

import logging
import re
import time

from aiogram import Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message

from ..services import linkguard as lg
from ..services import repo, shortener as sh
from ..utils import esc
from .setup_cmds import _reject_non_admin

log = logging.getLogger("shortener_cmds")
router = Router(name="shortener_cmds")


def _args(msg: Message) -> str:
    return (msg.text or "").partition(" ")[2].strip()


async def _set_or_clear(msg: Message, key: str, label: str) -> None:
    """Shared handler for the three text-setting commands ('clear' = default)."""
    val = _args(msg)
    if not val:
        cur = (await repo.get_setting(key)) or ""
        await msg.reply(f"Current {label}:\n" + (f"<code>{esc(cur)}</code>" if cur
                        else "<i>(default)</i>"), parse_mode="HTML")
        return
    await repo.set_setting(key, None if val.lower() == "clear" else val)
    await msg.reply(f"✅ {label} {'reset to default' if val.lower() == 'clear' else 'updated'}.")


@router.message(Command("shortener"))
async def cmd_shortener(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    arg = _args(msg).lower()
    if arg == "on":
        await repo.set_setting("shortener_enabled", "1")
        await msg.reply("✅ Shortener gate is now <b>ON</b>.", parse_mode="HTML")
        return
    if arg == "off":
        await repo.set_setting("shortener_enabled", None)
        await msg.reply("❌ Shortener gate is now <b>OFF</b> — files deliver instantly.",
                        parse_mode="HTML")
        return
    # default / "status"
    enabled = await sh.is_enabled()
    active = await sh.active_providers()
    ttl = await sh.get_ttl_hours()
    btns = await sh.get_secondary_buttons()
    await msg.reply(
        "<b>🔗 Shortener Gate</b>\n"
        f"status: <b>{'ON ✅' if enabled else 'OFF ❌'}</b>\n"
        f"api: <b>{'✅ active providers configured' if active else '❌ none active (gate fails open)'}</b>\n"
        f"verify unlock: <b>{ttl:g}h</b>\n"
        f"secondary buttons: <b>{len(btns)}</b>\n"
        f"providers (rotation): <b>{len(await sh.get_providers())}</b> — /shorteners\n"
        f"live tokens: <b>{await sh.token_count()}</b> · "
        f"unlocked users (DB): <b>{await sh.unlocked_count()}</b>\n\n"
        "<i>/shortener on · /shortener off · /shortenerapi · /setverifytime · "
        "/shortenermsg · /shortenerbotmsg · /verifymsg · /shortenerbtn · "
        "/clearshortenerbtns</i>",
        parse_mode="HTML")


@router.message(Command("shortenerapi"))
async def cmd_shortenerapi(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    val = _args(msg)
    if not val:
        cur = await sh.get_api_base()
        await msg.reply(
            ("Current API base: "
            + ("✅ set (hidden — it contains your token)" if cur else "<i>(not set)</i>"))
            + "\n\nSet it with:\n<code>/shortenerapi https://vplink.in/api?api=YOUR_TOKEN&url=</code>\n"
              "(end with the empty <code>url=</code> param — the destination is appended automatically)",
            parse_mode="HTML")
        return
    if "url=" not in val or not val.startswith("http"):
        await msg.reply("❌ Expected a full template like "
                        "<code>https://vplink.in/api?api=TOKEN&url=</code>", parse_mode="HTML")
        return
    try:
        await sh.add_provider("vplink", val, replace_legacy=True)
    except ValueError as exc:
        await msg.reply(f"❌ {esc(str(exc))}", parse_mode="HTML")
        return
    await repo.set_setting("shortener_api", val)

    # v5.0: re-push the shortener host into LinkGuard's finish2 referer
    # allowlist whenever the API base changes. No-op when LinkGuard is
    # off/unreachable (fail-open).
    try:
        if await lg.is_configured():
            from ..handlers.linkguard_cmds import push_ref_hosts
            await push_ref_hosts()
    except Exception:
        pass
    await msg.reply("✅ Shortener API saved. Test it with /shortener status.")


@router.message(Command("setverifytime"))
async def cmd_setverifytime(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    raw = _args(msg)
    try:
        hours = float(raw)
        if not (1 <= hours <= 168):
            raise ValueError
    except ValueError:
        await msg.reply("Usage: <code>/setverifytime 6</code> — hours, between 1 and 168.",
                        parse_mode="HTML")
        return
    await repo.set_setting("verify_ttl_hours", str(hours))
    await msg.reply(f"✅ One verification now unlocks for <b>{hours:g}h</b>.",
                    parse_mode="HTML")


@router.message(Command("shortenermsg"))
async def cmd_shortenermsg(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    await _set_or_clear(msg, "shortener_msg", "overlay/landing text")


@router.message(Command("shortenerbotmsg"))
async def cmd_shortenerbotmsg(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    await _set_or_clear(msg, "shortener_bot_msg", "bot-DM gate text")


@router.message(Command("verifymsg"))
async def cmd_verifymsg(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    await _set_or_clear(msg, "verify_msg", "post-verify success text")


@router.message(Command("shortenerbtn"))
async def cmd_shortenerbtn(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    args = _args(msg)
    if args.lower() == "clear" or "|" not in args:
        await msg.reply("Usage: <code>/shortenerbtn Button Label | https://…</code>\n"
                        "(<code>/clearshortenerbtns</code> removes all)",
                        parse_mode="HTML")
        return
    label, url = (p.strip() for p in args.split("|", 1))
    if not label or not url.startswith(("http://", "https://", "tg://")):
        await msg.reply("❌ Need a label and a link: <code>Label | https://…</code>",
                        parse_mode="HTML")
        return
    rows = await sh.get_secondary_buttons()
    rows.append([label[:60], url])
    await repo.set_setting_json("shortener_buttons", rows)
    await msg.reply(f"✅ Secondary button added ({len(rows)} total).")


@router.message(Command("clearshortenerbtns"))
async def cmd_clearshortenerbtns(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    await repo.set_setting_json("shortener_buttons", [])
    await msg.reply("✅ All secondary shortener buttons removed.")


# ---------------- v4.4: ban management ----------------
@router.message(Command("ban"))
async def cmd_ban(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    raw = _args(msg)
    try:
        uid = int(raw.split()[0])
    except (ValueError, IndexError):
        await msg.reply("Usage: <code>/ban &lt;user_id&gt;</code>", parse_mode="HTML")
        return
    reason = raw.partition(" ")[2].strip()
    await repo.ban_user(uid, reason)
    await msg.reply(f"🚫 User <code>{uid}</code> banned."
                    + (f" Reason: {esc(reason)}" if reason else ""), parse_mode="HTML")


@router.message(Command("unban"))
async def cmd_unban(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    raw = _args(msg)
    try:
        uid = int(raw.split()[0])
    except (ValueError, IndexError):
        await msg.reply("Usage: <code>/unban &lt;user_id&gt;</code>", parse_mode="HTML")
        return
    await repo.unban_user(uid)
    await repo.strikes_reset(uid)
    await msg.reply(f"✅ User <code>{uid}</code> unbanned — strikes reset to 0.",
                    parse_mode="HTML")


# v4.8: /banlist is now handled by handlers/richlist_cmds.py (rich table).
# This stub stays defined so old aliases keep matching, but the new router
# is registered FIRST in main.py, so this handler never actually runs.
async def _cmd_banlist_v47_stub(msg: Message) -> None:  # noqa: E501 (kept for compat)
    return


# ---------------------------------------------------------------------------
# v5.4: all providers are removable and independently pausable.
# ---------------------------------------------------------------------------
async def _sync_hosts():
    try:
        if await lg.is_configured():
            from .linkguard_cmds import push_ref_hosts
            await push_ref_hosts()
    except Exception:
        log.warning("LinkGuard host sync unavailable; provider settings saved")


@router.message(Command("shorteners"))
async def cmd_shorteners(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    providers = await sh.get_providers()
    lines = ["<b>🔗 Shortener rotation</b> — active providers only, one per solve."]
    for i, p in enumerate(providers):
        state = "🟢 ACTIVE" if p["enabled"] else "⏸ PAUSED"
        hosts = ", ".join(p["hosts"]) or "—"
        lines.append(f"<b>{i}. {esc(p['name'])}</b> · {state}\n"
                     f"   API: <code>{esc(sh.api_host(p['api']))}</code> · "
                     f"Hosts: <code>{esc(hosts)}</code>")
    if not any(p["enabled"] for p in providers):
        lines.append("⚠️ No active shorteners. Downloads currently bypass the shortener gate.")
    lines.append("\n/addshortener — guided setup (domain → API key → title)\n"
                 "/addshortener title | API | hosts — one-line form\n"
                 "/delshortener title-or-index\n/pause title-or-index\n/resume title-or-index\n"
                 "Indices are zero-based and can change after removal; titles are recommended.")
    await msg.reply("\n".join(lines), parse_mode="HTML")


# ---------------------------------------------------------------------------
# v5.6: guided /addshortener — domain → API key → title.
#
# Every family shortener speaks GET https://<host>/api?api=KEY&url=<dest>, so
# the bot builds the template itself instead of asking for one. Third-party
# protection services that expose the family-compatible route (e.g.
# LinkProtect's /api/shorten/compat?api=…&url=…) are added the same way: paste
# the full endpoint at step 1 and the path is kept.
# ---------------------------------------------------------------------------
class AddShortener(StatesGroup):
    endpoint = State()
    api_key = State()
    title = State()


WIZARD_TTL_SEC = 15 * 60     # an abandoned setup stops listening after 15 min


_ADD_BOX = ("<b>┌────────────────────┐\n"
            "│  ➕ ADD SHORTENER  │\n"
            "└────────────────────┘</b>\n")

_ADD_DOMAIN_PROMPT = (
    _ADD_BOX +
    "<b>Step 1 of 3 — domain</b>\n"
    "Send the shortener's domain:\n"
    "<blockquote><code>vplink.in</code> · <code>arolinks.com</code> · "
    "<code>liteshort.com</code></blockquote>\n"
    "Or paste the full API endpoint when the service gives you one:\n"
    "<blockquote><code>https://shortner-security.onrender.com/api/shorten/compat"
    "</code></blockquote>\n"
    "<i>/cancel at any step · the one-line form "
    "<code>/addshortener title | API | hosts</code> still works.</i>")


def _text_of(msg) -> str:
    return (getattr(msg, "text", "") or "").strip()


def _shape_html(base: str) -> str:
    """The mint URL with placeholders, safe for Telegram HTML parsing."""
    return f"{esc(base)}?api=<i>KEY</i>&amp;url=<i>LINK</i>"


def _is_private(msg) -> bool:
    chat = getattr(msg, "chat", None)
    return getattr(chat, "type", "private") in (None, "private")


async def _wizard_lost(msg, state: FSMContext) -> None:
    await state.clear()
    await msg.reply("⌛ That setup session expired. Start again with /addshortener.",
                    parse_mode="HTML")


async def _expired(msg, state: FSMContext, data: dict) -> bool:
    """True when the setup was left open too long — never swallow a later DM."""
    started = data.get("started_at")
    if started and time.time() - float(started) > WIZARD_TTL_SEC:
        await _wizard_lost(msg, state)
        return True
    return False


@router.message(Command("addshortener"))
async def cmd_addshortener(msg: Message, state: FSMContext) -> None:
    if await _reject_non_admin(msg):
        return
    raw = _args(msg)
    if raw:
        # One-line form (kept for scripts and muscle memory).
        parts = [p.strip() for p in raw.split("|")]
        if len(parts) not in (2, 3) or not parts[0] or not parts[1]:
            await msg.reply(
                "Usage: /addshortener title | https://example.com/api?api=KEY&url= | links.example.com\n"
                "Or send /addshortener alone for the guided 3-step setup.",
                parse_mode=None)
            return
        hosts = [h for h in re.split(r"[,\s]+", parts[2]) if h] if len(parts) == 3 else []
        try:
            provider = await sh.add_provider(parts[0], parts[1], hosts)
        except ValueError as exc:
            await msg.reply(f"❌ {esc(str(exc))}", parse_mode="HTML")
            return
        await _sync_hosts()
        await state.clear()
        await msg.reply(f"✅ Added <b>{esc(provider['name'])}</b> — ACTIVE. "
                        "New verifications rotate through active providers only.",
                        parse_mode="HTML")
        return

    if not _is_private(msg):
        await msg.reply("Run /addshortener in a private chat with me — the API key "
                        "must never be posted in a group.", parse_mode="HTML")
        return
    await state.set_state(AddShortener.endpoint)
    await state.set_data({"started_at": time.time()})
    await msg.reply(_ADD_DOMAIN_PROMPT, parse_mode="HTML")


@router.message(Command("cancel"))
async def cmd_cancel_add(msg: Message, state: FSMContext) -> None:
    current = await state.get_state()
    if current and str(current).startswith("AddShortener"):
        await state.clear()
        await msg.reply("✖ Cancelled — nothing was saved.", parse_mode="HTML")
        return
    await msg.reply("Nothing to cancel.", parse_mode="HTML")


@router.message(AddShortener.endpoint)
async def add_step_domain(msg: Message, state: FSMContext) -> None:
    if await _reject_non_admin(msg):
        await state.clear()
        return
    text = _text_of(msg)
    if text.startswith("/"):
        return                      # another command: let its handler run
    if await _expired(msg, state, await state.get_data()):
        return
    try:
        base, host, custom = sh.normalize_endpoint(text)
    except ValueError as exc:
        await msg.reply(f"❌ {esc(str(exc))}\n\nSend the domain again "
                        "(e.g. <code>vplink.in</code>) or /cancel.", parse_mode="HTML")
        return
    await state.update_data(endpoint=base, host=host, custom=custom,
                            started_at=time.time())
    await state.set_state(AddShortener.api_key)
    note = ("🔎 Custom API endpoint detected — its path is kept as-is.\n" if custom else "")
    await msg.reply(
        _ADD_BOX +
        "<b>Step 2 of 3 — API key</b>\n"
        f"{note}Domain: <b>{esc(host)}</b>\n"
        f"Each link will be minted with:\n<code>{_shape_html(base)}</code>\n\n"
        "Send the <b>API key / token</b> for this service.\n"
        "<i>It is stored with the provider and never shown in the chat or "
        "in /shorteners.</i>\n/cancel to stop.",
        parse_mode="HTML")


@router.message(AddShortener.api_key)
async def add_step_key(msg: Message, state: FSMContext) -> None:
    if await _reject_non_admin(msg):
        await state.clear()
        return
    text = _text_of(msg)
    if text.startswith("/"):
        return
    data = await state.get_data()
    if await _expired(msg, state, data):
        return
    endpoint = data.get("endpoint")
    if not endpoint:
        await _wizard_lost(msg, state)
        return
    try:
        template, host, custom = sh.build_api_template(endpoint, text)
    except ValueError as exc:
        await msg.reply(f"❌ {esc(str(exc))}\n\nSend the API key again — or /cancel.",
                        parse_mode="HTML")
        return
    await state.update_data(template=template, started_at=time.time())
    await state.set_state(AddShortener.title)
    await msg.reply(
        _ADD_BOX +
        "<b>Step 3 of 3 — title</b>\n"
        f"Saved: <b>{esc(host)}</b> · key <code>{esc(sh.mask_secret(text))}</code> ✅\n"
        f"Call URL: <code>{esc(sh.mask_template(template))}</code>\n\n"
        "Send the <b>title</b> — that is the name /shorteners shows "
        "(e.g. <i>Vplink Main</i>, <i>LinkProtect</i>).\n"
        "<i>Before saving I mint one real test link, so a wrong key is caught now "
        "instead of at a user's download.</i>\n/cancel to stop.",
        parse_mode="HTML")


@router.message(AddShortener.title)
async def add_step_title(msg: Message, state: FSMContext) -> None:
    if await _reject_non_admin(msg):
        await state.clear()
        return
    text = _text_of(msg)
    if text.startswith("/"):
        return
    data = await state.get_data()
    if await _expired(msg, state, data):
        return
    template, host = data.get("template"), data.get("host")
    if not template or not host:
        await _wizard_lost(msg, state)
        return
    try:
        title = sh.validate_title(text)
    except ValueError as exc:
        await msg.reply(f"❌ {esc(str(exc))}\n\nSend the title again — or /cancel.",
                        parse_mode="HTML")
        return
    if any(p["name"].casefold() == title.casefold() for p in await sh.get_providers()):
        await msg.reply(f"❌ A shortener titled <b>{esc(title)}</b> already exists. "
                        "Pick another title (/shorteners lists them) — or /cancel.",
                        parse_mode="HTML")
        return
    try:
        sh.validate_provider(title, template, [host])
    except ValueError as exc:
        await state.clear()
        await msg.reply(f"❌ {esc(str(exc))}\nStart again with /addshortener.",
                        parse_mode="HTML")
        return

    await msg.reply("⏳ Testing the credentials with one real link…", parse_mode="HTML")
    ok, value = await sh.probe_shortener(template)
    if not ok:
        # Stay on the key step: a wrong key is the usual cause, and a provider
        # that is temporarily down can be retried with the same key.
        await state.set_state(AddShortener.api_key)
        await state.update_data(started_at=time.time())
        await msg.reply(
            f"❌ <b>The test link failed — nothing was saved.</b>\n"
            f"<blockquote>{esc(value)}</blockquote>\n"
            f"Endpoint: <code>{esc(sh.mask_template(template))}</code>\n\n"
            "Send the API key again to retry (or a corrected key). If the service "
            "is simply down, try again later — /cancel to stop.",
            parse_mode="HTML")
        return

    hosts = [host]
    short_host = sh.api_host(value)
    if short_host and short_host not in hosts:
        hosts.append(short_host)      # the real redirect host (needed by LinkGuard)
    try:
        provider = await sh.add_provider(title, template, hosts)
    except ValueError as exc:
        await state.set_state(AddShortener.title)
        await msg.reply(f"❌ {esc(str(exc))}", parse_mode="HTML")
        return

    await state.clear()
    await _sync_hosts()
    await msg.reply(
        f"✅ <b>{esc(provider['name'])}</b> added — 🟢 ACTIVE.\n"
        f"Endpoint: <code>{esc(sh.mask_template(template))}</code>\n"
        f"Redirect hosts: <code>{esc(', '.join(hosts))}</code>\n"
        f"Test link: {esc(value)}\n\n"
        "New verifications now rotate through the active providers — /shorteners.",
        parse_mode="HTML")


@router.message(Command("delshortener"))
async def cmd_delshortener(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    if not _args(msg):
        await msg.reply("Usage: /delshortener name-or-index — see /shorteners")
        return
    try:
        provider = await sh.remove_provider(_args(msg))
    except ValueError as exc:
        await msg.reply(f"❌ {esc(str(exc))}", parse_mode="HTML")
        return
    await _sync_hosts()
    text = f"🗑 Removed <b>{esc(provider['name'])}</b>. No new links will use this provider."
    if not await sh.active_providers():
        text += "\n⚠️ No active shorteners remain — downloads now bypass the shortener gate."
    await msg.reply(text, parse_mode="HTML")


async def _toggle_provider(msg, enabled):
    if await _reject_non_admin(msg):
        return
    command = "resume" if enabled else "pause"
    if not _args(msg):
        await msg.reply(f"Usage: /{command} name-or-index — see /shorteners")
        return
    try:
        provider = await sh.set_provider_enabled(_args(msg), enabled)
    except ValueError as exc:
        await msg.reply(f"❌ {esc(str(exc))}", parse_mode="HTML")
        return
    text = f"{'▶️ Resumed' if enabled else '⏸ Paused'} <b>{esc(provider['name'])}</b>."
    text += " Active providers only are used for new verifications."
    if not await sh.active_providers():
        text += "\n⚠️ No active shorteners remain — downloads now bypass the shortener gate."
    await msg.reply(text, parse_mode="HTML")


@router.message(Command("pause"))
async def cmd_pause(msg: Message) -> None:
    await _toggle_provider(msg, False)


@router.message(Command("resume"))
async def cmd_resume(msg: Message) -> None:
    await _toggle_provider(msg, True)
