# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""UNO component behind LibreHarper's page in Tools > Options > Language Settings."""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

# writeRegistryInfo loads this file before the OXT root is on sys.path.
_this = os.path.abspath(__file__)
for _idx in range(4):  # locale → writer → plugin → OXT root
    _this = os.path.dirname(_this)
if _this not in sys.path:
    sys.path.insert(0, _this)

from plugin.framework.uno_bootstrap import ensure_plugin_on_path

ensure_plugin_on_path(__file__, levels_up=4, also_add_lib=True)

import unohelper

from com.sun.star.awt import XContainerWindowEventHandler
from com.sun.star.lang import XServiceInfo

from plugin.framework import config
from plugin.framework.constants import EXTENSION_ID_LIBREHARPER
from plugin.framework.i18n import _
from plugin.framework.uno_context import set_package_extension_id
from plugin.writer.locale import harper, harper_words
from plugin.writer.locale.grammar_proofread_cache import recheck_open_documents
from plugin.writer.locale.harper_language import AS_IN_LIBREOFFICE, AUTOMATIC, LANGUAGE_KEY, language_name, recognizes_language

# Explicit name: LibreOffice loads this file as a UNO component, so __name__ is not under plugin.*.
log = logging.getLogger("plugin.writer.locale.harper_options")

IMPLEMENTATION_NAME = f"{EXTENSION_ID_LIBREHARPER}.HarperOptionsHandler"


def document_language(ctx: Any) -> str:
    """Name of the language LibreOffice has for the current document, "" without a document."""
    try:
        document = ctx.ServiceManager.createInstanceWithContext("com.sun.star.frame.Desktop", ctx).getCurrentComponent()
        language = document.CharLocale.Language
    except Exception:
        return ""  # no document, or one without text such as the Start Center or a Basic window
    return language_name(ctx, language) if language else ""


class HarperOptionsHandler(unohelper.Base, XServiceInfo, XContainerWindowEventHandler):
    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx

    # XContainerWindowEventHandler
    def callHandlerMethod(self, xWindow: Any, EventObject: Any, MethodName: str) -> bool:  # noqa: N802, N803 -- UNO signature
        if MethodName != "external_event":
            return False
        try:
            if EventObject == "ok":
                self._save(xWindow)
            elif EventObject in ("initialize", "back"):
                self._load(xWindow)
        except Exception:
            log.exception("[harper] options page: %s failed", EventObject)
        return True

    def getSupportedMethodNames(self) -> tuple[str, ...]:  # noqa: N802 -- UNO signature
        return ("external_event",)

    def _load(self, window: Any) -> None:
        # LibreOffice may not have created the proofreader yet, for example in Calc.
        set_package_extension_id(EXTENSION_ID_LIBREHARPER)
        config.init_config(self._ctx)
        automatic = recognizes_language()
        language = document_language(self._ctx)
        installed = sorted(language_name(self._ctx, code) for code in harper.harper_installed_plugins())
        for name, text in (
            ("language_line", _("Language of the check")),
            ("libreoffice", _("Language set in LibreOffice")),
            ("document_language", _("This document: %s. LibreOffice sets it, for example in the status bar.") % language if language else _("LibreOffice sets it for the document or for a part of the text.")),
            ("automatic", _("Recognize the language automatically")),
            ("automatic_note", _("Each sentence is checked in its own language. Short text is checked in the language set in LibreOffice.")),
            ("installed_line", _("Installed languages")),
            ("installed", ", ".join([language_name(self._ctx, "en"), *installed])),
        ):
            # Labels of radio buttons and lines, text of fixed text: both are "Label" in the model.
            window.getControl(name).getModel().Label = text
        window.getControl("libreoffice").setState(not automatic)
        window.getControl("automatic").setState(automatic)

    def _save(self, window: Any) -> None:
        automatic = bool(window.getControl("automatic").getState())
        if automatic == recognizes_language():
            return
        config.save({LANGUAGE_KEY: AUTOMATIC if automatic else AS_IN_LIBREOFFICE})
        for checker in list(harper_words.live_spellcheckers):
            checker.check_again()
        recheck_open_documents()

    # XServiceInfo
    def getImplementationName(self) -> str:  # noqa: N802 -- UNO signature
        return IMPLEMENTATION_NAME

    def supportsService(self, ServiceName: str) -> bool:  # noqa: N802, N803 -- UNO signature
        return ServiceName == IMPLEMENTATION_NAME

    def getSupportedServiceNames(self) -> tuple[str, ...]:  # noqa: N802 -- UNO signature
        return (IMPLEMENTATION_NAME,)


g_ImplementationHelper = unohelper.ImplementationHelper()
g_ImplementationHelper.addImplementation(HarperOptionsHandler, IMPLEMENTATION_NAME, (IMPLEMENTATION_NAME,))
