import { useCallback, useEffect, useState } from "react";
import { classes, type Language } from "@papaia/kit";
import { Confirm } from "./Confirm";
import { text, type TextKey } from "./i18n";
import { formatWhen } from "./labels";
import { Alert, Badge, Card, ErrorBlock, Icon, List, ListRow, Loading, Message, Reference } from "./kit";
import { RefusedLoad } from "./RefusedLoad";
import {
  activate,
  decide,
  evaluate,
  getRelease,
  type Change,
  type Decision,
  type Evaluation,
  type FailedCase,
  type Line,
  type Refusal,
  type ModelDependent,
  type OutlineItem,
  type Release,
  type Result,
} from "./releaseApi";

// The review of a version (FL-06, FLO-07): what changes in plain words and as
// a text compare, the decision of the reviewer and the activation. The
// author's own version shows no decision buttons while four eyes hold, only
// the fixed text of FLOW-REVIEW-SELF; flow-api refuses the decision itself
// (403). A rejection needs a reason, which the author then sees. A decision
// the author took while four eyes were off carries "selbst geprüft"
// (FLO-07-A3, OPS-18-A4). Steps whose value or condition reads a model
// answer are marked "modellabhängig" under the kit's notice before the
// decision (FLO-45-A9, ADR 0159); flow-api derives them from the check.
// Persons are named by the display name flow-api reads from the directory,
// the id only where it knows none (FLOW-108). A version with a model step
// shows its test-set run (ADR 0083, issue 262): the state, the failed cases and
// the button that starts it, for whoever may edit the workflow; "Freigeben"
// stays shut and says why until the run passed.

export interface ReviewProps {
  readonly lang: Language;
  readonly csrf: string;
  readonly releaseId: string;
  readonly slot: string;
  readonly read?: (id: string) => Promise<Result<Release>>;
  readonly send?: (id: number, slot: string, decision: "approve" | "reject", reason: string, csrf: string) => Promise<Result<Release>>;
  readonly turnOn?: (id: number, csrf: string) => Promise<Result<string | null>>;
  readonly test?: (id: number, csrf: string) => Promise<Result<null>>;
}

/** How often the page reads the release again while its test-set run is open. */
const POLL_MS = 3000;
const MISSING_ID = "review-missing";

const SLOTS = new Set(["reviewer", "data_owner", "dpo", "works_council", "service_account", "entry:1", "entry:2"]);
const CHANGE_KEYS: Readonly<Record<string, TextKey>> = {
  first_version: "change.firstVersion",
  step_added: "change.stepAdded",
  step_removed: "change.stepRemoved",
  step_changed: "change.stepChanged",
  step_moved: "change.stepMoved",
  trigger_added: "change.triggerAdded",
  trigger_removed: "change.triggerRemoved",
  trigger_changed: "change.triggerChanged",
  run_as_changed: "change.runAs",
  data_class_changed: "change.dataClass",
};

function when(lang: Language, iso: string | null): string {
  return iso === null || iso === "" ? "–" : formatWhen(lang, iso);
}

export function statusLine(lang: Language, release: Release, version: string | null = null): string {
  switch (release.state) {
    case "submitted":
      return text(lang, "review.waiting", { since: when(lang, release.createdAt) });
    case "approved":
      return text(lang, "review.approved");
    case "active":
      return version === null
        ? text(lang, "review.activeSince", { since: when(lang, release.activatedAt) })
        : text(lang, "review.activeVersion", { since: when(lang, release.activatedAt), version });
    case "rejected": {
      const by = release.decisions.find((d) => d.decision === "reject");
      return text(lang, "review.rejected", { person: by?.name ?? "–" });
    }
    default:
      return text(lang, "review.other");
  }
}

export function ChangeList({ lang, changes }: { readonly lang: Language; readonly changes: readonly Change[] }) {
  return (
    <List label={text(lang, "review.changes")}>
      {changes.map((c, i) => {
        const key = CHANGE_KEYS[c.kind];
        return (
          <ListRow
            key={`${c.kind}-${i}`}
            symbol="pencil"
            primary={key === undefined ? text(lang, "change.other") : text(lang, key, { name: c.name, from: c.from, to: c.to })}
          />
        );
      })}
    </List>
  );
}

