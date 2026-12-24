import { useCallback, useEffect, useState, type FormEvent } from "react";
import { classes, type Language } from "@papaia/kit";
import { text, type TextKey } from "./i18n";
import { downloadCsv, toCsv } from "./csv";
import { formatDuration, formatWhen } from "./labels";
import { Alert, ButtonLink, Empty, Grid, Icon, List, ListRow, Loading, Message } from "./kit";
import { readLibrary } from "./libraryApi";
import { useMedia } from "./media";
import { runStateText, StateBadge, who } from "./runState";
import {
  filterSearch,
  listedSeconds,
  LIST_STATES,
  parseRunFilter,
  readRunList,
  reversed,
  type ListedRun,
  type RunFilter,
  type RunListAnswer,
} from "./runs";
import { signInAddress } from "./session";

// The run list (FLOW-052, FLO-08): the runs the person may see, newest first,
// with filters by state, workflow and the days of the start. The filters live
// in the page's address, so a filtered list can be bookmarked and sent on;
// the page checks them before it asks flow-api, and flow-api checks the right
// to every run (GET /api/v1/runs). Each run links to its run view. Every text
// is rendered as text, never as markup. The frame names the page "Läufe".

export interface WorkflowChoice {
  readonly workflow: string;
  readonly title: string;
}

export interface RunsPageProps {
  readonly lang: Language;
  readonly search: string;
  readonly read?: (filter: RunFilter, before: number | null) => Promise<RunListAnswer>;
  readonly readWorkflows?: () => Promise<readonly WorkflowChoice[] | null>;
  readonly go?: (address: string) => void;
}

// Where the five columns fit beside the navigation; below, each run is a row
// of the kit's list with its columns as the meta line.
export const RUN_TABLE_QUERY = "(min-width: 900px)";
const WORKFLOW = /^[a-z][a-z0-9-]{0,62}$/;
const MAX_TITLE = 200;

/** The workflows of the library the person may see, as choices of the workflow filter. */
export async function libraryWorkflows(): Promise<WorkflowChoice[] | null> {
  const listing = await readLibrary({ q: "", status: "", trigger: "", folder: "" });
  if (listing === null) {
    return null;
  }
  return listing.workflows.flatMap((item: unknown) => {
    if (typeof item !== "object" || item === null) {
      return [];
    }
    const { workflow, title } = item as Record<string, unknown>;
    if (typeof workflow !== "string" || !WORKFLOW.test(workflow)) {
      return [];
    }
    const named = typeof title === "string" && title.length > 0 && title.length <= MAX_TITLE ? title : workflow;
    return [{ workflow, title: named }];
  });
}

// "timed_out" reads as its own state in the filter; the run view shows it as failed.
function stateOption(lang: Language, state: string): string {
  return state === "timed_out" ? text(lang, "state.timedOut") : runStateText(lang, state);
}

// `nextBefore` is the last run flow-api scanned, also on its last page and
// also when the person may see none of them; `ended` marks that a further
// page brought nothing more, so the page can say so.
type Shown = { readonly runs: readonly ListedRun[]; readonly nextBefore: number | null; readonly ended?: boolean };

