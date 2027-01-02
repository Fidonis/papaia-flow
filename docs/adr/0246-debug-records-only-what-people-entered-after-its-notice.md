---
adr: 0246
title: Debug records only what people entered after its notice
status: Proposed
date: 2027-01-01
deciders:
  - WilhelmSebastian
tags:
  - governance
  - observability
  - privacy
supersedes: null
superseded_by: null
---

# ADR 0246: Debug records only what people entered after its notice

> Amends ADR 0241, decision 10 and its consequences.

## Context

Debug of a workflow (ADR 0241) can record what went into its runs and came out. The
people who use the workflow have to know before they enter something. A notice alone does
not ensure it: a page may have been open before, be of an older version, or show the
notice where nobody sees it. And Flow shows its pages only to people who sign in. Who
sends a mail, calls a webhook or uses another application sees nothing of Flow.

A workflow can also run as a part of another one. Its users then never see its name.

## Decision

1. **Content only after the notice.** A run leaves content only if every person who entered
   something into it in Flow had been shown the notice before. Otherwise it leaves
   measurements only.
2. **What the page says counts, and flow-control checks it.** Every change the console sends
   names the notices that were visible (`X-Flow-Debug-Notice`, the ids of the releases).
   flow-control compares them with every release the input can reach at that moment. One
   that is missing counts as not told. flow-api takes the header from the console only.
3. **The state stands at the run** (`runs.told_at`): up to which moment the releases were known
   to everybody who entered something. It only ever moves towards less; a trigger of the
   database holds that. Empty means not told, or not known, as for all runs from before.
   Without an OTLP endpoint nothing is kept, so an installation without the add-on does not
   change.

   | Way in | State |
   | --- | --- |
   | form or start by hand in the console | told, if the page named every notice |
   | schedule | nobody entered anything |
   | API, event, mail, webhook, chat, another application, error path, `emit` | not told |
   | decision or form of a task | told, if that page named every notice; else not told from then on |
   | signal from outside | not told from then on |
   | run continued or repeated | the least state of the run its input is from and of the runs above that one |
   | restore of a database | not told, for every run from before the restore |

4. **Before the input is taken.** A later input without the notice ends the content before the
   run gets it. So it holds for all a model makes of it, and for spans that wait: whether a
   run is told is asked right before each sending (`trace_notice.told`). Nothing turns it back.
5. **Parts of a workflow.** An input can reach every subflow the version pins, at any depth.
   So the notice of a workflow covers them all. A run below follows the runs above it, and
   an input into a run below ends the content of those above, which get its result.
6. **The notice** stands above a form, a task and a run, before anything can be entered, and
   stays at the top while the page scrolls. It has one line that says what is entered can be
   read, the details on demand, and no way to close it. It counts as seen only once that whole
   line was visible for 2 seconds on end: the page looks at what lies on top all over its
   text, so the header, a dialog or a message over any part of it does not count. An input
   can always be sent at once; sent before that, it counts as not told. Once
   seen, it stays seen while the page is open, so the keyboard of a phone may cover it. When an
   input is sent, it still has to be on the page. It has to be seen anew for another release,
   another end, limit or wording, for another workflow, run or task, after the page was loaded
   again, and after 30 minutes in the background by the clock. It names no workflow, because its user may not know the part in debug.
7. **It goes with the end.** An open page asks every 30 seconds while it is visible, and at once
   when it becomes visible again. An end by time takes the notice away to the second, whatever
   the clock of the browser says; an end by hand within 30 seconds. Until then it is there
   although nothing is recorded any more, never the other way round.
8. **It promises no level.** Which texts are redacted depends on their class and the limit of the
   release. The notice says "depending on their confidentiality" and no more. It asks not to
   enter credentials, because only recognised ones are removed.
9. **The person who releases is told.** A request goes to exactly those who can release it by the
   rules of ADR 0241, as far as the directory knows them: no deputies, never the person who
   asked, and neither the reason nor a name in the text. Who asks and can release it alone
   causes no message. The message opens in Flow, and its button leads to
   `/workflows/<name>/debug`, which needs no role in the folder, so a data protection officer
   gets there too. Once the request is released, turned down or ended, the message goes, also
   one that has not been sent yet.
10. **The page of the workflow says on demand** which starts leave content and which do not. The
    page of a run says which of the two holds for it.

## Consequences

- **A workflow that only mail or events start cannot be debugged with real inputs.** It can be
  started by hand in Flow to look into it.
- **Texts of other people.** A workflow can read mails, files, records and its own state by
  itself, also in a run of a schedule. Who wrote them is not told. The notice says that texts
  can name people, and such texts are recorded as their class allows.
- **Visible, not read.** Flow can tell only that the line was visible for 2 seconds, not that
  somebody read it. Who was typing when it came up may not have noticed it.
  Nor can Flow tell whether another person sits at the same signed-in device meanwhile.
  Something drawn over it that lets the pointer through is not noticed either.
- A run below that is started again by hand is a run of its own, with its own mode. Its state
  is the least of the line its input came down, and empty if a run of that line is gone.
- An administrator whose roles the directory does not record gets no message. They see the
  request on the page of the workflow.
- A restore changes no run: the engine keeps its moment (`flow_exec.told_restores`), and what
  runs from before it say does not count.
- Migration `0028` of the engine adds an empty column and an empty table, `0063` of flow-api a kind of notification.
  A backup taken after them goes back into this release or a later one.

## Alternatives considered

- **Let the person who releases include mail and events.** They would have to make sure that
  people outside know, and nobody could check it.
- **Ask people to confirm the notice.** One more click at every form; it would stop work in a
  workflow for a fault others look into.
- **Keep the state per step.** An answer of a model carries what it saw before, so a run that
  turned back to content could repeat an input nobody was told about.

## References

- ADR 0095, ADR 0113, ADR 0116, ADR 0237, ADR 0240, ADR 0241
- TEL-16
