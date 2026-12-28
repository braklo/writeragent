# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for reading and correcting the text LibreOffice does not proofread."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import plugin.writer.locale.harper_document_text as document_text
from plugin.writer.locale.harper_document_text import TextParagraph, iter_unproofread_paragraphs

SK = SimpleNamespace(Language="sk", Country="SK", Variant="")
EN = SimpleNamespace(Language="en", Country="US", Variant="")


class _Enumeration:
    def __init__(self, items: Any) -> None:
        self._items = list(items)

    def hasMoreElements(self) -> bool:  # noqa: N802 -- UNO signature
        return bool(self._items)

    def nextElement(self) -> Any:  # noqa: N802 -- UNO signature
        return self._items.pop(0)


class _Index:
    def __init__(self, *items: Any) -> None:
        self._items = items

    def getCount(self) -> int:  # noqa: N802 -- UNO signature
        return len(self._items)

    def getByIndex(self, index: int) -> Any:  # noqa: N802 -- UNO signature
        return self._items[index]


class _Portion:
    def __init__(self, text: str, locale: Any = SK, kind: str = "Text") -> None:
        self.text, self.CharLocale, self.TextPortionType = text, locale, kind

    def getString(self) -> str:  # noqa: N802 -- UNO signature
        return self.text

    def getStart(self) -> "_Portion":  # noqa: N802 -- UNO signature
        return self


class _Cursor:
    """Moves in UTF-16 units inside one portion, as LibreOffice does."""

    def __init__(self, portion: _Portion) -> None:
        self._portion, self._start, self._end = portion, 0, 0

    def goRight(self, count: int, expand: bool) -> None:  # noqa: N802 -- UNO signature
        self._end += count
        if not expand:
            self._start = self._end

    def _units(self) -> bytes:
        return self._portion.text.encode("utf-16-le")

    def getString(self) -> str:  # noqa: N802 -- UNO signature
        return self._units()[2 * self._start : 2 * self._end].decode("utf-16-le")

    def setString(self, new: str) -> None:  # noqa: N802 -- UNO signature
        units = self._units()
        self._portion.text = (units[: 2 * self._start] + new.encode("utf-16-le") + units[2 * self._end :]).decode("utf-16-le")


class _Paragraph:
    def __init__(self, *portions: _Portion) -> None:
        self.portions = portions

    def supportsService(self, _name: str) -> bool:  # noqa: N802 -- UNO signature
        return False

    def createEnumeration(self) -> _Enumeration:  # noqa: N802 -- UNO signature
        return _Enumeration(self.portions)


class _Text:
    """An XText. With ``lazy`` it lists no paragraphs before getString(), like an Impress table cell."""

    def __init__(self, *paragraphs: _Paragraph, lazy: bool = False, shape_type: str = "com.sun.star.drawing.RectangleShape") -> None:
        self.paragraphs, self._ready, self._shape_type = paragraphs, not lazy, shape_type

    def getShapeType(self) -> str:  # noqa: N802 -- UNO signature
        return self._shape_type

    def getString(self) -> str:  # noqa: N802 -- UNO signature
        self._ready = True
        return "\n".join("".join(p.text for p in paragraph.portions) for paragraph in self.paragraphs)

    def createEnumeration(self) -> _Enumeration:  # noqa: N802 -- UNO signature
        return _Enumeration(self.paragraphs if self._ready else ())

    def createTextCursorByRange(self, portion: _Portion) -> _Cursor:  # noqa: N802 -- UNO signature
        return _Cursor(portion)


def _shape(text: str, **kwargs: Any) -> _Text:
    return _Text(_Paragraph(_Portion(text)), **kwargs)


def _doc(service: str, **members: Any) -> Any:
    return SimpleNamespace(supportsService=lambda name: name == service, isReadonly=lambda: False, getUndoManager=MagicMock(), **members)


def _page(*shapes: Any, comments: Any = (), notes: Any = ()) -> Any:
    index = _Index(*shapes)
    return SimpleNamespace(
        getCount=index.getCount, getByIndex=index.getByIndex, createAnnotationEnumeration=lambda: _Enumeration(comments), getNotesPage=lambda: _Index(*notes)
    )


def _impress(*pages: Any) -> Any:
    return _doc("com.sun.star.presentation.PresentationDocument", getDrawPages=lambda: _Index(*pages))


def _places(doc: Any) -> list[tuple[str, str]]:
    return [(paragraph.place, paragraph.text) for paragraph in iter_unproofread_paragraphs(doc)]


