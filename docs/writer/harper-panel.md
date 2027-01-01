# LibreHarper sidebar panel

LibreOffice sends text to a grammar checker (`XProofreader`) only from the Writer body, its tables, headers, footers and notes. Slides, drawings, cells, text frames and comments reach a spell checker at most ([LibreHarper has one](harper-spelling-and-language.md)). The panel checks those places with all of Harper's rules, on demand.

| File | What it does |
|------|--------------|
| [`harper_document_text.py`](../../plugin/writer/locale/harper_document_text.py) | Lists the paragraphs LibreOffice does not proofread and writes corrections back |
| [`harper_panel.py`](../../plugin/writer/locale/harper_panel.py) | One check of a document, and the panel's controls |
| [`harper_panel_factory.py`](../../plugin/writer/locale/harper_panel_factory.py) | UNO factory the sidebar calls |
| `extension-harper/Dialogs/HarperPanelDialog.xdl` | The controls. Labels are set in Python, because only `_()` strings are translated |
| `extension-harper/registry/.../UI/LibreHarper*.xcu` | Deck, panel and factory. The ids and file names differ from WriterAgent's, so both sidebars can be installed |

## How a check runs

- It starts only with the **Check** button. The same button stops it, and so does closing the document.
- The document is read on the main thread in slices of about 50 ms; `harper_try_lint` runs on a worker. Findings appear as they come.
- Objects of the document are used and released only under the SolarMutex. Otherwise LibreOffice crashes when another program closes the document over UNO at that moment (`~SvxShapeText` after its `SdrModel` is gone; reproduced within a few tries on 26.8.3). So the worker gets plain text, and the buttons go through `main.post`: LibreOffice calls action listeners without the SolarMutex (`ImplExecuteAsyncWithoutSolarLock` in `toolkit/source/awt/vclxwindow.cxx`).
- The panel lets go of the document in `notifyClosing`. Its window is not disposed with the document.
- Each paragraph is checked whole, in the language of most of its text. A text that occurs again is not sent again.
- Paragraphs in a language Harper has no rules for are counted in the status line.
- The list ends at 500 findings.
- "Starts with a small letter" is not reported for a paragraph without closing punctuation: a bullet, a title or a cell is often not a sentence.

## LibreOffice behavior the code depends on

- **Undo.** A change made through UNO gets an undo step in a Calc cell, a Writer frame and a comment's `Content`. It gets none in a shape or a cell comment; there `add_undo_action` adds one.
- **Writer comments** keep a change only when it is written to `Content`. A cursor over the field's `TextRange` changes a copy.
- **Fields** are one cursor step, however long their text is.
- **Impress table cells** enumerate no paragraphs until `getString()` has been called.
- **Protection.** UNO writes into protected sheets and frames, so the panel looks before it writes.
- **Panel creation** runs in the thread that asks for it. The sidebar holds the SolarMutex, and another program may be opening the document over UNO; going through the main-thread queue would then block LibreOffice for 30 seconds.

## Limits

- Harper reads one paragraph at a time and LibreOffice draws no underline for these findings.
- Hidden sheets, formulas and numbers are left out.
- A change of a Writer comment removes the formatting inside that comment.
