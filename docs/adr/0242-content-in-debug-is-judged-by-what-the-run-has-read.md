---
adr: 0242
title: Content in debug is judged by what the run has read, and again before it leaves
status: Proposed
date: 2027-01-01
deciders:
  - WilhelmSebastian
tags:
  - observability
  - privacy
  - security
supersedes: null
superseded_by: null
---

# ADR 0242: Content in debug is judged by what the run has read, and again before it leaves

> Amends ADR 0237, decision 8, and ADR 0241, decision 7.

## Context

A release of debug (ADR 0241) exists to see what went into the calls of a
workflow and what came out. Until now no content left Flow in a trace. The trace
contract of the telemetry add-on shows content up to the class `internal`, and
wants the module to replace everything else before it sends it.

Flow knows one class per workflow (`spec.data_class`). Its author declared it and
a second person released it, but nothing keeps a run within it: a connection, an event
or a subflow can bring in more, and no step is refused for that. ADR 0121 found the same
when a run answers the caller of a webhook, and asks the sources for their class. The
class of the workflow alone would show a confidential record of the ERP as `internal`.

## Decision

1. **Where.** `chat` holds the messages of a model call and its answer, `execute_tool`
   the arguments and the result of a tool; a step that is itself one call of a
   provider holds them too. All other spans hold none, the action inside a provider
   and the steps flow-control executes itself included.
2. **The class of a text is the highest of everything the run has taken in up to that
   step.** flow-control finds it when it hands out the step, and the worker judges the
   texts by it.

   | Source | Class |
   | --- | --- |
   | definition, settings, system prompt | the one of the workflow |
   | start by hand, form, another module | the one of the workflow |
   | event of a provider or link | also the hint of the trigger; none: not known |
   | event of another workflow, error path | not known |
   | action of a provider, MCP tool | also the one of its connection, and of a link the highest its action may handle; neither: not known |
   | company memory | the one of the workflow: the request names it, and the gateway adds no entry above it (core 1.16.0, the earliest this version of Flow installs on) |
   | state between runs, batch | not known |
   | subflow, and the run above one | also that of everything the other run has taken in |
   | error of a call that holds more than codes, once a later step could read it | not known |
   | compensation | not known |

   Above `internal`, or not known, the text is replaced by the notice of the contract.
3. **The run counts, not the expression.** After a confidential step everything counts as
   confidential, also a step that uses nothing of it. Following the values through
   expressions, loops, checkpoints and error paths would show more, and each gap in
   it would be a leak.
4. **What a model writes** has at least the class of all it was told, its system prompt and
   the memory included. This follows from 2, for the next round and for later steps too.
   The same holds for the arguments it gives a tool.
5. **From before the release** (`no_release`). A run that began before it is not part of
   it. A run that continues or repeats an earlier one, or that belongs to one, can hold
   values of that time: then everything that goes into its steps is replaced, and the
   results of its tools, which can repeat it. Only what a model writes now shows,
   within its class. An event without a time counts as old.
6. **Only where everybody was told.** Flow records content only while everybody who entered
   something into the run had seen the notice of debug before (ADR 0246,
   `trace_notice.told`): a start in the console with the notice, or by a schedule.
   Otherwise the run has measurements alone, and the text of a call is not even looked at.
7. **Never, in no class:** attachments, references to files, base64 and `data:`
   addresses; credentials (see 9); the error of a call, of which only class and code from Flow's own lists
   are sent. A
   connection, its settings, the reference to its secret, the token of the step and the
   context of the run are no part of the recorded input, and the provider takes the
   secret out of its answer. The text of a memory entry never reaches Flow.
8. **The error of a call, and what becomes of it.** The message of a target can hold anything, a
   password it refused as well. What the model and later steps get does not change. In the
   trace:
   - A model with tools is told of the error in its next round. There its messages show the class and
     the code in place of the error.
   - It may repeat the message in its answer or in the arguments of its next call. So both have no
     known class and are replaced, and so is everything after them: the next round, later steps, an
     error path (`on_error`, `try`) that reads `steps.<id>.error`, a subflow that is given it, and a
     run that continues this one.
   - An error of codes alone, such as `rate_limited`, changes no class. Neither does the last
     step of a run that failed: nothing could read it.
   - The workflow of `on_failure` starts with an event whose class is not known (see 2). Messages
     to people, tasks and answers to callers are no content of a span.
9. **Credentials.** What is named like one is taken out: fields, pairs of a name and a value, columns
   of a table, values in a text, in JSON packed into a text, in XML, in an address and in a
   connection string, and what has the form of a token or a key. Where it is not clear where a
   value ends, the whole text is replaced (`data_class`, level unknown), and what came out of that
   call and all that follows in the run has no known class. A value taken out and the settings of
   the connection are also looked for word by word, as Base64 and encoded for an address, in every
   later call of the run; the token of a step in its own call, and later if a text of that call
   held it. A value taken out does not raise the class of an answer. Values with fewer than 6 characters are not looked for. With more than 200 in
   one run nothing that follows is known. The list
   of cases (`credential_cases.json`) is shared with the workplace of the platform.
   A value can go on without its name: into a later step, a subflow, the run above or a run that
   continues this one, and from the data of an event. So flow-control looks for named values in
   all that these connected runs have taken in and in what their calls in debug are given
   (`trace_known.py`). The worker asks for them when it looks through a call, after the step has
   reported, so no claim and no step waits. flow-control looks in one thread beside its loop and
   answers within 4 seconds; without an answer nothing of the call shows. It answers only a
   worker it handed a step of that run to, and only while the run is in debug with content. The
   values stand in the memory of both processes alone, in flow-control for at most 200 runs and
   30 seconds after the end of a run. Without debug nothing is read, kept or asked.
   Of a value that is taken out the first word that is none of an ordinary sentence is also
   looked for alone, because the line may go on after it. What a worker found in a run counts for
   all runs flow-control names as connected, also if an earlier question had no answer. After a call
   without room or too long, nothing of these runs shows.
   What a file holds or what stands beside it is not shown, but learnt from in the same way.
