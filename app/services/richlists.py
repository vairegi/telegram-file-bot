"""v4.9 — /banlist, /verified_users, /banmessage + daily download logging.

v4.9 changes to this module:
  * record_download() — counts how many POSTS a user actually fetched today.
  * build_verified_list() columns are now:
        # · Name · Elapsed · File · Link Type · Count · Tokens left
    (Category removed per owner request). v5.5: name uses a public username
    profile URL or native RichTextTextMention, never a raw tg:// RichTextUrl.
  * Tokens column comes from services/tokens.py (balance for today's wallet).

Logging happens at REDEMPTION/download time, not in repo.verified_set():
  shortener.consume_token_timed() -> record_verification() (v5.5 snapshot)
  Rescue callbacks only deliver files; they do not count as solves.
  posting.py (every delivered post)         -> record_download()
"""
from __future__ import annotations

import logging
from html import escape
import time
from typing import Optional
from zoneinfo import ZoneInfo

from . import browse, repo, tokens
from .recommend import parse_tags

log = logging.getLogger("richlists")

IST = ZoneInfo("Asia/Kolkata")
TABLE_CELL_LIMIT = 100
_NAME_MAX = 18

VCOLUMNS = ["#", "Name", "Elapsed", "File", "Link Type", "Count", "Tokens left"]


# ============================================================================
# Rich-table helpers
# ============================================================================
def _cell(text: str, header: bool = False) -> dict:
    c: dict = {"text": browse.rt(text)}
    if header:
        c["is_header"] = True
    return c


def rich_table(headers: list[str], rows: list[list[dict]],
               caption: str = "", striped: bool = True) -> dict:
    cells = [[_cell(h, header=True) for h in headers]] + rows
    blk: dict = {"type": "table", "cells": cells, "is_striped": bool(striped)}
    if caption:
        blk["caption"] = browse.rt(caption)
    return blk


def _wrap(title: str, table_block: dict, note: str = "") -> dict:
    blocks = [browse.block_heading(title, size=2), table_block]
    if note:
        blocks.append(browse.block_paragraph(note))
    return browse.rich_message(blocks)


async def send_rich_or_plain(bot, chat_id: int, rm: dict, plain_html: str,
                             reply_to: int = 0) -> None:
    try:
        payload = {"chat_id": chat_id, "rich_message": rm}
        if reply_to:
            payload["reply_parameters"] = {"message_id": reply_to}
        await browse.api_post(bot, "sendRichMessage", payload)
    except browse.BrowseError as e:
        log.warning("rich table rejected (%s) — falling back to plain", e)
        for chunk in _fallback_chunks(plain_html):
            await bot.send_message(chat_id, chunk, parse_mode="HTML",
                                   disable_web_page_preview=True)


def _fallback_chunks(html, limit=3200):
    """Split generated fallback rows without cutting links or <pre> blocks.
    Our table builders keep each individual row/link far below this limit.
    """
    out, lines, length, pre = [], [], 0, False
    for line in html.splitlines():
        if lines and length + len(line) + 1 > limit:
            out.append("\n".join(lines) + ("\n</pre>" if pre else ""))
            lines = ["<pre>"] if pre else []
            length = sum(len(x) + 1 for x in lines)
        lines.append(line)
        length += len(line) + 1
        if line == "<pre>":
            pre = True
        elif line == "</pre>":
            pre = False
    if lines:
        out.append("\n".join(lines))
    return out or [html]


# ============================================================================
# /banlist
# ============================================================================
async def _banned_rows() -> list[dict]:
    out: list[dict] = []
    try:
        from .. import mongo_db  # type: ignore
        if repo._mongo():
            async def _op(db):
                cur = db.user_directory.find(
                    {"banned": True},
                    {"user_id": 1, "username": 1, "first_name": 1,
                     "ban_reason": 1, "banned_at": 1})
                return await cur.to_list(length=None)
            docs = await mongo_db.with_retry(_op)
            for d in docs:
                out.append({"user_id": int(d.get("user_id") or d.get("_id")),
                            "username": d.get("username"),
                            "first_name": d.get("first_name"),
                            "reason": d.get("ban_reason") or "manual ban",
                            "banned_at": d.get("banned_at") or ""})
    except Exception as e:
        log.warning("mongo ban list failed (%s) — settings fallback", e)
    if not out:
        data = await repo.get_setting_json("banned_users", {}) or {}
        for uid, reason in data.items():
            out.append({"user_id": int(uid), "username": None,
                        "first_name": None,
                        "reason": ("manual ban" if reason is True
                                   else str(reason)),
                        "banned_at": ""})
    out.sort(key=lambda r: r.get("banned_at") or "", reverse=True)
    return out


