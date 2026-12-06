"""v5.6: guided /addshortener (domain → API key → title) + family-compatible
third-party endpoints (e.g. LinkProtect's /api/shorten/compat).

Real storage on both engines (local MongoDB on 127.0.0.1:27017 and a temporary
libsql file). The shortener itself is a REAL local aiohttp server — the wizard's
test call, the built template and the response parsing are exercised over HTTP,
not mocked. Nothing here talks to a live paid shortener or a production DB.
"""
import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from aiohttp import web

from app import db, mongo_db
from app.config import settings
from app.handlers import shortener_cmds as cmds
from app.services import linkguard as lg, posting
from app.services import repo
from app.services import shortener as sh


# --------------------------------------------------------------------------
# storage fixture: same pattern as the v5.4/v5.5 suites
# --------------------------------------------------------------------------
@pytest_asyncio.fixture(params=["turso", "mongo"])
async def storage(request, monkeypatch, tmp_path):
    repo.cache_flush()
    monkeypatch.setattr(sh, "_provider_lock", asyncio.Lock())
    mode = request.param
    monkeypatch.setattr(settings, "db_backend", mode)
    if mode == "mongo":
        monkeypatch.setattr(settings, "mongodb_uri",
                            "mongodb://127.0.0.1:27017/?retryWrites=false")
        monkeypatch.setattr(settings, "mongodb_db_name", "wizard_test_" + uuid4().hex)
        await mongo_db.reset_conn()
        await mongo_db._get_db().command("ping")
    else:
        monkeypatch.setattr(settings, "turso_database_url", str(tmp_path / "wizard.db"))
        monkeypatch.setattr(settings, "turso_auth_token", "")
        db.reset_conn()
        db.init_schema()

    async def admin(_):
        return False

    async def not_configured():
        return False

    monkeypatch.setattr(cmds, "_reject_non_admin", admin)
    monkeypatch.setattr(lg, "is_configured", not_configured)
    yield mode
    if mode == "mongo":
        await mongo_db._client.drop_database(settings.mongodb_db_name)
        await mongo_db.reset_conn()
    else:
        db.reset_conn()
    repo.cache_flush()


class FakeState:
    """Minimal FSMContext stand-in (aiogram injects the real one at runtime)."""

    def __init__(self):
        self._state = None
        self._data = {}

    async def set_state(self, value):
        # aiogram's State carries its fully-qualified name in .state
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
    def __init__(self, text, uid=101, chat_type="private"):
        self.text = text
        self.from_user = SimpleNamespace(id=uid)
        self.chat = SimpleNamespace(type=chat_type)
        self.replies = []

    async def reply(self, text, **kwargs):
        self.replies.append(text)

    @property
    def said(self):
        return "\n".join(self.replies)


async def say(handler, msg, state):
    await handler(msg, state)
    return msg.said


# --------------------------------------------------------------------------
# the real local shortener: family /api and LinkProtect's /api/shorten/compat
# --------------------------------------------------------------------------
class Provider:
    def __init__(self):
        self.requests = []
        self.mode = "success"
        self.app = web.Application()
        self.app.router.add_get("/api", self.handle)
        self.app.router.add_get("/api/shorten/compat", self.handle)
        self.runner = None
        self.port = None

    async def handle(self, request):
        self.requests.append({"path": request.path, "url": request.query.get("url"),
                              "api": request.query.get("api")})
        if self.mode == "error":
            return web.json_response({"status": "error",
                                      "message": "Invalid API key"})
        if self.mode == "garbage":
            return web.Response(text="<html>bad gateway</html>", status=200)
        n = len(self.requests)
        return web.json_response({"status": "success",
                                  "shortenedUrl": f"https://links.example/view/{n}"})

    async def __aenter__(self):
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        await self.runner.cleanup()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}"


