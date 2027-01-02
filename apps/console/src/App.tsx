import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import { classes, type Language } from "@papaia/kit";
import { text } from "./i18n";
import { Alert, Lead, Loading, Message, StatePage } from "./kit";
import { Library } from "./Library";
import { RunsPage } from "./RunList";
import { runIdOf } from "./runs";
import { readSession, signInAddress, type SessionState } from "./session";
import { FormPage, FormsPage } from "./Forms";
import { ApprovalPage, ReauthPage, TasksPage } from "./Tasks";
import { ReviewPage } from "./Review";
import { TestRunPage } from "./TestRun";
import { VersionsPage } from "./Versions";
import { GuidedStartPage, Overview, TemplatesPage } from "./Start";
import { ServiceAccountsPage, SettingsPage } from "./Admin";
import { AuditPage, ConnectionsPage, EmergencyStopPage, ServicesPage } from "./AdminPages";
import { MePage } from "./MePage";
import { NoticePage } from "./NoticePage";
import { NoticesPage } from "./Notices";
import { RequestsPage } from "./Requests";
import { DebugNotice } from "./DebugNotice";
import { DebugPage } from "./DebugPage";

// The editor and the run view draw on the canvas of the graph library, whose
// stylesheets are the console's only ones. They are loaded with their page,
// so every other page carries the kit's stylesheet alone (ADR 0148).
const RunPage = lazy(() => import("./RunPage").then((m) => ({ default: m.RunPage })));
const NewWorkflowPage = lazy(() => import("./EditorPage").then((m) => ({ default: m.NewWorkflowPage })));
const EditWorkflowPage = lazy(() => import("./EditorPage").then((m) => ({ default: m.EditWorkflowPage })));

export interface AppProps {
  readonly lang: Language;
  readonly read?: () => Promise<SessionState>;
  readonly go?: (address: string) => void;
  readonly path?: string;
  readonly search?: string;
}

const APPROVAL = /^\/tasks\/approvals\/([0-9]{1,18})$/;
const REAUTH = /^\/tasks\/runs\/([0-9]{1,19})$/;
const FORM = /^\/forms\/([A-Za-z0-9._-]{1,128})$/;
// The link of a mail to one notice of the person (ADR 0113).
const NOTICE = /^\/notifications\/([0-9]{1,18})$/;
const RELEASE = /^\/tasks\/releases\/([0-9]{1,18})$/;
const TEST_RUN = /^\/workflows\/([A-Za-z0-9._-]{1,128})\/test$/;
const VERSIONS = /^\/workflows\/([A-Za-z0-9._-]{1,128})\/versions$/;
// Debug of one workflow (ADR 0246).
const DEBUG = /^\/workflows\/([a-z][a-z0-9-]{0,62})\/debug$/;
// The editor (FL-04, ADR 0166): a workflow name as the definition schema has it.
const EDIT = /^\/workflows\/([a-z][a-z0-9-]{0,62})\/edit$/;

