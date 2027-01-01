# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for the Harper sidebar panel."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

import plugin.writer.locale.harper_panel as harper_panel
from plugin.writer.locale.harper_document_text import TextParagraph
from plugin.writer.locale.harper_panel import CONTROL_NAMES, MAX_FINDINGS, DocumentCheck, HarperPanel, findings_from_errors, panel_layout


def _paragraph(text: str, language: str = "sk") -> TextParagraph:
    paragraph = TextParagraph("Slide 1", text, SimpleNamespace(Language=language, Country="", Variant=""), None, 0, None)
    paragraph.show = MagicMock()  # type: ignore[method-assign]
    paragraph.replace = MagicMock(side_effect=lambda _doc, expected, start, old, new: expected[:start] + new + expected[start + len(old) :])  # type: ignore[method-assign]
    return paragraph


def _error(text: str, wrong: str, *suggestions: str, rule: str = "Prepositions", nth: int = 0) -> dict[str, Any]:
    start = -1
    for _ in range(nth + 1):
        start = text.index(wrong, start + 1)
    return {"n_error_start": start, "wrong": wrong, "suggestions": list(suggestions), "full_comment": f"({rule}) Why.", "type": rule}


class _Control:
    """A list box, a button or a text field: just enough of the three."""

    def __init__(self) -> None:
        self.items: list[str] = []
        self.selected = -1
        self.text = ""
        self.model = SimpleNamespace(Enabled=True)
        self.addActionListener = self.addItemListener = lambda _listener: None
        self.setPosSize = MagicMock()

    def getModel(self) -> Any:  # noqa: N802 -- UNO signature
        return self.model

    def getPosSize(self) -> Any:  # noqa: N802 -- UNO signature
        return SimpleNamespace(Width=200, Height=20)

    def setLabel(self, text: str) -> None:  # noqa: N802 -- UNO signature
        self.text = text

    def addItems(self, items: Any, position: int) -> None:  # noqa: N802 -- UNO signature
        self.items[position:position] = items

    def removeItems(self, position: int, count: int) -> None:  # noqa: N802 -- UNO signature
        del self.items[position : position + count]
        self.selected = -1

    def selectItemPos(self, position: int, _select: bool) -> None:  # noqa: N802 -- UNO signature
        self.selected = position

    def getSelectedItemPos(self) -> int:  # noqa: N802 -- UNO signature
        return self.selected


@pytest.fixture
def panel(monkeypatch: pytest.MonkeyPatch) -> HarperPanel:
    def set_items(control: _Control, items: Any) -> None:
        control.items, control.selected = list(items), -1

    monkeypatch.setattr(harper_panel, "set_combo_items", set_items)
    monkeypatch.setattr(harper_panel, "set_control_text", lambda control, text: setattr(control, "text", text))
    monkeypatch.setattr(harper_panel, "set_model_enabled", lambda control, enabled, _what: setattr(control.model, "Enabled", enabled))
    monkeypatch.setattr(harper_panel, "set_package_extension_id", MagicMock())
    monkeypatch.setattr(harper_panel, "init_config", MagicMock())
    monkeypatch.setattr(harper_panel, "iter_unproofread_paragraphs", MagicMock())
    monkeypatch.setattr(harper_panel, "DocumentCheck", MagicMock(side_effect=lambda *_args: MagicMock(unsupported=0)))
    controls = {name: _Control() for name in CONTROL_NAMES}
    window = SimpleNamespace(getControl=controls.__getitem__, getPosSize=lambda: SimpleNamespace(Width=240, Height=700), addWindowListener=MagicMock())
    return HarperPanel(MagicMock(), window, MagicMock())


def _control(panel: HarperPanel, name: str) -> Any:
    return panel._controls[name]


def _checked(panel: HarperPanel, *found: tuple[TextParagraph, list[dict[str, Any]]]) -> None:
    panel.toggle_check()
    for paragraph, errors in found:
        panel._add_findings(findings_from_errors(paragraph, errors))
    panel._finish("")


