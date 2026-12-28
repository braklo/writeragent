# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""The paragraphs of a document that LibreOffice never sends to a grammar checker.

LibreOffice calls ``XProofreader`` only for the Writer body, its tables, headers, footers and
notes. Slides, drawings, cells, text frames and comments reach a spell checker at most. The Harper
sidebar panel (``harper_panel.py``) reads them here, and writes the corrections back.

Everything here runs on the main thread.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from plugin.doc.compound_undo import add_undo_action
from plugin.framework.i18n import _
from plugin.framework.uno_context import enum_has_more, execute_dispatch, get_ctx, supports_service

if TYPE_CHECKING:
    from collections.abc import Iterator

_CELL_FLAGS_STRING = 4  # com.sun.star.sheet.CellFlags.STRING: typed text, no numbers and no formulas


@dataclass(eq=False)
class TextParagraph:
    """One paragraph: its text and language, where it is, and how to change it."""

    place: str
    text: str
    locale: Any
    # The XText that holds the paragraph, and the paragraph's position in it. A paragraph object
    # itself does not survive an edit of the text around it.
    host: Any
    index: int
    # What to select so that the user sees the paragraph; the page or sheet it is on, if any.
    target: Any
    page: Any = None
    # False where LibreOffice does not put a change made through UNO on the undo stack.
    records_undo: bool = False

    def show(self, controller: Any) -> None:
        """Select the paragraph's shape, cell or frame. This also ends typing in a shape."""
        if self.page is not None:
            if hasattr(controller, "setActiveSheet"):
                controller.setActiveSheet(self.page)
            else:
                controller.setCurrentPage(self.page)
        if self.target is not None:
            controller.select(self.target)

    def read(self) -> str | None:
        """The paragraph's text now, or None when the paragraph is gone."""
        portions = self._portions()
        return None if portions is None else "".join(text for _portion, text in portions)

    def replace(self, doc: Any, expected: str, start: int, old: str, new: str) -> str | None:
        """Replace *old* at *start* by *new* and return the paragraph's new text.

        Returns None, with the document as it was, when the paragraph is no longer *expected* or
        when the user could not change it either (read-only document, protected sheet or frame).
        """
        if doc.isReadonly() or self._is_protected():
            return None
        changed = self._write(expected, start, old, new)
        if changed is not None and not self.records_undo:
            add_undo_action(
                doc.getUndoManager(),
                f"Harper: {new or old}",
                lambda: self._write(changed, start, new, old),
                lambda: self._write(expected, start, old, new),
            )
        return changed

    def _is_protected(self) -> bool:
        """LibreOffice lets UNO write where it stops the user, so the panel has to look itself."""
        if getattr(self.target, "ContentProtected", False):  # Writer frame
            return True
        if self.page is None or not hasattr(self.page, "isProtected") or not self.page.isProtected():
            return False
        # A protected Calc sheet: only the text of an unlocked cell may change, no shape or comment.
        return self.host is not self.target or self.host.CellProtection.IsLocked

    def _portions(self) -> list[tuple[Any, str]] | None:
        for index, element in enumerate(_elements(self.host)):
            if index == self.index:
                return _text_portions(element)
        return None

    def _write(self, expected: str, start: int, old: str, new: str) -> str | None:
        if self.read() != expected or not self._write_range(start, old, new):
            return None
        changed = expected[:start] + new + expected[start + len(old) :]
        return changed if self.read() == changed else None

    def _write_range(self, start: int, old: str, new: str) -> bool:
        # The cursor starts from the portion that holds *start*: a field is one cursor step,
        # however long its text is, so steps from the start of the paragraph would miss.
        for portion, text in self._portions() or ():
            if start < len(text):
                if portion.TextPortionType == "TextField":
                    return False
                cursor = self.host.createTextCursorByRange(portion.getStart())
                cursor.goRight(_utf16_len(text[:start]), False)
                cursor.goRight(_utf16_len(old), True)
                if cursor.getString() != old:
                    return False
                cursor.setString(new)
                return True
            start -= len(text)
        return False


@dataclass(eq=False)
class _WriterCommentLine(TextParagraph):
    """One line of a Writer comment; ``host`` is the annotation field.

    The comment keeps a change only when it is written to ``Content``. A cursor over the field's
    ``TextRange`` changes a copy that is not saved with the document.
    """

    records_undo: bool = True

    def show(self, controller: Any) -> None:
        # With a shape or a frame selected, selecting text elsewhere has no effect.
        execute_dispatch(get_ctx(), controller, ".uno:Escape")
        super().show(controller)

    def read(self) -> str | None:
        lines = self.host.Content.split("\n")
        return lines[self.index] if self.index < len(lines) else None

    def _write_range(self, start: int, old: str, new: str) -> bool:
        lines = self.host.Content.split("\n")
        line = lines[self.index]
        if line[start : start + len(old)] != old:
            return False
        lines[self.index] = line[:start] + new + line[start + len(old) :]
        self.host.Content = "\n".join(lines)
        return True


def iter_unproofread_paragraphs(doc: Any) -> Iterator[TextParagraph]:
    """Every non-blank paragraph of *doc* that LibreOffice does not proofread, in document order."""
    if supports_service(doc, "com.sun.star.sheet.SpreadsheetDocument"):
        return _calc_paragraphs(doc)
    if supports_service(doc, "com.sun.star.text.TextDocument"):
        return _writer_paragraphs(doc)
    return _page_paragraphs(doc)


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _items(container: Any) -> Iterator[Any]:
    """The items of an XIndexAccess."""
    for index in range(container.getCount()):
        yield container.getByIndex(index)


