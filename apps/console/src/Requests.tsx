// Requests for workflows (issue 290, ADR 0235): a person asks for a workflow
// in papaia Studio; here the people who build workflows see the inbox and
// accept a request, decline it with a reason or link the workflow that
// answers it. Every person sees her own requests with their state below.
// flow-api checks every right; the page shows what it answers.
import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { classes, type Language } from "@papaia/kit";
import { text, type TextKey } from "./i18n";
import { formatWhen } from "./labels";
import { Alert, Badge, Card, Dialog, Dl, Empty, Lead, Loading, Message, Section } from "./kit";
import { libraryWorkflows, type WorkflowChoice } from "./RunList";
import { decide, readInbox, readMine, REASON_MAX, type Decided, type Decision, type Inbox, type RequestState, type WorkflowRequest } from "./requestsApi";

export interface RequestsPageProps {
  readonly lang: Language;
  readonly csrf: string;
  readonly inbox?: (all: boolean) => Promise<Inbox>;
  readonly mine?: () => Promise<readonly WorkflowRequest[] | null>;
  readonly workflows?: () => Promise<readonly WorkflowChoice[] | null>;
  readonly send?: (id: number, decision: Decision, extra: { readonly reason?: string; readonly workflow?: string }, csrf: string) => Promise<Decided>;
}

const TONES: Readonly<Record<RequestState, "neutral" | "info" | "success" | "warning">> = {
  open: "info",
  accepted: "neutral",
  declined: "warning",
  done: "success",
};

function StateBadge({ lang, state }: { readonly lang: Language; readonly state: RequestState }) {
  return <Badge text={text(lang, `requests.state.${state}` as TextKey)} tone={TONES[state]} />;
}

function details(lang: Language, row: WorkflowRequest, inbox: boolean) {
  const items: (readonly [string, ReactNode])[] = [[text(lang, "requests.stateLabel"), <StateBadge key="s" lang={lang} state={row.state} />]];
  if (inbox && row.requestedBy !== "") {
    items.push([text(lang, "requests.requestedBy"), row.requestedBy]);
  }
  if (row.appRef !== null) {
    items.push([text(lang, "requests.app"), row.appRef]);
  }
  if (row.origin !== null) {
    items.push([text(lang, "requests.origin"), row.origin]);
  }
  if (row.createdAt !== null) {
    items.push([text(lang, "requests.created"), formatWhen(lang, row.createdAt)]);
  }
  if (row.decidedAt !== null) {
    items.push([text(lang, "requests.decided"), inbox && row.decidedBy !== "" ? `${formatWhen(lang, row.decidedAt)}, ${row.decidedBy}` : formatWhen(lang, row.decidedAt)]);
  }
  if (row.reason !== null) {
    items.push([text(lang, "requests.reason"), row.reason]);
  }
  if (row.workflow !== null) {
    // Who decides builds workflows and opens the editor; the requester may only run it.
    const name = row.workflow.title;
    items.push([text(lang, "requests.workflow"), inbox ? <a key="w" href={`/workflows/${encodeURIComponent(row.workflow.name)}/edit`}>{name}</a> : name]);
  }
  return items;
}

interface Asking {
  readonly row: WorkflowRequest;
  readonly decision: "decline" | "link";
}

export function RequestsPage({ lang, csrf, inbox = readInbox, mine = readMine, workflows = libraryWorkflows, send = (id, d, extra, token) => decide(id, d, extra, token, fetch, lang) }: RequestsPageProps) {
  const [all, setAll] = useState(false);
  const [listed, setListed] = useState<Inbox | undefined>(undefined);
  const [own, setOwn] = useState<readonly WorkflowRequest[] | null | undefined>(undefined);
  const [asking, setAsking] = useState<Asking | null>(null);
  const [notice, setNotice] = useState<{ readonly tone: "success" | "error"; readonly text: string } | null>(null);

  const load = useCallback(() => {
    setListed(undefined);
    setOwn(undefined);
    void inbox(all).then(setListed);
    void mine().then(setOwn);
  }, [inbox, mine, all]);
  useEffect(load, [load]);

  const finish = (answer: Decided, done: string) => {
    if (answer.ok) {
      setAsking(null);
      setNotice({ tone: "success", text: done });
      load();
    } else {
      setNotice({ tone: "error", text: answer.text || text(lang, "requests.failed") });
    }
    return answer;
  };

  const accept = async (row: WorkflowRequest) => {
    setNotice(null);
    finish(await send(row.id, "accept", {}, csrf), text(lang, "requests.accepted", { title: row.title }));
  };

  return (
    <div className={classes.stack}>
      <Lead>{text(lang, "requests.lead")}</Lead>
      {notice !== null && (
        <Alert tone={notice.tone}>
          <Message>{notice.text}</Message>
        </Alert>
      )}
      {listed === undefined && <Loading lang={lang} />}
      {listed?.kind === "failed" && (
        <Alert tone="error">
          <Message>{text(lang, "unreachable.text")}</Message>
          <button type="button" className={classes.btn} onClick={load}>
            {text(lang, "unreachable.retry")}
          </button>
        </Alert>
      )}
      {listed?.kind === "ok" && (
        <Section
          title={text(lang, "requests.inbox")}
          id="requests-inbox"
          count={listed.open}
          countText={text(lang, "requests.openCount")}
          action={
            <label className="flow-test-check" htmlFor="requests-all">
              <input id="requests-all" type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} /> {text(lang, "requests.showAll")}
            </label>
          }
        >
          {listed.requests.length === 0 ? (
            <Empty text={text(lang, all ? "requests.none" : "requests.noneOpen")} />
          ) : (
            listed.requests.map((row) => (
              <Card
                key={row.id}
                id={`request-${String(row.id)}`}
                title={row.title}
                action={
                  row.state === "open" || row.state === "accepted" ? (
                    <span className={classes.cluster}>
                      {row.state === "open" && (
                        <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={() => void accept(row)}>
                          {text(lang, "requests.accept")}
                        </button>
                      )}
                      <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={() => setAsking({ row, decision: "link" })}>
                        {text(lang, "requests.link")}
                      </button>
                      <button type="button" className={classes.btn} data-pk-variant="ghost" onClick={() => setAsking({ row, decision: "decline" })}>
                        {text(lang, "requests.decline")}
                      </button>
                    </span>
                  ) : undefined
                }
              >
                {row.description !== "" && <p className="flow-request-description">{row.description}</p>}
                <Dl items={details(lang, row, true)} />
              </Card>
            ))
          )}
        </Section>
      )}
      <Section title={text(lang, "requests.mine")} id="requests-mine">
        {own === undefined && <Loading lang={lang} />}
        {own === null && (
          <Alert tone="error">
            <Message>{text(lang, "unreachable.text")}</Message>
          </Alert>
        )}
        {own !== undefined && own !== null && own.length === 0 && <Empty text={text(lang, "requests.noneMine")} />}
        {own !== undefined &&
          own !== null &&
          own.map((row) => (
            <Card key={row.id} id={`my-request-${String(row.id)}`} title={row.title}>
              {row.description !== "" && <p className="flow-request-description">{row.description}</p>}
              <Dl items={details(lang, row, false)} />
            </Card>
          ))}
      </Section>
      {asking !== null && (
        <DecisionDialog
          lang={lang}
          asking={asking}
          workflows={workflows}
          close={() => setAsking(null)}
          send={async (extra) => {
            const done = asking.decision === "decline" ? "requests.declined" : "requests.linked";
            return finish(await send(asking.row.id, asking.decision, extra, csrf), text(lang, done, { title: asking.row.title }));
          }}
        />
      )}
    </div>
  );
}