def _replace(paragraph: TextParagraph, doc: Any, start: int, old: str, new: str) -> tuple[str | None, MagicMock]:
    with patch.object(document_text, "add_undo_action") as undo:
        return paragraph.replace(doc, paragraph.text, start, old, new), undo


def test_impress_lists_shapes_groups_tables_comments_and_notes() -> None:
    group = SimpleNamespace(getShapeType=lambda: "com.sun.star.drawing.GroupShape", getCount=lambda: 1, getByIndex=lambda _i: _shape("In a group"))
    cells = {(0, 0): _shape("A1 text", lazy=True), (1, 0): _shape("B1 text", lazy=True)}
    table = SimpleNamespace(
        getShapeType=lambda: "com.sun.star.drawing.TableShape",
        Model=SimpleNamespace(Rows=SimpleNamespace(Count=1), Columns=SimpleNamespace(Count=2), getCellByPosition=lambda c, r: cells[c, r]),
    )
    prompt = _shape("Click to add Title")
    prompt.IsEmptyPresentationObject = True  # type: ignore[attr-defined]
    notes = _shape("Said aloud", shape_type="com.sun.star.presentation.NotesShape")
    doc = _impress(_page(_shape("First"), _shape("  "), prompt), _page(group, table, comments=[SimpleNamespace(TextRange=_shape("Remark"))], notes=[_shape("7"), notes]))

    assert _places(doc) == [
        ("Slide 1", "First"),
        ("Slide 2", "In a group"),
        ("Slide 2, A1", "A1 text"),
        ("Slide 2, B1", "B1 text"),
        ("Slide 2, comment", "Remark"),
        ("Slide 2, speaker notes", "Said aloud"),
    ]
    # A member of a group cannot be selected on its own.
    assert [p.target for p in iter_unproofread_paragraphs(doc)][1] is group


def test_calc_reads_a_visible_comment_once_and_skips_hidden_sheets() -> None:
    cell = _shape("Typed")
    cell.AbsoluteName = "$Sheet1.$B$3"  # type: ignore[attr-defined]
    cells = SimpleNamespace(getRangeAddress=lambda: SimpleNamespace(StartRow=2, EndRow=2, StartColumn=1, EndColumn=1), getCellByPosition=lambda _c, _r: cell)
    comment = SimpleNamespace(getString=lambda: "Note", getPosition=lambda: SimpleNamespace(Column=1, Row=2), getAnnotationShape=lambda: _shape("Note"))
    shapes = _Index(_shape("Note", shape_type="com.sun.star.drawing.CaptionShape"), _shape("Arrow"))
    sheet = SimpleNamespace(
        IsVisible=True, getName=lambda: "Sheet1", queryContentCells=lambda _f: _Index(cells), getCellByPosition=lambda _c, _r: cell, getAnnotations=lambda: _Index(comment), getDrawPage=lambda: shapes
    )
    doc = _doc("com.sun.star.sheet.SpreadsheetDocument", getSheets=lambda: _Index(SimpleNamespace(IsVisible=False), sheet))

    assert _places(doc) == [("Sheet1.B3", "Typed"), ("Sheet1.B3, comment", "Note"), ("Sheet1, shape", "Arrow")]


def _writer(field: Any = None, frame: Any = None) -> Any:
    shapes = _Index(_shape("Of the frame", shape_type="FrameShape"), _shape("Drawn"))
    fields = SimpleNamespace(createEnumeration=lambda: _Enumeration([field] if field else []))
    return _doc("com.sun.star.text.TextDocument", getTextFrames=lambda: _Index(*([frame] if frame else [])), getDrawPage=lambda: shapes, getTextFields=lambda: fields)


def _comment_field(content: str) -> Any:
    return SimpleNamespace(
        Content=content,
        supportsService=lambda name: name == "com.sun.star.text.textfield.Annotation",
        getAnchor=lambda: "anchor",
        TextRange=SimpleNamespace(createTextCursor=lambda: SimpleNamespace(CharLocale=SK)),
    )


def test_writer_lists_frames_drawings_and_comment_lines() -> None:
    frame = _shape("Framed")
    frame.getName = lambda: "Frame1"  # type: ignore[attr-defined]
    assert _places(_writer(_comment_field("One\n\nTwo"), frame)) == [("Frame1", "Framed"), ("Drawing", "Drawn"), ("Comment", "One"), ("Comment", "Two")]


