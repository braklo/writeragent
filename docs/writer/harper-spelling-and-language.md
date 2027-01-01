# LibreHarper: spelling everywhere, and the language of the check

## Spell checker

LibreOffice sends sentences to a grammar checker only in Writer's body text ([harper-panel.md](harper-panel.md)). Everywhere else it asks the spell checkers, one word at a time. LibreHarper registers one, so Harper's spelling works in Calc, Impress, Draw, text frames and comments too.

| File | What it does |
|------|--------------|
| [`harper_spellchecker.py`](../../plugin/writer/locale/harper_spellchecker.py) | The `XSpellChecker` service |
| [`harper_words.py`](../../plugin/writer/locale/harper_words.py) | Queue, cache and waiting between LibreOffice's calls and harper-ls |

LibreOffice behavior the code depends on:

- **One answer.** Calc, Impress and Draw do not ask about a word again until the text changes (`ImpEditEngine::DoOnlineSpelling`, `editeng/source/editeng/impedit4.cxx`). Only Writer listens to `SPELL_CORRECT_WORDS_AGAIN` (`sw/source/uibase/uno/dlelstnr.cxx`). So the main thread waits for a new word. That usually takes about 1 ms. The waiting is limited in total: 5 s while harper-ls starts, later 2 s that grow back at 0.2 s per second, and at most 1 s for one word. A stuck harper-ls therefore does not hold LibreOffice for long.
- **SolarMutex.** The main thread holds it while it waits, so the worker must not call UNO.
- **One yes is enough.** LibreOffice accepts a word when any configured spell checker does (`SpellCheckerDispatcher::isValid_Impl`, `linguistic/source/spelldsp.cxx`). A service that stays silent would hide Hunspell's findings, so LibreHarper always answers from Harper. With Hunspell on as well, only words that both reject are underlined.
- **Phrases.** After a wrong word Writer asks about that word together with its neighbors, in case a dictionary has the phrase (`SwTextFrame::AutoSpell_`, `sw/source/core/txtnode/txtedt.cxx`). The answer for text with a space is therefore always "wrong".
- **Updates.** LibreOffice adds a newly installed spell checker to the configured ones. A user who wants Harper alone turns Hunspell off for the language under **Writing Aids**.

Only Harper's spelling rules count for a single word. A typo that Harper reports under another rule ("teh") is found in Writer's body text only.

In Writer's body text the proofreader leaves spelling findings out when the language has a spell checker, so a word is not underlined twice.

## Language

**Tools > Options > Language Settings > LibreHarper** has two choices:

- **Language set in LibreOffice** (default): the language the text has in the document.
- **Recognize the language automatically**: harper-ls recognizes the language of each sentence (`"language": "auto"`). It gets the language set in LibreOffice as `fallbackLanguage`, which decides where the text is too short to tell. The spell checker sees single words, which harper-ls mostly gives to that fallback, so a wrong word is looked up in the other installed languages too. It is underlined only when none of them knows it; the suggestions come from the language set in LibreOffice.

With automatic recognition every text is a new document for harper-ls, because a document remembers its language and short text would follow the text checked before it. LibreOffice still asks LibreHarper only about text in a language that LibreHarper is configured for.

The page shows the document's language and the installed languages. It changes neither: the first belongs to LibreOffice, the second follows the `harper-<language>.wasm` files.

The sidebar panel shows the language at the cursor ([`harper_badge.py`](../../plugin/writer/locale/harper_badge.py)). To name a recognized language it asks harper-ls with the `HarperDocumentLanguages` command; a harper-ls without it gives "recognized automatically".