interface DecisionDialogProps {
  readonly lang: Language;
  readonly asking: Asking;
  readonly workflows: () => Promise<readonly WorkflowChoice[] | null>;
  readonly close: () => void;
  readonly send: (extra: { readonly reason?: string; readonly workflow?: string }) => Promise<Decided>;
}

function DecisionDialog({ lang, asking, workflows, close, send }: DecisionDialogProps) {
  const declining = asking.decision === "decline";
  const [reason, setReason] = useState("");
  const [choices, setChoices] = useState<readonly WorkflowChoice[] | null | undefined>(declining ? [] : undefined);
  const [workflow, setWorkflow] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (declining) {
      return undefined;
    }
    let live = true;
    void workflows().then((found) => {
      if (live) {
        setChoices(found);
      }
    });
    return () => {
      live = false;
    };
  }, [declining, workflows]);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (declining && reason.trim() === "") {
      setProblem(text(lang, "requests.reasonRequired"));
      return;
    }
    if (!declining && workflow === "") {
      setProblem(text(lang, "requests.workflowRequired"));
      return;
    }
    setProblem(null);
    setBusy(true);
    const answer = await send(declining ? { reason } : { workflow, reason });
    setBusy(false);
    if (!answer.ok) {
      setProblem(answer.text || text(lang, "requests.failed"));
    }
  };
  const title = text(lang, declining ? "requests.declineTitle" : "requests.linkTitle", { title: asking.row.title });
  return (
    <Dialog labelledBy="request-dialog-title" onCancel={close} testId="request-dialog">
      <h2 id="request-dialog-title">{title}</h2>
      <form onSubmit={(e) => void submit(e)} noValidate>
        {!declining && (
          <div className={classes.field}>
            <label htmlFor="request-workflow">{text(lang, "requests.workflow")}</label>
            {choices === undefined && <Loading lang={lang} />}
            {choices === null && (
              <Alert tone="error">
                <Message>{text(lang, "unreachable.text")}</Message>
              </Alert>
            )}
            {choices !== undefined && choices !== null && (
              <select id="request-workflow" value={workflow} onChange={(e) => setWorkflow(e.target.value)}>
                <option value="">{text(lang, "requests.chooseWorkflow")}</option>
                {choices.map((c) => (
                  <option key={c.workflow} value={c.workflow}>
                    {c.title === c.workflow ? c.title : `${c.title} (${c.workflow})`}
                  </option>
                ))}
              </select>
            )}
          </div>
        )}
        <div className={classes.field}>
          <label htmlFor="request-reason">{text(lang, declining ? "requests.reason" : "requests.note")}</label>
          <textarea id="request-reason" maxLength={REASON_MAX} rows={3} value={reason} onChange={(e) => setReason(e.target.value)} aria-describedby="request-reason-help" />
          <p id="request-reason-help">{text(lang, declining ? "requests.reasonHint" : "requests.noteHint")}</p>
        </div>
        {problem !== null && (
          <Alert tone="error">
            <Message>{problem}</Message>
          </Alert>
        )}
        <div className={classes.dialogActions}>
          <button type="submit" className={classes.btn} data-pk-variant="primary" disabled={busy}>
            {text(lang, declining ? "requests.decline" : "requests.link")}
          </button>
          <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={close}>
            {text(lang, "requests.cancel")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