/** The page of the console for `path` (oberflaeche 6.1, group "Arbeiten"). */
function Page({
  lang,
  path,
  search,
  csrf,
  name,
  user,
  roles,
  contact = null,
}: {
  lang: Language;
  path: string;
  search: string;
  csrf: string;
  name: string;
  user: string;
  roles: readonly string[];
  contact?: string | null;
}) {
  if (path === "/") {
    return <Overview lang={lang} name={name} roles={roles} search={search} />;
  }
  if (path === "/start") {
    return <GuidedStartPage lang={lang} csrf={csrf} />;
  }
  if (path === "/templates") {
    return <TemplatesPage lang={lang} csrf={csrf} roles={roles} contact={contact} />;
  }
  if (path === "/admin/service-accounts") {
    return <ServiceAccountsPage lang={lang} csrf={csrf} />;
  }
  if (path === "/admin/settings") {
    return <SettingsPage lang={lang} csrf={csrf} />;
  }
  if (path === "/admin/settings/services") {
    return <ServicesPage lang={lang} />;
  }
  if (path === "/admin/emergency-stop") {
    return <EmergencyStopPage lang={lang} csrf={csrf} />;
  }
  if (path === "/admin/connections") {
    return <ConnectionsPage lang={lang} csrf={csrf} />;
  }
  if (path === "/admin/audit") {
    return <AuditPage lang={lang} />;
  }
  if (path === "/me") {
    return <MePage lang={lang} csrf={csrf} />;
  }
  if (path === "/tasks") {
    return <TasksPage lang={lang} csrf={csrf} />;
  }
  if (path === "/notifications") {
    return <NoticesPage lang={lang} csrf={csrf} />;
  }
  if (path === "/forms") {
    return <FormsPage lang={lang} />;
  }
  if (path === "/runs") {
    return <RunsPage lang={lang} search={search} />;
  }
  if (path === "/workflows") {
    return <Library lang={lang} csrf={csrf} />;
  }
  if (path === "/workflows/requests") {
    return <RequestsPage lang={lang} csrf={csrf} />;
  }
  if (path === "/workflows/new") {
    return <NewWorkflowPage lang={lang} csrf={csrf} admin={roles.includes("flow-admin")} />;
  }
  const edited = EDIT.exec(path)?.[1];
  if (edited !== undefined) {
    return <EditWorkflowPage lang={lang} csrf={csrf} workflow={edited} admin={roles.includes("flow-admin")} />;
  }
  const task = APPROVAL.exec(path)?.[1];
  if (task !== undefined) {
    return (
      <>
        <DebugNotice lang={lang} target={{ task }} />
        <ApprovalPage lang={lang} taskId={task} csrf={csrf} decision={new URLSearchParams(search).get("decision")} />
      </>
    );
  }
  const run = REAUTH.exec(path)?.[1];
  if (run !== undefined) {
    return <ReauthPage lang={lang} runId={run} csrf={csrf} />;
  }
  const notice = NOTICE.exec(path)?.[1];
  if (notice !== undefined) {
    return <NoticePage lang={lang} id={notice} csrf={csrf} />;
  }
  const release = RELEASE.exec(path)?.[1];
  if (release !== undefined) {
    const slot = new URLSearchParams(search).get("slot") ?? "reviewer";
    return <ReviewPage lang={lang} releaseId={release} slot={slot} csrf={csrf} />;
  }
  const tested = TEST_RUN.exec(path)?.[1];
  if (tested !== undefined) {
    return <TestRunPage lang={lang} workflow={tested} csrf={csrf} trial={new URLSearchParams(search).get("trial")} />;
  }
  const versioned = VERSIONS.exec(path)?.[1];
  if (versioned !== undefined) {
    return <VersionsPage lang={lang} workflow={versioned} csrf={csrf} />;
  }
  const debugged = DEBUG.exec(path)?.[1];
  if (debugged !== undefined) {
    return <DebugPage lang={lang} workflow={debugged} csrf={csrf} />;
  }
  const form = FORM.exec(path)?.[1];
  if (form !== undefined) {
    return (
      <>
        <DebugNotice lang={lang} target={{ workflow: form }} />
        <FormPage lang={lang} name={form} csrf={csrf} person={user} />
      </>
    );
  }
  const runId = runIdOf(path);
  if (runId !== null) {
    return (
      <>
        <DebugNotice lang={lang} target={{ run: runId }} />
        <RunPage lang={lang} runId={runId} csrf={csrf} />
      </>
    );
  }
  // No page of the console takes this address: say so and lead back.
  return (
    <section aria-labelledby="not-found-title" className={classes.stack}>
      <h2 id="not-found-title">{text(lang, "notFound.title")}</h2>
      <p>{text(lang, "notFound.text")}</p>
      <p className={classes.formActions}>
        <a className={classes.btn} data-pk-variant="primary" href="/">
          {text(lang, "notFound.home")}
        </a>
        <a className={classes.btn} data-pk-variant="secondary" href="/workflows">
          {text(lang, "notFound.library")}
        </a>
      </p>
      <Lead>{text(lang, "start.signedInAs", { name })}</Lead>
    </section>
  );
}

// flow-api renders the kit frame around this content: the page heading, the
// navigation and the account menu with sign-out are the frame's (ADR 0148).
export function App({
  lang,
  read = readSession,
  go = (a) => window.location.assign(a),
  path = window.location.pathname,
  search = window.location.search,
}: AppProps) {
  const [state, setState] = useState<SessionState | null>(null);
  const load = useCallback(() => {
    setState(null);
    void read().then(setState);
  }, [read]);
  useEffect(load, [load]);
  useEffect(() => {
    if (state?.kind === "signed-out") {
      go(signInAddress());
    }
  }, [state, go]);

  if (state === null || state.kind === "signed-out") {
    return <Loading lang={lang} />;
  }
  if (state.kind === "unreachable") {
    return (
      <Alert tone="error">
        <Message>{text(lang, "unreachable.text")}</Message>
        <button type="button" className={classes.btn} onClick={load}>
          {text(lang, "unreachable.retry")}
        </button>
      </Alert>
    );
  }
  if (state.kind === "no-access") {
    return (
      <StatePage
        lang={lang}
        reference={state.reference}
        lines={[
          text(lang, "noAccess.text"),
          state.contact === null ? text(lang, "noAccess.todoWithoutContact") : text(lang, "noAccess.todo", { contact: state.contact }),
        ]}
      />
    );
  }
  return (
    <>
      <FrameNotice lang={lang} search={search} />
      <Suspense fallback={<Loading lang={lang} />}>
        <Page lang={lang} path={path} search={search} csrf={state.csrf} name={state.name} user={state.user ?? state.name} roles={state.roles} contact={state.contact ?? null} />
      </Suspense>
    </>
  );
}

/** The marker flow-api adds when a choice of the frame (appearance, language) could not be stored. */
export const FRAME_UNSAVED = "pk_notice=frame-unsaved";

// A choice in the frame is a form of the page; when the platform's settings
// could not store it, flow-api sends the person back with a marker instead of
// an error document, and the page says so once.
function FrameNotice({ lang, search }: { readonly lang: Language; readonly search: string }) {
  const shown = search.replace(/^\?/, "").split("&").includes(FRAME_UNSAVED);
  useEffect(() => {
    if (shown && typeof window !== "undefined") {
      const url = new URL(window.location.href);
      url.searchParams.delete("pk_notice");
      window.history.replaceState(window.history.state, "", url.pathname + url.search + url.hash);
    }
  }, [shown]);
  return shown ? (
    <Alert tone="warning">
      <Message>{text(lang, "frame.unsaved")}</Message>
    </Alert>
  ) : null;
}
