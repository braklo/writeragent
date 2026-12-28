# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""UNO component that creates the Harper sidebar panel (``harper_panel.py``) of LibreHarper."""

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

from com.sun.star.container import NoSuchElementException
from com.sun.star.lang import IllegalArgumentException
from com.sun.star.ui import XSidebarPanel, XToolPanel, XUIElement, XUIElementFactory
from com.sun.star.ui.UIElementType import TOOLPANEL

from plugin.framework.constants import EXTENSION_ID_LIBREHARPER
from plugin.framework.errors import UnoObjectError
from plugin.framework.sidebar_column import apply_sidebar_height_for_width
from plugin.framework.uno_context import get_extension_url, property_arg

# Explicit name: LibreOffice loads this file as a UNO component, so __name__ is not under plugin.*.
log = logging.getLogger("plugin.writer.locale.harper_panel_factory")

IMPLEMENTATION_NAME = f"{EXTENSION_ID_LIBREHARPER}.HarperPanelFactory"
PANEL_URL = "private:resource/toolpanel/HarperPanelFactory/HarperPanel"
XDL_PATH = "Dialogs/HarperPanelDialog.xdl"
_MINIMAL_WIDTH = 220


class HarperToolPanel(unohelper.Base, XToolPanel, XSidebarPanel):
    """The panel window, as the sidebar sees it."""

    def __init__(self, window: Any, parent_window: Any) -> None:
        self.Window = window
        self._parent_window = parent_window

    def createAccessible(self, ParentAccessible: Any) -> Any:  # noqa: N802, N803 -- UNO signature
        return self.Window

    def getHeightForWidth(self, nWidth: int) -> Any:  # noqa: N802, N803 -- UNO signature
        _size, layout = apply_sidebar_height_for_width(self.Window, self._parent_window, nWidth, min_w=_MINIMAL_WIDTH)
        return layout

    def getMinimalWidth(self) -> int:  # noqa: N802 -- UNO signature
        return _MINIMAL_WIDTH


class HarperPanelElement(unohelper.Base, XUIElement):
    """Creates the panel window when the sidebar first asks for it."""

    def __init__(self, ctx: Any, frame: Any, parent_window: Any) -> None:
        self._ctx = ctx
        self._parent_window = parent_window
        self._tool_panel: HarperToolPanel | None = None
        self._panel: Any = None
        self.Frame = frame
        self.ResourceURL = PANEL_URL
        self.Type = TOOLPANEL

    def getRealInterface(self) -> Any:  # noqa: N802 -- UNO signature
        if self._tool_panel is None:
            try:
                # Never through the main-thread queue: the sidebar holds the SolarMutex here, also when
                # another program opens the document over UNO, and the main thread would wait for it.
                self._create()
            except Exception as exc:
                log.exception("[harper] sidebar panel was not created")
                raise UnoObjectError("Failed to create the Harper sidebar panel", details={"resource": PANEL_URL}) from exc
        return self._tool_panel

    def _create(self) -> None:
        from plugin.writer.locale.harper_panel import HarperPanel

        provider = self._ctx.getServiceManager().createInstanceWithContext("com.sun.star.awt.ContainerWindowProvider", self._ctx)
        dialog_url = f"{get_extension_url(self._ctx, EXTENSION_ID_LIBREHARPER)}/{XDL_PATH}"
        window = provider.createContainerWindow(dialog_url, "", self._parent_window, None)
        if window is None:
            raise UnoObjectError("createContainerWindow returned no window", details={"dialog_url": dialog_url})
        window.setVisible(True)
        self._panel = HarperPanel(self._ctx, window, self.Frame)
        self._tool_panel = HarperToolPanel(window, self._parent_window)


class HarperPanelFactory(unohelper.Base, XUIElementFactory):
    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx

    def createUIElement(self, ResourceURL: str, Args: Any) -> HarperPanelElement:  # noqa: N802, N803 -- UNO signature
        if ResourceURL != PANEL_URL:
            raise NoSuchElementException("Unknown resource: " + ResourceURL, self)
        parent_window = property_arg(Args, "ParentWindow")
        if not parent_window:
            # The last argument is the zero-based position of Args.
            raise IllegalArgumentException("ParentWindow is required", self, 1)
        return HarperPanelElement(self._ctx, property_arg(Args, "Frame"), parent_window)


g_ImplementationHelper = unohelper.ImplementationHelper()
g_ImplementationHelper.addImplementation(HarperPanelFactory, IMPLEMENTATION_NAME, ("com.sun.star.ui.UIElementFactory",))
