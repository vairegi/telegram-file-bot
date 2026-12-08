"""v5.7 watermarks — /setwatermark wizard, /listwatermarks, preview buttons.

Wizard (admin only, one command, always adds a NEW watermark):

  1. send an image or a static sticker
  2. position: Top-Left · Top-Right · Bottom-Left · Bottom-Right · Center ·
     Custom X/Y (Custom asks X, then Y — percent of the image dimensions)
  3. size 1–100 (percent of the image width; height keeps the aspect)
  4. opacity 25/50/75/100 or Custom (1–100)
  5. a preview on the newest cover photo: Save · Start Over · Cancel
     → saved as {file_id, position_x, position_y, size_pct, opacity, added_at}

Every text step falls through to /cancel (the bot's shared /cancel handler in
shortener_cmds also clears a Watermark state). The wizard state lives in the
process memory (MemoryStorage) and expires after 15 minutes, exactly like the
guided /addshortener flow.
"""
from __future__ import annotations

import logging
import time
from io import BytesIO

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (BufferedInputFile, CallbackQuery, InlineKeyboardButton,
                           InlineKeyboardMarkup, Message)

from ..config import settings
from ..services import repo, tg, watermarks
from ..utils import esc
from .setup_cmds import _reject_non_admin

log = logging.getLogger("watermark_cmds")
router = Router(name="watermark_cmds")

WIZARD_TTL_SEC = 15 * 60


class Watermark(StatesGroup):
    image = State()
    position = State()
    size = State()
    opacity = State()
    preview = State()
    custom_x = State()
    custom_y = State()
    custom_opacity = State()


_BOX = (
    "<b>┌─────────────────────┐\n"
    "│  🖼 SET WATERMARK  │\n"
    "└─────────────────────┘</b>\n")


def _step(step: int) -> str:
    return f"<i>Step {step} of 5</i>\n"


def _cancel_row() -> list:
    return [InlineKeyboardButton(text="✖ Cancel", callback_data="wm:abort")]


# ============================================================================
# wizard helpers
# ============================================================================
def _text_of(msg) -> str:
    return (getattr(msg, "text", "") or "").strip()


def _skip_if_command(msg) -> None:
    """Let another command (e.g. /listwatermarks, /setwatermark) run mid-wizard."""
    if _text_of(msg).startswith("/"):
        raise SkipHandler


async def _reject_non_admin_cb(cb) -> bool:
    """Admin check for a button tap (cb.message.from_user is the BOT)."""
    uid = cb.from_user.id
    if (await repo.is_admin(uid)) or uid == settings.super_admin_id:
        return False
    await cb.answer("🚫 Admin only.", show_alert=True)
    return True


def _cb_msg(cb):
    return getattr(cb, "message", None)


def _image_prompt() -> str:
    return (_BOX + _step(1) +
            "<b>Send the watermark image or a sticker.</b>\n"
            "<blockquote>🖼 A photo or an image file works.\n"
            "🏷 A static sticker works too (animated/video stickers do not)."
            "</blockquote>\n"
            "<i>Every /setwatermark adds a NEW watermark — an existing one is "
            "never replaced.</i>\n/cancel at any step.")


def _position_kb() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="↖ Top-Left", callback_data="wm:pos:tl"),
         InlineKeyboardButton(text="↗ Top-Right", callback_data="wm:pos:tr")],
        [InlineKeyboardButton(text="↙ Bottom-Left", callback_data="wm:pos:bl"),
         InlineKeyboardButton(text="↘ Bottom-Right", callback_data="wm:pos:br")],
        [InlineKeyboardButton(text="🎯 Center", callback_data="wm:pos:center"),
         InlineKeyboardButton(text="✏️ Custom X/Y", callback_data="wm:pos:custom")],
        _cancel_row(),
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _position_prompt() -> str:
    return (_BOX + _step(2) +
            "<b>Where should the watermark sit?</b>\n"
            "<blockquote>Presets keep the watermark 2% inside the cover edge.\n"
            "Custom X/Y asks for two numbers: percent of the cover's width (X) "
            "and height (Y).</blockquote>")


def _size_prompt() -> str:
    return (_BOX + _step(3) +
            "<b>How big should it be?</b>\n"
            "Send a number from <b>1 to 100</b> — the watermark's width as a "
            "percentage of the cover's width.\n"
            "<i>Height follows automatically.</i>\n"
            "<blockquote>e.g. <code>15</code> — a small corner mark · "
            "<code>35</code> — a large mark</blockquote>\n/cancel to stop.")


