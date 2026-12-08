"""v5.7 watermark system — real Pillow rendering, real storage on both engines,
the /setwatermark wizard and the cover-posting hook.

Local MongoDB on 127.0.0.1:27017 and a temporary libsql file; no Telegram calls
(the Bot is a stub, tg.send_photo is captured). Images are generated with
Pillow, so the geometry/opacity assertions read real output pixels.
"""
import asyncio
import io
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from PIL import Image

from app import db, mongo_db
from app.config import settings
from app.handlers import shortener_cmds, watermark_cmds as wm
from app.services import posting, repo, tg
from app.services import watermarks as ws


# --------------------------------------------------------------------------
# storage fixture (same pattern as the v5.4/v5.5/v5.6 suites)
# --------------------------------------------------------------------------
@pytest_asyncio.fixture(params=["turso", "mongo"])
async def storage(request, monkeypatch, tmp_path):
    repo.cache_flush()
    mode = request.param
    monkeypatch.setattr(settings, "db_backend", mode)
    if mode == "mongo":
        monkeypatch.setattr(settings, "mongodb_uri",
                            "mongodb://127.0.0.1:27017/?retryWrites=false")
        monkeypatch.setattr(settings, "mongodb_db_name", "wm_test_" + uuid4().hex)
        await mongo_db.reset_conn()
        await mongo_db._get_db().command("ping")
        await mongo_db.init_schema()
    else:
        monkeypatch.setattr(settings, "turso_database_url", str(tmp_path / "wm.db"))
        monkeypatch.setattr(settings, "turso_auth_token", "")
        db.reset_conn()
        db.init_schema()
    yield mode
    if mode == "mongo":
        await mongo_db._client.drop_database(settings.mongodb_db_name)
        await mongo_db.reset_conn()
    else:
        db.reset_conn()
    repo.cache_flush()


@pytest.fixture(autouse=True)
def _clear_wm_cache():
    posting._WM_BYTES_CACHE.clear()
    yield
    posting._WM_BYTES_CACHE.clear()


