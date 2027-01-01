# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""The language Harper checks the text at the cursor in, for the Harper sidebar panel."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from plugin.framework.config import init_config, user_config_dir
from plugin.framework.constants import EXTENSION_ID_LIBREHARPER
from plugin.framework.deadline_thread import DeadlineThread
from plugin.framework.errors import best_effort
from plugin.framework.i18n import _
from plugin.framework.queue_executor import main
from plugin.framework.uno_context import set_package_extension_id
from plugin.framework.uno_listeners import BaseCloseListener, BaseModifyListener, BaseSelectionChangeListener
from plugin.framework.worker_pool import run_in_background
from plugin.writer.locale import harper
from plugin.writer.locale.harper_language import language_name, recognizes_language

if TYPE_CHECKING:
    from collections.abc import Callable

log = logging.getLogger(__name__)

# The badge follows the cursor once it rests.
_DELAY_SEC = 0.4
# harper-ls may still be starting when the panel opens.
_RETRY_SEC = 2.0
_MAX_RETRIES = 5


def text_at_cursor(controller: Any) -> tuple[str, int, Any] | None:
    """The paragraph, cell or shape text at the cursor, the cursor's offset in it, and its locale."""
    if hasattr(controller, "getViewCursor"):
        try:
            position = controller.getViewCursor().getStart()
            paragraph = position.getText().createTextCursorByRange(position)
            paragraph.gotoStartOfParagraph(False)
            paragraph.gotoRange(position, True)
            offset = len(paragraph.getString())
            paragraph.gotoStartOfParagraph(False)
            paragraph.gotoEndOfParagraph(True)
            return paragraph.getString(), offset, position.CharLocale
        except Exception:
            log.debug("[harper] no text cursor; trying the selection", exc_info=True)  # a shape or a frame is selected
    selection = controller.getSelection()
    if hasattr(selection, "getCellByPosition") and not hasattr(selection, "getString"):
        selection = selection.getCellByPosition(0, 0)
    elif hasattr(selection, "getByIndex") and not hasattr(selection, "getString"):
        selection = selection.getByIndex(0) if selection.getCount() else None
    if selection is None or not hasattr(selection, "getString"):
        return None
    return selection.getString(), 0, selection.CharLocale


def language_at(parts: list[tuple[int, int, str | None]], offset: int) -> str | None:
    """The language of the part with *offset*; after the last character, of the last part."""
    for start, end, language in parts:
        if start <= offset < end:
            return language
    return parts[-1][2] if parts else None


class _SelectionListener(BaseSelectionChangeListener):
    def __init__(self, badge: LanguageBadge) -> None:
        self._badge = badge

    def on_selection_changed(self, aEvent: Any) -> None:  # noqa: N803 -- UNO signature
        self._badge.refresh()

    def on_disposing(self, Source: Any) -> None:  # noqa: N803 -- UNO signature
        self._badge.detach()


class _ModifyListener(BaseModifyListener):
    def __init__(self, badge: LanguageBadge) -> None:
        self._badge = badge

    def on_modified(self, aEvent: Any) -> None:  # noqa: N803 -- UNO signature
        self._badge.refresh()


class _CloseListener(BaseCloseListener):
    def __init__(self, badge: LanguageBadge) -> None:
        self._badge = badge

    def on_notify_closing(self, Source: Any) -> None:  # noqa: N803 -- UNO signature
        self._badge.dispose()


class LanguageBadge:
    """Calls *show* with the text of the badge whenever the cursor rests in other text."""

    def __init__(self, ctx: Any, frame: Any, show: Callable[[str], None]) -> None:
        self._ctx = ctx
        self._frame = frame
        self._show = show
        self._controller: Any = None
        self._model: Any = None
        self._selection_listener = _SelectionListener(self)
        self._modify_listener = _ModifyListener(self)
        self._timer = DeadlineThread(lambda: main.post(self._update), "harper-language-badge")
        self._query = 0
        self._retries = 0
        self._disposed = False

    def attach(self) -> None:
        """Follow the cursor of the frame's document. Safe to call again; does nothing without a document."""
        if self._disposed or self._controller is not None:
            return
        controller = self._frame.getController()
        if controller is None or not hasattr(controller, "addSelectionChangeListener"):
            return
        # LibreOffice may not have created the proofreader yet, for example in Impress.
        set_package_extension_id(EXTENSION_ID_LIBREHARPER)
        init_config(self._ctx)
        self._controller = controller
        controller.addSelectionChangeListener(self._selection_listener)
        if self._model is None:
            self._model = controller.getModel()
            self._model.addModifyListener(self._modify_listener)
            self._model.addCloseListener(_CloseListener(self))
        self.refresh()

    def detach(self) -> None:
        """The view is gone, for example for the print preview."""
        self._controller = None

    def dispose(self) -> None:
        """Main thread only: lets go of the document."""
        if self._disposed:
            return
        self._disposed = True
        self._timer.stop()
        controller, self._controller = self._controller, None
        model, self._model = self._model, None
        if controller is not None:
            best_effort(lambda: controller.removeSelectionChangeListener(self._selection_listener), "harper badge: the view is gone")
        if model is not None:
            best_effort(lambda: model.removeModifyListener(self._modify_listener), "harper badge: the document is gone")

    def refresh(self) -> None:
        self._retries = 0
        self._timer.arm(_DELAY_SEC)

    def _update(self) -> None:
        if self._controller is None:
            return
        self._query += 1
        place = best_effort(lambda: text_at_cursor(self._controller), "harper badge: no text at the cursor")
        if place is None:
            self._show("")
            return
        text, offset, locale = place
        bcp47 = harper.normalize_harper_locale_to_bcp47(locale)
        if bcp47 is None:
            language = locale.Language
            # "zxx" is LibreOffice's "no language": the text is not checked on purpose.
            self._show(_("Language: %s (not checked by Harper)") % language_name(self._ctx, language) if language not in ("", "zxx") else _("Language: none"))
        elif not recognizes_language():
            self._show(_("Language: %s") % language_name(self._ctx, bcp47.partition("-")[0]))
        elif not text.strip():
            self._show(_("Language: recognized automatically"))
        else:
            # The worker gets text only: releasing an object of the document there can crash LibreOffice.
            run_in_background(self._recognize, self._query, text, offset, bcp47, name="harper-badge-language", dedicated=True)

    def _recognize(self, query: int, text: str, offset: int, bcp47: str) -> None:
        parts = harper.harper_languages(text, bcp47)
        main.post(self._recognized, query, parts, offset)

    def _recognized(self, query: int, parts: list[tuple[int, int, str | None]] | None, offset: int) -> None:
        if self._disposed or query != self._query:
            return  # the cursor has moved on
        if not parts:
            self._show(_("Language: recognized automatically"))
            if not harper.runtime.is_ready() and self._retries < _MAX_RETRIES:
                self._retries += 1
                harper.maybe_start_harper_async(user_config_dir() or "")
                self._timer.arm(_RETRY_SEC)
            return
        language = language_at(parts, offset)
        self._show(_("Language: %s (recognized)") % language_name(self._ctx, language) if language else _("Language: not installed"))
