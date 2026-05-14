"""Cyrillic command aliases must dispatch to the same handlers as the
English originals.

We exercise aiogram's ``Command`` filter directly (extract → validate)
rather than spinning up a Dispatcher. That's enough to catch any silent
breakage in the alias list or in ``ignore_case`` handling — both of which
are easy to lose when someone reorders the registrations in
``commands.py::build_router``.
"""
from __future__ import annotations

import pytest
from aiogram.filters.command import Command, CommandException

from claude_agent.bot.handlers.bot_management import build_router as build_mgmt_router
from claude_agent.bot.handlers.commands import build_router as build_cmd_router


def _command_filters_for(router) -> dict[str, Command]:
    """Walk a Router's message handlers and pull out every Command filter.

    Keyed by handler callback id so we can match aliases to their target
    handler regardless of registration order.
    """
    out: dict[int, list[Command]] = {}
    for handler in router.message.handlers:
        for f in handler.filters:
            if isinstance(f.callback, Command):
                out.setdefault(id(handler.callback), []).append(f.callback)
    return out


def _matches(filt: Command, text: str) -> bool:
    """Run the synchronous portion of Command. We skip ``validate_mention``
    because it needs an aiogram Bot; @-mentions aren't relevant here."""
    try:
        obj = filt.extract_command(text)
        filt.validate_prefix(obj)
        filt.validate_command(obj)
    except CommandException:
        return False
    return True


def _any_filter_matches(filters: list[Command], text: str) -> bool:
    return any(_matches(f, text) for f in filters)


# Map: handler-callback name → (english_command, [cyrillic_aliases]).
# Keeps the test declarative — adding a new alias = one line here.
ALIASES: dict[str, tuple[str, list[str]]] = {
    "handle_help": ("/help", ["/помощь"]),
    "handle_stop": ("/stop", ["/стоп"]),
    "handle_status": ("/status", ["/статус"]),
    "handle_reset": ("/new", ["/reset", "/новый", "/сброс"]),
    "handle_compact": ("/compact", ["/сжать"]),
    "handle_tasks": ("/tasks", ["/задачи"]),
}


@pytest.fixture
def cmd_router_filters():
    router = build_cmd_router()
    by_name: dict[str, list[Command]] = {}
    for handler in router.message.handlers:
        name = getattr(handler.callback, "__name__", None)
        if not name:
            continue
        for f in handler.filters:
            if isinstance(f.callback, Command):
                by_name.setdefault(name, []).append(f.callback)
    return by_name


@pytest.mark.parametrize(
    "handler,canonical,aliases",
    [(h, c, a) for h, (c, a) in ALIASES.items()],
    ids=list(ALIASES.keys()),
)
def test_english_and_cyrillic_aliases_match_same_handler(
    cmd_router_filters, handler, canonical, aliases
):
    filters = cmd_router_filters[handler]
    assert _any_filter_matches(filters, canonical), (
        f"canonical {canonical} should match {handler}"
    )
    for alias in aliases:
        assert _any_filter_matches(filters, alias), (
            f"alias {alias} should match {handler}"
        )


def test_case_insensitive_aliases(cmd_router_filters):
    """ignore_case should accept upper-case and mixed-case forms for both
    English and Cyrillic spellings."""
    cases = [
        ("handle_status", "/STATUS"),
        ("handle_status", "/Статус"),
        ("handle_status", "/СТАТУС"),
        ("handle_stop", "/Стоп"),
        ("handle_tasks", "/Задачи"),
        ("handle_reset", "/Сброс"),
    ]
    for handler, text in cases:
        assert _any_filter_matches(cmd_router_filters[handler], text), text


def test_unknown_commands_do_not_match(cmd_router_filters):
    """Sanity check: random non-registered commands must NOT spuriously
    fire. Catches a regression where ignore_case=True somehow widens to
    "match anything"."""
    all_filters = [f for fs in cmd_router_filters.values() for f in fs]
    for text in ("/random", "/привет", "/foo", "/123"):
        assert not any(_matches(f, text) for f in all_filters), text


def test_createbot_has_cyrillic_alias():
    """/createbot lives in a separate router (bot_management); verify the
    Cyrillic alias was added there too."""
    router = build_mgmt_router()
    filters: list[Command] = []
    for handler in router.message.handlers:
        for f in handler.filters:
            if isinstance(f.callback, Command):
                filters.append(f.callback)
    assert any(_matches(f, "/createbot") for f in filters)
    assert any(_matches(f, "/создатьбота") for f in filters)
    assert any(_matches(f, "/СоздатьБота") for f in filters)
    # Args must still survive parsing.
    assert any(
        _matches(f, "/создатьбота research_helper") for f in filters
    )