# --------------------------------------------------------------------------
# real images
# --------------------------------------------------------------------------
def png_bytes(w, h, color=(0, 0, 0, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


def jpeg_size(data: bytes):
    img = Image.open(io.BytesIO(data))
    img.load()
    return img.size, img.convert("RGB")


class FakeBot:
    """bot.download(file_id) → the bytes registered for that id."""

    def __init__(self, files: dict | None = None):
        self.files = files or {}
        self.downloads = []

    async def download(self, file_id):
        self.downloads.append(file_id)
        data = self.files.get(file_id)
        if data is None:
            raise RuntimeError("file not found")
        return io.BytesIO(data)


class FakeState:
    def __init__(self):
        self._state = None
        self._data = {}

    async def set_state(self, value):
        self._state = value if isinstance(value, str) else getattr(value, "state", str(value))

    async def get_state(self):
        return self._state

    async def set_data(self, data):
        self._data = dict(data or {})

    async def update_data(self, **kwargs):
        self._data.update(kwargs)

    async def get_data(self):
        return dict(self._data)

    async def clear(self):
        self._state = None
        self._data = {}


class Message:
    def __init__(self, text=None, uid=101, photo=None, sticker=None,
                 document=None, bot=None, chat_id=101):
        self.text = text
        self.from_user = SimpleNamespace(id=uid)
        self.chat = SimpleNamespace(id=chat_id, type="private")
        self.photo = photo
        self.sticker = sticker
        self.document = document
        self.bot = bot or FakeBot()
        self.replies = []
        self.last_kwargs = {}
        self.message_id = 1

    async def reply(self, text, **kwargs):
        self.replies.append(text)
        self.last_kwargs = kwargs

    async def answer(self, text, **kwargs):
        self.replies.append(text)

    @property
    def said(self):
        return "\n".join(self.replies)


class CbMessage:
    def __init__(self, chat_id=101):
        self.chat = SimpleNamespace(id=chat_id)
        self.message_id = 10
        self.replies = []
        self.edits = []

    async def reply(self, text, **kwargs):
        self.replies.append((text, kwargs))

    async def edit_caption(self, caption=None, **kwargs):
        self.edits.append(("caption", caption))

    async def edit_text(self, text, **kwargs):
        self.edits.append(("text", text))

    async def edit_reply_markup(self, reply_markup=None):
        self.edits.append(("markup", reply_markup))


class Cb:
    def __init__(self, data, uid=101, message=None):
        self.data = data
        self.from_user = SimpleNamespace(id=uid)
        self.message = message or CbMessage()
        self.answers = []

    async def answer(self, text=None, **kwargs):
        self.answers.append(text)


@pytest_asyncio.fixture
async def admin(monkeypatch):
    async def allow(_msg):
        return False

    async def allow_cb(_cb):
        return False

    monkeypatch.setattr(wm, "_reject_non_admin", allow)
    monkeypatch.setattr(wm, "_reject_non_admin_cb", allow_cb)
    yield allow


@pytest_asyncio.fixture
async def sent_photos(monkeypatch):
    sent = []

    async def fake_send_photo(bot, **kwargs):
        sent.append(kwargs)
        return SimpleNamespace(message_id=99)

    monkeypatch.setattr(wm.tg, "send_photo", fake_send_photo)
    yield sent


# ==========================================================================
# geometry (pure)
# ==========================================================================
def test_presets_anchor_corners_at_two_percent():
    wm_size, base = (200, 100), (800, 1000)
    assert ws.preset_position("tl", wm_size, base, 25) == (2.0, 2.0)
    # 25% of width = 200 px wide, 100 px tall → 10% of the base height
    x, y = ws.preset_position("tr", wm_size, base, 25)
    assert x == 73.0 and y == 2.0
    x, y = ws.preset_position("bl", wm_size, base, 25)
    assert x == 2.0 and y == 88.0
    x, y = ws.preset_position("br", wm_size, base, 25)
    assert x == 73.0 and y == 88.0
    x, y = ws.preset_position("center", wm_size, base, 25)
    assert x == 37.5 and y == 45.0


def test_preset_never_goes_outside_the_image():
    assert ws.preset_position("tr", (200, 100), (800, 1000), 100) == (0.0, 2.0)
    assert ws.preset_position("br", (200, 100), (800, 1000), 100)[0] == 0.0


def test_preset_rejects_bad_dimensions():
    with pytest.raises(ValueError):
        ws.preset_position("tl", (0, 0), (100, 100), 10)


def test_render_places_watermark_and_keeps_size():
    base = png_bytes(800, 1000, (255, 255, 255, 255))
    mark = png_bytes(100, 100, (255, 0, 0, 255))
    out = ws.render(base, mark, 0, 0, 25, 100)
    size, img = jpeg_size(out)
    assert size == (800, 1000)
    assert img.getpixel((10, 10))[0] > 200 and img.getpixel((10, 10))[1] < 60
    assert img.getpixel((700, 900)) == pytest.approx((255, 255, 255), abs=6)


def test_render_opacity_blends_towards_the_base():
    base = png_bytes(400, 400, (255, 255, 255, 255))
    mark = png_bytes(100, 100, (0, 0, 0, 255))
    full = jpeg_size(ws.render(base, mark, 0, 0, 50, 100))[1]
    pale = jpeg_size(ws.render(base, mark, 0, 0, 50, 25))[1]
    assert full.getpixel((10, 10))[0] < 20
    assert 90 < pale.getpixel((10, 10))[0] < 200
    assert pale.getpixel((10, 10))[0] > full.getpixel((10, 10))[0]


def test_render_clamps_position_to_the_picture():
    base = png_bytes(400, 400, (255, 255, 255, 255))
    mark = png_bytes(100, 100, (0, 0, 255, 255))
    out = ws.render(base, mark, 100, 100, 50, 100)
    _, img = jpeg_size(out)
    # clamped to the bottom-right corner: that corner must be blue
    assert img.getpixel((390, 390))[2] > 200


def test_render_rejects_unreadable_images():
    with pytest.raises(Exception):
        ws.render(b"not an image", png_bytes(10, 10), 0, 0, 10, 100)


def test_cover_to_jpeg_is_jpeg():
    out = ws.cover_to_jpeg(Image.new("RGBA", (120, 80), (10, 20, 30, 255)))
    assert out[:2] == b"\xff\xd8"


# ==========================================================================
# storage on both engines
# ==========================================================================
@pytest.mark.asyncio
async def test_add_list_get_delete_both_backends(storage):
    assert await ws.count_watermarks() == 0
    a = await ws.add_watermark("FILE_A", 2, 2, 15, 75)
    b = await ws.add_watermark("FILE_B", 73, 88, 25, 100)
    assert a["id"] != b["id"]
    assert a["file_id"] == "FILE_A" and a["size_pct"] == 15
    assert a["added_at"]
    rows = await ws.list_watermarks()
    assert [r["file_id"] for r in rows] == ["FILE_A", "FILE_B"]
    got = await ws.get_watermark(b["id"])
    assert got["position_x"] == 73 and got["opacity"] == 100
    assert await ws.count_watermarks() == 2
    assert await ws.delete_watermark(a["id"]) is True
    assert await ws.delete_watermark(a["id"]) is False
    assert [r["file_id"] for r in await ws.list_watermarks()] == ["FILE_B"]


@pytest.mark.asyncio
async def test_same_file_can_be_saved_twice_never_replaced(storage):
    await ws.add_watermark("SAME", 2, 2, 10, 50)
    await ws.add_watermark("SAME", 50, 50, 30, 100)
    rows = await ws.list_watermarks()
    assert len(rows) == 2
    assert {r["size_pct"] for r in rows} == {10, 30}


@pytest.mark.asyncio
async def test_pick_watermark_none_and_random(storage, monkeypatch):
    assert await ws.pick_watermark() is None
    await ws.add_watermark("A", 0, 0, 10, 100)
    second = await ws.add_watermark("B", 0, 0, 20, 100)
    monkeypatch.setattr(ws.random, "choice", lambda rows: rows[1])
    assert (await ws.pick_watermark())["id"] == second["id"]


# ==========================================================================
# wizard
# ==========================================================================
@pytest.mark.asyncio
async def test_wizard_preset_flow_saves(storage, admin, sent_photos):
    bot = FakeBot({"WMFILE": png_bytes(60, 60, (255, 0, 0, 255)),
                   "BASEFILE": png_bytes(300, 400)})
    state = FakeState()
    start = Message("/setwatermark", bot=bot)
    await wm.cmd_setwatermark(start, state)
    assert await state.get_state() == "Watermark:image"

    step = Message(photo=[SimpleNamespace(file_id="WMFILE")], bot=bot)
    await wm.wm_step_image(step, state)
    assert await state.get_state() == "Watermark:position"

    cb = Cb("wm:pos:tl")
    await wm.wm_cb_position(cb, state, bot)
    assert await state.get_state() == "Watermark:size"

    await wm.wm_step_size(Message("20", bot=bot), state)
    assert await state.get_state() == "Watermark:opacity"

    cover = await repo.insert_cover(-100, 1, "Test cover", "photo", "BASEFILE", None)
    assert cover

    cb = Cb("wm:op:50")
    await wm.wm_cb_opacity(cb, state, bot)
    assert await state.get_state() == "Watermark:preview"
    assert sent_photos, "a preview photo must be sent"
    from aiogram.types import BufferedInputFile
    photo = sent_photos[-1]["photo"]
    assert isinstance(photo, BufferedInputFile)
    assert getattr(photo, "filename", "") == "watermark-preview.jpg"
    assert "Watermark preview" in sent_photos[-1]["caption"]

    data = await state.get_data()
    assert data["position_x"] == 2.0 and data["position_y"] == 2.0

    cb = Cb("wm:save")
    await wm.wm_cb_save(cb, state)
    assert await state.get_state() is None
    rows = await ws.list_watermarks()
    assert len(rows) == 1
    assert rows[0]["file_id"] == "WMFILE"
    assert rows[0]["size_pct"] == 20 and rows[0]["opacity"] == 50


@pytest.mark.asyncio
async def test_wizard_custom_xy_flow(storage, admin, sent_photos):
    bot = FakeBot({"WMFILE": png_bytes(50, 50, (0, 0, 255, 255)),
                   "BASEFILE": png_bytes(300, 400)})
    state = FakeState()
    await wm.cmd_setwatermark(Message("/setwatermark", bot=bot), state)
    await wm.wm_step_image(Message(photo=[SimpleNamespace(file_id="WMFILE")], bot=bot), state)
    await wm.wm_cb_position(Cb("wm:pos:custom"), state, bot)
    assert await state.get_state() == "Watermark:custom_x"
    await wm.wm_step_custom_x(Message("90", bot=bot), state)
    assert await state.get_state() == "Watermark:custom_y"
    await wm.wm_step_custom_y(Message("95", bot=bot), state)
    assert await state.get_state() == "Watermark:size"
    await wm.wm_step_size(Message("30%", bot=bot), state)
    await wm.wm_cb_opacity(Cb("wm:op:custom"), state, bot)
    assert await state.get_state() == "Watermark:custom_opacity"
    await repo.insert_cover(-100, 1, "c", "photo", "BASEFILE", None)
    await wm.wm_step_opacity(Message("75", bot=bot), state, bot)
    assert await state.get_state() == "Watermark:preview"
    data = await state.get_data()
    assert data["position_x"] == 90 and data["position_y"] == 95
    await wm.wm_cb_save(Cb("wm:save"), state)
    rows = await ws.list_watermarks()
    assert rows and rows[0]["position_x"] == 90 and rows[0]["opacity"] == 75


@pytest.mark.asyncio
async def test_wizard_start_over_and_cancel(storage, admin, sent_photos):
    bot = FakeBot({"WMFILE": png_bytes(20, 20)})
    state = FakeState()
    await wm.cmd_setwatermark(Message("/setwatermark", bot=bot), state)
    await wm.wm_step_image(Message(photo=[SimpleNamespace(file_id="WMFILE")], bot=bot), state)
    await wm.wm_cb_again(Cb("wm:again"), state)
    assert await state.get_state() == "Watermark:image"
    assert (await state.get_data()).get("file_id") is None

    await wm.wm_step_image(Message(photo=[SimpleNamespace(file_id="WMFILE")], bot=bot), state)
    await wm.wm_cb_abort(Cb("wm:abort"), state)
    assert await state.get_state() is None
    assert await ws.count_watermarks() == 0


@pytest.mark.asyncio
async def test_wizard_rejects_bad_size_and_opacity(storage, admin, sent_photos):
    bot = FakeBot({"WMFILE": png_bytes(20, 20)})
    state = FakeState()
    await wm.cmd_setwatermark(Message("/setwatermark", bot=bot), state)
    await wm.wm_step_image(Message(photo=[SimpleNamespace(file_id="WMFILE")], bot=bot), state)
    await wm.wm_cb_position(Cb("wm:pos:center"), state, bot)
    for bad in ("0", "101", "abc", "-5"):
        msg = Message(bad, bot=bot)
        await wm.wm_step_size(msg, state)
        assert "1 to 100" in msg.said
        assert await state.get_state() == "Watermark:size"
    await wm.wm_step_size(Message("15", bot=bot), state)
    await wm.wm_cb_opacity(Cb("wm:op:custom"), state, bot)
    bad = Message("0", bot=bot)
    await wm.wm_step_opacity(bad, state, bot)
    assert "1 to 100" in bad.said
    assert await state.get_state() == "Watermark:custom_opacity"


@pytest.mark.asyncio
async def test_wizard_rejects_animated_sticker_and_non_image(storage, admin):
    state = FakeState()
    await wm.cmd_setwatermark(Message("/setwatermark"), state)
    sticker = SimpleNamespace(file_id="ANIM", is_animated=True, is_video=False)
    msg = Message(sticker=sticker)
    await wm.wm_step_image(msg, state)
    assert "animated" in msg.said.lower()

    text_msg = Message("hello")
    await wm.wm_step_image(text_msg, state)
    assert "Send an image" in text_msg.said


@pytest.mark.asyncio
async def test_other_commands_are_not_swallowed_mid_wizard(storage, admin):
    from aiogram.dispatcher.event.bases import SkipHandler
    state = FakeState()
    await wm.cmd_setwatermark(Message("/setwatermark"), state)
    with pytest.raises(SkipHandler):
        await wm.wm_step_image(Message("/listwatermarks"), state)
    await state.set_state(wm.Watermark.size)
    with pytest.raises(SkipHandler):
        await wm.wm_step_size(Message("/setwatermark"), state)


@pytest.mark.asyncio
async def test_wizard_expires(storage, admin):
    state = FakeState()
    await state.set_state(wm.Watermark.position)
    await state.set_data({"started_at": time.time() - 1000, "file_id": "X"})
    msg = Message("hi")
    await wm.wm_step_image(msg, state)
    assert "expired" in msg.said.lower()
    assert await state.get_state() is None


@pytest.mark.asyncio
async def test_wizard_without_any_cover_says_so(storage, admin, sent_photos):
    bot = FakeBot({"WMFILE": png_bytes(20, 20)})
    state = FakeState()
    await wm.cmd_setwatermark(Message("/setwatermark", bot=bot), state)
    await wm.wm_step_image(Message(photo=[SimpleNamespace(file_id="WMFILE")], bot=bot), state)
    await wm.wm_cb_position(Cb("wm:pos:tl"), state, bot)
    await wm.wm_step_size(Message("20", bot=bot), state)
    msg = Message("", bot=bot)
    await wm.wm_cb_opacity(Cb("wm:op:75"), state, bot)
    # _show_preview replies through cb.message.reply
    # (no cover row exists → the wizard clears itself with a clear message)
    assert await state.get_state() is None


@pytest.mark.asyncio
async def test_shared_cancel_clears_watermark_state(storage):
    state = FakeState()
    await state.set_state(wm.Watermark.size)
    await state.set_data({"started_at": time.time()})
    msg = Message("/cancel")
    await shortener_cmds.cmd_cancel_add(msg, state)
    assert await state.get_state() is None
    assert "Cancelled" in msg.said


@pytest.mark.asyncio
async def test_admin_guard_on_commands(storage, monkeypatch):
    async def deny(_msg):
        await _msg.reply("🚫 Admin only.")
        return True
    monkeypatch.setattr(wm, "_reject_non_admin", deny)
    msg = Message("/setwatermark")
    await wm.cmd_setwatermark(msg, FakeState())
    assert "Admin only" in msg.said
    msg = Message("/listwatermarks")
    await wm.cmd_listwatermarks(msg)
    assert "Admin only" in msg.said


# ==========================================================================
# /listwatermarks
# ==========================================================================
@pytest.mark.asyncio
async def test_list_empty_and_populated(storage, admin):
    msg = Message("/listwatermarks")
    await wm.cmd_listwatermarks(msg)
    assert "No watermarks yet" in msg.said

    await ws.add_watermark("F1", 2, 2, 15, 75)
    await ws.add_watermark("F2", 70, 80, 25, 100)
    msg = Message("/listwatermarks")
    await wm.cmd_listwatermarks(msg)
    assert "2 watermark(s)" in msg.said
    assert "Size 15%" in msg.said and "Opacity 75%" in msg.said
    assert "X 70%" in msg.said and "Y 80%" in msg.said
    keyboard = msg.last_kwargs.get("reply_markup")
    assert keyboard is not None
    assert len(keyboard.inline_keyboard) == 2
    assert keyboard.inline_keyboard[0][0].callback_data.startswith("wm:lp:")
    assert keyboard.inline_keyboard[0][1].callback_data.startswith("wm:ld:")


@pytest.mark.asyncio
async def test_list_preview_and_delete_confirmation(storage, admin, sent_photos):
    bot = FakeBot({"BASEFILE": png_bytes(300, 400, (255, 255, 255, 255)),
                   "MARK": png_bytes(30, 30, (255, 0, 0, 255))})
    wid = (await ws.add_watermark("MARK", 2, 2, 20, 100))["id"]
    await repo.insert_cover(-100, 1, "c", "photo", "BASEFILE", None)

    cb = Cb("wm:lp:%s" % wid)
    await wm.wm_cb_list_preview(cb, bot)
    assert sent_photos and "preview" in sent_photos[-1]["caption"].lower()

    ask = Cb("wm:ld:%s" % wid)
    await wm.wm_cb_delete_ask(ask)
    assert "Delete watermark" in ask.message.replies[-1][0]
    assert ask.message.replies[-1][1]["reply_markup"] is not None
    assert await ws.count_watermarks() == 1

    confirm = Cb("wm:ldc:%s" % wid)
    await wm.wm_cb_delete_confirm(confirm)
    assert await ws.count_watermarks() == 0
    assert any("deleted" in str(e[1]) for e in confirm.message.edits)


@pytest.mark.asyncio
async def test_delete_cancel_keeps_it(storage, admin):
    wid = (await ws.add_watermark("MARK", 2, 2, 20, 100))["id"]
    cb = Cb("wm:ldx")
    await wm.wm_cb_delete_cancel(cb)
    assert await ws.count_watermarks() == 1


# ==========================================================================
# posting hook
# ==========================================================================
@pytest_asyncio.fixture
async def publish_env(monkeypatch):
    sent = []

    async def fake_send_photo(bot, **kwargs):
        sent.append(("photo", kwargs))
        return SimpleNamespace(message_id=501)

    async def fake_send_video(bot, **kwargs):
        sent.append(("video", kwargs))
        return SimpleNamespace(message_id=502)

    async def one_main():
        return [{"chat_id": -1001}]

    async def spoiler_off():
        return False

    async def extra_buttons():
        return []

    monkeypatch.setattr(posting.tg, "send_photo", fake_send_photo)
    monkeypatch.setattr(posting.tg, "send_video", fake_send_video)
    monkeypatch.setattr(posting.repo, "get_main_channels", one_main)
    monkeypatch.setattr(posting, "_spoiler", spoiler_off)
    monkeypatch.setattr(posting, "_protect", spoiler_off)
    monkeypatch.setattr(posting, "_extra_post_buttons", extra_buttons)

    async def username(_bot):
        return "TestBot"

    monkeypatch.setattr(posting, "get_bot_username", username)
    yield sent


@pytest.mark.asyncio
async def test_post_without_watermarks_is_unchanged(storage, publish_env):
    pid = await repo.insert_cover(-100, 1, "Cover one", "photo", "COVERFILE", None)
    cover = await repo.get_post_by_id(pid)
    await posting.publish_cover_to_mains(FakeBot(), cover)
    kind, kwargs = publish_env[-1]
    assert kind == "photo" and kwargs["photo"] == "COVERFILE"


@pytest.mark.asyncio
async def test_post_with_one_watermark_uploads_watermarked_photo(storage, publish_env):
    await repo.insert_cover(-100, 1, "Cover one", "photo", "COVERFILE", None)
    pid = await repo.get_post_by_id((await repo.next_queued_cover())["id"])
    await ws.add_watermark("MARK", 0, 0, 50, 100)
    bot = FakeBot({"COVERFILE": png_bytes(400, 500, (255, 255, 255, 255)),
                   "MARK": png_bytes(50, 50, (255, 0, 0, 255))})
    await posting.publish_cover_to_mains(bot, pid)
    kind, kwargs = publish_env[-1]
    assert kind == "photo"
    photo = kwargs["photo"]
    assert getattr(photo, "filename", "") == "cover.jpg"
    data = photo.data
    _size, img = jpeg_size(data)
    assert img.getpixel((5, 5))[0] > 180 and img.getpixel((5, 5))[1] < 80


@pytest.mark.asyncio
async def test_post_picks_one_of_several_randomly(storage, publish_env, monkeypatch):
    await repo.insert_cover(-100, 1, "Cover one", "photo", "COVERFILE", None)
    pid = await repo.get_post_by_id((await repo.next_queued_cover())["id"])
    await ws.add_watermark("RED", 0, 0, 50, 100)
    blue = await ws.add_watermark("BLUE", 0, 0, 50, 100)
    bot = FakeBot({"COVERFILE": png_bytes(200, 200, (255, 255, 255, 255)),
                   "RED": png_bytes(20, 20, (255, 0, 0, 255)),
                   "BLUE": png_bytes(20, 20, (0, 0, 255, 255))})
    monkeypatch.setattr(ws.random, "choice",
                        lambda rows: next(r for r in rows if r["id"] == blue["id"]))
    await posting.publish_cover_to_mains(bot, pid)
    photo = publish_env[-1][1]["photo"]
    _size, img = jpeg_size(photo.data)
    px = img.getpixel((5, 5))
    assert px[2] > 150 and px[0] < 100


@pytest.mark.asyncio
async def test_watermark_failure_posts_the_original(storage, publish_env):
    await repo.insert_cover(-100, 1, "Cover one", "photo", "COVERFILE", None)
    pid = await repo.get_post_by_id((await repo.next_queued_cover())["id"])
    await ws.add_watermark("MARK", 0, 0, 50, 100)
    # the base download works, the watermark download does not → fail open
    bot = FakeBot({"COVERFILE": png_bytes(100, 100)})
    await posting.publish_cover_to_mains(bot, pid)
    assert publish_env[-1][1]["photo"] == "COVERFILE"


@pytest.mark.asyncio
async def test_video_cover_is_never_watermarked(storage, publish_env):
    await repo.insert_cover(-100, 1, "Clip", "video", "VIDFILE", None)
    pid = await repo.get_post_by_id((await repo.next_queued_cover())["id"])
    await ws.add_watermark("MARK", 0, 0, 50, 100)
    await posting.publish_cover_to_mains(FakeBot({"VIDFILE": b"xx"}), pid)
    kind, kwargs = publish_env[-1]
    assert kind == "video" and kwargs["video"] == "VIDFILE"


@pytest.mark.asyncio
async def test_watermark_image_is_cached_between_posts(storage, publish_env):
    await repo.insert_cover(-100, 1, "Cover one", "photo", "COVERFILE", None)
    pid = await repo.get_post_by_id((await repo.next_queued_cover())["id"])
    await ws.add_watermark("MARK", 0, 0, 20, 100)
    bot = FakeBot({"COVERFILE": png_bytes(100, 100),
                   "MARK": png_bytes(10, 10, (0, 0, 0, 255))})
    await posting.publish_cover_to_mains(bot, pid)
    await posting.publish_cover_to_mains(bot, pid)
    # cover downloaded twice, watermark only once
    assert bot.downloads.count("MARK") == 1


@pytest.mark.asyncio
async def test_latest_photo_cover_prefers_published(storage):
    first = await repo.insert_cover(-100, 1, "old", "photo", "F1", None)
    second = await repo.insert_cover(-100, 2, "new", "photo", "F2", None)
    assert (await repo.latest_photo_cover())["file_id"] == "F2"
    await repo.mark_published(first, -1001, 11)
    assert (await repo.latest_photo_cover())["file_id"] == "F1"