/** What the workflow does, in order: triggers first, nested steps indented. */
function Outline({ lang, items }: { readonly lang: Language; readonly items: readonly OutlineItem[] }) {
  return (
    <ol className="flow-review-outline">
      {items.map((o, i) => (
        <li key={i} style={{ marginInlineStart: `${o.depth * 1.5}rem` }}>
          {o.titled
            ? text(lang, o.kind === "trigger" ? "review.outlineTrigger" : "review.outlineStep", { name: o.name, kind: o.block[lang] ?? o.block.en ?? "" })
            : (o.block[lang] ?? o.block.en ?? o.name)}
        </li>
      ))}
    </ol>
  );
}

function Decisions({ lang, decisions }: { readonly lang: Language; readonly decisions: readonly Decision[] }) {
  return (
    <List label={text(lang, "review.decisions")}>
      {decisions.map((d, i) => (
        <ListRow
          key={`${d.slot}-${i}`}
          symbol={d.decision === "approve" ? "circle-check" : "circle-x"}
          primary={text(lang, d.decision === "approve" ? "review.decidedApprove" : "review.decidedReject", { person: d.name })}
          meta={when(lang, d.decidedAt)}
          trail={d.self ? <Badge text={text(lang, "review.selfReviewed")} tone="warning" /> : undefined}
        />
      ))}
    </List>
  );
}

export function ModelNotice({ lang, steps }: { readonly lang: Language; readonly steps: readonly ModelDependent[] }) {
  const title = text(lang, "review.modelDependent");
  return (
    <Card title={title} id="review-model">
      <div className={classes.alert} role="note" data-pk-tone="warning">
        <Icon name="warning" />
        <p className={classes.messageText}>{text(lang, "review.modelNotice")}</p>
      </div>
      <List label={title}>
        {steps.map((s, i) => (
          <ListRow
            key={`${s.step}-${i}`}
            symbol="warning"
            primary={s.step}
            meta={s.models.length > 0 ? text(lang, "review.modelFrom", { models: s.models.join(", ") }) : undefined}
            trail={<Badge text={text(lang, "review.modelMark")} tone="warning" />}
          />
        ))}
      </List>
    </Card>
  );
}

const FAILED_CHECKS: Readonly<Record<string, TextKey>> = {
  schema: "evaluation.check.schema",
  contains: "evaluation.check.contains",
  excludes: "evaluation.check.excludes",
  equals: "evaluation.check.equals",
  fields: "evaluation.check.fields",
};

function failedCheck(lang: Language, check: string): string {
  if (check.startsWith("call:")) {
    return text(lang, "evaluation.check.call", { reason: check.slice("call:".length) });
  }
  const key = FAILED_CHECKS[check];
  return key === undefined ? check : text(lang, key);
}

function caseName(lang: Language, c: FailedCase): string {
  const number = text(lang, "evaluation.case", { step: c.step, n: String(c.case) });
  return c.name === "" ? number : `${number}: ${c.name}`;
}

const IMPOSSIBLE: Readonly<Record<string, TextKey>> = {
  "FLOW-RELEASE-LLM-ROUTE-UNKNOWN": "evaluation.noRoute",
  "FLOW-RELEASE-LLM-PROMPT-DYNAMIC": "evaluation.dynamicPrompt",
  "FLOW-RELEASE-LLM-TESTSET-MISSING": "evaluation.noTestSet",
};

function evaluationText(lang: Language, e: Evaluation): string {
  switch (e.state) {
    case "impossible":
      return text(lang, IMPOSSIBLE[e.code ?? ""] ?? "evaluation.impossible");
    case "missing":
      return text(lang, "evaluation.missing", { n: String(e.cases) });
    case "queued":
      return text(lang, "evaluation.queued");
    case "running":
      return text(lang, "evaluation.running");
    case "passed":
      return text(lang, e.code === "FLOW-RELEASE-LLM-EVALUATION-STANDIN" ? "evaluation.standin" : "evaluation.passed", { date: when(lang, e.finishedAt) });
    case "failed":
      return text(lang, "evaluation.failed", { date: when(lang, e.finishedAt) });
  }
}

