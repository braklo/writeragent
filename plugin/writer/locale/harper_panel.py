# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""The Harper sidebar panel: checks the text LibreOffice does not proofread, and corrects it.

The panel reads the document (``harper_document_text.py``) on the main thread in short slices and
checks it on a worker, so a long spreadsheet neither blocks typing nor hides the first results.
Nothing runs until the user asks for a check.
"""

from __future__ import annotations

import functools
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from plugin.chatbot.dialogs import set_combo_items, set_control_text, set_model_enabled
from plugin.framework.config import init_config, user_config_dir
from plugin.framework.constants import EXTENSION_ID_LIBREHARPER
from plugin.framework.errors import best_effort, is_disposal
from plugin.framework.i18n import _
from plugin.framework.queue_executor import main
from plugin.framework.uno_context import set_package_extension_id
from plugin.framework.uno_listeners import BaseCloseListener, BaseWindowListener, CallbackListener
from plugin.framework.worker_pool import run_in_background
from plugin.writer.locale import harper
from plugin.writer.locale.harper_badge import LanguageBadge
from plugin.writer.locale.harper_document_text import TextParagraph, iter_unproofread_paragraphs

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

log = logging.getLogger(__name__)

# How long one slice of reading may keep the main thread.
_READ_SLICE_SEC = 0.05
# The first check may have to download harper-ls and load a language plugin.
_HARPER_WAIT_SEC = 60.0
_HARPER_RETRY_SEC = 0.25
# A list box with more rows is of no use to anybody; the user is told that the check stopped.
MAX_FINDINGS = 500
_CONTEXT_CHARS = 60

# A bullet, a title or a cell is often not a sentence, so it may start with a small letter.
_SENTENCE_START_RULES = ("SentenceCapitalization", "SentenceStart")
_SENTENCE_END = re.compile(r"[.!?…][\"'“”’»)\]]*\s*$")

_BUTTONS = ("check", "fix", "ignore_once", "ignore_all")
CONTROL_NAMES = (*_BUTTONS, "language", "status", "findings", "detail", "suggestions")
_MARGIN = 6
_POS_SIZE_FLAGS = 15  # com.sun.star.awt.PosSize.POSSIZE


class HarperUnavailableError(Exception):
    """harper-ls did not start or did not answer."""


@dataclass(eq=False)
class Finding:
    """One Harper diagnostic in one paragraph."""

    paragraph: TextParagraph
    text: str  # the paragraph as Harper saw it, with the corrections made since
    start: int
    wrong: str
    suggestions: list[str]
    message: str
    rule: str

    @property
    def key(self) -> tuple[str, str]:
        """What "Ignore All" compares."""
        return self.rule, self.wrong

    def label(self) -> str:
        correction = f" → {_suggestion_label(self.suggestions[0])}" if self.suggestions else ""
        return f"{self.wrong}{correction}  ({self.paragraph.place})"

    def detail(self) -> str:
        end = self.start + len(self.wrong)
        before, after = self.text[: self.start], self.text[end:]
        if len(before) > _CONTEXT_CHARS:
            before = "…" + before[-_CONTEXT_CHARS:]
        if len(after) > _CONTEXT_CHARS:
            after = after[:_CONTEXT_CHARS] + "…"
        return f"{self.message}\n\n{before}{self.wrong}{after}\n\n{self.paragraph.place}"


def _suggestion_label(suggestion: str) -> str:
    return suggestion or _("(delete)")


def findings_from_errors(paragraph: TextParagraph, errors: list[dict[str, Any]]) -> list[Finding]:
    is_sentence = _SENTENCE_END.search(paragraph.text) is not None
    return [
        Finding(
            paragraph,
            paragraph.text,
            error["n_error_start"],
            error["wrong"],
            error["suggestions"],
            error["full_comment"].removeprefix(f"({error['type']}) "),
            error["type"],
        )
        for error in errors
        if is_sentence or not error["type"].endswith(_SENTENCE_START_RULES)
    ]


class DocumentCheck:
    """One run over a document. The callbacks are called on the main thread, never after ``cancel()``.

    The worker sees plain text only: releasing an object of the document without the SolarMutex
    crashes LibreOffice when the document closes meanwhile.
    """

    def __init__(self, ctx: Any, paragraphs: Iterator[TextParagraph], on_findings: Callable[[list[Finding]], None], on_done: Callable[[str], None]) -> None:
        self._ctx = ctx
        self._paragraphs = paragraphs
        # The paragraphs the worker is checking now.
        self._slice: list[TextParagraph] = []
        self._callbacks: tuple[Callable[[list[Finding]], None], Callable[[str], None]] | None = (on_findings, on_done)
        self._cancelled = threading.Event()
        self._cache: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._user_config_dir = user_config_dir() or ""
        # Paragraphs in a language Harper has no rules for here (its plugin is not installed).
        self.unsupported = 0

    def start(self) -> None:
        run_in_background(self._run, name="harper-document-check", dedicated=True)

    def cancel(self) -> None:
        """Main thread only: this lets go of the document."""
        self._cancelled.set()
        self._paragraphs = iter(())
        self._slice = []
        self._callbacks = None

    def _run(self) -> None:
        problem = ""
        try:
            texts = main.call(self._advance, [])
            while texts:
                texts = main.call(self._advance, [self._lint(text, bcp47) for text, bcp47 in texts])
        except HarperUnavailableError:
            problem = _("Harper is not available.")
        except Exception:
            log.exception("[harper] document check failed")
            problem = _("The check did not finish. Please check again.")
        main.post(self._finish, problem)

    def _finish(self, problem: str) -> None:
        if self._callbacks is not None:
            _on_findings, on_done = self._callbacks
            on_done(problem)
        self.cancel()

    def _advance(self, results: list[list[dict[str, Any]]]) -> list[tuple[str, str]]:
        """Report the errors found in the last slice, and return the next texts with their Harper language.

        Empty at the end of the document. An error ends the check here: raised in the worker, its
        traceback would carry document objects there.
        """
        try:
            findings = [finding for paragraph, errors in zip(self._slice, results) for finding in findings_from_errors(paragraph, errors)]
            if findings and self._callbacks is not None:
                self._callbacks[0](findings)
            return self._read_slice()
        except Exception as exc:
            # The user may delete a slide during the check.
            if not is_disposal(exc):
                log.exception("[harper] reading the document failed")
            self._finish(_("The check did not finish. Please check again."))
            return []

    def _read_slice(self) -> list[tuple[str, str]]:
        until = time.monotonic() + _READ_SLICE_SEC
        self._slice = []
        texts: list[tuple[str, str]] = []
        while not texts or time.monotonic() < until:
            paragraph = next(self._paragraphs, None)
            if paragraph is None:
                break
            bcp47 = harper.normalize_harper_locale_to_bcp47(paragraph.locale)
            if bcp47 is None:
                self.unsupported += 1
            else:
                self._slice.append(paragraph)
                texts.append((paragraph.text, bcp47))
        return texts

    def _lint(self, text: str, bcp47: str) -> list[dict[str, Any]]:
        key = (bcp47, text)
        if key not in self._cache:
            deadline = time.monotonic() + _HARPER_WAIT_SEC
            while (result := harper.harper_try_lint(text, self._user_config_dir, bcp47, ctx=self._ctx)) is None:
                # None also means "still starting": harper_try_lint has started harper-ls in the background.
                if harper.runtime.state is harper.HarperRuntimeState.FAILED or time.monotonic() > deadline or self._cancelled.wait(_HARPER_RETRY_SEC):
                    raise HarperUnavailableError
            self._cache[key] = result["errors"]
        return self._cache[key]


def panel_layout(width: int, height: int, row: int) -> dict[str, tuple[int, int, int, int]]:
    """Control rectangles for a panel of the given size; *row* is the height of a button."""
    full = max(row, width - 2 * _MARGIN)
    status_height = 2 * row  # three lines of text
    fixed = 6 * row + status_height + 10 * _MARGIN  # the six rows below, the status, and the gaps
    flexible = max(2 * row, height - fixed)
    findings_height = flexible * 3 // 5

    rects: dict[str, tuple[int, int, int, int]] = {}
    y = _MARGIN
    for name, control_height in (
        ("language", row),
        ("check", row),
        ("status", status_height),
        ("findings", findings_height),
        ("detail", flexible - findings_height),
        ("suggestions", row),
        ("fix", row),
        # Side by side, the two would not fit their labels in many languages.
        ("ignore_once", row),
        ("ignore_all", row),
    ):
        rects[name] = (_MARGIN, y, full, control_height)
        y += control_height + _MARGIN
    return rects


class _PanelWindowListener(BaseWindowListener):
    def __init__(self, panel: HarperPanel) -> None:
        self._panel = panel

    def on_window_resized(self, rEvent: Any) -> None:  # noqa: N803 -- UNO signature
        self._panel.relayout()

    def on_disposing(self, Source: Any) -> None:  # noqa: N803 -- UNO signature
        self._panel.dispose()


class _DocumentCloseListener(BaseCloseListener):
    """The panel's window is not disposed with the document, and shapes held after that may crash LibreOffice."""

    def __init__(self, panel: HarperPanel) -> None:
        self._panel = panel

    def on_notify_closing(self, Source: Any) -> None:  # noqa: N803 -- UNO signature
        self._panel.dispose()


