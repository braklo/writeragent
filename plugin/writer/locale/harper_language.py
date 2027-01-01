# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Which language LibreHarper checks a text in, and what the languages are called."""

from __future__ import annotations

from typing import Any

from plugin.framework import config, uno_context
from plugin.framework.i18n import _

LANGUAGE_KEY = "doc.harper_language"
# Check every text in the language LibreOffice has for it.
AS_IN_LIBREOFFICE = "libreoffice"
# harper-ls recognizes the language sentence by sentence; the language LibreOffice has for the
# text decides where the text is too short to tell.
AUTOMATIC = "auto"


def recognizes_language() -> bool:
    """True when Harper recognizes the language itself. Only LibreHarper has the setting."""
    return uno_context.is_libreharper() and config.get_config(LANGUAGE_KEY) == AUTOMATIC


def language_name(ctx: Any, language: str) -> str:
    """Name of an ISO 639 *language* for the user, in the language of LibreOffice where it is known."""
    names = {
        "de": _("German"),
        "en": _("English"),
        "es": _("Spanish"),
        "fr": _("French"),
        "it": _("Italian"),
        "nl": _("Dutch"),
        "pt": _("Portuguese"),
        "sk": _("Slovak"),
        "uk": _("Ukrainian"),
    }
    if language in names:
        return names[language]
    try:
        import uno

        locale = uno.createUnoStruct("com.sun.star.lang.Locale", Language=language, Country="", Variant="")
        data = ctx.ServiceManager.createInstanceWithContext("com.sun.star.i18n.LocaleData2", ctx)
        return str(data.getLanguageCountryInfo(locale).LanguageDefaultName) or language
    except Exception:
        return language
