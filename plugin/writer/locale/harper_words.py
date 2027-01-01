# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Single words checked by Harper, for LibreOffice's spell checker interface.

LibreOffice asks a spell checker about one word at a time, on the main thread, from the timer
that underlines text in Calc, Impress, Draw, text frames and comments. harper-ls lints documents,
so the words go through a queue to a worker that lints them, one word per paragraph, and the
answers are kept. The main thread waits a moment for a new word. A word that is not answered in
time counts as correct; if Harper then finds it wrong, LibreOffice is asked to check its "correct"
words again, which Writer does and Calc, Impress and Draw ignore until the text changes.
"""

from __future__ import annotations

import logging
import threading
import time
import weakref
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from plugin.writer.locale.harper import SPELL_RULE_SUFFIX

log = logging.getLogger("writeragent.grammar")

# Only Writer asks again after an answer that came late; Calc, Impress and Draw keep "correct"
# until the text changes. So the caller waits for a running harper-ls: long enough for a word in
# a loaded language, short enough that a cell full of new words does not hold the main thread.
_ANSWER_WAIT_SEC: float = 0.3
# While harper-ls is still starting the first words wait longer, this long in total, so a
# document opened right after LibreOffice starts is not left unchecked.
_STARTUP_WAIT_SEC: float = 5.0
# After an answer that came too late the next words do not wait at all for this long.
_LATE_PAUSE_SEC: float = 1.0
_MAX_BATCH_WORDS = 400
# harper-ls may be downloading or loading a language plugin when the first words arrive.
_NOT_READY_PAUSE_SEC: float = 0.5
_MAX_NOT_READY_TRIES = 120
_MAX_CACHED_WORDS = 50_000
_PARAGRAPH_BREAK = "\n\n"


@dataclass(frozen=True)
class WordAnswer:
    valid: bool
    suggestions: tuple[str, ...] = ()


_CORRECT = WordAnswer(True)
_NOT_A_PHRASE = WordAnswer(False)

Lint = Callable[[str, str], "dict[str, Any] | None"]

# The spell checkers LibreOffice holds, so that the options page can have the words checked again.
# Kept here because LibreOffice loads harper_spellchecker.py itself, apart from sys.modules.
live_spellcheckers: weakref.WeakSet[Any] = weakref.WeakSet()


def checkable(word: str) -> str | None:
    """The word as Harper should see it, or None for a word that is not checked.

    LibreOffice asks about "etc." with the full stop and may leave soft hyphens in. Words with
    digits are left alone, as LibreOffice does by default.
    """
    word = word.replace("\u00ad", "").strip().rstrip(".")
    if not word or len(word) > 64 or not any(ch.isalpha() for ch in word) or any(ch.isdigit() for ch in word):
        return None
    return word


def answers_from_errors(words: list[str], errors: list[dict[str, Any]]) -> dict[str, WordAnswer]:
    """Map the spelling errors of a lint of ``_PARAGRAPH_BREAK.join(words)`` back to the words."""
    starts: list[int] = []
    pos = 0
    for word in words:
        starts.append(pos)
        pos += len(word) + len(_PARAGRAPH_BREAK)
    out = dict.fromkeys(words, _CORRECT)
    for err in errors:
        if not str(err.get("type", "")).endswith(SPELL_RULE_SUFFIX):
            continue
        start = int(err.get("n_error_start", -1))
        for word, word_start in zip(words, starts):
            if word_start <= start < word_start + len(word):
                out[word] = WordAnswer(False, tuple(s for s in err.get("suggestions", ()) if s))
                break
    return out


class WordChecker:
    """Cache and queue between LibreOffice's word-by-word calls and harper-ls."""

    def __init__(self, lint: Lint, *, on_late_wrong: Callable[[], None] | None = None) -> None:
        self._lint = lint
        self._on_late_wrong = on_late_wrong
        # Until the first answer harper-ls counts as starting.
        self._answered = False
        self._startup_left = _STARTUP_WAIT_SEC
        self._lock = threading.Lock()
        self._cache: OrderedDict[tuple[str, str], WordAnswer] = OrderedDict()
        self._pending: dict[tuple[str, str], threading.Event] = {}
        # Words LibreOffice was told are correct before Harper answered.
        self._assumed: set[tuple[str, str]] = set()
        self._worker: threading.Thread | None = None
        self._no_wait_until = 0.0

    def clear(self) -> None:
        """Forget every answer (the settings that decide them have changed)."""
        with self._lock:
            self._cache.clear()
            self._assumed.clear()

    def check(self, word: str, bcp47: str, *, wait: float | None = None) -> WordAnswer:
        """The answer for *word*, or "correct" when Harper has not answered within *wait*."""
        cleaned = checkable(word)
        if cleaned is None:
            return _CORRECT
        if any(ch.isspace() for ch in cleaned):
            # After a wrong word Writer asks about it together with the next one, in case a dictionary has
            # the phrase. "Correct" would take the underline off the wrong word.
            return _NOT_A_PHRASE
        key = (bcp47, cleaned)
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                self._cache.move_to_end(key)
                return hit
            event = self._pending.get(key)
            if event is None:
                event = self._pending[key] = threading.Event()
            self._start_worker_locked()
            starting = False
            if wait is None:
                if not self._answered:
                    starting = True
                    wait = self._startup_left
                else:
                    wait = 0.0 if time.monotonic() < self._no_wait_until else _ANSWER_WAIT_SEC
        started = time.monotonic()
        if wait > 0:
            event.wait(wait)
        with self._lock:
            if starting:
                self._startup_left = max(0.0, self._startup_left - (time.monotonic() - started))
            hit = self._cache.get(key)
            if hit is not None:
                return hit
            self._assumed.add(key)
            if not starting:
                self._no_wait_until = time.monotonic() + _LATE_PAUSE_SEC
        return _CORRECT

    def _start_worker_locked(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._worker = threading.Thread(target=self._run, name="harper-words", daemon=True)
        self._worker.start()

    def _run(self) -> None:
        misses = 0
        while True:
            with self._lock:
                if not self._pending:
                    self._worker = None
                    return
                bcp47 = next(iter(self._pending))[0]
                words = [w for (tag, w) in self._pending if tag == bcp47][:_MAX_BATCH_WORDS]
            answers: dict[str, WordAnswer] | None = None
            try:
                result = self._lint(_PARAGRAPH_BREAK.join(words), bcp47)
                if result is not None:
                    answers = answers_from_errors(words, list(result.get("errors", ())))
            except Exception:
                log.exception("[harper] word check failed (%d words, %s)", len(words), bcp47)
            if answers is None and misses < _MAX_NOT_READY_TRIES:
                # harper-ls is starting: keep the words and ask again.
                misses += 1
                time.sleep(_NOT_READY_PAUSE_SEC)
                continue
            misses = 0
            late_wrong = False
            with self._lock:
                for word in words:
                    key = (bcp47, word)
                    event = self._pending.pop(key, None)
                    if answers is not None:
                        self._answered = True
                        answer = answers[word]
                        self._cache[key] = answer
                        if key in self._assumed and not answer.valid:
                            late_wrong = True
                    self._assumed.discard(key)
                    if event is not None:
                        event.set()
                while len(self._cache) > _MAX_CACHED_WORDS:
                    self._cache.popitem(last=False)
            if late_wrong and self._on_late_wrong is not None:
                try:
                    self._on_late_wrong()
                except Exception:
                    log.exception("[harper] word check: could not ask LibreOffice to check again")