def _user_label(r: dict) -> str:
    if r.get("username"):
        return "@" + str(r["username"])
    if r.get("first_name"):
        return str(r["first_name"])[:_NAME_MAX]
    return f"id:{r['user_id']}"


async def build_ban_list() -> tuple[dict, str, int]:
    rows = await _banned_rows()
    total = len(rows)
    headers = ["#", "User", "Detail", "Tap to copy"]
    cells: list[list[dict]] = []
    plain = [f"🚫 <b>Banned users — {total}</b>", "<pre>",
             f"{'#':<3} {'User':<20} {'Detail':<22} /unban"]
    for i, r in enumerate(rows[:TABLE_CELL_LIMIT], 1):
        label = _user_label(r)
        detail = (r.get("reason") or "manual ban")[:22]
        cells.append([_cell(str(i)), _cell(label), _cell(detail),
                      {"text": f"/unban {r['user_id']}"}])
        plain.append(f"{i:<3} {label:<20} {detail:<22} /unban {r['user_id']}")
    plain.append("</pre>")
    if total > TABLE_CELL_LIMIT:
        plain.append(f"… and {total - TABLE_CELL_LIMIT} more.")
    rm = _wrap(f"🚫 Banned users ({total})",
               rich_table(headers, cells),
               "Tap a row's /unban command to copy it.")
    return rm, "\n".join(plain), total


# ============================================================================
# Daily log (IST day key)
# ============================================================================
def _ist_day(ts: Optional[float] = None) -> str:
    import datetime as _dt
    t = _dt.datetime.fromtimestamp(ts or time.time(), tz=IST)
    return t.strftime("%Y-%m-%d")


def _log_key(day: Optional[str] = None) -> str:
    return f"verified_log:{day or _ist_day()}"


def detect_link_type(api_base: str) -> str:
    b = (api_base or "").lower()
    for name in ("vplink", "arolink", "shorturllink", "linkshortify",
                 "shortink", "gplinks"):
        if name in b:
            return name
    return "other" if b else "unknown"


async def _link_type_now() -> str:
    try:
        base = await repo.get_setting("shortener_api") or ""
    except Exception:
        base = ""
    return detect_link_type(base)


async def category_for_code(code: str) -> str:
    """Caption tags of a post (kept for other callers/logging)."""
    try:
        post = await repo.get_post_by_code(code)
        if not post:
            return ""
        tags = parse_tags(post.get("caption") or "")
        parts = []
        for sec in ("parodies", "tags", "artists"):
            for t in sorted(tags.get(sec, [])):
                if t not in parts:
                    parts.append(t)
                    if len(parts) >= 3:
                        return ", ".join(parts)
        return ", ".join(parts)
    except Exception:
        return ""


async def _bump(user_id: int, field: str, **extra) -> None:
    key = _log_key()
    data = await repo.get_setting_json(key, {}) or {}
    rec = data.get(str(user_id)) or {"count": 0, "downloads": 0,
                                     "link_type": ""}
    rec[field] = int(rec.get(field, 0)) + 1
    for k, v in extra.items():
        if v not in (None, ""):
            rec[k] = v
    rec["ts"] = time.time()
    data[str(user_id)] = rec
    await repo.set_setting_json(key, data)


async def record_verification(user_id: int, elapsed: Optional[float] = None,
                              category: str = "",
                              link_type: str = "", sent_at=None, event_id="") -> None:
    """Called once per successful shortener solve."""
    try:
        if event_id:
            from . import verification_history
            inserted = await verification_history.record(user_id, sent_at, elapsed,
                                                         link_type or "unknown", event_id)
            if not inserted:
                return  # retry of the same redemption must not bump daily count
        if not link_type:
            link_type = await _link_type_now()
        key = _log_key()
        data = await repo.get_setting_json(key, {}) or {}
        rec = data.get(str(user_id)) or {"count": 0, "downloads": 0,
                                         "link_type": ""}
        rec["count"] = int(rec.get("count", 0)) + 1
        if elapsed is not None:
            rec["elapsed"] = round(float(elapsed), 1)
        if category:
            rec["category"] = category[:60]
        if link_type:
            lt = set(filter(None, (rec.get("link_type") or "").split(",")))
            lt.add(link_type)
            rec["link_type"] = ",".join(sorted(lt))
        rec["ts"] = time.time()
        data[str(user_id)] = rec
        await repo.set_setting_json(key, data)
    except Exception as e:
        log.info("record_verification skipped: %s", e)


