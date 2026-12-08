"""v5.7 watermark system — storage (Mongo + libsql) and Pillow rendering.

One watermark is a row/document:

    {file_id, position_x, position_y, size_pct, opacity, added_at}

* `file_id`       — the Telegram file the admin uploaded (photo or static sticker).
* `position_x/y`  — where the watermark's TOP-LEFT corner goes, as a percentage
                    of the cover image's width/height (0–100). `/setwatermark`
                    converts the preset buttons into these numbers at save time,
                    so posting only needs the numbers.
* `size_pct`      — watermark width as a percentage of the cover image width
                    (1–100); the height follows the watermark's own aspect.
* `opacity`       — 1–100 percent alpha multiplier.
* `added_at`      — ISO-8601 UTC stamp.

Posting picks ONE watermark per post at random; no watermark means the cover
is posted exactly as before. Every Pillow/IO failure is fail-open: the cover is
posted unwatermarked instead of dropping the post.
"""
from __future__ import annotations

import io
import logging
import random
from typing import Optional

from . import repo

log = logging.getLogger("watermarks")

MARGIN_PCT = 2.0          # preset inset from the edge, percent of the axis
MAX_LIST = 40             # defensive cap for one /listwatermarks message (2 buttons each)

# Preset keys used by the wizard buttons and stored position math.
POSITION_PRESETS = {
    "tl": "Top-Left",
    "tr": "Top-Right",
    "bl": "Bottom-Left",
    "br": "Bottom-Right",
    "center": "Center",
    "custom": "Custom X/Y",
}


# ============================================================================
# Storage
# ============================================================================
def _ensure_sql() -> None:
    """Idempotent table creation for the libsql backend (and old DBs that were
    initialised before v5.7). Same lazy pattern as verification_history."""
    repo.execute(
        "CREATE TABLE IF NOT EXISTS watermarks ("
        "  id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "  file_id TEXT NOT NULL,"
        "  position_x REAL NOT NULL,"
        "  position_y REAL NOT NULL,"
        "  size_pct REAL NOT NULL,"
        "  opacity INTEGER NOT NULL,"
        "  added_at TEXT NOT NULL)")


def _row_out(doc: dict) -> dict:
    """Normalise a Mongo doc or a SQL row to the public dict shape."""
    out = dict(doc)
    if "id" not in out and "_id" in out:
        out["id"] = int(out.pop("_id"))
    else:
        out.pop("_id", None)
    try:
        out["id"] = int(out["id"])
    except Exception:
        pass
    return out


async def add_watermark(file_id: str, position_x: float, position_y: float,
                        size_pct: float, opacity: int) -> dict:
    """Insert a NEW watermark. Never replaces or de-duplicates an existing one."""
    from ..utils import now_iso
    row = {
        "file_id": str(file_id),
        "position_x": round(float(position_x), 2),
        "position_y": round(float(position_y), 2),
        "size_pct": round(float(size_pct), 2),
        "opacity": int(opacity),
        "added_at": now_iso(),
    }
    if repo._mongo():
        from .. import mongo_db

        async def _op(db):
            _id = await mongo_db.next_counter("watermark_id")
            doc = {"_id": int(_id), **row}
            await db.watermarks.insert_one(doc)
            return doc
        return _row_out(await mongo_db.with_retry(_op))

    _ensure_sql()
    new_id = repo.insert(
        "INSERT INTO watermarks(file_id, position_x, position_y, size_pct, "
        "opacity, added_at) VALUES(?,?,?,?,?,?)",
        (row["file_id"], row["position_x"], row["position_y"],
         row["size_pct"], row["opacity"], row["added_at"]))
    row["id"] = int(new_id)
    return row


async def list_watermarks() -> list[dict]:
    """Every saved watermark, oldest first."""
    if repo._mongo():
        from .. import mongo_db

        async def _op(db):
            cur = db.watermarks.find({}).sort("_id", 1).limit(MAX_LIST)
            return await cur.to_list(length=MAX_LIST)
        docs = await mongo_db.with_retry(_op)
        return [_row_out(d) for d in docs]

    _ensure_sql()
    rows = repo.query_all(
        "SELECT id, file_id, position_x, position_y, size_pct, opacity, added_at "
        "FROM watermarks ORDER BY id ASC LIMIT ?", (MAX_LIST,))
    return [_row_out(r) for r in rows]


async def get_watermark(wid: int) -> Optional[dict]:
    wid = int(wid)
    if repo._mongo():
        from .. import mongo_db

        async def _op(db):
            return await db.watermarks.find_one({"_id": wid})
        doc = await mongo_db.with_retry(_op)
        return _row_out(doc) if doc else None

    _ensure_sql()
    row = repo.query_one(
        "SELECT id, file_id, position_x, position_y, size_pct, opacity, added_at "
        "FROM watermarks WHERE id = ?", (wid,))
    return _row_out(row) if row else None


