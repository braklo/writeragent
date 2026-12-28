# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for the UNO factory of the Harper sidebar panel."""

import re
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

import plugin.writer.locale.harper_panel as harper_panel
import plugin.writer.locale.harper_panel_factory as factory
from plugin.framework.errors import UnoObjectError
from plugin.framework.queue_executor import main

REGISTRY = Path(__file__).resolve().parents[3] / "extension-harper" / "registry" / "org" / "openoffice" / "Office" / "UI"


def _ctx(window: Any) -> Any:
    provider = SimpleNamespace(createContainerWindow=MagicMock(return_value=window))
    return SimpleNamespace(getServiceManager=lambda: SimpleNamespace(createInstanceWithContext=lambda _name, _ctx: provider))


def _element(window: Any) -> factory.HarperPanelElement:
    args = (SimpleNamespace(Name="Frame", Value="frame"), SimpleNamespace(Name="ParentWindow", Value="parent"))
    return factory.HarperPanelFactory(_ctx(window)).createUIElement(factory.PANEL_URL, args)


def test_registry_names_the_panel_the_factory_makes() -> None:
    factories = (REGISTRY / "LibreHarperFactories.xcu").read_text(encoding="utf-8")
    sidebar = (REGISTRY / "LibreHarperSidebar.xcu").read_text(encoding="utf-8")
    assert f"<value>{factory.IMPLEMENTATION_NAME}</value>" in factories
    assert f"<value>{factory.PANEL_URL}</value>" in sidebar
    assert set(re.findall(r"(\w+), any, visible", sidebar)) == {"TextDocument", "SpreadsheetDocument", "DrawingDocument", "PresentationDocument"}


def test_the_panel_is_created_once_in_the_calling_thread() -> None:
    # LibreOffice holds the SolarMutex during the call, so waiting for the main thread would hang it.
    element = _element(MagicMock())
    made: list[Any] = []
    with (
        patch.object(harper_panel, "HarperPanel") as panel,
        patch.object(factory, "get_extension_url", return_value="file:///ext"),
        patch.object(type(main), "call", side_effect=AssertionError("marshalled")),
        patch("plugin.framework.thread_guard.UNTAGGED_DUMMY_IS_CURRENT", False),
    ):
        worker = threading.Thread(target=lambda: made.extend((element.getRealInterface(), element.getRealInterface())))
        worker.start()
        worker.join(5)
    assert made[0] is made[1]
    panel.assert_called_once()


def test_a_missing_window_is_reported() -> None:
    with patch.object(factory, "get_extension_url", return_value="file:///ext"), pytest.raises(UnoObjectError):
        _element(None).getRealInterface()
