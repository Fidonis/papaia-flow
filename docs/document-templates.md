# Word documents from templates

`docs/docx_fill@1` turns a Word template and the values of a run into a
document. Whoever writes the template needs Word and nothing else.

## Placeholders

| In the template | Result |
|---|---|
| `{{customer}}` | the value `customer`, in the format the placeholder has |
| `{{customer.city}}` | `city` of the object `customer` |
| `{{total\|money}}` | `1.234,50` (German) or `1,234.50` (English), two decimals; write the currency next to it |
| `{{amount\|number}}` | `1.234,5` or `1,234.5`, the decimals as they are |
| `{{due\|date}}` | `24.12.2026` or `24 December 2026` from `2026-12-24` |
| `{{#items}}` … `{{/items}}` | what stands between, once for every entry of the list `items` |
| `{{.}}`, `{{@number}}` | inside of it: the entry itself, its number from 1 |
| `{{#urgent}}` … `{{/urgent}}` | shown only when `urgent` is `true` or has a value |
| `{{^items}}` … `{{/items}}` | shown only when `items` is missing, empty or `false` |

A name consists of letters, digits, `_` and `-` and begins with a letter;
umlauts are allowed. Inside a repetition, a name the entry does not have is
looked up outside of it.

**Where the markers of a section stand**

- *Table rows*: `{{#items}}` in the first cell and `{{/items}}` in the last cell
  of the row. The row is repeated.
- *Paragraphs, headings, whole tables*: each marker alone in a paragraph of its
  own, before and behind. These two paragraphs disappear.
- *Words in a sentence*: both markers in the same paragraph.

A value that stands alone in its paragraph may hold several paragraphs,
separated by an empty line; each takes the style of the template. That is how
a longer text a model wrote gets in.

## Using it

1. Store the template where a step can read it, for example in the directory of
   `files`, and read it with `files/read_file@1`.
2. `docs/docx_fields@1` lists the values the template needs as JSON Schema, for
   the input form of the workflow. A section with names inside is read as a
   list; when it is meant as a condition, change it to a yes or no.
3. `docs/docx_fill@1` takes the template as `artifact` and the values as `data`.
4. The output `artifact` goes to `files/write_file@1` or any other step that takes a file.

`missing` decides about values that are not there: `error` (default) stops the
step and names all of them, `empty` leaves the place empty, `mark` writes
`[name: fehlt]`. The output `missing` lists them.

The template `s6-document-from-template` shows the whole way, with a release by
a second person that holds only for the file that was presented.

## Ready to use from the gallery

"Vorlagen" in the console offers two workflows in German. Both need a
connection of `files` (the person chooses it when taking the template) and a
Word template in the directory of this connection:

| Template | Word template | Example to start from |
|---|---|---|
| Angebot aus einer Word-Vorlage | `vorlagen/angebot.docx` | [angebot.docx](examples/angebot.docx) |
| Angebot aus der Wissensbasis mit Quellen | `vorlagen/angebot-mit-quellen.docx` | [angebot-mit-quellen.docx](examples/angebot-mit-quellen.docx) |

The connection `files` of the installation file is for the administration
alone. For a department the administration creates one of its own under
"Verbindungen" (contract `files@1`, provider `files`, host `provider-files`,
effect `write`), has it approved by a second person and shares it with the
authors and the service account.

Drafts go to `entwuerfe/`, released offers to `freigegeben/`. Open the example
in Word, put your letterhead around the placeholders and keep their names. The
console asks who releases the offer and who is told the result.

"Angebot aus der Wissensbasis mit Quellen" fills its template twice:

| File | For | Content |
|---|---|---|
| `angebot-<number>-mit-quellen.docx` | whoever releases it, internal | every paragraph, with source numbers, marks and the list of sources |
| `angebot-<number>.docx` | the customer | the paragraphs with a proof alone |

Both are there before the release, and it holds for exactly these two files. In
the template, what stands between `{{#pruefung}}` and `{{/pruefung}}` appears
only in the file with sources. Put a heading and its text between
`{{#vorgehen}}` and `{{/vorgehen}}`, as the example does, so that the heading
disappears where nothing was proven. A template without these markers still
works; the file for the customer then keeps the headings, "Quellen" too.
Read the file for the customer as well: a paragraph left out can take the
sense from the one behind it.

## Sections a language model writes

`docs/cited_text@1` stands between the model and the template, so that a
document names only sources that were found (ADR 0217):

1. Search the knowledge base as the person who asks, for example with
   `qdrant_collections/search_my_collections@1`.
2. Let `llm@1` write from the hits. Its `output_schema` holds per section a
   list of paragraphs with `text` and `quotes`, the words of the passages that
   prove the paragraph.
3. `docs/cited_text@1` takes the answer as `sections` and the hits as
   `passages`. It gives `texts` (per section, with numbers such as `[1]`) and
   `sources` (`number`, `title`, `pages`, `label`). Name the sections in
   `order` as they follow each other in the document, so that the numbers do.
4. In the Word template `{{scope}}` stands alone in its paragraph, and the list
   of sources is `{{#sources}}`, `[{{number}}] {{label}}`, `{{/sources}}`.

`unsupported` decides about a paragraph without a quotation, with one that does
not stand in the passages, or with a figure in digits the cited passages do not
hold: `error` (default) stops the step, `mark` writes
`[ohne Beleg]` behind it and `[kein belegter Inhalt]` into a section without a
paragraph, `drop` leaves it out. The output `unsupported` lists
them.

The output `plain` holds the same sections for a reader outside: the paragraphs
with a proof alone, without numbers and marks. A section without one is empty.

The check proves that the quoted words and the figures exist, not that the paragraph follows
from them: "we respond within 4 hours" can become "we repair within 4 hours"
with a true quotation and a true figure. Never send such a text without a
person who has read it. Readers
of the draft see text from documents they may not be able to open themselves.

The template `s7-document-with-sources` shows the whole way. It needs the
search of the platform as an approved link, a model route, and
`FLOW_LLM_TIMEOUT_S` high enough for a long answer.

## What it does not do

- No PDF. Convert the document with a service that does, or in Word.
- No pictures, links or fields from values: a value is text, whatever it holds.
- Page numbers and tables of contents are fields of Word, which updates them.
- Templates with macros, controls, embedded programs or linked pictures are refused.

Limits: template and document 25 MiB, 20 000 repetitions.
