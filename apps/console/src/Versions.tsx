import { useCallback, useEffect, useState } from "react";
import { classes, type Language } from "@papaia/kit";
import { Confirm } from "./Confirm";
import { readFigures, WorkflowFigures } from "./Figures";
import { text } from "./i18n";
import { formatWhen } from "./labels";
import { Alert, Badge, ErrorBlock, Loading, Message } from "./kit";
import { RefusedLoad } from "./RefusedLoad";
import { Compare } from "./Review";
import { libraryWorkflows, type WorkflowChoice } from "./RunList";
import { TraceDebugCard } from "./TraceDebug";
import { TraceModeCard } from "./TraceMode";
import { compareLines, judgeVersion, listVersions, restore, restoreAs, retire, versionChanges, versionEvaluation, versionText, type EvaluationRow, type Line, type Result, type StepChange, type Version } from "./releaseApi";

// The versions of a workflow (FL-06, FLO-07-A3/A4): every version without a
// time limit, the compare of two versions and the restore of one. A restore
// is a new submission with the old content under a new number (FLO-07-A3,
// ADR 0170); it needs a review and the active version stays active until
// then. A restored number names the version its content comes from.

export interface VersionsProps {
  readonly lang: Language;
  readonly csrf: string;
  readonly workflow: string;
  readonly read?: (workflow: string) => Promise<Result<readonly Version[]>>;
  readonly definition?: (workflow: string, version: string) => Promise<Result<string>>;
  readonly bringBack?: (workflow: string, version: string, csrf: string) => Promise<Result<number>>;
  readonly next?: (workflow: string, version: string) => Promise<Result<string>>;
  readonly takeOut?: (workflow: string, reason: string, csrf: string) => Promise<Result<true>>;
  readonly figures?: typeof readFigures;
  readonly changes?: typeof versionChanges;
  readonly evaluate?: typeof versionEvaluation;
  readonly judge?: typeof judgeVersion;
  /** The workflows of the library, for the title of this one. */
  readonly titles?: () => Promise<readonly WorkflowChoice[] | null>;
}

interface EvaluationsProps {
  readonly lang: Language;
  readonly rows: readonly EvaluationRow[];
  readonly left: string;
  readonly right: string;
  // Asks for the model judge of the open checks; absent: no button.
  readonly onJudge?: () => Promise<Result<"queued" | "none">>;
}

/** The evaluation cases on both versions (ADR 0191); nothing without cases. */
function Evaluations({ lang, rows, left, right, onJudge }: EvaluationsProps) {
  const [judged, setJudged] = useState<Result<"queued" | "none"> | null>(null);
  const [judging, setJudging] = useState(false);
  if (rows.length === 0) {
    return null;
  }
  const open = rows.reduce((n, r) => n + (r.pending ?? 0), 0);
  const ask = async () => {
    if (onJudge === undefined) {
      return;
    }
    setJudging(true);
    setJudged(await onJudge());
    setJudging(false);
  };
  const result = (passed: boolean | null) => text(lang, passed === null ? "versions.evalNone" : passed ? "versions.evalPassed" : "versions.evalFailed");
  return (
    <section className="flow-evaluations" aria-labelledby="flow-evaluations-title">
      <h3 id="flow-evaluations-title">{text(lang, "versions.evaluations")}</h3>
      <table className={classes.table}>
        <thead>
          <tr>
            <th scope="col">{text(lang, "versions.evalCase")}</th>
            <th scope="col">{text(lang, "versions.evalIn", { version: left })}</th>
            <th scope="col">{text(lang, "versions.evalIn", { version: right })}</th>
            <th scope="col">{text(lang, "versions.evalChange")}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.name}>
              <td>
                {r.name}
                {(r.pending ?? 0) > 0 && <> {text(lang, "versions.evalOpen")}</>}
              </td>
              <td>{result(r.before)}</td>
              <td>{result(r.after)}</td>
              <td>{text(lang, `versions.eval.${r.change}`)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {open > 0 && onJudge !== undefined && (
        <p>
          {text(lang, "versions.evalOpenCount", { count: String(open) })}{" "}
          <button type="button" className={classes.btn} disabled={judging} onClick={() => void ask()}>
            {text(lang, "versions.evalJudge")}
          </button>
        </p>
      )}
      {judged !== null && (
        <Alert tone={judged.kind === "ok" ? "info" : "error"}>
          {judged.kind === "ok" ? text(lang, judged.value === "queued" ? "versions.evalJudgeQueued" : "versions.evalJudgeNone") : text(lang, "versions.evalJudgeRefused")}
        </Alert>
      )}
    </section>
  );
}