interface EvaluationCardProps {
  readonly lang: Language;
  readonly evaluation: Evaluation;
  /** Who can start the run when the reader may not edit the workflow. */
  readonly author: string;
  /** The version still waits for its approval or activation. */
  readonly pending: boolean;
  readonly busy: boolean;
  readonly onStart: () => void;
}

/** The test-set run of a version with a model step: its state, the failed cases, and its start. */
export function EvaluationCard({ lang, evaluation: e, author, pending, busy, onStart }: EvaluationCardProps) {
  const startable = pending && e.state !== "impossible" && e.state !== "queued" && e.state !== "running";
  const tone = e.state === "passed" && e.code === null ? "success" : e.state === "queued" || e.state === "running" ? "info" : "warning";
  return (
    <Card title={text(lang, "evaluation.title")} id="review-evaluation">
      <Alert tone={tone}>
        <Message>{evaluationText(lang, e)}</Message>
      </Alert>
      {e.failed.length > 0 && (
        <List label={text(lang, "evaluation.failedCases")}>
          {e.failed.map((c, i) => (
            <ListRow key={i} symbol="circle-x" primary={caseName(lang, c)} meta={failedCheck(lang, c.check)} />
          ))}
        </List>
      )}
      {startable && e.mayStart && (
        <div className={classes.formActions}>
          <button type="button" className={classes.btn} data-pk-variant={e.open ? "secondary" : "primary"} disabled={busy} onClick={onStart}>
            {text(lang, e.state === "missing" ? "evaluation.start" : "evaluation.startAgain")}
          </button>
        </div>
      )}
      {startable && !e.mayStart && !e.open && <p>{text(lang, "evaluation.startBy", { person: author })}</p>}
    </Card>
  );
}

export function Compare({ lang, lines, cut }: { readonly lang: Language; readonly lines: readonly Line[]; readonly cut: boolean }) {
  return (
    <figure>
      <figcaption>{text(lang, "review.compare")}</figcaption>
      <pre className="flow-compare">
        {lines.map((line, i) =>
          line.op === "+" ? (
            <ins key={i} aria-label={text(lang, "review.added")}>{`+ ${line.text}\n`}</ins>
          ) : line.op === "-" ? (
            <del key={i} aria-label={text(lang, "review.removed")}>{`- ${line.text}\n`}</del>
          ) : (
            <span key={i}>{`  ${line.text}\n`}</span>
          ),
        )}
      </pre>
      {cut && <p>{text(lang, "review.cut")}</p>}
    </figure>
  );
}

export function SelfReview({ lang, code }: { readonly lang: Language; readonly code: string }) {
  return (
    <div className={classes.error} role="note">
      <Icon name="circle-x" />
      <p data-pk-part="what">
        {text(lang, "review.selfWhat")} <span data-pk-part="consequence">{text(lang, "consequence.notChanged")}</span>
      </p>
      <p data-pk-part="todo">{text(lang, "review.selfTodo")}</p>
      {code !== "" && <Reference lang={lang} id={code} />}
    </div>
  );
}

type Asking = { readonly kind: "approve" } | { readonly kind: "reject" } | { readonly kind: "activate" } | null;