export function RunsPage({
  lang,
  search,
  read = readRunList,
  readWorkflows = libraryWorkflows,
  go = (a) => window.location.assign(a),
}: RunsPageProps) {
  const [{ filter, invalid }] = useState(() => parseRunFilter(search));
  const [draft, setDraft] = useState<RunFilter>(filter);
  const [range, setRange] = useState(false);
  const [workflows, setWorkflows] = useState<readonly WorkflowChoice[]>([]);
  const [shown, setShown] = useState<Shown | Exclude<RunListAnswer, { kind: "ok" }> | undefined>(undefined);
  const [more, setMore] = useState<"idle" | "loading" | "failed">("idle");
  // A technician often knows the number of the run from a message or a log.
  const [jump, setJump] = useState("");
  const [jumpInvalid, setJumpInvalid] = useState(false);

  const load = useCallback(() => {
    setShown(undefined);
    void read(filter, null).then((answer) => setShown(answer.kind === "ok" ? { runs: answer.runs, nextBefore: answer.nextBefore } : answer));
  }, [read, filter]);
  useEffect(load, [load]);
  useEffect(() => {
    void readWorkflows().then((found) => setWorkflows(found ?? []));
  }, [readWorkflows]);
  useEffect(() => {
    if (shown !== undefined && "kind" in shown && shown.kind === "signed-out") {
      go(signInAddress());
    }
  }, [shown, go]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (reversed(draft)) {
      setRange(true);
      return;
    }
    go("/runs" + filterSearch(draft));
  };

  const loadMore = async (list: Shown) => {
    setMore("loading");
    const answer = await read(filter, list.nextBefore);
    if (answer.kind !== "ok") {
      setMore("failed");
      return;
    }
    setMore("idle");
    setShown({
      runs: [...list.runs, ...answer.runs],
      nextBefore: answer.nextBefore,
      ended: answer.nextBefore === null && answer.runs.length === 0,
    });
  };

  const choices = [...workflows].sort((a, b) => a.title.localeCompare(b.title, lang));
  if (filter.workflow !== "" && !choices.some((c) => c.workflow === filter.workflow)) {
    choices.push({ workflow: filter.workflow, title: filter.workflow });
  }
  const filtered = filterSearch(filter) !== "";

  return (
    <div>
      <form
        className="flow-run-jump"
        aria-label={text(lang, "runs.jump")}
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          const number = jump.trim().replace(/^#/, "");
          if (/^[1-9]\d{0,17}$/.test(number)) {
            go(`/runs/${number}`);
          } else {
            setJumpInvalid(true);
          }
        }}
      >
        <div className={classes.field}>
          <label htmlFor="runs-jump">{text(lang, "runs.jumpLabel")}</label>
          <input
            id="runs-jump"
            inputMode="numeric"
            autoComplete="off"
            value={jump}
            aria-invalid={jumpInvalid || undefined}
            aria-describedby={jumpInvalid ? "runs-jump-problem" : undefined}
            onChange={(e) => {
              setJump(e.target.value);
              setJumpInvalid(false);
            }}
          />
          {jumpInvalid && (
            <p id="runs-jump-problem" className="flow-hint">
              {text(lang, "runs.jumpInvalid")}
            </p>
          )}
        </div>
        <button type="submit" className={classes.btn} data-pk-variant="secondary">
          {text(lang, "runs.jumpOpen")}
        </button>
      </form>
      <form role="search" aria-label={text(lang, "runs.filters")} noValidate onSubmit={submit}>
        {range && (
          <Alert tone="error">
            <Message>{text(lang, "runs.range")}</Message>
          </Alert>
        )}
        <Grid min="sm">
          <div className={classes.field}>
            <label htmlFor="runs-state">{text(lang, "runs.state")}</label>
            <select id="runs-state" value={draft.state} onChange={(e) => setDraft({ ...draft, state: e.target.value })}>
              <option value="">{text(lang, "runs.all")}</option>
              {LIST_STATES.map((s) => (
                <option key={s} value={s}>
                  {stateOption(lang, s)}
                </option>
              ))}
            </select>
          </div>
          <div className={classes.field}>
            <label htmlFor="runs-workflow">{text(lang, "runs.workflow")}</label>
            <select id="runs-workflow" value={draft.workflow} onChange={(e) => setDraft({ ...draft, workflow: e.target.value })}>
              <option value="">{text(lang, "runs.all")}</option>
              {choices.map((c) => (
                <option key={c.workflow} value={c.workflow}>
                  {c.title}
                </option>
              ))}
            </select>
          </div>
          <div className={classes.field}>
            <label htmlFor="runs-note">{text(lang, "runs.note")}</label>
            <input
              id="runs-note"
              type="search"
              maxLength={264}
              aria-describedby="runs-note-help"
              value={draft.note}
              onChange={(e) => setDraft({ ...draft, note: e.target.value })}
            />
            <p id="runs-note-help" className="flow-hint">{text(lang, "runs.noteHelp")}</p>
          </div>
          <div className={classes.field}>
            <label htmlFor="runs-from">{text(lang, "runs.from")}</label>
            <input
              id="runs-from"
              type="date"
              value={draft.from}
              aria-invalid={range || undefined}
              onChange={(e) => {
                setRange(false);
                setDraft({ ...draft, from: e.target.value });
              }}
            />
          </div>
          <div className={classes.field}>
            <label htmlFor="runs-to">{text(lang, "runs.to")}</label>
            <input
              id="runs-to"
              type="date"
              value={draft.to}
              aria-invalid={range || undefined}
              onChange={(e) => {
                setRange(false);
                setDraft({ ...draft, to: e.target.value });
              }}
            />
          </div>
        </Grid>
        <div className={classes.formActions}>
          <button type="submit" className={classes.btn} data-pk-variant="secondary">
            {text(lang, "runs.apply")}
          </button>
          {(filtered || invalid) && (
            <ButtonLink href="/runs" variant="ghost">
              {text(lang, "runs.reset")}
            </ButtonLink>
          )}
        </div>
      </form>
      {invalid && (
        <Alert tone="warning">
          <Message>{text(lang, "runs.invalid")}</Message>
        </Alert>
      )}
      <Results lang={lang} shown={shown} filtered={filtered} retry={load} />
      {shown !== undefined && !("kind" in shown) && shown.ended === true && shown.runs.length > 0 && (
        <p role="status">{text(lang, "runs.noMore")}</p>
      )}
      {shown !== undefined && !("kind" in shown) && shown.nextBefore !== null && (
        <div className={classes.formActions}>
          {more === "failed" && (
            <Alert tone="error">
              <Message>{text(lang, "unreachable.text")}</Message>
            </Alert>
          )}
          <button type="button" className={classes.btn} data-pk-variant="secondary" disabled={more === "loading"} onClick={() => void loadMore(shown)}>
            {text(lang, shown.runs.length === 0 ? "runs.older" : "runs.more")}
          </button>
        </div>
      )}
    </div>
  );
}

