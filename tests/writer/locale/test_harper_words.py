# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Word queue between LibreOffice's spell checker calls and harper-ls."""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from plugin.writer.locale import harper_words
from plugin.writer.locale.harper_words import WordAnswer, WordChecker, answers_from_errors, checkable


def _errors_for(text: str, wrong: dict[str, list[str]], *, rule: str = "SlovakSpellCheck") -> dict[str, Any]:
    """What harper_lint_words returns for *text* when the words in *wrong* are misspelled."""
    errors = []
    pos = 0
    for word in text.split("\n\n"):
        if word in wrong:
            errors.append({"type": rule, "n_error_start": pos, "n_error_length": len(word), "suggestions": wrong[word]})
        pos += len(word) + 2
    return {"errors": errors}


@pytest.mark.parametrize(
    ("word", "expected"),
    [("dom", "dom"), ("etc.", "etc"), ("spo\u00adlu", "spolu"), ("20-tich", None), ("2027", None), ("...", None), ("", None)],
)
def test_checkable(word: str, expected: str | None) -> None:
    assert checkable(word) == expected


def test_answers_from_errors_maps_each_word_and_ignores_other_rules() -> None:
    words = ["velky", "dom", "nieje"]
    errors = _errors_for("\n\n".join(words), {"velky": ["veľký"], "nieje": ["nie je", ""]})["errors"]
    errors.append({"type": "SlovakSentenceStart", "n_error_start": 7, "n_error_length": 3, "suggestions": ["Dom"]})
    assert answers_from_errors(words, errors) == {
        "velky": WordAnswer(False, ("veľký",)),
        "dom": WordAnswer(True),
        "nieje": WordAnswer(False, ("nie je",)),
    }


def test_check_waits_for_harper_and_then_answers_from_the_cache() -> None:
    texts: list[str] = []

    def lint(text: str, bcp47: str) -> dict[str, Any]:
        texts.append(text)
        return _errors_for(text, {"velky": ["veľký"]})

    checker = WordChecker(lint)
    assert checker.check("velky", "sk-SK", wait=2.0) == WordAnswer(False, ("veľký",))
    assert checker.check("dom", "sk-SK", wait=2.0) == WordAnswer(True)
    assert checker.check("velky", "sk-SK", wait=0.0) == WordAnswer(False, ("veľký",))
    assert texts == ["velky", "dom"]


def test_a_phrase_is_not_in_the_dictionary() -> None:
    """Writer asks about "velky dom" after "velky"; "correct" would take the underline off "velky"."""

    def lint(text: str, bcp47: str) -> dict[str, Any]:
        raise AssertionError("nothing to ask Harper")

    assert WordChecker(lint).check("velky dom.", "sk-SK") == WordAnswer(False, ())


def test_late_answer_counts_as_correct_and_asks_libreoffice_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(harper_words, "_LATE_PAUSE_SEC", 0.0)
    release = threading.Event()
    asked_again = threading.Event()

    def lint(text: str, bcp47: str) -> dict[str, Any]:
        release.wait(5.0)
        return _errors_for(text, {"velky": ["veľký"]})

    checker = WordChecker(lint, on_late_wrong=asked_again.set)
    assert checker.check("velky", "sk-SK", wait=0.0).valid
    release.set()
    assert asked_again.wait(5.0)
    assert checker.check("velky", "sk-SK", wait=0.0) == WordAnswer(False, ("veľký",))


def test_late_correct_answer_does_not_ask_again(monkeypatch: pytest.MonkeyPatch) -> None:
    asked_again = threading.Event()
    done = threading.Event()

    def lint(text: str, bcp47: str) -> dict[str, Any]:
        done.set()
        return {"errors": []}

    checker = WordChecker(lint, on_late_wrong=asked_again.set)
    assert checker.check("dom", "sk-SK", wait=0.0).valid
    assert done.wait(5.0)
    time.sleep(0.05)
    assert not asked_again.is_set()


def test_first_words_wait_longer_while_harper_is_starting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(harper_words, "_STARTUP_WAIT_SEC", 5.0)
    monkeypatch.setattr(harper_words, "_ANSWER_WAIT_SEC", 0.0)
    started = time.monotonic()

    def lint(text: str, bcp47: str) -> dict[str, Any]:
        time.sleep(0.2)
        return _errors_for(text, {"velky": ["veľký"]})

    checker = WordChecker(lint)
    assert not checker.check("velky", "sk-SK").valid
    assert checker._startup_left < 5.0
    assert time.monotonic() - started < 3.0


def test_words_wait_while_harper_is_starting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(harper_words, "_NOT_READY_PAUSE_SEC", 0.01)
    calls: list[str] = []

    def lint(text: str, bcp47: str) -> dict[str, Any] | None:
        calls.append(text)
        return None if len(calls) < 3 else _errors_for(text, {"velky": []})

    checker = WordChecker(lint)
    assert checker.check("velky", "sk-SK", wait=5.0) == WordAnswer(False, ())
    assert len(calls) == 3


def test_languages_are_linted_apart_and_words_together() -> None:
    gate = threading.Event()
    seen: list[tuple[str, str]] = []

    def lint(text: str, bcp47: str) -> dict[str, Any]:
        gate.wait(5.0)
        seen.append((bcp47, text))
        return {"errors": []}

    checker = WordChecker(lint)
    checker.check("prvy", "sk-SK", wait=0.0)
    for word, tag in (("dom", "sk-SK"), ("house", "en-US"), ("strom", "sk-SK")):
        checker.check(word, tag, wait=0.0)
    gate.set()
    deadline = time.monotonic() + 5.0
    while len(seen) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert ("en-US", "house") in seen
    slovak = [text for tag, text in seen if tag == "sk-SK"]
    assert "\n\n".join(slovak).split("\n\n") == ["prvy", "dom", "strom"]
    assert len(slovak) <= 2


def test_failed_lint_does_not_block_the_queue() -> None:
    def lint(text: str, bcp47: str) -> dict[str, Any]:
        raise RuntimeError("harper-ls closed")

    checker = WordChecker(lint)
    assert checker.check("velky", "sk-SK", wait=2.0).valid


def test_spell_checker_answers_libreoffice(monkeypatch: pytest.MonkeyPatch) -> None:
    """The UNO service: a wrong word gets alternatives, an unsupported language counts as correct."""
    from types import SimpleNamespace

    from plugin.writer.locale import harper, harper_spellchecker

    monkeypatch.setattr(harper, "harper_installed_plugins", lambda: frozenset({"sk"}))
    monkeypatch.setattr(harper, "harper_lint_words", lambda text, _dir, _tag: _errors_for(text, {"velky": ["veľký"]}))
    monkeypatch.setattr(harper_spellchecker, "init_config", lambda _ctx: None)
    monkeypatch.setattr(harper_spellchecker, "user_config_dir", lambda: "/tmp/lo-user")
    checker = harper_spellchecker.HarperSpellChecker(None)
    slovak = SimpleNamespace(Language="sk", Country="SK", Variant="")
    polish = SimpleNamespace(Language="pl", Country="PL", Variant="")

    assert checker.hasLocale(slovak)
    assert not checker.hasLocale(polish)
    assert not checker.isValid("velky", slovak, ())
    assert checker.isValid("dom", slovak, ())
    assert checker.isValid("velky", polish, ())
    found = checker.spell("velky", slovak, ())
    assert (found.getWord(), found.getLocale(), found.getAlternatives(), found.getAlternativesCount()) == ("velky", slovak, ("veľký",), 1)
    assert checker.spell("dom", slovak, ()) is None