class HarperPanel:
    """Wires the controls of ``HarperPanelDialog.xdl``."""

    def __init__(self, ctx: Any, window: Any, frame: Any) -> None:
        self._ctx = ctx
        self._window = window
        self._frame = frame
        self._controls = {name: window.getControl(name) for name in CONTROL_NAMES}
        self._row = self._controls["check"].getPosSize().Height
        self._doc: Any = None
        self._check: DocumentCheck | None = None
        self._findings: list[Finding] = []
        self._ignored: set[tuple[str, str]] = set()

        for name, label in (("check", _("Check")), ("fix", _("Correct")), ("ignore_once", _("Ignore Once")), ("ignore_all", _("Ignore All"))):
            self._controls[name].setLabel(label)
        for name, action in (("check", self.toggle_check), ("fix", self.fix), ("ignore_once", self.ignore_once), ("ignore_all", self.ignore_all)):
            # LibreOffice calls action listeners without the SolarMutex (``ImplExecuteAsyncWithoutSolarLock`` in
            # toolkit/source/awt/vclxwindow.cxx), so another program could close the document in the middle of one.
            self._controls[name].addActionListener(CallbackListener(functools.partial(main.post, action)))
        self._controls["findings"].addItemListener(CallbackListener(self.show_selected))
        self._show_finding(None)
        self._set_detail(_("Checks text that LibreOffice does not check while you type: slides, drawings, cells, text frames and comments."))
        window.addWindowListener(_PanelWindowListener(self))
        self._badge = LanguageBadge(ctx, frame, self._set_language)
        self.relayout()

    def dispose(self) -> None:
        self._badge.dispose()
        if self._check is not None:
            self._check.cancel()
        self._check = None
        self._findings = []
        self._doc = None

    def relayout(self) -> None:
        size = self._window.getPosSize()
        for name, rect in panel_layout(size.Width, size.Height, self._row).items():
            self._controls[name].setPosSize(*rect, _POS_SIZE_FLAGS)
        # The frame may have no document yet when the sidebar creates the panel.
        best_effort(self._badge.attach, "harper panel: the language badge has no document")

    def toggle_check(self) -> None:
        if self._check is not None:
            self._check.cancel()
            self._finish(_("Stopped."))
            return
        # LibreOffice may not have created the proofreader yet, for example in Impress.
        set_package_extension_id(EXTENSION_ID_LIBREHARPER)
        init_config(self._ctx)
        if self._doc is None:
            controller = self._frame.getController()
            if controller is None:
                return  # The document closed after the click.
            self._doc = controller.getModel()
            self._doc.addCloseListener(_DocumentCloseListener(self))
        self._findings = []
        set_combo_items(self._controls["findings"], ())
        self._show_finding(None)
        self._check = DocumentCheck(self._ctx, iter_unproofread_paragraphs(self._doc), self._add_findings, self._finish)
        self._controls["check"].setLabel(_("Stop"))
        self._set_status(_("Checking…"))
        self._check.start()

    def _add_findings(self, findings: list[Finding]) -> None:
        new = [finding for finding in findings if finding.key not in self._ignored]
        room = MAX_FINDINGS - len(self._findings)
        if new:
            self._controls["findings"].addItems(tuple(finding.label() for finding in new[:room]), len(self._findings))
            self._findings += new[:room]
        if len(new) > room and self._check is not None:
            self._check.cancel()
            self._finish(_("Only the first %d are listed.") % MAX_FINDINGS)

    def _finish(self, problem: str) -> None:
        check, self._check = self._check, None
        self._controls["check"].setLabel(_("Check"))
        notes = [problem] if problem else []
        if check is not None and check.unsupported:
            notes.append(_("Paragraphs in a language without Harper: %d.") % check.unsupported)
        self._set_status(" ".join([self._count(), *notes]))
        if self._findings and self._selected() is None:
            self._select(0)
            self.show_selected()

    def _count(self) -> str:
        return _("Findings: %d.") % len(self._findings) if self._findings else _("No findings.")

    def _selected(self) -> int | None:
        position = self._controls["findings"].getSelectedItemPos()
        return position if 0 <= position < len(self._findings) else None

    def _select(self, position: int) -> None:
        if self._findings:
            self._controls["findings"].selectItemPos(min(position, len(self._findings) - 1), True)

    def show_selected(self) -> None:
        position = self._selected()
        finding = None if position is None else self._findings[position]
        self._show_finding(finding)
        if finding is not None:
            best_effort(lambda: finding.paragraph.show(self._frame.getController()), "harper panel: the place of a finding is gone")

    def _show_finding(self, finding: Finding | None) -> None:
        self._set_detail(finding.detail() if finding is not None else "")
        suggestions = finding.suggestions if finding is not None else []
        labels = [_suggestion_label(suggestion) for suggestion in suggestions]
        if finding is not None and not labels:
            labels = [_("(no suggestions)")]
        set_combo_items(self._controls["suggestions"], labels)
        if labels:
            self._controls["suggestions"].selectItemPos(0, True)
        for name, enabled in (("suggestions", bool(suggestions)), ("fix", bool(suggestions)), ("ignore_once", finding is not None), ("ignore_all", finding is not None)):
            set_model_enabled(self._controls[name], enabled, f"harper panel {name}")

    def fix(self) -> None:
        position = self._selected()
        if position is None:
            return
        finding = self._findings[position]
        suggestion = finding.suggestions[max(0, self._controls["suggestions"].getSelectedItemPos())]
        changed = best_effort(lambda: self._replace(finding, suggestion), "harper panel: correction failed")
        if changed is None:
            self._set_status(_("The text has changed or is protected. Please check again."))
            return
        end = finding.start + len(finding.wrong)

        def is_corrected(other: Finding) -> bool:
            return other.paragraph is finding.paragraph and other.start < end and other.start + len(other.wrong) > finding.start

        others = [other for other in self._findings if other.paragraph is finding.paragraph and not is_corrected(other)]
        self._remove(is_corrected)
        for other in others:
            other.text = changed
            if other.start >= end:
                other.start += len(suggestion) - len(finding.wrong)
        self.show_selected()

    def _replace(self, finding: Finding, suggestion: str) -> str | None:
        # Selecting the shape also ends typing in it, so the text read next is the current one.
        finding.paragraph.show(self._frame.getController())
        return finding.paragraph.replace(self._doc, finding.text, finding.start, finding.wrong, suggestion)

    def ignore_once(self) -> None:
        position = self._selected()
        if position is not None:
            ignored = self._findings[position]
            self._remove(lambda finding: finding is ignored)
            self.show_selected()

    def ignore_all(self) -> None:
        position = self._selected()
        if position is not None:
            key = self._findings[position].key
            self._ignored.add(key)
            self._remove(lambda finding: finding.key == key)
            self.show_selected()

    def _remove(self, is_gone: Callable[[Finding], bool]) -> None:
        """Take findings off the list and select the one that takes the selected one's place."""
        position = self._selected() or 0
        for index in reversed(range(len(self._findings))):
            if is_gone(self._findings[index]):
                self._controls["findings"].removeItems(index, 1)
                del self._findings[index]
                if index < position:
                    position -= 1
        if self._check is None:
            self._set_status(self._count())
        self._select(position)

    def _set_status(self, text: str) -> None:
        set_control_text(self._controls["status"], text)

    def _set_language(self, text: str) -> None:
        set_control_text(self._controls["language"], text)

    def _set_detail(self, text: str) -> None:
        set_control_text(self._controls["detail"], text)