async def record_download(user_id: int, code: str = "") -> None:
    """Called for EVERY delivered post (1 post = 1 token spent)."""
    try:
        await _bump(int(user_id), "downloads")
    except Exception as e:
        log.info("record_download skipped: %s", e)


async def _today_log() -> dict:
    return await repo.get_setting_json(_log_key(), {}) or {}


DAY_PAGE_SIZE = 20          # v5.7: 20 users per page for /verified_users <n>d
MAX_DAY_OFFSET = 7         # "/verified_users 1d" … "7d"


def _ist_day_of_offset(days: int) -> str:
    """IST calendar day N days before today (0 = today)."""
    return _ist_day(time.time() - max(0, int(days)) * 86400)


async def build_verified_list(day_offset: int = 0, page: int = 1
                              ) -> tuple[dict, str, int, int]:
    """Verification overview.

    day_offset=0 → today since midnight IST (the v4.9 behaviour, unchanged).
    day_offset=1..7 → one past IST day ("/verified_users 1d" = yesterday),
    20 users per page. `page` is ignored for today, as before.
    """
    offset = max(0, int(day_offset))
    page = max(1, int(page))
    day = _ist_day() if offset == 0 else _ist_day_of_offset(offset)
    data = await repo.get_setting_json(_log_key(day), {}) or {}
    uids = [int(u) for u in data.keys()]
    directory: dict = {}
    try:
        directory = await repo.get_directory_users(uids) if uids else {}
    except Exception:
        directory = {}
    wallets: dict = {}
    try:
        wallets = await tokens.get_many(uids) if uids else {}
    except Exception:
        wallets = {}

    rows: list[dict] = []
    for uid_s, rec in data.items():
        uid = int(uid_s)
        d = directory.get(uid) or directory.get(str(uid)) or {}
        display = (d.get("first_name")
                   or (("@" + d["username"]) if d.get("username")
                       else f"id:{uid}"))
        w = wallets.get(uid) or {}
        rows.append({
            "uid": uid,
            "name": str(display)[:_NAME_MAX],
            "username": d.get("username"),
            "elapsed": rec.get("elapsed"),
            "downloads": int(rec.get("downloads", 0) or 0),
            "link_type": rec.get("link_type") or "—",
            "count": int(rec.get("count", 0) or 0),
            "tokens": int(w.get("tokens", 0) or 0),
            "expiry": float(w.get("expiry", 0) or 0),
            "ts": float(rec.get("ts", 0)),
        })
    rows.sort(key=lambda r: r["ts"])
    users = len(rows)
    solves = sum(r["count"] for r in rows)

    page_size = TABLE_CELL_LIMIT if offset == 0 else DAY_PAGE_SIZE
    start = 0 if offset == 0 else (page - 1) * page_size
    shown = rows[start:start + page_size]

    if offset == 0:
        title = f"✅ Verified users — {day}"
        first = (f"✅ <b>Verified users — {day} (since midnight IST): "
                 f"{users} users · {solves} solves</b>")
        note = (f"Since midnight IST · {users} users · {solves} solves · "
                f"File = posts fetched · Count = solves · Tokens expire "
                f"4:00 AM IST.")
    else:
        title = f"✅ Verified users — {day} ({offset}d ago)"
        first = (f"✅ <b>Verified users — {day} ({offset}d ago): "
                 f"{users} users · {solves} solves</b> · Page {page}")
        note = (f"Day {day}, midnight–midnight IST · {users} users · "
                f"{solves} solves · Page {page} · File = posts fetched · "
                f"Count = solves · Tokens expire 4:00 AM IST.")

    cells: list[list[dict]] = []
    plain = [first, "<pre>",
             f"{'#':<3} {'Name':<18} {'Elap':<6} {'File':<5} {'Link':<9} "
             f"{'Solve':<6} {'Tok':<4}"]
    for i, r in enumerate(shown, start + 1):
        el = f"{int(r['elapsed'])}s" if r.get("elapsed") is not None else "—"
        cells.append([
            _cell(str(i)),
            {"text": profile_text(r["uid"], r["name"], r.get("username"))},
            _cell(el),
            _cell(str(r["downloads"])),
            _cell(r["link_type"]),
            _cell(str(r["count"])),
            _cell(str(r["tokens"])),
        ])
        plain.append(f"{i:<3} {escape(r['name']):<18} {el:<6} {r['downloads']:<5} "
                     f"{escape(r['link_type']):<9} {r['count']:<6} {r['tokens']:<4}")
    plain.append("</pre>")
    plain.extend(profile_html(r["uid"], r["name"], r.get("username"))
                 for r in shown)
    if offset == 0:
        if users > TABLE_CELL_LIMIT:
            plain.append(f"… and {users - TABLE_CELL_LIMIT} more.")
    elif page * page_size < users:
        plain.append(f"… and {users - page * page_size} more.")
    rm = _wrap(title, rich_table(VCOLUMNS, cells), note)
    if offset and page * page_size < users:
        hint = f"Next: /verified_users {offset}d {page + 1}"
        rm["blocks"].append(browse.block_paragraph(hint))
        plain.append(hint)
    return rm, "\n".join(plain), users, solves