10. **Asked again right before each request.** The answer of ADR 0240 that lets spans leave also
   says whether their content may: the release stands by its real end, four eyes are not
   needed where one person released it alone (the platform catalog is read anew for
   that), everybody was told, the platform is not halted, the run is neither erased nor
   restricted. Otherwise all content of the span is replaced (`no_release`, `halted`,
   `excluded`). Without an answer nothing is sent. A batch is sent once and never
   repeated.
11. **Beside the steps.** A step reports its result first. Its span has ended by then and waits for
    one thread of the worker, which looks through the calls one after the other, in the order they
    ended: what was found in an earlier call of a run is known for the next. So neither a step nor a
    heartbeat waits. At most 64 calls wait, with 16 million characters together and 2 million
    each; a small value counts as 16. A longer text than 131,072 characters is looked through in
    pieces, which end at a space or a comma with no name of a credential near it, so that
    the loop goes on meanwhile. Without room, with more than that, over the
    limit of work for one call or for all calls of a run, after an error and at the stop of the
    worker (half a second), the content is replaced and what follows in the run is not known. The
    work is counted in characters, so that a slow machine shows the same; a clock of 5 seconds per
    call is the last resort.
12. **Bounds.** Texts are shortened before they are encoded, to whole characters and
    65,536 per field. A request holds about 2 MiB of content and the queue 32 MiB; a span
    beyond that keeps its measurements and loses its content.
13. **Nothing else changes.** Content is never stored and never logged. Without a collector,
    in the mode `quality` and outside a release no text is looked at, and spans, claims
    and logs are as before. An error while a class is looked up means "not known", and
    a step never fails or waits for it.

Debug stays locked by `trace_debug.NOTICE_SHOWN` until the change that brings the notice
(ADR 0246) unlocks it.

## Consequences

- Debug shows much in a workflow of the class `internal` or `public` whose connections
  have such a class too. It shows measurements and notices alone in a workflow above
  that. After `state.get` or a batch, and after the first connection above `internal` or
  without a class, nothing shows from there on. Connections named in the file of the
  installation often have no class. A run started by a mail, another event, the API or another
  application has no content at all (ADR 0246).
- The class of a connection matters more than before. Whoever sets it too low shows its
  data in debug.
- After a tool that failed with a message, debug shows that it failed and with which code, but not how
  the model went on. The page of the run shows it to those who may see its data.
- What a person types into a free text can be a password or a name. No rule finds all
  of these; the notice says so. After the name of a password every word is taken for the
  password, except those that usually follow there, such as `Passwort vergessen`; so an unusual
  word goes as well, with the rest of its line. Not found are a password that is one of these
  words, another credential, such as a token, that looks like an ordinary word and follows its
  name without a sign, and one that was changed, such as spelled backwards or cut in pieces.
  `credential_cases.json` holds the words and, for each kind of value, the places where it is
  not found. Other ways to say a password in a sentence may exist. In a list of names, such as
  `fields` or `required`, a word after the name of a password counts as the next name. A field
  with a clear name does not depend on any of this.
- More than 64 large calls at once do not find room. Then no content shows of the runs they
  belong to, nor of the runs connected with these; other runs of the worker are not concerned.
- A call with more than can be looked at shows nothing, and neither does what follows in the run:
  a credential named behind the limit may stand without its name before it. A table with more
  than about 13,000 rows of four columns is such a call, and so is a long text with the name of
  a credential everywhere.
- A value is known from the moment something named it. One that stood in an earlier call without
  a name was sent by then, and is taken out from the next call on.
- A credential named only in the arguments of a call is known to another worker as long as
  flow-control remembers it: until flow-control restarts, or until 30 seconds after the end of
  the run. If another worker continues the run after that, the value can be readable. The settings
  of a connection are known only to the worker that used it. Neither happens with one worker, as
  the bundle has it, as long as that worker runs; debug with content is meant for that.
- What only the arguments of a run that was not in debug named is not known to a connected run
  that is.
- Where the data that started a run, or a result, names something like a credential in a form
  that is not clear, nothing of the run shows from there on, also where no step uses it.
- An answer may take up text from before the release, as the contract allows.
- The workflow above a subflow need not be in debug itself: what it hands over is the
  input of the subflow and shows in its debug, within the classes of both.
- What ends by itself while a request is being sent, at most 5 seconds, is not called back.

## Alternatives considered

- **The class of the workflow alone.** See the context.
- **Following values through the definition.** See decision 3.
- **Refusing a connection above the class of its workflow.** Worth a decision of its own, but
  it would stop workflows that run today.
- **Let the worker find the class.** It knows neither the connections nor the earlier steps.
- **Redacting at the collector alone.** The contract wants both; what left Flow cannot be
  taken back.

## References

- ADR 0052, ADR 0087, ADR 0116, ADR 0121, ADR 0219, ADR 0237, ADR 0240, ADR 0241, ADR 0246
- TEL-05, TEL-18, TEL-20
