"""v5.7 cleanup guarantees: LinkGuard gone, /shortenerapi gone, /help complete.

These are structural tests — they read the shipped source so a leftover import,
command or menu entry fails here instead of at boot on Render.
"""
import glob
import importlib
import importlib.util
import os
import re
from html.parser import HTMLParser

import pytest


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as f:
        return f.read()


def command_names():
    names = set()
    for path in glob.glob(os.path.join(ROOT, "app", "handlers", "*.py")):
        names |= set(re.findall(r'Command\("([a-z0-9_]+)"', read(
            os.path.relpath(path, ROOT))))
    return names


class _Balance(HTMLParser):
    VOID = {"br", "hr", "img"}

    def __init__(self):
        super().__init__()
        self.stack = []
        self.bad = []

    def handle_starttag(self, tag, attrs):
        if tag not in self.VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1] != tag:
            self.bad.append(tag)
        else:
            self.stack.pop()


def assert_balanced_html(text, allow=("blockquote",)):
    """Telegram accepts only a small HTML subset; every opened tag must close."""
    p = _Balance()
    p.feed(text)
    leftovers = [t for t in p.stack if t not in allow]
    assert not p.bad, f"mis-nested tags: {p.bad}"
    assert not leftovers, f"unclosed tags: {leftovers}"


# ==========================================================================
# removed modules
# ==========================================================================
def test_linkguard_modules_are_gone():
    for mod in ("app.services.linkguard", "app.handlers.linkguard_cmds",
                "app.handlers.lgobserve_cmds"):
        assert importlib.util.find_spec(mod) is None, mod
    assert not os.path.exists(os.path.join(ROOT, "linkguard"))
    assert not os.path.exists(os.path.join(ROOT, "app", "services", "linkguard.py"))
    assert not os.path.exists(os.path.join(ROOT, "app", "handlers", "linkguard_cmds.py"))


def test_no_linkguard_references_in_shipped_code():
    hits = []
    for path in glob.glob(os.path.join(ROOT, "app", "**", "*.py"), recursive=True):
        text = read(os.path.relpath(path, ROOT))
        if "linkguard" in text.lower():
            hits.append(os.path.relpath(path, ROOT))
    assert hits == []


def test_shortener_gate_has_no_worker_hop_and_no_shortenerapi():
    src = read("app/services/shortener.py")
    assert "mint_return_grant" not in src
    src_cmds = read("app/handlers/shortener_cmds.py")
    assert "shortenerapi" not in src_cmds.lower()


def test_app_imports_without_linkguard():
    mod = importlib.import_module("app.main")
    router_names = [r.name for r in mod.dp.sub_routers]
    assert "watermark_cmds" in router_names
    assert not any("linkguard" in n or n.startswith("lg") for n in router_names)


# ==========================================================================
# commands + menus
# ==========================================================================
def test_removed_commands_are_not_registered():
    cmds = command_names()
    for gone in ("linkguard", "lgobserve", "lghosts", "lgallow", "lgclear",
                 "shortenerapi"):
        assert gone not in cmds


def test_new_watermark_commands_exist():
    cmds = command_names()
    assert {"setwatermark", "listwatermarks"} <= cmds


def test_admin_menu_lists_watermarks_and_drops_linkguard():
    mod = importlib.import_module("app.main")
    cmds = {c.command for c in mod.ADMIN_MENU}
    assert {"setwatermark", "listwatermarks"} <= cmds
    assert not {"linkguard", "lgobserve", "lghosts", "lgallow", "lgclear"} & cmds
    assert "shortenerapi" not in cmds


def test_user_menu_has_no_admin_commands():
    mod = importlib.import_module("app.main")
    user = {c.command for c in mod.USER_MENU}
    assert "setwatermark" not in user and "listwatermarks" not in user


# ==========================================================================
# /help
# ==========================================================================
def test_help_documents_every_registered_command():
    from app.handlers import setup_cmds
    text = setup_cmds._USER_HELP + setup_cmds._ADMIN_HELP
    missing = sorted(c for c in command_names() if f"/{c}" not in text)
    assert missing == []


def test_help_has_no_removed_features():
    from app.handlers import setup_cmds
    text = (setup_cmds._USER_HELP + setup_cmds._ADMIN_HELP).lower()
    assert "linkguard" not in text
    assert "shortenerapi" not in text
    assert "/setwatermark" in text and "/listwatermarks" in text
    assert "/verified_users 1d" in text


def test_help_html_is_well_formed():
    from app.handlers import setup_cmds
    for part in (setup_cmds._USER_HELP, setup_cmds._ADMIN_HELP_1,
                 setup_cmds._ADMIN_HELP_2):
        assert_balanced_html(part)


def test_every_help_message_fits_telegrams_limit():
    from app.handlers import setup_cmds
    for part in (setup_cmds._USER_HELP, setup_cmds._ADMIN_HELP_1,
                 setup_cmds._ADMIN_HELP_2):
        assert len(part.encode("utf-16-le")) // 2 <= 4096


def test_help_sections_are_ordered():
    from app.handlers import setup_cmds
    text = setup_cmds._ADMIN_HELP
    order = ["🏗 Setup", "📚 Posting", "🎨 Watermarks", "🛡 Content",
             "🔗 Shortener", "🚫 Moderation", "💻 MTProto", "💾 Backups",
             "🎨 /start", "🩺 Diagnostics"]
    positions = [text.index(h) for h in order]
    assert positions == sorted(positions)


# ==========================================================================
# requirements
# ==========================================================================
def test_pillow_is_required():
    req = read("requirements.txt")
    assert re.search(r"(?i)^pillow", req, re.MULTILINE)
