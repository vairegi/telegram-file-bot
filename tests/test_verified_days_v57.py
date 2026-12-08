"""v5.7 /verified_users day ranges (1d … 7d) on both storage engines.

The daily log is the same `verified_log:<IST day>` structure v4.9 already
writes, so these tests seed past days directly and assert the rendered table,
pagination and the command's argument handling. No Telegram calls.
"""
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio

from app import db, mongo_db
from app.config import settings
from app.handlers import richlist_cmds as rc
from app.services import repo, richlists


@pytest_asyncio.fixture(params=["turso", "mongo"])
async def storage(request, monkeypatch, tmp_path):
    repo.cache_flush()
    mode = request.param
    monkeypatch.setattr(settings, "db_backend", mode)
    if mode == "mongo":
        monkeypatch.setattr(settings, "mongodb_uri",
                            "mongodb://127.0.0.1:27017/?retryWrites=false")
        monkeypatch.setattr(settings, "mongodb_db_name", "vdays_test_" + uuid4().hex)
        await mongo_db.reset_conn()
        await mongo_db._get_db().command("ping")
        await mongo_db.init_schema()
    else:
        monkeypatch.setattr(settings, "turso_database_url", str(tmp_path / "days.db"))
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


async def seed_day(offset: int, users: dict) -> str:
    day = richlists._ist_day_of_offset(offset)
    await repo.set_setting_json(f"verified_log:{day}", users)
    return day


def rec(count=1, downloads=3, elapsed=42.0, link="vplink", ts=None):
    return {"count": count, "downloads": downloads, "elapsed": elapsed,
            "link_type": link, "ts": ts if ts is not None else time.time()}


class Msg:
    def __init__(self, text="/verified_users", uid=101, chat_id=101):
        self.text = text
        self.from_user = SimpleNamespace(id=uid)
        self.chat = SimpleNamespace(id=chat_id, type="private")
        self.message_id = 5
        self.replies = []

    async def reply(self, text, **kwargs):
        self.replies.append(text)

    @property
    def said(self):
        return "\n".join(self.replies)


@pytest.fixture(autouse=True)
def allow_admin(monkeypatch):
    async def allow(_msg):
        return False
    monkeypatch.setattr(rc, "_reject_non_admin", allow)


@pytest_asyncio.fixture
async def captured(monkeypatch):
    sent = {}

    async def fake_send(bot, chat_id, rm, plain, reply_to=0):
        sent["chat_id"] = chat_id
        sent["rm"] = rm
        sent["plain"] = plain

    monkeypatch.setattr(rc.richlists, "send_rich_or_plain", fake_send)
    return sent


# ==========================================================================
# building
# ==========================================================================
@pytest.mark.asyncio
async def test_today_is_unchanged(storage):
    await seed_day(0, {"101": rec(), "102": rec(count=2)})
    rm, plain, users, solves = await richlists.build_verified_list()
    assert users == 2 and solves == 3
    assert "since midnight IST" in plain
    assert richlists._ist_day() in plain


@pytest.mark.asyncio
async def test_one_day_ago_lists_yesterdays_users(storage):
    day = await seed_day(1, {"201": rec(), "202": rec(downloads=9)})
    await seed_day(0, {"999": rec()})            # today must not leak in
    rm, plain, users, solves = await richlists.build_verified_list(1, 1)
    assert users == 2 and solves == 2
    assert day in plain and "(1d ago)" in plain
    assert "999" not in plain and "id:999" not in plain


@pytest.mark.asyncio
async def test_two_days_ago_and_seven_days_ago(storage):
    d2 = await seed_day(2, {"301": rec()})
    d7 = await seed_day(7, {"701": rec()})
    _, plain2, u2, _ = await richlists.build_verified_list(2)
    _, plain7, u7, _ = await richlists.build_verified_list(7)
    assert u2 == 1 and d2 in plain2 and "(2d ago)" in plain2
    assert u7 == 1 and d7 in plain7 and "(7d ago)" in plain7


@pytest.mark.asyncio
async def test_empty_day_reports_zero(storage):
    _, plain, users, solves = await richlists.build_verified_list(3)
    assert users == 0 and solves == 0
    assert "(3d ago)" in plain


@pytest.mark.asyncio
async def test_day_pagination_20_per_page(storage):
    base = time.time() - 1000
    users = {str(1000 + i): rec(ts=base + i) for i in range(25)}
    day = await seed_day(1, users)
    _, p1, u1, _ = await richlists.build_verified_list(1, page=1)
    _, p2, u2, _ = await richlists.build_verified_list(1, page=2)
    assert u1 == u2 == 25
    assert "Next: /verified_users 1d 2" in p1
    assert "Next: /verified_users 1d 3" not in p2
    assert "id:1020" in p2 and "id:1019" not in p2
    assert "id:1019" in p1 and "id:1020" not in p1
    assert day in p1


@pytest.mark.asyncio
async def test_day_rows_use_directory_and_wallets(storage):
    await seed_day(1, {"501": rec()})
    await repo.upsert_directory_user(501, "alice", "Alice")
    rm, plain, users, _ = await richlists.build_verified_list(1)
    assert "Alice" in plain
    assert "File" in plain and "Solve" in plain and "Tok" in plain


# ==========================================================================
# command arguments
# ==========================================================================
@pytest.mark.asyncio
async def test_command_renders_requested_day(storage, captured):
    day = await seed_day(2, {"601": rec()})
    await rc.cmd_verified_users(Msg("/verified_users 2d"), None)
    assert day in captured["plain"] and "(2d ago)" in captured["plain"]


@pytest.mark.asyncio
async def test_command_accepts_page(storage, captured):
    base = time.time() - 1000
    await seed_day(1, {str(2000 + i): rec(ts=base + i) for i in range(25)})
    await rc.cmd_verified_users(Msg("/verified_users 1d 2"), None)
    assert "Page 2" in captured["plain"]
    assert "id:2020" in captured["plain"] and "id:2019" not in captured["plain"]


@pytest.mark.asyncio
async def test_command_rejects_out_of_range_and_bad_args(storage):
    for text in ("/verified_users 0d", "/verified_users 8d",
                 "/verified_users 1d 0", "/verified_users 99d"):
        msg = Msg(text)
        await rc.cmd_verified_users(msg, None)
        assert "Usage" in msg.said, text


@pytest.mark.asyncio
async def test_command_page_beyond_last_page(storage):
    base = time.time() - 1000
    await seed_day(1, {str(3000 + i): rec(ts=base + i) for i in range(3)})
    msg = Msg("/verified_users 1d 4")
    await rc.cmd_verified_users(msg, None)
    assert "no page 4" in msg.said
    assert "1d 1" in msg.said


@pytest.mark.asyncio
async def test_command_empty_day_says_zero(storage):
    msg = Msg("/verified_users 5d")
    await rc.cmd_verified_users(msg, None)
    assert "0 users" in msg.said


@pytest.mark.asyncio
async def test_user_history_path_still_works(storage, captured):
    await seed_day(1, {"701": rec()})
    msg = Msg("/verified_users 12345")
    await rc.cmd_verified_users(msg, None)
    assert captured.get("plain") is not None
    assert "12345" in captured["plain"]