async def delete_watermark(wid: int) -> bool:
    wid = int(wid)
    if repo._mongo():
        from .. import mongo_db

        async def _op(db):
            res = await db.watermarks.delete_one({"_id": wid})
            return bool(res.deleted_count)
        return await mongo_db.with_retry(_op)

    _ensure_sql()
    return repo.execute("DELETE FROM watermarks WHERE id = ?", (wid,)) > 0


async def count_watermarks() -> int:
    if repo._mongo():
        from .. import mongo_db

        async def _op(db):
            return await db.watermarks.count_documents({})
        return int(await mongo_db.with_retry(_op))

    _ensure_sql()
    return int(repo.query_scalar("SELECT count(*) FROM watermarks", (), 0))


async def pick_watermark() -> Optional[dict]:
    """One random watermark per post. None when none are saved."""
    rows = await list_watermarks()
    if not rows:
        return None
    return random.choice(rows)


# ============================================================================
# Geometry (pure, unit-tested)
# ============================================================================
def preset_position(preset: str, wm_size: tuple[int, int],
                    base_size: tuple[int, int], size_pct: float
                    ) -> tuple[float, float]:
    """Convert a preset button to the watermark's top-left percentages.

    The preset keeps the watermark's matching corner MARGIN_PCT inside the
    cover edge; size_pct is the watermark width as a percentage of the base
    width, so the height percentage follows from both aspect ratios.
    """
    wm_w, wm_h = wm_size
    base_w, base_h = base_size
    if wm_w <= 0 or wm_h <= 0 or base_w <= 0 or base_h <= 0:
        raise ValueError("bad image dimensions")
    wp = max(1.0, min(100.0, float(size_pct)))
    hp = wp * (wm_h / wm_w) * (base_w / base_h)
    m = MARGIN_PCT
    if preset == "tl":
        x, y = m, m
    elif preset == "tr":
        x, y = 100.0 - wp - m, m
    elif preset == "bl":
        x, y = m, 100.0 - hp - m
    elif preset == "br":
        x, y = 100.0 - wp - m, 100.0 - hp - m
    elif preset == "center":
        x, y = (100.0 - wp) / 2.0, (100.0 - hp) / 2.0
    else:
        raise ValueError(f"unknown preset: {preset}")
    return round(max(0.0, min(100.0, x)), 2), round(max(0.0, min(100.0, y)), 2)


def _open_image(data: bytes):
    from PIL import Image
    img = Image.open(io.BytesIO(data))
    img.load()
    return img


def cover_to_jpeg(img, quality: int = 95) -> bytes:
    """Encode a Pillow image as a photo-friendly JPEG, under Telegram's limit."""
    from PIL import Image
    out = img.convert("RGB")
    buf = io.BytesIO()
    out.save(buf, format="JPEG", quality=quality, optimize=True)
    data = buf.getvalue()
    if len(data) > 9_500_000:                      # keep under the 10 MB cap
        out.thumbnail((2560, 2560), Image.LANCZOS)
        buf = io.BytesIO()
        out.save(buf, format="JPEG", quality=85, optimize=True)
        data = buf.getvalue()
    return data


def render(base_bytes: bytes, wm_bytes: bytes, position_x: float,
           position_y: float, size_pct: float, opacity: int) -> bytes:
    """Apply one watermark to a cover image and return JPEG bytes.

    position_x/y are the watermark's top-left corner as percentages of the
    base image. The final position is clamped so the watermark can never be
    placed outside the picture. Raises on unreadable images — callers fail
    open and post the cover untouched.
    """
    from PIL import Image
    base = _open_image(base_bytes)
    wm = _open_image(wm_bytes)
    W, H = base.size
    pct = max(1.0, min(100.0, float(size_pct)))
    target_w = max(1, int(round(W * pct / 100.0)))
    ratio = target_w / float(wm.width)
    target_h = max(1, int(round(wm.height * ratio)))
    wm = wm.convert("RGBA").resize((target_w, target_h), Image.LANCZOS)
    op = max(1, min(100, int(opacity)))
    if op < 100:
        alpha = wm.getchannel("A").point(lambda a: int(a * op / 100.0))
        wm.putalpha(alpha)
    x = int(round(W * max(0.0, min(100.0, float(position_x))) / 100.0))
    y = int(round(H * max(0.0, min(100.0, float(position_y))) / 100.0))
    x = max(0, min(x, W - target_w))
    y = max(0, min(y, H - target_h))
    canvas = base.convert("RGBA")
    canvas.alpha_composite(wm, (x, y))
    return cover_to_jpeg(canvas)


def describe_position(wm: dict) -> str:
    """Human label for /listwatermarks — the stored numbers are the truth."""
    x = float(wm.get("position_x") or 0)
    y = float(wm.get("position_y") or 0)
    return f"X {x:g}% · Y {y:g}%"


# ============================================================================
# Telegram helpers (fail-open)
# ============================================================================
async def download(bot, file_id: str) -> Optional[bytes]:
    """Download a Telegram file to bytes. None on any failure."""
    try:
        buf = await bot.download(file_id)
        if buf is None:
            return None
        data = buf.getvalue() if hasattr(buf, "getvalue") else bytes(buf)
        return data or None
    except Exception as e:
        log.warning("watermark download failed: %s", e)
        return None