def _opacity_kb() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="25%", callback_data="wm:op:25"),
         InlineKeyboardButton(text="50%", callback_data="wm:op:50")],
        [InlineKeyboardButton(text="75%", callback_data="wm:op:75"),
         InlineKeyboardButton(text="100%", callback_data="wm:op:100")],
        [InlineKeyboardButton(text="✏️ Custom", callback_data="wm:op:custom")],
        _cancel_row(),
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _opacity_prompt() -> str:
    return (_BOX + _step(4) +
            "<b>How opaque should it be?</b>\n"
            "<blockquote>25% = very faint · 100% = fully solid\n"
            "Custom takes any whole number 1–100.</blockquote>")


def _preview_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Save", callback_data="wm:save"),
        InlineKeyboardButton(text="🔄 Start Over", callback_data="wm:again"),
        InlineKeyboardButton(text="✖ Cancel", callback_data="wm:abort"),
    ]])


def _fmt_size(v) -> str:
    return f"{float(v):g}"


async def _expired(msg, state: FSMContext, data: dict) -> bool:
    started = data.get("started_at")
    if started and time.time() - float(started) > WIZARD_TTL_SEC:
        await state.clear()
        await msg.reply("⌛ That watermark session expired. Start again with "
                        "/setwatermark.", parse_mode="HTML")
        return True
    return False


async def _reload_image(bot, file_id: str):
    raw = await watermarks.download(bot, file_id)
    if not raw:
        return None, None
    try:
        img = watermarks._open_image(raw)
    except Exception:
        return None, None
    return raw, img


async def _send_preview(bot: Bot, chat_id: int, data: dict) -> tuple[bool, str]:
    """Render the draft on the newest cover and send it as a photo.

    Returns (ok, error-or-empty). The computed top-left percentages are stored
    back into `data` so Save never re-derives them.
    """
    file_id = data.get("file_id")
    size_pct = float(data.get("size_pct") or 0)
    opacity = int(data.get("opacity") or 100)
    if not file_id or not (1 <= size_pct <= 100):
        return False, "The draft is incomplete — start again with /setwatermark."

    cover = await repo.latest_photo_cover()
    if not cover or not cover.get("file_id"):
        return False, ("No cover photo to preview on yet — publish at least one "
                       "cover first, then run /setwatermark again.")
    base_bytes = await watermarks.download(bot, cover["file_id"])
    wm_bytes, wm_img = await _reload_image(bot, file_id)
    if not base_bytes or not wm_bytes or wm_img is None:
        return False, ("Couldn't load the images for a preview — check the bot "
                       "logs, then start again with /setwatermark.")

    preset = data.get("position_key") or "custom"
    if preset == "custom":
        x = float(data.get("custom_x") or 0)
        y = float(data.get("custom_y") or 0)
    else:
        try:
            base_img = watermarks._open_image(base_bytes)
            x, y = watermarks.preset_position(
                preset, wm_img.size, base_img.size, size_pct)
        except Exception:
            return False, "Couldn't compute that position — start again."

    try:
        out = watermarks.render(base_bytes, wm_bytes, x, y, size_pct, opacity)
    except Exception as e:
        log.exception("watermark preview render failed: %s", e)
        return False, "Couldn't render the preview — check the bot logs."

    caption = (f"🖼 <b>Watermark preview</b>\n"
               f"<blockquote>Position: {esc(watermarks.describe_position({'position_x': x, 'position_y': y}))}\n"
               f"Size: <b>{_fmt_size(size_pct)}%</b> of the cover width\n"
               f"Opacity: <b>{opacity}%</b></blockquote>\n"
               f"<i>Applied to post "
               f"#{int(cover.get('post_number') or 0) or '—'} for this preview.</i>")
    data["position_x"] = x
    data["position_y"] = y
    data["preview_cover_id"] = cover.get("id")
    try:
        await tg.send_photo(bot, chat_id=chat_id,
                            photo=BufferedInputFile(out, filename="watermark-preview.jpg"),
                            caption=caption, reply_markup=_preview_kb())
    except Exception as e:
        log.exception("watermark preview send failed: %s", e)
        return False, "Couldn't send the preview — check the bot logs."
    return True, ""