def test_a_title_may_start_with_a_small_letter_but_a_sentence_may_not() -> None:
    for text, count in (("rýchlejšie načítanie", 0), ("rýchlejšie načítanie.", 1), ("povedal „áno.“", 1)):
        errors = [_error(text, text[:3], "Xxx", rule="SkSentenceStart")]
        assert len(findings_from_errors(_paragraph(text), errors)) == count
    assert len(findings_from_errors(_paragraph("cesta s mesta"), [_error("cesta s mesta", "s ", "z ")])) == 1


def test_finding_texts() -> None:
    text = "a" * 80 + " s mesta"
    finding = findings_from_errors(_paragraph(text), [_error(text, " s ", "", " z ")])[0]
    assert finding.label() == " s  → (delete)  (Slide 1)"
    assert finding.detail() == "Why.\n\n…" + "a" * 60 + " s mesta\n\nSlide 1"
    finding.suggestions = []
    assert finding.label() == " s   (Slide 1)"


def test_layout_fills_the_panel_without_overlaps() -> None:
    for width, height in ((220, 700), (400, 1200), (100, 50)):
        rects = panel_layout(width, height, 24)
        assert set(rects) == set(CONTROL_NAMES)
        rows = sorted((y, y + h) for _x, y, _w, h in rects.values())
        assert all(end < start for (_y, end), (start, _end) in zip(rows, rows[1:]))
        if height > 300:
            assert rows[-1][1] == height - 6
        assert {(x, w) for x, _y, w, _h in rects.values()} == {(6, width - 12)}


def test_check_lists_findings_and_shows_the_first(panel: HarperPanel) -> None:
    paragraph = _paragraph("s mesta")
    _checked(panel, (paragraph, [_error("s mesta", "s", "z")]))
    assert _control(panel, "findings").items == ["s → z  (Slide 1)"]
    assert _control(panel, "status").text == "Findings: 1."
    assert _control(panel, "suggestions").items == ["z"]
    assert _control(panel, "fix").model.Enabled is True
    paragraph.show.assert_called_once()  # type: ignore[attr-defined]


def test_nothing_to_correct_leaves_the_buttons_disabled(panel: HarperPanel) -> None:
    _checked(panel)
    assert _control(panel, "status").text == "No findings."
    assert [_control(panel, name).model.Enabled for name in ("fix", "ignore_once", "ignore_all")] == [False] * 3


def test_a_finding_without_suggestions_can_only_be_ignored(panel: HarperPanel) -> None:
    _checked(panel, (_paragraph("s mesta"), [_error("s mesta", "s")]))
    assert _control(panel, "suggestions").items == ["(no suggestions)"]
    assert [_control(panel, name).model.Enabled for name in ("fix", "ignore_once")] == [False, True]


def test_the_button_stops_a_running_check(panel: HarperPanel) -> None:
    panel.toggle_check()
    check: Any = panel._check
    assert _control(panel, "check").text == "Stop"
    panel.toggle_check()
    check.cancel.assert_called_once()
    assert (_control(panel, "check").text, _control(panel, "status").text) == ("Check", "No findings. Stopped.")


def test_languages_without_harper_are_counted(panel: HarperPanel) -> None:
    panel.toggle_check()
    panel._check.unsupported = 3  # type: ignore[union-attr]
    panel._finish("")
    assert _control(panel, "status").text == "No findings. Paragraphs in a language without Harper: 3."


def test_the_list_is_limited_and_says_so(panel: HarperPanel) -> None:
    panel.toggle_check()
    check: Any = panel._check
    finding = findings_from_errors(_paragraph("s mesta"), [_error("s mesta", "s", "z")])
    panel._add_findings(finding * (MAX_FINDINGS + 1))
    check.cancel.assert_called_once()
    assert len(_control(panel, "findings").items) == MAX_FINDINGS
    assert _control(panel, "status").text == "Findings: 500. Only the first 500 are listed."