/** The steps that differ between two versions, before the line by line compare (ADR 0190). */
function StepChanges({ lang, changes }: { readonly lang: Language; readonly changes: readonly StepChange[] }) {
  if (changes.length === 0) {
    return <p className="flow-step-changes">{text(lang, "versions.stepsSame")}</p>;
  }
  return (
    <section className="flow-step-changes" aria-labelledby="flow-step-changes-title">
      <h3 id="flow-step-changes-title">{text(lang, "versions.steps")}</h3>
      <ul>
        {changes.map((c) => (
          <li key={`${c.change}-${c.step}`}>
            <code>{c.step}</code> {text(lang, `versions.step.${c.change}`)}
            {c.change === "changed" && (
              <>
                {": "}
                {c.fields.join(", ")}
                {c.layoutOnly && ` (${text(lang, "versions.stepLayout")})`}
              </>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

export function VersionsPage({ lang, csrf, workflow, read = listVersions, definition = versionText, bringBack = restore, next = restoreAs, takeOut = retire, figures = readFigures, changes = versionChanges, evaluate = versionEvaluation, judge = judgeVersion, titles = libraryWorkflows }: VersionsProps) {
  // The page names the workflow by its title, as the library does; the name until it is known.
  const [title, setTitle] = useState(workflow);
  useEffect(() => {
    let live = true;
    void titles().then((found) => {
      const own = found?.find((w) => w.workflow === workflow);
      if (live && own !== undefined) {
        setTitle(own.title);
      }
    });
    return () => {
      live = false;
    };
  }, [titles, workflow]);
  const [versions, setVersions] = useState<Result<readonly Version[]> | null>(null);
  const [left, setLeft] = useState("");
  const [right, setRight] = useState("");
  const [lines, setLines] = useState<readonly Line[] | null>(null);
  const [steps, setSteps] = useState<readonly StepChange[] | null>(null);
  const [evaluated, setEvaluated] = useState<readonly EvaluationRow[] | null>(null);
  const [asking, setAsking] = useState<string | null>(null);
  // The number the restore would create; null while it is asked for.
  const [upcoming, setUpcoming] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<Result<number> | null>(null);
  const [reason, setReason] = useState("");
  const [retiring, setRetiring] = useState(false);
  const [modeChanges, setModeChanges] = useState(0);
  const [retired, setRetired] = useState<Result<true> | null>(null);

  const load = useCallback(() => {
    void read(workflow).then((answer) => {
      setVersions(answer);
      if (answer.kind === "ok" && answer.value.length > 0) {
        setRight(answer.value[0]!.version);
        setLeft(answer.value[Math.min(1, answer.value.length - 1)]!.version);
      }
    });
  }, [read, workflow]);
  useEffect(load, [load]);

  if (versions === null) {
    return <Loading lang={lang} />;
  }
  if (versions.kind === "refused") {
    return <RefusedLoad lang={lang} refusal={versions} />;
  }

  const compare = async () => {
    const [a, b, c, e] = await Promise.all([definition(workflow, left), definition(workflow, right), changes(workflow, left, right), evaluate(workflow, left, right)]);
    setEvaluated(e.kind === "ok" ? e.value : null);
    setLines(a.kind === "ok" && b.kind === "ok" ? compareLines(a.value, b.value) : null);
    setSteps(c.kind === "ok" ? c.value : null);
  };
  const ask = (version: string) => {
    setUpcoming(null);
    setAsking(version);
    void next(workflow, version).then((answer) => setUpcoming(answer.kind === "ok" ? answer.value : null));
  };
  const onRestore = (version: string) => {
    setBusy(true);
    void bringBack(workflow, version, csrf).then((answer) => {
      setBusy(false);
      setAsking(null);
      setDone(answer);
    });
  };

  return (
    <div>
      {done?.kind === "ok" && (
        <Alert tone="success">
          <Message>
            {text(lang, "versions.restored")} <a href={`/tasks/releases/${done.value}?slot=reviewer`}>{text(lang, "versions.toReview")}</a>
          </Message>
        </Alert>
      )}
      {done?.kind === "refused" && (
        <ErrorBlock
          lang={lang}
          parts={{
            what: text(lang, "action.refused"),
            consequence: text(lang, "consequence.notSubmitted"),
            todo: text(lang, "action.reloadPage"),
            reference: done.code,
          }}
        />
      )}
      <h2 className="flow-versions-name">{title}</h2>
      <nav className="flow-context" aria-label={text(lang, "versions.context")}>
        <a href={`/workflows/${encodeURIComponent(workflow)}/edit`}>{text(lang, "versions.toEditor")}</a>
        <a href={`/runs?workflow=${encodeURIComponent(workflow)}`}>{text(lang, "versions.toRuns")}</a>
      </nav>
      <WorkflowFigures lang={lang} workflow={workflow} read={figures} />
      <h2>{text(lang, "versions.caption", { name: title })}</h2>
      <div className={classes.tableScroll} tabIndex={0} aria-label={text(lang, "versions.caption", { name: title })}>
        <table className={classes.table}>
          <caption className={classes.srOnly}>{text(lang, "versions.caption", { name: title })}</caption>
          <thead>
            <tr>
              <th scope="col">{text(lang, "versions.version")}</th>
              <th scope="col">{text(lang, "versions.state")}</th>
              <th scope="col">{text(lang, "versions.note")}</th>
              <th scope="col">{text(lang, "versions.created")}</th>
              <th scope="col">
                <span className={classes.srOnly}>{text(lang, "versions.restore")}</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {versions.value.map((v) => (
              <tr key={v.version}>
                <td>{text(lang, "run.version", { version: v.version })}</td>
                <td>
                  {v.active && <Badge text={text(lang, "versions.active")} tone="success" symbol="circle-check" />}
                  {v.draft === true && <Badge text={text(lang, "versions.draft")} tone="info" symbol="clock" />}
                  {v.rejected === true && <Badge text={text(lang, "versions.rejected")} tone="warning" symbol="warning" />}
                </td>
                <td>
                  {/* The default note of a restore says the same as the origin line. */}
                  {v.changeNote !== `restored from version ${v.restoredFrom ?? ""}` && v.changeNote}
                  {v.restoredFrom && (
                    <>
                      {v.changeNote !== "" && v.changeNote !== `restored from version ${v.restoredFrom}` && <br />}
                      {text(lang, "versions.restoredFrom", { version: v.restoredFrom })}
                    </>
                  )}
                </td>
                <td>{v.createdAt === "" ? "–" : formatWhen(lang, v.createdAt)}</td>
                <td>
                  {!v.active && v.draft !== true && (
                    <button type="button" className={classes.btn} data-pk-variant="secondary" disabled={busy} onClick={() => ask(v.version)}>
                      {text(lang, "versions.restore")}
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {versions.value.length > 1 && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void compare();
          }}
        >
          {(
            [
              ["versions-left", "versions.from", left, setLeft],
              ["versions-right", "versions.to", right, setRight],
            ] as const
          ).map(([id, label, value, set]) => (
            <div className={classes.field} key={id}>
              <label htmlFor={id}>
                {text(lang, label)}
              </label>
              <select id={id} value={value} onChange={(e) => set(e.target.value)}>
                {versions.value.map((v) => (
                  <option key={v.version} value={v.version}>
                    {text(lang, "run.version", { version: v.version })}
                  </option>
                ))}
              </select>
            </div>
          ))}
          <div className={classes.formActions}>
            <button type="submit" className={classes.btn} data-pk-variant="secondary">
              {text(lang, "versions.compare")}
            </button>
          </div>
        </form>
      )}
      {steps !== null && <StepChanges lang={lang} changes={steps} />}
      {evaluated !== null && <Evaluations lang={lang} rows={evaluated} left={left} right={right} onJudge={() => judge(workflow, left, right, csrf)} />}
      {lines !== null && <Compare lang={lang} lines={lines} cut={false} />}
      <TraceModeCard lang={lang} csrf={csrf} workflow={workflow} changed={() => setModeChanges((n) => n + 1)} />
      <TraceDebugCard key={modeChanges} lang={lang} csrf={csrf} workflow={workflow} />
      {/* Rarely needed and with consequences: closed until asked for, and it asks again before it acts. */}
      <details className="flow-retire" open={retired !== null}>
        <summary>{text(lang, "retire.title")}</summary>
        <p>{text(lang, "retire.help")}</p>
        {retired?.kind === "ok" ? (
          <Alert tone="success">
            <Message>{text(lang, "retire.done")}</Message>
          </Alert>
        ) : (
          <form
            onSubmit={(event) => {
              event.preventDefault();
              if (reason.trim() !== "") {
                setRetiring(true);
              }
            }}
            noValidate
          >
            <div className={classes.field}>
              <label htmlFor="flow-retire-reason">{text(lang, "retire.reason")}</label>
              <textarea id="flow-retire-reason" rows={2} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
            </div>
            {retired?.kind === "refused" && (
              <Alert tone="error">
                {/* The API says why (e.g. only stage G for this person) and what to do next. */}
                <Message>{retired.title !== undefined ? [retired.title, retired.next ?? ""].join(" ").trim() : text(lang, "retire.refused")}</Message>
              </Alert>
            )}
            <div className={classes.formActions}>
              <button type="submit" className={classes.btn} data-pk-variant="secondary" disabled={reason.trim() === ""}>
                {text(lang, "retire.action")}
              </button>
            </div>
          </form>
        )}
      </details>
      {retiring && (
        <Confirm
          lang={lang}
          action="workflow.retire"
          title={text(lang, "retire.confirmTitle", { name: title })}
          confirm={text(lang, "retire.action")}
          busy={busy}
          onConfirm={() => {
            setBusy(true);
            void takeOut(workflow, reason, csrf).then((answer) => {
              setBusy(false);
              setRetiring(false);
              setRetired(answer);
            });
          }}
          onCancel={() => setRetiring(false)}
        >
          <p>{text(lang, "retire.sentence")}</p>
        </Confirm>
      )}
      {asking !== null && (
        <Confirm
          lang={lang}
          action="version.restore"
          title={text(lang, "versions.restoreTitle", { version: asking, name: title })}
          confirm={text(lang, "versions.restore")}
          busy={busy}
          onConfirm={() => onRestore(asking)}
          onCancel={() => setAsking(null)}
        >
          <p>
            {upcoming === null
              ? text(lang, "versions.restoreSentence", { version: asking })
              : text(lang, "versions.restoreSentenceNumbered", { version: asking, next: upcoming })}
          </p>
          <p>{text(lang, "versions.affects", { name: title })}</p>
        </Confirm>
      )}
    </div>
  );
}