def test_writer_comment_is_corrected_through_its_content() -> None:
    field = _comment_field("One\nprišiel s mesta")
    doc = _writer(field)
    line = list(iter_unproofread_paragraphs(doc))[-1]
    changed, undo = _replace(line, doc, 8, "s", "z")
    assert (changed, field.Content) == ("prišiel z mesta", "One\nprišiel z mesta")
    undo.assert_not_called()  # LibreOffice records a change of Content itself


def test_showing_a_writer_comment_leaves_a_selected_shape_first() -> None:
    line = list(iter_unproofread_paragraphs(_writer(_comment_field("One"))))[-1]
    controller = MagicMock(spec=["select"])
    with patch.object(document_text, "get_ctx"), patch.object(document_text, "execute_dispatch") as dispatch:
        line.show(controller)
    assert dispatch.call_args.args[2] == ".uno:Escape"
    controller.select.assert_called_once_with("anchor")


def test_language_is_the_one_of_most_of_the_paragraph() -> None:
    doc = _impress(_page(_Text(_Paragraph(_Portion("", EN), _Portion("OK ", EN), _Portion("a zvyšok po slovensky", SK)))))
    assert next(iter_unproofread_paragraphs(doc)).locale is SK


def test_correction_lands_after_an_emoji_and_a_field() -> None:
    portions = (_Portion("😀 dňa "), _Portion("28. 12. 2026", kind="TextField"), _Portion(" 😀 s mesta"))
    doc = _impress(_page(_Text(_Paragraph(_Portion("Iný odsek")), _Paragraph(*portions))))
    paragraph = list(iter_unproofread_paragraphs(doc))[1]
    start = paragraph.text.index("s mesta")
    changed, undo = _replace(paragraph, doc, start, "s", "z")
    assert changed == "😀 dňa 28. 12. 2026 😀 z mesta"
    assert portions[2].text == " 😀 z mesta"

    _um, title, on_undo, on_redo = undo.call_args.args
    assert title == "Harper: z"
    on_undo()
    assert paragraph.read() == paragraph.text
    on_redo()
    assert paragraph.read() == changed


def test_nothing_is_written_into_a_field_or_a_changed_paragraph() -> None:
    field, text = _Portion("s mesta", kind="TextField"), _Portion(" s mesta")
    doc = _impress(_page(_Text(_Paragraph(field, text))))
    paragraph = next(iter_unproofread_paragraphs(doc))
    assert _replace(paragraph, doc, 0, "s", "z")[0] is None
    text.text = " a s mesta"
    changed, undo = _replace(paragraph, doc, 8, "s", "z")
    assert changed is None
    assert (field.text, text.text) == ("s mesta", " a s mesta")
    undo.assert_not_called()


def _protected_sheet_paragraph(*, locked: bool, comment: bool = False) -> tuple[TextParagraph, _Text]:
    cell = _shape("s mesta")
    cell.CellProtection = SimpleNamespace(IsLocked=locked)  # type: ignore[attr-defined]
    host = _shape("s mesta") if comment else cell
    return TextParagraph("A1", "s mesta", SK, host, 0, cell, SimpleNamespace(isProtected=lambda: True), True), host


def test_only_an_unlocked_cell_of_a_protected_sheet_is_corrected() -> None:
    doc = _impress()
    for locked, comment, expected in ((True, False, "s mesta"), (False, True, "s mesta"), (False, False, "z mesta")):
        paragraph, host = _protected_sheet_paragraph(locked=locked, comment=comment)
        _replace(paragraph, doc, 0, "s", "z")
        assert host.getString() == expected


def test_a_protected_frame_and_a_read_only_document_are_left_alone() -> None:
    frame = _shape("s mesta")
    paragraph = TextParagraph("Frame1", "s mesta", SK, frame, 0, frame)
    read_only = _impress()
    read_only.isReadonly = lambda: True
    assert _replace(paragraph, read_only, 0, "s", "z")[0] is None
    frame.ContentProtected = True  # type: ignore[attr-defined]
    assert _replace(paragraph, _impress(), 0, "s", "z")[0] is None
    assert frame.getString() == "s mesta"


def test_show_opens_the_sheet_or_the_slide() -> None:
    sheet, cell = object(), object()
    calc = MagicMock(spec=["setActiveSheet", "select"])
    TextParagraph("A1", "x", SK, cell, 0, cell, sheet).show(calc)
    calc.setActiveSheet.assert_called_once_with(sheet)
    calc.select.assert_called_once_with(cell)

    impress = MagicMock(spec=["setCurrentPage", "select"])
    TextParagraph("Slide 1, comment", "x", SK, cell, 0, None, sheet).show(impress)
    impress.setCurrentPage.assert_called_once_with(sheet)
    impress.select.assert_not_called()