def _enumerated(enumeration: Any) -> Iterator[Any]:
    while enum_has_more(enumeration):
        yield enumeration.nextElement()


def _elements(host: Any) -> Iterator[Any]:
    # A cell of an Impress table enumerates no paragraphs until its text has been read once.
    host.getString()
    return _enumerated(host.createEnumeration())


def _text_portions(paragraph: Any) -> list[tuple[Any, str]]:
    return [(portion, portion.getString()) for portion in _enumerated(paragraph.createEnumeration())]


def _main_locale(portions: list[tuple[Any, str]]) -> Any:
    """The language of most of the paragraph."""
    lengths: dict[tuple[str, str], int] = {}
    locales: dict[tuple[str, str], Any] = {}
    for portion, text in portions:
        if not text:
            continue
        locale = portion.CharLocale
        key = (locale.Language, locale.Country)
        lengths[key] = lengths.get(key, 0) + len(text)
        locales[key] = locale
    return locales[max(lengths, key=lambda key: lengths[key])]


def _text(host: Any, place: str, target: Any, page: Any = None, *, records_undo: bool = False) -> Iterator[TextParagraph]:
    for index, element in enumerate(_elements(host)):
        if supports_service(element, "com.sun.star.text.TextTable"):
            for name in element.getCellNames():
                yield from _text(element.getCellByName(name), f"{place}, {name}", target, page, records_undo=records_undo)
            continue
        portions = _text_portions(element)
        text = "".join(text for _portion, text in portions)
        if text.strip():
            yield TextParagraph(place, text, _main_locale(portions), host, index, target, page, records_undo)


def _shape_text(shape: Any, place: str, target: Any, page: Any = None) -> Iterator[TextParagraph]:
    """The text of a shape; *target* stays the outermost group, the one that can be selected."""
    shape_type = shape.getShapeType()
    if shape_type.endswith(".GroupShape"):
        for member in _items(shape):
            yield from _shape_text(member, place, target, page)
    elif shape_type.endswith(".TableShape"):
        table = shape.Model
        for row in range(table.Rows.Count):
            for column in range(table.Columns.Count):
                cell_place = "%s, %s%d" % (place, _column_name(column), row + 1)
                yield from _text(table.getCellByPosition(column, row), cell_place, target, page)
    # An empty placeholder reads as its prompt ("Click to add Title").
    elif hasattr(shape, "createEnumeration") and not getattr(shape, "IsEmptyPresentationObject", False):
        yield from _text(shape, place, target, page)


def _column_name(column: int) -> str:
    name = ""
    column += 1
    while column:
        column, letter = divmod(column - 1, 26)
        name = chr(65 + letter) + name
    return name


def _page_paragraphs(doc: Any) -> Iterator[TextParagraph]:
    """Impress and Draw: shapes, comments and, in Impress, the speaker notes."""
    impress = supports_service(doc, "com.sun.star.presentation.PresentationDocument")
    for number, page in enumerate(_items(doc.getDrawPages()), 1):
        place = (_("Slide %d") if impress else _("Page %d")) % number
        for shape in _items(page):
            yield from _shape_text(shape, place, shape, page)
        for comment in _enumerated(page.createAnnotationEnumeration()):
            yield from _text(comment.TextRange, _("%s, comment") % place, None, page)
        if impress:
            for shape in _items(page.getNotesPage()):
                if shape.getShapeType().endswith(".NotesShape"):
                    yield from _shape_text(shape, _("%s, speaker notes") % place, None, page)


def _calc_paragraphs(doc: Any) -> Iterator[TextParagraph]:
    """Calc: cells with typed text, their comments, and shapes. Hidden sheets are left out."""
    for sheet in _items(doc.getSheets()):
        if not sheet.IsVisible:
            continue
        for cells in _items(sheet.queryContentCells(_CELL_FLAGS_STRING)):
            size = cells.getRangeAddress()
            for row in range(size.EndRow - size.StartRow + 1):
                for column in range(size.EndColumn - size.StartColumn + 1):
                    cell = cells.getCellByPosition(column, row)
                    yield from _text(cell, _cell_place(cell), cell, sheet, records_undo=True)
        comments = set()
        for comment in _items(sheet.getAnnotations()):
            comments.add(comment.getString())
            position = comment.getPosition()
            cell = sheet.getCellByPosition(position.Column, position.Row)
            yield from _text(comment.getAnnotationShape(), _("%s, comment") % _cell_place(cell), cell, sheet)
        for shape in _items(sheet.getDrawPage()):
            # A visible comment is on the draw page too.
            if not (shape.getShapeType().endswith(".CaptionShape") and shape.getString() in comments):
                yield from _shape_text(shape, _("%s, shape") % sheet.getName(), shape, sheet)


def _cell_place(cell: Any) -> str:
    return cell.AbsoluteName.replace("$", "")


def _writer_paragraphs(doc: Any) -> Iterator[TextParagraph]:
    """Writer: text frames, drawing shapes and comments."""
    for frame in _items(doc.getTextFrames()):
        yield from _text(frame, frame.getName(), frame, records_undo=True)
    for shape in _items(doc.getDrawPage()):
        # The draw page lists the text frames and images too, as "FrameShape".
        if not shape.getShapeType().endswith("FrameShape"):
            yield from _shape_text(shape, _("Drawing"), shape)
    for field in _enumerated(doc.getTextFields().createEnumeration()):
        if supports_service(field, "com.sun.star.text.textfield.Annotation"):
            locale = field.TextRange.createTextCursor().CharLocale
            for index, line in enumerate(field.Content.split("\n")):
                if line.strip():
                    yield _WriterCommentLine(_("Comment"), line, locale, field, index, field.getAnchor())