export function ReviewPage({ lang, csrf, releaseId, slot, read = getRelease, send = decide, turnOn = activate, test = evaluate }: ReviewProps) {
  const [release, setRelease] = useState<Result<Release> | null>(null);
  const [asking, setAsking] = useState<Asking>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [refusal, setRefusal] = useState<Refusal | null>(null);
  const [version, setVersion] = useState<string | null>(null);
  const load = useCallback(() => {
    void read(releaseId).then(setRelease);
  }, [read, releaseId]);
  useEffect(load, [load]);
  const state = release?.kind === "ok" ? release.value.evaluation?.state : undefined;
  const open = state === "queued" || state === "running";
  useEffect(() => {
    if (!open) {
      return undefined;
    }
    const timer = window.setInterval(() => {
      // A read that does not get through leaves the page, and a typed reason,
      // as they are; a refusal (the session ended) replaces it.
      void read(releaseId).then((answer) => {
        if (answer.kind === "ok" || (answer.status >= 400 && answer.status < 500 && answer.status !== 429)) {
          setRelease(answer);
        }
      });
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [open, read, releaseId]);

  if (release === null) {
    return <Loading lang={lang} />;
  }
  if (release.kind === "refused") {
    return <RefusedLoad lang={lang} refusal={release} />;
  }
  const r = release.value;
  const reviewSlot = SLOTS.has(slot) ? slot : "reviewer";
  const own = r.selfReview || refusal?.code === "FLOW-REVIEW-SELF";
  const rejection = r.decisions.find((d) => d.decision === "reject" && d.reason !== null);
  // The slot of this page is decided: the decision stands, the buttons go.
  const decided = r.decisions.some((d) => d.slot === reviewSlot);
  // Without a passed test-set run flow-control refuses approval and activation (ADR 0083).
  const shut = r.evaluation !== null && !r.evaluation.open;
  const missing = shut ? (
    <p id={MISSING_ID}>
      {text(lang, r.state === "approved" ? "evaluation.shutActivate" : "evaluation.shutApprove")} <a href="#review-evaluation">{text(lang, "evaluation.toRun")}</a>
    </p>
  ) : null;

  const finish = (answer: Result<Release>) => {
    setBusy(false);
    setAsking(null);
    if (answer.kind === "ok") {
      setRefusal(null);
      // Read the release again: the answer of a decision carries no compare.
      load();
    } else {
      setRefusal(answer);
    }
  };
  const onEvaluate = () => {
    setBusy(true);
    void test(r.id, csrf).then((answer) => {
      setBusy(false);
      setRefusal(answer.kind === "ok" ? null : answer);
      if (answer.kind === "ok") {
        load();
      }
    });
  };
  const onDecide = (decision: "approve" | "reject") => {
    setBusy(true);
    void send(r.id, reviewSlot, decision, decision === "reject" ? reason : "", csrf).then(finish);
  };
  const onActivate = () => {
    setBusy(true);
    void turnOn(r.id, csrf).then((answer) => {
      setBusy(false);
      setAsking(null);
      if (answer.kind === "ok") {
        setVersion(answer.value);
        load();
      } else {
        setRefusal(answer);
      }
    });
  };

  return (
    <div>
      <Alert tone={r.state === "active" || r.state === "approved" ? "success" : r.state === "rejected" ? "warning" : "info"}>
        <Message>{statusLine(lang, r, version)}</Message>
      </Alert>
      {r.state === "submitted" && r.unfillableAccount !== null && (
        <Alert tone="warning">
          <Message>{text(lang, "review.unfillable", { account: r.unfillableAccount })}</Message>
        </Alert>
      )}
      {rejection !== undefined && (
        <p>
          {text(lang, "review.reason")} {rejection.reason}
        </p>
      )}
      {decided && r.state === "submitted" && (
        <Alert tone="success">
          <Message>
            {text(lang, "review.yourDecision")} {text(lang, "review.stillWaiting")} <a href="/tasks">{text(lang, "review.backToTasks")}</a>
          </Message>
        </Alert>
      )}
      <p>{text(lang, "review.submitted", { person: r.submitterName, date: when(lang, r.createdAt) })}</p>
      {r.changeNote !== "" && (
        <p>
          {text(lang, "review.note")} {r.changeNote}
        </p>
      )}
      {r.outline.length > 0 && (
        <Card title={text(lang, "review.outline")} id="review-outline">
          <Outline lang={lang} items={r.outline} />
          <p>
            <a href={`/workflows/${encodeURIComponent(r.workflow)}`}>{text(lang, "review.openWorkflow", { name: r.title })}</a>
          </p>
        </Card>
      )}
      <Card title={text(lang, "review.changes")} id="review-changes">
        {r.versionBefore !== null && <p>{text(lang, "review.against", { version: r.versionBefore })}</p>}
        <ChangeList lang={lang} changes={r.changes} />
        {/* The text compare is for those who want the details (round 2, no. 9). */}
        <details>
          <summary>{text(lang, "review.compareShow")}</summary>
          <Compare lang={lang} lines={r.lines} cut={r.cut} />
        </details>
      </Card>
      {r.modelDependent.length > 0 && <ModelNotice lang={lang} steps={r.modelDependent} />}
      {r.evaluation !== null && (
        <EvaluationCard
          lang={lang}
          evaluation={r.evaluation}
          author={r.submitterName}
          pending={r.state === "submitted" || r.state === "approved"}
          busy={busy}
          onStart={onEvaluate}
        />
      )}
      {r.decisions.length > 0 && (
        <Card title={text(lang, "review.decisions")} id="review-decisions">
          <Decisions lang={lang} decisions={r.decisions} />
        </Card>
      )}
      {own && r.state === "submitted" && <SelfReview lang={lang} code={refusal?.code ?? ""} />}
      {refusal !== null && refusal.code !== "FLOW-REVIEW-SELF" && (
        <ErrorBlock
          lang={lang}
          parts={{
            what: refusal.title ?? text(lang, "action.refused"),
            consequence: text(lang, "consequence.notChanged"),
            todo: refusal.next ?? text(lang, "action.reloadPage"),
            reference: refusal.code,
          }}
        />
      )}
      {!own && !decided && r.state === "submitted" && (
        <div>
          <div className={classes.field}>
            <label htmlFor="review-reason">
              {text(lang, "review.reasonLabel")}
            </label>
            <textarea id="review-reason" rows={3} maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} />
          </div>
          {missing}
          <div className={classes.formActions}>
            <button
              type="button"
              className={classes.btn}
              data-pk-variant="primary"
              disabled={busy || shut}
              aria-describedby={shut ? MISSING_ID : undefined}
              onClick={() => setAsking({ kind: "approve" })}
            >
              {text(lang, "review.approve")}
            </button>
            <button
              type="button"
              className={classes.btn}
              data-pk-variant="secondary"
              disabled={busy || reason.trim() === ""}
              onClick={() => setAsking({ kind: "reject" })}
            >
              {text(lang, "review.reject")}
            </button>
          </div>
        </div>
      )}
      {r.state === "approved" && !r.mayActivate && <p>{text(lang, "review.activateBy")}</p>}
      {r.state === "approved" && r.mayActivate && (
        <div>
          {missing}
          <div className={classes.formActions}>
            <button
              type="button"
              className={classes.btn}
              data-pk-variant="primary"
              disabled={busy || shut}
              aria-describedby={shut ? MISSING_ID : undefined}
              onClick={() => setAsking({ kind: "activate" })}
            >
              {text(lang, "review.activate")}
            </button>
          </div>
        </div>
      )}
      {asking?.kind === "approve" && (
        <Confirm
          lang={lang}
          action="release.approve"
          title={text(lang, "review.approveTitle", { name: r.title })}
          confirm={text(lang, "review.approve")}
          busy={busy}
          onConfirm={() => onDecide("approve")}
          onCancel={() => setAsking(null)}
        >
          <p>{text(lang, "review.affects", { name: r.title, person: r.submitterName })}</p>
        </Confirm>
      )}
      {asking?.kind === "reject" && (
        <Confirm
          lang={lang}
          action="release.reject"
          title={text(lang, "review.rejectTitle", { name: r.title })}
          confirm={text(lang, "review.reject")}
          busy={busy}
          onConfirm={() => onDecide("reject")}
          onCancel={() => setAsking(null)}
        >
          <p>{text(lang, "review.affects", { name: r.title, person: r.submitterName })}</p>
        </Confirm>
      )}
      {asking?.kind === "activate" && (
        <Confirm
          lang={lang}
          action="release.activate"
          title={text(lang, "review.activateTitle", { name: r.title })}
          confirm={text(lang, "review.activate")}
          busy={busy}
          onConfirm={onActivate}
          onCancel={() => setAsking(null)}
        >
          <p>{text(lang, "review.activateAffects", { name: r.title })}</p>
          {r.existingFiles.map((e, i) => (
            <p key={i} role="note">
              {text(lang, e.subfolders ? "review.existingFilesBelow" : "review.existingFiles", {
                folder: e.directory === "" ? text(lang, "review.existingFilesRoot") : `„${e.directory}“`,
              })}
            </p>
          ))}
        </Confirm>
      )}
    </div>
  );
}
