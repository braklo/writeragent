# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Word queue between LibreOffice's spell checker calls and harper-ls."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest

from plugin.writer.locale import harper_words
from plugin.writer.locale.harper_words import WordAnswer, WordChecker, answers_from_errors, checkable


@pytest.fixture(autouse=True)
def _join_workers(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    handles: list[Any] = []
    start = harper_words.run_in_background

    def run(*args: Any, **kwargs: Any) -> Any:
        handles.append(start(*args, **kwargs))
        return handles[-1]

    monkeypatch.setattr(harper_words, "run_in_background", run)
    yield
    for handle in handles:
        handle.join(5.0)
        assert not handle.is_alive()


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


def test_late_correct_answer_does_not_ask_again() -> None:
    asked_again = threading.Event()
    checker = WordChecker(lambda _text, _bcp47: {"errors": []}, on_late_wrong=asked_again.set)
    checker.check("house", "sk-SK", wait=0.0)
    assert checker.check("house", "sk-SK", wait=5.0).valid
    assert not asked_again.is_set()


def test_a_slow_word_does_not_cost_the_next_ones_their_wait() -> None:
    """Calc never asks again, so the words after a slow one still have to wait for their answer."""
    slow = iter([0.3])

    def lint(text: str, bcp47: str) -> dict[str, Any]:
        time.sleep(next(slow, 0.0))
        return _errors_for(text, {"velky": ["veľký"], "wrng": []})

    checker = WordChecker(lint)
    assert not checker.check("velky", "sk-SK").valid
    assert not checker.check("wrng", "sk-SK").valid


def test_a_stuck_harper_uses_up_the_allowance(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(harper_words, "_START_ALLOWANCE_SEC", 0.1)
    release = threading.Event()

    def lint(text: str, bcp47: str) -> dict[str, Any]:
        release.wait(5.0)
        return {"errors": []}

    checker = WordChecker(lint)
    assert checker.check("velky", "sk-SK").valid
    assert checker._allowed_wait_locked() == 0.0  # the next word does not wait at all
    release.set()


def test_the_allowance_grows_back_up_to_its_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    checker = WordChecker(lambda _text, _bcp47: {"errors": []})
    checker._allowance = 0.0
    now = checker._allowance_at
    monkeypatch.setattr(harper_words.time, "monotonic", lambda: now + 2.0)
    assert checker._allowed_wait_locked() == 0.0  # harper-ls has never answered
    checker._answered = True
    assert checker._allowed_wait_locked() == pytest.approx(0.4)
    monkeypatch.setattr(harper_words.time, "monotonic", lambda: now + 1000.0)
    assert checker._allowed_wait_locked() == harper_words._MAX_WORD_WAIT_SEC
    assert checker._allowance == harper_words._MAX_ALLOWANCE_SEC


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
    words = [("prvy", "sk-SK"), ("dom", "sk-SK"), ("house", "en-US"), ("strom", "sk-SK")]
    for word, tag in words:
        checker.check(word, tag, wait=0.0)
    gate.set()
    for word, tag in words:
        checker.check(word, tag, wait=5.0)
    assert ("en-US", "house") in seen
    # The first word may be on its way before the others arrive.
    together = [text for tag, text in seen if tag == "sk-SK"]
    assert "\n\n".join(together).split("\n\n") == ["prvy", "dom", "strom"]
    assert len(together) <= 2


def test_a_failed_lint_is_not_repeated_and_not_remembered() -> None:
    calls: list[str] = []

    def lint(text: str, bcp47: str) -> dict[str, Any]:
        calls.append(text)
        if len(calls) == 1:
            raise RuntimeError("harper-ls closed")
        return _errors_for(text, {"wrng": []})

    checker = WordChecker(lint)
    assert checker.check("wrng", "sk-SK", wait=5.0).valid
    assert calls == ["wrng"]
    assert not checker.check("wrng", "sk-SK", wait=5.0).valid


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