async def _send_preview_for(bot: Bot, chat_id: int, wm: dict) -> tuple[bool, str]:
    """Preview an already-saved watermark (used by /listwatermarks)."""
    cover = await repo.latest_photo_cover()
    if not cover or not cover.get("file_id"):
        return False, "No cover photo to preview on yet."
    base_bytes = await watermarks.download(bot, cover["file_id"])
    wm_bytes, _ = await _reload_image(bot, wm["file_id"])
    if not base_bytes or not wm_bytes:
        return False, "Couldn't load the images for a preview."
    try:
        out = watermarks.render(base_bytes, wm_bytes,
                                float(wm["position_x"]), float(wm["position_y"]),
                                float(wm["size_pct"]), int(wm["opacity"]))
    except Exception as e:
        log.exception("watermark list preview failed: %s", e)
        return False, "Couldn't render the preview."
    caption = (f"🖼 <b>Watermark #{wm['id']} preview</b>\n"
               f"<blockquote>{esc(watermarks.describe_position(wm))} · "
               f"Size {_fmt_size(wm['size_pct'])}% · "
               f"Opacity {int(wm['opacity'])}%</blockquote>")
    try:
        await tg.send_photo(bot, chat_id=chat_id,
                            photo=BufferedInputFile(out, filename="watermark-preview.jpg"),
                            caption=caption)
    except Exception as e:
        log.exception("watermark list preview send failed: %s", e)
        return False, "Couldn't send the preview."
    return True, ""


def _parse_number(text: str) -> float | None:
    raw = (text or "").strip().replace("%", "").replace(",", ".").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


# ============================================================================
# /setwatermark
# ============================================================================
@router.message(Command("setwatermark"))
async def cmd_setwatermark(msg: Message, state: FSMContext) -> None:
    if await _reject_non_admin(msg):
        return
    await state.set_state(Watermark.image)
    await state.set_data({"started_at": time.time()})
    await msg.reply(_image_prompt(), parse_mode="HTML")


@router.message(Watermark.image)
async def wm_step_image(msg: Message, state: FSMContext) -> None:
    if await _reject_non_admin(msg):
        await state.clear()
        return
    _skip_if_command(msg)             # let another command run (/cancel etc.)
    data = await state.get_data()
    if await _expired(msg, state, data):
        return

    file_id = None
    if getattr(msg, "photo", None):
        file_id = msg.photo[-1].file_id
    elif getattr(msg, "sticker", None):
        st = msg.sticker
        if getattr(st, "is_animated", False) or getattr(st, "is_video", False):
            await msg.reply("❌ That sticker is animated/video — Pillow can't "
                            "apply it. Send a static sticker or a normal image.",
                            parse_mode="HTML")
            return
        file_id = st.file_id
    elif getattr(msg, "document", None):
        doc = msg.document
        mime = (getattr(doc, "mime_type", "") or "").lower()
        name = (getattr(doc, "file_name", "") or "").lower()
        if (mime.startswith("image/") and not name.endswith((".tgs", ".webm"))):
            file_id = doc.file_id

    if not file_id:
        await msg.reply("❌ Send an image (photo or image file) or a static "
                        "sticker — /cancel to stop.", parse_mode="HTML")
        return

    probe = await watermarks.download(msg.bot, file_id)
    if not probe:
        await msg.reply("❌ Couldn't download that image — try sending it again "
                        "(as a photo) or /cancel.", parse_mode="HTML")
        return
    try:
        watermarks._open_image(probe)
    except Exception:
        await msg.reply("❌ That file isn't a readable image — send a JPG/PNG "
                        "photo, a static sticker, or /cancel.", parse_mode="HTML")
        return

    await state.update_data(file_id=file_id, started_at=time.time())
    await state.set_state(Watermark.position)
    await msg.reply(_position_prompt(), parse_mode="HTML",
                    reply_markup=_position_kb())


@router.message(Watermark.position)
async def wm_step_position_text(msg: Message, state: FSMContext) -> None:
    _skip_if_command(msg)
    if await _expired(msg, state, await state.get_data()):
        return
    await msg.reply("Please pick a position with the buttons above — or /cancel.",
                    parse_mode="HTML", reply_markup=_position_kb())