async def walk(msg_texts, state, uid=101, chat_type="private"):
    """Drive the wizard: /addshortener, then one input per step."""
    first = Message("/addshortener", uid, chat_type)
    out = [await say(cmds.cmd_addshortener, first, state)]
    for text in msg_texts:
        step = Message(text, uid, chat_type)
        handler = {
            "AddShortener:endpoint": cmds.add_step_domain,
            "AddShortener:api_key": cmds.add_step_key,
            "AddShortener:title": cmds.add_step_title,
        }[await state.get_state()]
        out.append(await say(handler, step, state))
    return "\n".join(out)


# --------------------------------------------------------------------------
# template builder (pure)
# --------------------------------------------------------------------------
def test_builder_bare_domain_uses_standard_api_path():
    template, host, custom = sh.build_api_template("vplink.in", "KEY123")
    assert template == "https://vplink.in/api?api=KEY123&url="
    assert host == "vplink.in" and custom is False
    assert template.endswith("url=")
    assert sh.validate_provider("Vplink", template, [])


def test_builder_accepts_full_endpoint_and_keeps_its_path():
    template, host, custom = sh.build_api_template(
        "https://shortner-security.onrender.com/api/shorten/compat", "av_botz_x9")
    assert template == ("https://shortner-security.onrender.com"
                        "/api/shorten/compat?api=av_botz_x9&url=")
    assert host == "shortner-security.onrender.com" and custom is True


def test_builder_keeps_extra_query_but_replaces_api_and_url():
    template, _, _ = sh.build_api_template(
        "https://x.com/api/shorten/compat?format=json&api=OLD&url=OLD", "NEW")
    assert template == "https://x.com/api/shorten/compat?format=json&api=NEW&url="


@pytest.mark.parametrize("bad", ["", "   ", "ftp://vplink.in", "notadomain",
                                 "https://user:pw@vplink.in"])
def test_builder_rejects_bad_endpoints(bad):
    with pytest.raises(ValueError):
        sh.build_api_template(bad, "KEY")


@pytest.mark.parametrize("bad", ["", "  ", "has space", "a&b", "a?b", "x" * 201])
def test_builder_rejects_bad_keys(bad):
    with pytest.raises(ValueError):
        sh.build_api_template("vplink.in", bad)


def test_secret_is_masked_in_display_strings():
    template, _, _ = sh.build_api_template("vplink.in", "d068db49b6fe5627aa3e2a")
    shown = sh.mask_template(template)
    assert "d068db49b6fe5627aa3e2a" not in shown
    assert shown.endswith("url=") and "****" in shown


def test_title_rules():
    assert sh.validate_title("Vplink Main") == "Vplink Main"
    assert sh.validate_title("  LinkProtect  ") == "LinkProtect"
    for bad in ["", "   ", "12345", "|", "a|b", "x" * 41, "\n"]:
        with pytest.raises(ValueError):
            sh.validate_title(bad)


# --------------------------------------------------------------------------
# wizard, end to end over real HTTP
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_wizard_bare_domain_saves_provider(storage):
    async with Provider() as prov:
        state = FakeState()
        text = await walk([prov.base, "SECRET_KEY_123", "Vplink Main"], state)

        assert state._state is None                       # wizard finished
        providers = await sh.get_providers()
        assert len(providers) == 1
        p = providers[0]
        assert p["name"] == "Vplink Main" and p["enabled"] is True
        # URL points at OUR test server while keeping the built template shape
        assert p["api"] == f"http://127.0.0.1:{prov.port}/api?api=SECRET_KEY_123&url="
        assert prov.requests[0]["url"] == "https://example.com/"   # real probe
        assert prov.requests[0]["path"] == "/api"
        assert "✅" in text and "Vplink Main" in text
        assert "https://links.example/view/1" in text     # the test link is shown


class _LocalProvider:
    """Adds a provider whose domain is our local test server, via the wizard."""

    def __init__(self, prov, key="SECRET_KEY_123"):
        self.prov, self.key = prov, key

    async def add(self, state, title="Local Shortener", endpoint=None):
        return await walk([endpoint or self.prov.base, self.key, title], state)


