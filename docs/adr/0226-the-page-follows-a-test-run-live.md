# 0226 The page follows a test run live

Status: accepted

## Context

A test run used to walk inside the answer to the silent sign-in at
flow-engine (ADR 0180). The browser only came back to the editor when every
step had answered. With a model step that takes half a minute, the page
stood still, and the person did not see which step was working. Feedback of
2026-12-29: the person wants to follow the test run live.

## Decision

1. The console answers the callback of the silent sign-in at once and walks
   the test run in the background of its own process. The page comes back to
   the editor or the test page immediately.
2. While the walk waits for a live read, the trial walker reports the steps
   so far. The waiting step is reported as `running`. The report sits in the
   memory of the console process, under the id of the test run whose token
   flow-control holds. The console runs flow-api in the same process
   (ADR 0179), so no second store is needed.
3. `GET /auth/test-run/<result>` answers `running: true` with the steps so
   far while the walk runs. The page may read it as often as it wants. Only
   the session that started the test run reads it. Once the walk has
   answered, the result is read once, as before, and the progress is
   forgotten.
4. The page reads again every 700 ms while the test run runs. On the canvas
   the running step pulses and says how long it has been running. A model
   step says that it asks the model. The step list grows as steps answer.
   Nachspielen and keeping test data wait until the end. When the walk ends,
   the last step stands open.
5. Payload visibility is unchanged. The progress carries what the result
   would carry for this person (ADR 0042, point 6).

## Consequences

- The token of the person is held exactly as long as before. Only the
  browser does not wait for it any more.
- A running test run is followed for at most 15 minutes. After that, its
  entry is forgotten like a stale result.
- With several console processes behind a balancer without sticky sessions,
  a read could reach a process that does not know the test run. The
  delivered stack runs one console process. A shared store would be the
  answer if that changes.