@router.callback_query(F.data.startswith("wm:pos:"))
async def wm_cb_position(cb: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if await _reject_non_admin_cb(cb):
        return
    if _cb_msg(cb) is None:
        await cb.answer("This message is no longer available.")
        return
    data = await state.get_data()
    if await _expired(cb.message, state, data):
        await cb.answer("Session expired.")
        return
    if not data.get("file_id"):
        await state.clear()
        await cb.answer()
        await cb.message.reply("⌛ Session lost — start again with /setwatermark.",
                               parse_mode="HTML")
        return
    key = (cb.data or "").split(":", 2)[2]
    if key not in watermarks.POSITION_PRESETS:
        await cb.answer("Unknown position.")
        return
    await state.update_data(position_key=key, started_at=time.time())
    await cb.answer()
    if key == "custom":
        await state.set_state(Watermark.custom_x)
        await cb.message.reply(
            _BOX + _step(2) +
            "<b>Custom X</b>\nSend X as a percentage of the cover width "
            "(0–100).\n<blockquote><code>0</code> = left edge · "
            "<code>100</code> = right edge</blockquote>\n/cancel to stop.",
            parse_mode="HTML")
        return
    await state.set_state(Watermark.size)
    await cb.message.reply(_size_prompt(), parse_mode="HTML")


@router.message(Watermark.custom_x)
async def wm_step_custom_x(msg: Message, state: FSMContext) -> None:
    _skip_if_command(msg)
    data = await state.get_data()
    if await _expired(msg, state, data):
        return
    val = _parse_number(_text_of(msg))
    if val is None or not (0 <= val <= 100):
        await msg.reply("❌ X must be a number from 0 to 100 — send it again "
                        "or /cancel.", parse_mode="HTML")
        return
    await state.update_data(custom_x=round(val, 2), started_at=time.time())
    await state.set_state(Watermark.custom_y)
    await msg.reply(
        _BOX + _step(2) +
        f"<b>Custom Y</b>\nX = <b>{val:g}%</b>. Now send Y as a percentage of "
        f"the cover height (0–100).\n<blockquote><code>0</code> = top edge · "
        f"<code>100</code> = bottom edge</blockquote>\n/cancel to stop.",
        parse_mode="HTML")


@router.message(Watermark.custom_y)
async def wm_step_custom_y(msg: Message, state: FSMContext) -> None:
    _skip_if_command(msg)
    data = await state.get_data()
    if await _expired(msg, state, data):
        return
    val = _parse_number(_text_of(msg))
    if val is None or not (0 <= val <= 100):
        await msg.reply("❌ Y must be a number from 0 to 100 — send it again "
                        "or /cancel.", parse_mode="HTML")
        return
    await state.update_data(custom_y=round(val, 2), started_at=time.time())
    await state.set_state(Watermark.size)
    await msg.reply(_size_prompt(), parse_mode="HTML")


@router.message(Watermark.size)
async def wm_step_size(msg: Message, state: FSMContext) -> None:
    _skip_if_command(msg)
    data = await state.get_data()
    if await _expired(msg, state, data):
        return
    val = _parse_number(_text_of(msg))
    if val is None or not (1 <= val <= 100):
        await msg.reply("❌ Size must be a number from 1 to 100 — send it again "
                        "or /cancel.", parse_mode="HTML")
        return
    await state.update_data(size_pct=round(val, 2), started_at=time.time())
    await state.set_state(Watermark.opacity)
    await msg.reply(_opacity_prompt(), parse_mode="HTML",
                    reply_markup=_opacity_kb())


@router.message(Watermark.opacity)
async def wm_step_opacity_text(msg: Message, state: FSMContext) -> None:
    _skip_if_command(msg)
    if await _expired(msg, state, await state.get_data()):
        return
    await msg.reply("Please pick an opacity with the buttons above — or /cancel.",
                    parse_mode="HTML", reply_markup=_opacity_kb())


@router.callback_query(F.data.startswith("wm:op:"))
async def wm_cb_opacity(cb: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if await _reject_non_admin_cb(cb):
        return
    if _cb_msg(cb) is None:
        await cb.answer("This message is no longer available.")
        return
    data = await state.get_data()
    if await _expired(cb.message, state, data):
        await cb.answer("Session expired.")
        return
    if not data.get("file_id"):
        await state.clear()
        await cb.answer()
        await cb.message.reply("⌛ Session lost — start again with /setwatermark.",
                               parse_mode="HTML")
        return
    raw = (cb.data or "").split(":", 2)[2]
    await cb.answer()
    if raw == "custom":
        await state.set_state(Watermark.custom_opacity)
        await cb.message.reply(
            _BOX + _step(4) +
            "<b>Custom opacity</b>\nSend a whole number from 1 to 100 "
            "(100 = fully solid).\n/cancel to stop.", parse_mode="HTML")
        return
    try:
        op = int(raw)
        if not (1 <= op <= 100):
            raise ValueError
    except ValueError:
        await cb.message.reply("❌ Unknown opacity — pick one of the buttons.",
                               parse_mode="HTML", reply_markup=_opacity_kb())
        return
    await state.update_data(opacity=op, started_at=time.time())
    await _show_preview(cb.message, state, bot, op)


@router.message(Watermark.custom_opacity)
async def wm_step_opacity(msg: Message, state: FSMContext, bot: Bot) -> None:
    _skip_if_command(msg)
    data = await state.get_data()
    if await _expired(msg, state, data):
        return
    val = _parse_number(_text_of(msg))
    if val is None or not (1 <= val <= 100) or val != int(val):
        await msg.reply("❌ Opacity must be a whole number from 1 to 100 — "
                        "send it again or /cancel.", parse_mode="HTML")
        return
    await state.update_data(opacity=int(val), started_at=time.time())
    await _show_preview(msg, state, bot, int(val))


async def _show_preview(msg: Message, state: FSMContext, bot: Bot,
                        opacity: int) -> None:
    await msg.reply("🎨 Rendering the preview…", parse_mode="HTML")
    data = await state.get_data()
    ok, err = await _send_preview(bot, msg.chat.id, data)
    if not ok:
        await state.clear()
        await msg.reply(f"❌ {esc(err)}", parse_mode="HTML")
        return
    await state.set_data(data)
    await state.set_state(Watermark.preview)


@router.message(Watermark.preview)
async def wm_step_preview_text(msg: Message, state: FSMContext) -> None:
    _skip_if_command(msg)
    if await _expired(msg, state, await state.get_data()):
        return
    await msg.reply("Use the buttons under the preview photo — Save, Start "
                    "Over or Cancel — or /cancel.", parse_mode="HTML")


@router.callback_query(F.data == "wm:save")
async def wm_cb_save(cb: CallbackQuery, state: FSMContext) -> None:
    if await _reject_non_admin_cb(cb):
        return
    if _cb_msg(cb) is None:
        await cb.answer("This message is no longer available.")
        return
    data = await state.get_data()
    if await _expired(cb.message, state, data):
        await cb.answer("Session expired.")
        return
    if not data.get("file_id") or "position_x" not in data:
        await state.clear()
        await cb.answer("Session lost.", show_alert=True)
        return
    try:
        wm = await watermarks.add_watermark(
            data["file_id"], data["position_x"], data["position_y"],
            data["size_pct"], int(data["opacity"]))
    except Exception:
        log.exception("watermark save failed")
        await cb.answer("❌ Save failed — check logs.", show_alert=True)
        return
    await state.clear()
    await cb.answer("✅ Saved")
    try:
        await cb.message.edit_caption(
            caption=(f"✅ <b>Watermark #{wm['id']} saved</b>\n"
                     f"<blockquote>{esc(watermarks.describe_position(wm))} · "
                     f"Size {_fmt_size(wm['size_pct'])}% · "
                     f"Opacity {int(wm['opacity'])}%</blockquote>\n"
                     "It is now in the random rotation — /listwatermarks."),
            parse_mode="HTML", reply_markup=None)
    except Exception:
        await cb.message.reply(
            f"✅ Watermark #{wm['id']} saved — /listwatermarks.", parse_mode="HTML")


@router.callback_query(F.data == "wm:again")
async def wm_cb_again(cb: CallbackQuery, state: FSMContext) -> None:
    if await _reject_non_admin_cb(cb):
        return
    if _cb_msg(cb) is None:
        await cb.answer("This message is no longer available.")
        return
    await cb.answer()
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await state.set_state(Watermark.image)
    await state.set_data({"started_at": time.time()})
    await cb.message.reply(_image_prompt(), parse_mode="HTML")


@router.callback_query(F.data == "wm:abort")
async def wm_cb_abort(cb: CallbackQuery, state: FSMContext) -> None:
    await cb.answer()
    await state.clear()
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await cb.message.reply("✖ Cancelled — nothing was saved.", parse_mode="HTML")


# ============================================================================
# /listwatermarks
# ============================================================================
@router.message(Command("listwatermarks"))
async def cmd_listwatermarks(msg: Message) -> None:
    if await _reject_non_admin(msg):
        return
    try:
        rows = await watermarks.list_watermarks()
    except Exception:
        log.exception("listwatermarks failed")
        await msg.reply("❌ Couldn't read the watermark list — check logs.",
                        parse_mode="HTML")
        return
    if not rows:
        await msg.reply("🖼 <b>No watermarks yet.</b>\n"
                        "Add the first one with /setwatermark.", parse_mode="HTML")
        return

    lines = [_BOX + f"<b>{len(rows)} watermark(s)</b> — one is picked at random "
             "for every cover post.\n"]
    buttons = []
    for i, wm in enumerate(rows, 1):
        lines.append(
            f"{i}. {esc(watermarks.describe_position(wm))} · "
            f"Size {_fmt_size(wm['size_pct'])}% · "
            f"Opacity {int(wm['opacity'])}%")
        buttons.append([
            InlineKeyboardButton(text=f"👁 Preview #{i}", callback_data=f"wm:lp:{wm['id']}"),
            InlineKeyboardButton(text=f"🗑 Delete #{i}", callback_data=f"wm:ld:{wm['id']}"),
        ])
    total = await watermarks.count_watermarks()
    if total > len(rows):
        lines.append(f"\n<i>… and {total - len(rows)} more — delete some to see "
                     "the rest.</i>")
    lines.append("\n<i>Preview applies it to the newest cover. Delete asks for "
                 "confirmation.</i>")
    await msg.reply("\n".join(lines), parse_mode="HTML",
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))


@router.callback_query(F.data.startswith("wm:lp:"))
async def wm_cb_list_preview(cb: CallbackQuery, bot: Bot) -> None:
    if await _reject_non_admin_cb(cb):
        return
    if _cb_msg(cb) is None:
        await cb.answer("This message is no longer available.")
        return
    try:
        wid = int((cb.data or "").split(":")[2])
    except Exception:
        await cb.answer("Bad data.")
        return
    wm = await watermarks.get_watermark(wid)
    if not wm:
        await cb.answer("That watermark no longer exists.", show_alert=True)
        return
    await cb.answer("Rendering…")
    ok, err = await _send_preview_for(bot, cb.message.chat.id, wm)
    if not ok:
        await cb.message.reply(f"❌ {esc(err)}", parse_mode="HTML")


@router.callback_query(F.data.startswith("wm:ld:"))
async def wm_cb_delete_ask(cb: CallbackQuery) -> None:
    if await _reject_non_admin_cb(cb):
        return
    if _cb_msg(cb) is None:
        await cb.answer("This message is no longer available.")
        return
    try:
        wid = int((cb.data or "").split(":")[2])
    except Exception:
        await cb.answer("Bad data.")
        return
    wm = await watermarks.get_watermark(wid)
    if not wm:
        await cb.answer("That watermark no longer exists.", show_alert=True)
        return
    await cb.answer()
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🗑 Yes, delete", callback_data=f"wm:ldc:{wid}"),
        InlineKeyboardButton(text="↩ Keep it", callback_data="wm:ldx"),
    ]])
    await cb.message.reply(
        f"🗑 <b>Delete watermark #{wid}?</b>\n"
        f"<blockquote>{esc(watermarks.describe_position(wm))} · "
        f"Size {_fmt_size(wm['size_pct'])}% · "
        f"Opacity {int(wm['opacity'])}%</blockquote>\n"
        "This cannot be undone.", parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data.startswith("wm:ldc:"))
async def wm_cb_delete_confirm(cb: CallbackQuery) -> None:
    if await _reject_non_admin_cb(cb):
        return
    if _cb_msg(cb) is None:
        await cb.answer("This message is no longer available.")
        return
    try:
        wid = int((cb.data or "").split(":")[2])
    except Exception:
        await cb.answer("Bad data.")
        return
    try:
        ok = await watermarks.delete_watermark(wid)
    except Exception:
        log.exception("watermark delete failed")
        await cb.answer("❌ Delete failed — check logs.", show_alert=True)
        return
    await cb.answer("Deleted." if ok else "Already gone.")
    try:
        await cb.message.edit_text(
            (f"🗑 <b>Watermark #{wid} deleted.</b>" if ok
             else f"ℹ️ Watermark #{wid} was already gone.") +
            "\n/listwatermarks shows the rest.", parse_mode="HTML")
    except Exception:
        pass


@router.callback_query(F.data == "wm:ldx")
async def wm_cb_delete_cancel(cb: CallbackQuery) -> None:
    await cb.answer()
    try:
        await cb.message.edit_text("↩ Kept — nothing was deleted.", parse_mode="HTML")
    except Exception:
        pass