interface ResultsProps {
  readonly lang: Language;
  readonly shown: Shown | Exclude<RunListAnswer, { kind: "ok" }> | undefined;
  readonly filtered: boolean;
  readonly retry: () => void;
}

function Results({ lang, shown, filtered, retry }: ResultsProps) {
  const wide = useMedia(RUN_TABLE_QUERY, true);
  if (shown === undefined || ("kind" in shown && shown.kind === "signed-out")) {
    return <Loading lang={lang} />;
  }
  if ("kind" in shown) {
    if (shown.kind === "hidden") {
      return (
        <Alert tone="error">
          <Message>{text(lang, "runs.hidden")}</Message>
        </Alert>
      );
    }
    if (shown.kind === "invalid") {
      return (
        <Alert tone="error">
          <Message>{text(lang, "runs.rejected")}</Message>
        </Alert>
      );
    }
    return (
      <Alert tone="error">
        <Message>{text(lang, "unreachable.text")}</Message>
        <button type="button" className={classes.btn} onClick={retry}>
          {text(lang, "unreachable.retry")}
        </button>
      </Alert>
    );
  }
  if (shown.runs.length === 0) {
    // Older runs may still hold one the person may see: only the end of the
    // scan makes the list empty.
    const end = shown.nextBefore === null;
    const key = filtered ? (end ? "runs.noMatch" : "runs.noMatchSoFar") : end ? "runs.empty" : "runs.emptySoFar";
    return <Empty text={text(lang, key)} symbol="flow" />;
  }
  const started = (run: ListedRun) => (run.startedAt === null ? "–" : formatWhen(lang, run.startedAt));
  const number = (run: ListedRun) => text(lang, "runs.number", { id: String(run.runId) });
  const lasted = (run: ListedRun) => (run.finishedAt === null ? "–" : formatDuration(lang, listedSeconds(run)));
  // The runs shown, as a file for a spreadsheet: counts and states, no payload.
  const exported = () =>
    downloadCsv(
      "laeufe.csv",
      toCsv(lang, [
        (["workflow", "run", "state", "started", "finished", "durationSeconds", "atStep", "startedBy"] as const).map((c) => text(lang, `runs.csv.${c}` as TextKey)),
        ...shown.runs.map((run) => {
          const seconds = listedSeconds(run);
          return [
            run.title,
            String(run.runId),
            runStateText(lang, run.state),
            run.startedAt ?? "",
            run.finishedAt ?? "",
            seconds === null ? "" : seconds.toLocaleString(lang, { maximumFractionDigits: 1, useGrouping: false }),
            run.atStepTitle ?? run.atStep ?? "",
            who(lang, run.identity),
          ];
        }),
      ]),
    );
  // Why a starter shows as a code or without a name (#66 study): said once below the list.
  const notes = whoNotes(lang, shown.runs);
  const exportButton = (
    <div className="flow-run-export">
      <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={exported}>
        <Icon name="download" /> {text(lang, "runs.export")}
      </button>
    </div>
  );
  if (!wide) {
    return (
      <>
      {exportButton}
      <List label={text(lang, "runs.table")}>
        {shown.runs.map((run) => (
          <ListRow
            key={run.runId}
            primary={run.title}
            href={`/runs/${run.runId}`}
            symbol="flow"
            meta={
              <>
                <StateBadge state={run.state} label={runStateText(lang, run.state)} />
                {" · "}
                {number(run)}
                {" · "}
                {started(run)}
                {" · "}
                {who(lang, run.identity)}
                {run.atStep !== null && (
                  <>
                    {" · "}
                    {text(lang, "runs.atStep", { step: run.atStepTitle ?? run.atStep })}
                  </>
                )}
              </>
            }
          />
        ))}
      </List>
      {notes}
      </>
    );
  }
  return (
    <>
    {exportButton}
    <div className={classes.tableScroll} tabIndex={0} role="region" aria-label={text(lang, "runs.table")}>
      <table className={classes.table}>
        <thead>
          <tr>
            {(["workflow", "run", "state", "started", "duration", "atStep", "startedBy"] as const).map((c) => (
              <th key={c} scope="col">
                {text(lang, `column.${c}` as TextKey)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {shown.runs.map((run) => (
            <tr key={run.runId}>
              <td>
                <a href={`/runs/${run.runId}`}>{run.title}</a>
              </td>
              <td>{run.runId}</td>
              <td>
                <StateBadge state={run.state} label={runStateText(lang, run.state)} />
              </td>
              <td>{started(run)}</td>
              <td>{lasted(run)}</td>
              <td>{run.atStep === null ? "–" : (run.atStepTitle ?? <code>{run.atStep}</code>)}</td>
              <td>{who(lang, run.identity)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
    {notes}
    </>
  );
}

const PSEUDONYM = /^Person [0-9A-Za-z-]{1,8}$/;

/** The notes on the names of the starters shown, only for what is shown. */
function whoNotes(lang: Language, runs: readonly ListedRun[]) {
  const pseudonym = runs.some((r) => r.identity?.kind === "person" && PSEUDONYM.test(r.identity.name));
  const unnamed = runs.some((r) => r.identity === null);
  if (!pseudonym && !unnamed) {
    return null;
  }
  return (
    <div className="flow-notes">
      {pseudonym && <p>{text(lang, "runs.notePseudonym")}</p>}
      {unnamed && <p>{text(lang, "runs.noteUnnamed")}</p>}
    </div>
  );
}
