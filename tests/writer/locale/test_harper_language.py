# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""The language setting of LibreHarper: harper-ls settings, language query and the sidebar badge."""

from __future__ import annotations

import queue
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from plugin.writer.locale import harper, harper_badge, harper_language
from plugin.writer.locale.harper_badge import LanguageBadge, language_at, text_at_cursor


def _locale(language: str, country: str) -> Any:
    return SimpleNamespace(Language=language, Country=country, Variant="")


@pytest.fixture
def automatic(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (harper, harper_badge):
        monkeypatch.setattr(module, "recognizes_language", lambda: True)
    monkeypatch.setattr(harper, "harper_installed_plugins", lambda: frozenset({"sk"}))


def _client(commands: frozenset[str] = frozenset()) -> harper.HarperLSClient:
    with patch.object(harper.HarperLSClient, "_initialize", lambda self: None):
        client = harper.HarperLSClient("/bin/harper-ls", bcp47="sk-SK")
    client.proc = MagicMock()
    client.proc.poll.return_value = None
    client.stdout_queue = queue.Queue()
    client._commands = commands
    return client


def test_only_libreharper_recognizes_the_language(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(harper_language.config, "get_config", lambda key: harper_language.AUTOMATIC)
    monkeypatch.setattr(harper_language.uno_context, "is_libreharper", lambda: False)
    assert not harper_language.recognizes_language()
    monkeypatch.setattr(harper_language.uno_context, "is_libreharper", lambda: True)
    assert harper_language.recognizes_language()


def test_automatic_sends_the_language_of_libreoffice_as_the_fallback(automatic: None) -> None:
    slovak = harper._harper_lsp_settings("sk-SK", "")["harper-ls"]
    assert (slovak["language"], slovak["fallbackLanguage"]) == ("auto", "sk")
    british = harper._harper_lsp_settings("en-GB", "")["harper-ls"]
    assert (british["language"], british["fallbackLanguage"], british["dialect"]) == ("auto", "en", "British")


def test_language_of_libreoffice_sends_no_fallback() -> None:
    settings = harper._harper_lsp_settings("sk-SK", "")["harper-ls"]
    assert settings["language"] == "sk"
    assert "fallbackLanguage" not in settings


def test_automatic_checks_every_text_as_a_new_document(automatic: None) -> None:
    """A document remembers its language, so short text would follow the text checked before it."""
    client = _client()
    sent: list[dict[str, Any]] = []
    with patch.object(client, "_write", sent.append), patch.object(client, "_collect_diagnostics", lambda _version, _deadline: []):
        client.lint("The weather was nice.", bcp47="sk-SK")
        client.lint("Dobre.", bcp47="sk-SK")
    opened = [m["params"]["textDocument"]["uri"] for m in sent if m["method"] == "textDocument/didOpen"]
    assert len(set(opened)) == 2
    assert not [m for m in sent if m["method"] == "textDocument/didChange"]


def test_languages_asks_after_the_diagnostics_and_maps_the_ranges(automatic: None) -> None:
    client = _client(frozenset({"HarperDocumentLanguages"}))
    text = "Dobrý deň.\nHello there."
    sent: list[str] = []

    def write(message: dict[str, Any]) -> None:
        sent.append(message["method"])
        if message["method"] == "workspace/executeCommand":
            assert message["params"] == {"command": "HarperDocumentLanguages", "arguments": [client.uri]}
            parts = [
                {"language": "sk", "range": {"start": {"line": 0, "character": 0}, "end": {"line": 1, "character": 0}}},
                {"language": None, "range": {"start": {"line": 1, "character": 0}, "end": {"line": 1, "character": 12}}},
            ]
            client.stdout_queue.put({"jsonrpc": "2.0", "id": message["id"], "result": parts})

    with patch.object(client, "_write", write), patch.object(client, "_collect_diagnostics", lambda _version, _deadline: sent.append("diagnostics") or []):
        assert client.languages(text, "sk-SK", deadline=time.monotonic() + 5) == [(0, 11, "sk"), (11, 23, None)]
    assert sent[-2:] == ["diagnostics", "workspace/executeCommand"]


def test_languages_of_an_older_harper_ls_are_unknown(automatic: None) -> None:
    client = _client()
    with patch.object(client, "_write", MagicMock(side_effect=AssertionError("nothing to send"))):
        assert client.languages("Dobrý deň.", "sk-SK", deadline=time.monotonic() + 5) is None


def test_a_word_another_language_knows_is_not_wrong(automatic: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """harper-ls gives a short word to the fallback language, so "not" would be wrong in a Slovak document."""
    known = {"sk-SK": {"dom"}, "en-US": {"not"}, "en-GB": {"colour"}}
    asked: list[tuple[str, str, bool]] = []

    def lint_now(_self: Any, text: str, bcp47: str, *, deadline: float, recognize: bool = True) -> tuple[dict[str, Any], None]:
        asked.append((bcp47, text, recognize))
        errors = [{"wrong": word, "type": "SpellCheck"} for word in text.split("\n\n") if word not in known[bcp47]]
        return {"errors": errors}, None

    monkeypatch.setattr(harper.HarperRuntime, "lint_now", lint_now)
    found = harper.harper_lint_words("dom\n\nnot\n\ncolour\n\nvelky", "/tmp/lo-user", "sk-SK")
    assert found is not None
    assert [e["wrong"] for e in found["errors"]] == ["velky"]
    assert asked[1:] == [("en-US", "not\n\ncolour\n\nvelky", False), ("en-GB", "colour\n\nvelky", False)]


def test_a_set_language_asks_no_other_language(monkeypatch: pytest.MonkeyPatch) -> None:
    lint_now = MagicMock(return_value=({"errors": [{"wrong": "not", "type": "SlovakSpellCheck"}]}, None))
    monkeypatch.setattr(harper.HarperRuntime, "lint_now", lint_now)
    found = harper.harper_lint_words("not", "/tmp/lo-user", "sk-SK")
    assert found is not None and len(found["errors"]) == 1
    lint_now.assert_called_once()


def test_language_at() -> None:
    parts = [(0, 11, "sk"), (11, 23, "en")]
    assert [language_at(parts, offset) for offset in (0, 10, 11, 23)] == ["sk", "sk", "en", "en"]
    assert language_at([], 0) is None


def test_text_at_cursor_of_a_cell_and_of_a_cell_range() -> None:
    cell = SimpleNamespace(getString=lambda: "velky dom", CharLocale=_locale("sk", "SK"))
    cells = SimpleNamespace(getCellByPosition=lambda _column, _row: cell)
    for selection in (cell, cells):
        assert text_at_cursor(SimpleNamespace(getSelection=lambda s=selection: s)) == ("velky dom", 0, cell.CharLocale)
    nothing = SimpleNamespace(getCount=lambda: 0, getByIndex=None)
    assert text_at_cursor(SimpleNamespace(getSelection=lambda: nothing)) is None


@pytest.fixture
def badge(monkeypatch: pytest.MonkeyPatch) -> tuple[LanguageBadge, list[str], dict[str, Any]]:
    shown: list[str] = []
    place: dict[str, Any] = {"text": "Dobrý deň. Hello there.", "offset": 0, "locale": _locale("sk", "SK")}
    monkeypatch.setattr(harper_badge, "text_at_cursor", lambda _controller: (place["text"], place["offset"], place["locale"]))
    monkeypatch.setattr(harper_badge, "run_in_background", lambda fn, *args, **_kwargs: fn(*args))
    monkeypatch.setattr(harper_badge.main, "post", lambda fn, *args: fn(*args))
    monkeypatch.setattr(harper_badge, "DeadlineThread", lambda *_args: MagicMock())
    monkeypatch.setattr(harper, "harper_installed_plugins", lambda: frozenset({"sk"}))
    monkeypatch.setattr(harper, "harper_languages", lambda _text, _bcp47: [(0, 11, "sk"), (11, 23, "en")])
    made = LanguageBadge(None, MagicMock(), shown.append)
    made._controller = object()
    return made, shown, place


def test_badge_shows_the_language_of_libreoffice(badge: tuple[LanguageBadge, list[str], dict[str, Any]]) -> None:
    made, shown, place = badge
    made._update()
    place["locale"] = _locale("zxx", "")
    made._update()
    assert shown == ["Language: Slovak", "Language: none"]


def test_badge_shows_the_recognized_language_at_the_cursor(automatic: None, badge: tuple[LanguageBadge, list[str], dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    made, shown, place = badge
    made._update()
    place["offset"] = 15
    made._update()
    monkeypatch.setattr(harper, "harper_languages", lambda _text, _bcp47: [(0, 23, None)])
    made._update()
    assert shown == ["Language: Slovak (recognized)", "Language: English (recognized)", "Language: not installed"]


def test_badge_drops_an_answer_for_text_the_cursor_has_left(automatic: None, badge: tuple[LanguageBadge, list[str], dict[str, Any]]) -> None:
    made, shown, _place = badge
    made._query = 2
    made._recognized(1, [(0, 11, "sk")], 0)
    assert shown == []