@pytest.mark.asyncio
async def test_wizard_never_echoes_the_api_key(storage):
    async with Provider() as prov:
        text = await walk([prov.base, "SUPER_SECRET_KEY_42", "Local"], FakeState())
        assert "SUPER_SECRET_KEY_42" not in text
        assert "SUPE****Y_42" in text                     # masked form only


@pytest.mark.asyncio
async def test_wizard_accepts_linkprotect_compat_endpoint(storage):
    async with Provider() as prov:
        state = FakeState()
        text = await walk([f"{prov.base}/api/shorten/compat", "av_botz_abc123",
                           "LinkProtect"], state)
        saved = (await sh.get_providers())[0]
        assert saved["name"] == "LinkProtect"
        assert saved["api"] == (f"{prov.base}/api/shorten/compat"
                                "?api=av_botz_abc123&url=")
        assert prov.requests[0]["path"] == "/api/shorten/compat"
        assert prov.requests[0]["api"] == "av_botz_abc123"
        assert prov.requests[0]["url"] == "https://example.com/"
        assert "Custom API endpoint detected" in text
        assert "✅" in text


@pytest.mark.asyncio
async def test_wizard_records_redirect_host_of_the_minted_link(storage):
    """LinkGuard's referer allowlist needs the host the short link lives on."""
    async with Provider() as prov:
        await walk([f"{prov.base}/api/shorten/compat", "k", "LinkProtect"], FakeState())
        saved = (await sh.get_providers())[0]
        assert saved["hosts"] == ["127.0.0.1", "links.example"]


@pytest.mark.asyncio
async def test_wizard_failed_test_saves_nothing_and_returns_to_key(storage):
    async with Provider() as prov:
        prov.mode = "error"
        state = FakeState()
        text = await walk([f"{prov.base}/api", "WRONG", "Broken"], state)
        assert await sh.get_providers() == []
        assert state._state == "AddShortener:api_key"
        assert "nothing was saved" in text.lower()
        assert "Invalid API key" in text


@pytest.mark.asyncio
async def test_wizard_retry_after_failure_then_success(storage):
    async with Provider() as prov:
        prov.mode = "error"
        state = FakeState()
        await walk([prov.base, "WRONG", "Local"], state)
        prov.mode = "success"
        msg = Message("RIGHT_KEY")
        text = await say(cmds.add_step_key, msg, state)   # resend the key
        assert "Step 3 of 3" in text
        msg = Message("Local")
        text = await say(cmds.add_step_title, msg, state)
        assert "✅" in text
        assert (await sh.get_providers())[0]["name"] == "Local"


@pytest.mark.asyncio
async def test_wizard_non_json_response_is_reported(storage):
    async with Provider() as prov:
        prov.mode = "garbage"
        state = FakeState()
        text = await walk([prov.base, "K", "Local"], state)
        assert await sh.get_providers() == []
        assert "failed" in text.lower() and "unexpected response" in text


@pytest.mark.asyncio
async def test_wizard_rejects_duplicate_title_and_stays_on_step(storage):
    async with Provider() as prov:
        await walk([prov.base, "K1", "Local"], FakeState())
        state = FakeState()
        text = await walk([prov.base, "K2", "local"], state)
        assert "already exists" in text
        assert state._state == "AddShortener:title"
        assert len(await sh.get_providers()) == 1


@pytest.mark.asyncio
async def test_wizard_title_may_contain_spaces(storage):
    async with Provider() as prov:
        await walk([prov.base, "K", "Vplink Main 2"], FakeState())
        assert (await sh.get_providers())[0]["name"] == "Vplink Main 2"
        assert "Vplink Main 2" in await _shorteners_text()


async def _shorteners_text():
    msg = Message("/shorteners")
    await cmds.cmd_shorteners(msg)
    return msg.said