# ============================================================================
# Ban message template
# ============================================================================
DEFAULT_BAN_MESSAGE = (
    "🚫 <b>You have been banned</b>\n\n"
    "<blockquote>Bypass tools are strictly prohibited. Please solve the "
    "shortener manually.</blockquote>\n"
    "<i>Last elapsed:</i> <code>{elapsed}s</code>")


async def get_ban_message() -> str:
    raw = (await repo.get_setting("ban_message")) or ""
    return raw.strip() or DEFAULT_BAN_MESSAGE


def render_ban_message(template: str, elapsed: float, user_id: int) -> str:
    try:
        return template.format(elapsed=f"{elapsed:.1f}", user_id=user_id)
    except (KeyError, IndexError, ValueError):
        return template


# v5.5: use a native text_mention, not tg://user encoded as an ordinary URL.
def profile_text(uid, name, username=None):
    import re
    username = str(username or "").lstrip("@")
    if re.fullmatch(r"[A-Za-z0-9_]{1,32}", username):
        return browse.rt_url(str(name), f"https://t.me/{username}?profile")
    return {"type": "text_mention", "text": str(name),
            "user": {"id": int(uid), "is_bot": False, "first_name": str(name)}}


def profile_html(uid, name, username=None):
    node = profile_text(uid, name, username)
    url = node.get("url") or f"tg://user?id={int(uid)}"
    # Here tg://user is an HTML mention consumed by the Bot API, NOT a raw
    # RichTextUrl. Telegram turns it into a mention entity for the client.
    return f'<a href="{escape(url, quote=True)}">{escape(str(name))}</a>'


async def build_verified_user(user_id, page=1):
    from . import verification_history
    uid = int(user_id)
    directory = (await repo.get_directory_users([uid])).get(uid) or {}
    name = directory.get("first_name") or directory.get("username") or f"id:{uid}"
    wallet = await tokens.get_wallet(uid)
    rows, total = await verification_history.history(uid, page=page, page_size=20)
    from datetime import datetime
    def stamp(ts):
        return datetime.fromtimestamp(float(ts), IST).strftime("%d %b %Y, %I:%M:%S %p") if ts else "Not recorded"
    cells, plain = [], [f"👤 {profile_html(uid, name, directory.get('username'))} · <code>{uid}</code>"]
    plain.append("<b>TIME (IST) | SOLVE | TYPE</b>")
    for row in rows:
        when = stamp(row.get("sent_at"))
        elapsed = row.get("elapsed")
        solve = f"{float(elapsed):.1f}s" if elapsed is not None else "Not recorded"
        provider = row.get("provider") or "unknown"
        cells.append([_cell(when), _cell(solve), _cell(provider)])
        plain.append(f"{when} | {solve} | {escape(provider)}")
    live = wallet['tokens'] if wallet['expiry'] > time.time() else 0
    note = (f"User ID: {uid} · Balance: {live} · {total} recorded solve(s) · Page {page}. "
            "TIME = link DM sent, IST. SOLVE = sent-to-redemption duration, including "
            "captcha, waiting and return to bot; not ad-page time alone. "
            "History starts with v5.5; earlier per-solve fields were not retained.")
    if not rows:
        cells = [[_cell("No recorded solves"), _cell("—"), _cell("—")]]
    rm = browse.rich_message([
        browse.block_heading("👤 Verification history", size=2),
        {"type": "paragraph", "text": profile_text(uid, name, directory.get("username"))},
        rich_table(["TIME (IST)", "SOLVE", "TYPE"], cells),
        browse.block_paragraph(note)])
    plain.append(escape(note))
    if page * 20 < total:
        hint = f"Next: /verified_users {uid} {page + 1}"
        rm["blocks"].append(browse.block_paragraph(hint))
        plain.append(hint)
    return rm, "\n".join(plain)