def test_a_correction_moves_the_later_findings_of_the_paragraph(panel: HarperPanel) -> None:
    text = "s mesta a s mesta"
    paragraph, other = _paragraph(text), _paragraph(text)
    errors = [_error(text, "s mesta", "zo mesta"), _error(text, "mesta", "Mesta"), _error(text, "s mesta", "z mesta", nth=1)]
    _checked(panel, (paragraph, errors), (other, errors[:1]))
    panel.fix()
    # "mesta" overlapped the corrected words, so only the last one of this paragraph is left.
    assert [(f.paragraph, f.start) for f in panel._findings] == [(paragraph, 11), (other, 0)]
    panel.fix()
    assert paragraph.replace.call_args.args[1:] == ("zo mesta a s mesta", 11, "s mesta", "z mesta")  # type: ignore[attr-defined]


def test_the_chosen_suggestion_is_used(panel: HarperPanel) -> None:
    paragraph = _paragraph("s mesta")
    _checked(panel, (paragraph, [_error("s mesta", "s", "z", "zo")]))
    _control(panel, "suggestions").selectItemPos(1, True)
    panel.fix()
    assert paragraph.replace.call_args.args[-1] == "zo"  # type: ignore[attr-defined]


@pytest.mark.parametrize("outcome", [{"return_value": None}, {"side_effect": RuntimeError("the slide is gone")}])
def test_a_refused_correction_keeps_the_finding(panel: HarperPanel, outcome: dict[str, Any]) -> None:
    paragraph = _paragraph("s mesta")
    paragraph.replace = MagicMock(**outcome)  # type: ignore[method-assign]
    _checked(panel, (paragraph, [_error("s mesta", "s", "z")]))
    panel.fix()
    assert len(panel._findings) == 1
    assert _control(panel, "status").text == "The text has changed or is protected. Please check again."


def test_ignore_once_and_ignore_all(panel: HarperPanel) -> None:
    text = "s mesta a s mesta od mesta"
    errors = [_error(text, "s", "z"), _error(text, "od", "zo"), _error(text, "s", "z", nth=2)]
    _checked(panel, (_paragraph(text), errors), (_paragraph(text), errors))
    panel.ignore_once()
    assert len(panel._findings) == 5
    _control(panel, "findings").selectItemPos(1, True)
    panel.ignore_all()
    assert _control(panel, "findings").items == ["od → zo  (Slide 1)"] * 2 == [f.label() for f in panel._findings]
    _checked(panel, (_paragraph(text), errors))
    assert [f.wrong for f in panel._findings] == ["od"]


def _run_check(paragraphs: Any, lint: Any, cancel_after: int | None = None) -> tuple[Any, list[str], list[str]]:
    seen_by_worker: list[Any] = []
    found: list[str] = []
    done: list[str] = []

    def on_findings(findings: list[Any]) -> None:
        found.extend(finding.text for finding in findings)
        if cancel_after is not None and len(found) >= cancel_after:
            check.cancel()

    def call(fn: Any, *args: Any) -> Any:
        result = fn(*args)
        seen_by_worker.extend(result)
        return result

    executor = SimpleNamespace(call=call, post=lambda fn, *args: fn(*args))
    with (
        patch.object(harper_panel, "main", executor),
        patch.object(harper_panel, "user_config_dir", return_value="/tmp/x"),
        patch.object(harper_panel, "_READ_SLICE_SEC", 0.0),
        patch.object(harper_panel, "_HARPER_RETRY_SEC", 0.0),
        patch.object(harper_panel.harper, "normalize_harper_locale_to_bcp47", side_effect=lambda locale: {"sk": "sk-SK"}.get(locale.Language)),
        patch.object(harper_panel.harper, "harper_try_lint", side_effect=lint) as try_lint,
    ):
        check: Any = DocumentCheck(MagicMock(), iter(paragraphs), on_findings, done.append)
        check._run()
    # However it ended: the worker got plain text, and nothing holds the document any more.
    assert all(type(item) is tuple and [type(part) for part in item] == [str, str] for item in seen_by_worker)
    assert (list(check._paragraphs), check._slice, check._callbacks) == ([], [], None)
    check.lint_calls = try_lint.call_count
    return check, found, done