@pytest.mark.asyncio
async def test_cancel_and_reset(storage):
    state = FakeState()
    start = Message("/addshortener")
    await say(cmds.cmd_addshortener, start, state)
    assert state._state == "AddShortener:endpoint"
    text = await say(cmds.cmd_cancel_add, Message("/cancel"), state)
    assert "Cancelled" in text and state._state is None
    assert await sh.get_providers() == []


@pytest.mark.asyncio
async def test_cancel_without_wizard_says_nothing_to_cancel(storage):
    text = await say(cmds.cmd_cancel_add, Message("/cancel"), FakeState())
    assert "Nothing to cancel" in text


@pytest.mark.asyncio
async def test_wizard_is_admin_private_only(storage, monkeypatch):
    async def denied(_):
        return True

    monkeypatch.setattr(cmds, "_reject_non_admin", denied)
    state = FakeState()
    msg = Message("/addshortener")
    assert await say(cmds.cmd_addshortener, msg, state) == ""

    monkeypatch.setattr(cmds, "_reject_non_admin", lambda _: _false())
    async def _false():
        return False
    group = Message("/addshortener", chat_type="group")
    text = await say(cmds.cmd_addshortener, group, FakeState())
    assert "private chat" in text


@pytest.mark.asyncio
async def test_wizard_rejects_bad_domain_and_keeps_step(storage):
    state = FakeState()
    await say(cmds.cmd_addshortener, Message("/addshortener"), state)
    text = await say(cmds.add_step_domain, Message("not a domain"), state)
    assert "❌" in text
    assert state._state == "AddShortener:endpoint"
    text = await say(cmds.add_step_domain, Message("ftp://vplink.in"), state)
    assert "http://" in text


@pytest.mark.asyncio
async def test_commands_do_not_break_the_wizard_step(storage):
    state = FakeState()
    await say(cmds.cmd_addshortener, Message("/addshortener"), state)
    msg = Message("/shorteners")
    await say(cmds.add_step_domain, msg, state)   # command text is ignored
    assert msg.replies == []
    assert state._state == "AddShortener:endpoint"


@pytest.mark.asyncio
async def test_legacy_one_line_form_still_works(storage):
    state = FakeState()
    text = await say(cmds.cmd_addshortener,
                     Message("/addshortener arolinks | https://arolinks.com/api?api=T&url= "
                             "| links.arolinks.com"), state)
    assert "Added" in text
    p = (await sh.get_providers())[0]
    assert p["name"] == "arolinks" and p["hosts"] == ["links.arolinks.com"]


@pytest.mark.asyncio
async def test_one_line_form_rejects_bad_title(storage):
    text = await say(cmds.cmd_addshortener,
                     Message("/addshortener ba|d | https://x.com/api?api=T&url="), FakeState())
    assert "❌" in text
    assert await sh.get_providers() == []


@pytest.mark.asyncio
async def test_shorteners_screen_lists_titles_hosts_and_hides_keys(storage):
    async with Provider() as prov:
        await walk([prov.base, "HIDDEN_KEY_999", "Local Title"], FakeState())
    text = await _shorteners_text()
    assert "Local Title" in text and "ACTIVE" in text
    assert "127.0.0.1" in text
    assert "HIDDEN_KEY_999" not in text
    assert "guided" in text


@pytest.mark.asyncio
async def test_new_provider_is_used_by_the_gate(storage, monkeypatch):
    """The link minted for a real download goes through the added provider."""
    async with Provider() as prov:
        await walk([f"{prov.base}/api/shorten/compat", "GATE_KEY", "LinkProtect"],
                   FakeState())
        await repo.set_setting("shortener_enabled", "1")
        sent = []

        async def username(bot):
            return "TestBot"

        async def token(uid, code):
            return "Tok"

        async def send_message(**kwargs):
            sent.append(kwargs)
            return SimpleNamespace(message_id=None)

        monkeypatch.setattr(posting, "get_bot_username", username)
        monkeypatch.setattr(sh, "new_token", token)
        bot = SimpleNamespace(send_message=send_message)
        assert await sh.send_gate(bot, 101, "post") is True
        button = sent[0]["reply_markup"].inline_keyboard[0][0].url
        # request 1 was the wizard's probe, request 2 is this gate
        assert button == f"https://links.example/view/{len(prov.requests)}"
        assert prov.requests[-1]["path"] == "/api/shorten/compat"
        assert prov.requests[-1]["url"] == "https://t.me/TestBot?start=verify_Tok"


@pytest.mark.asyncio
async def test_wizard_state_does_not_touch_storage(storage):
    """Nothing is written while the wizard is mid-flight."""
    state = FakeState()
    await say(cmds.cmd_addshortener, Message("/addshortener"), state)
    await say(cmds.add_step_domain, Message("vplink.in"), state)
    await say(cmds.add_step_key, Message("KEY_ONLY_IN_MEMORY"), state)
    assert await sh.get_providers() == []
    assert "KEY_ONLY_IN_MEMORY" not in str(await repo.get_setting_json(sh.PROVIDERS_KEY, []))


# --------------------------------------------------------------------------
# Telegram would reject malformed HTML with "can't parse entities", so every
# wizard message is checked for balanced tags and well-formed entities.
# --------------------------------------------------------------------------
_ALLOWED = {"b", "i", "u", "s", "code", "pre", "a", "blockquote", "em", "strong"}
_ENTITY = r"&(?:amp|lt|gt|quot|#\d+|#x[0-9a-fA-F]+);"


def _html_errors(text: str):
    import re
    problems = []
    stack = []
    for m in re.finditer(r"<\s*(/?)\s*([a-zA-Z]+)[^>]*?(/?)\s*>", text):
        closing, name, selfclose = m.group(1), m.group(2).lower(), m.group(3)
        if name not in _ALLOWED:
            problems.append(f"unsupported tag <{name}>")
        elif selfclose:
            continue
        elif closing:
            if not stack or stack[-1] != name:
                problems.append(f"unbalanced </{name}>")
            else:
                stack.pop()
        else:
            stack.append(name)
    if stack:
        problems.append(f"unclosed {stack}")
    for amp in re.finditer(r"&", text):
        if not re.match(_ENTITY, text[amp.start():]):
            problems.append("unescaped &")
            break
    return problems


@pytest.mark.asyncio
async def test_every_wizard_message_is_valid_telegram_html(storage):
    async with Provider() as prov:
        async def one_pass(message_texts):
            state = FakeState()
            first = Message("/addshortener")
            texts = []
            await cmds.cmd_addshortener(first, state)
            texts.extend(first.replies)
            for text in message_texts:
                step = Message(text)
                handler = {"AddShortener:endpoint": cmds.add_step_domain,
                           "AddShortener:api_key": cmds.add_step_key,
                           "AddShortener:title": cmds.add_step_title}[await state.get_state()]
                await handler(step, state)
                texts.extend(step.replies)
            return texts

        texts = await one_pass([prov.base, "KEY_123", "LinkProtect"])
        prov.mode = "error"
        texts += await one_pass([prov.base, "K", "Bad"])
        texts += await one_pass(["not a domain"])          # domain error message

    assert len(texts) >= 10
    for body in texts:
        assert _html_errors(body) == [], f"{_html_errors(body)} in:\n{body}"


@pytest.mark.asyncio
async def test_abandoned_wizard_expires_and_stops_listening(storage):
    state = FakeState()
    await say(cmds.cmd_addshortener, Message("/addshortener"), state)
    await say(cmds.add_step_domain, Message("vplink.in"), state)
    await state.update_data(started_at=1.0)          # 1970: long past the TTL
    text = await say(cmds.add_step_key, Message("SOME_LATE_MESSAGE"), state)
    assert "expired" in text.lower()
    assert state._state is None
    assert await sh.get_providers() == []