def _always_wrong(text: str, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
    return {"errors": [_error(text, text[:1], "z")]}


def test_check_reads_the_document_once_per_distinct_text() -> None:
    check, found, done = _run_check([_paragraph("s mesta"), _paragraph("s mesta"), _paragraph("szia", "hu"), _paragraph("s lesa")], _always_wrong)
    assert (found, done) == (["s mesta", "s mesta", "s lesa"], [""])
    assert (check.unsupported, check.lint_calls) == (1, 2)


def test_check_waits_for_harper_to_start() -> None:
    answers = iter([None, None, {"errors": [_error("s mesta", "s", "z")]}])
    assert _run_check([_paragraph("s mesta")], lambda *_a, **_k: next(answers))[1:] == (["s mesta"], [""])


def test_check_reports_that_harper_is_not_available() -> None:
    with patch.object(harper_panel, "_HARPER_WAIT_SEC", -1.0):
        assert _run_check([_paragraph("s mesta")], lambda *_a, **_k: None)[1:] == ([], ["Harper is not available."])


def test_check_reports_an_unexpected_error(caplog: pytest.LogCaptureFixture) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise ValueError("no")

    assert _run_check([_paragraph("s mesta")], broken)[1:] == ([], ["The check did not finish. Please check again."])
    assert "document check failed" in caplog.text


def _one_then(error: Exception) -> Any:
    yield _paragraph("s mesta")
    raise error


def test_an_error_while_reading_stays_on_the_main_thread(caplog: pytest.LogCaptureFixture) -> None:
    # Its traceback holds document objects, so main.call must not hand it to the worker.
    assert _run_check(_one_then(ValueError("no")), _always_wrong)[1:] == (["s mesta"], ["The check did not finish. Please check again."])
    assert "reading the document failed" in caplog.text


def test_a_deleted_slide_is_no_error(caplog: pytest.LogCaptureFixture) -> None:
    disposed = type("DisposedException", (Exception,), {})
    assert _run_check(_one_then(disposed()), _always_wrong)[1:] == (["s mesta"], ["The check did not finish. Please check again."])
    assert "failed" not in caplog.text


def test_buttons_work_under_the_solar_mutex() -> None:
    # LibreOffice calls an action listener without it; what main.post runs has it.
    controls = {name: MagicMock() for name in CONTROL_NAMES}
    size = SimpleNamespace(Width=240, Height=700)
    window = SimpleNamespace(getControl=controls.__getitem__, getPosSize=lambda: size, addWindowListener=MagicMock())
    for control in controls.values():
        control.getPosSize.return_value = size
    with patch.object(harper_panel, "main") as main:
        panel = HarperPanel(MagicMock(), window, MagicMock())
    for name, action in (("check", panel.toggle_check), ("fix", panel.fix), ("ignore_once", panel.ignore_once), ("ignore_all", panel.ignore_all)):
        main.post.reset_mock()
        controls[name].addActionListener.call_args.args[0].actionPerformed(None)
        main.post.assert_called_once_with(action)


def test_a_click_that_arrives_after_closing_does_nothing(panel: HarperPanel) -> None:
    _checked(panel, (_paragraph("s mesta"), [_error("s mesta", "s", "z")]))
    panel.dispose()
    frame: Any = panel._frame
    frame.getController.return_value = None
    for action in (panel.toggle_check, panel.fix, panel.ignore_once, panel.ignore_all):
        action()
    assert (panel._doc, panel._check) == (None, None)


def test_the_panel_lets_go_of_a_closing_document(panel: HarperPanel) -> None:
    _checked(panel, (_paragraph("s mesta"), [_error("s mesta", "s", "z")]))
    doc = panel._doc
    panel.toggle_check()
    check: Any = panel._check
    listeners = [call.args[0] for call in doc.addCloseListener.call_args_list]
    assert len(listeners) == 2  # one of the panel, however many checks, and one of the language badge
    for listener in listeners:
        listener.notifyClosing(None)
    check.cancel.assert_called_once()
    assert (panel._doc, panel._check, panel._findings) == (None, None, [])


def test_a_cancelled_check_stays_silent() -> None:
    _check, found, done = _run_check([_paragraph("s mesta"), _paragraph("s lesa")], _always_wrong, cancel_after=1)
    assert (found, done) == (["s mesta"], [])
