import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { keepDraft, readDraft } from "../src/formDraft";
import { FormPage, FormsPage } from "../src/Forms";
import { ApprovalPage, ReauthPage, readTaskList, TasksPage } from "../src/Tasks";

afterEach(cleanup);

type Route = { status: number; body: unknown };

/** A stand-in for flow-api: answers per method and path; records every call. */
function api(routes: Record<string, Route>) {
  const calls: { method: string; path: string; init?: RequestInit | undefined }[] = [];
  const fetcher = vi.fn(async (path: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    calls.push({ method, path, init });
    const route = routes[`${method} ${path}`];
    if (route === undefined) {
      return new Response("{}", { status: 404 });
    }
    return new Response(JSON.stringify(route.body), { status: route.status });
  });
  return { fetcher, calls };
}

const LIST = {
  count: 3,
  hints: ["Studio ist gerade nicht erreichbar. Aufgaben aus Studio sind gerade nicht abrufbar."],
  tasks: [
    { id: "data:1", source: "data", source_label: "Data", kind: "kpi_review", title: "Kennzahl prüfen", due_at: "2026-12-01T09:00:00+00:00", link: "https://data.example.test/kpis/1" },
    { id: "flow:approval:7", source: "flow", source_label: "Flow", kind: "run_approval", title: "Freigabe im Ablauf „purchase“", due_at: null, link: "/tasks/approvals/7" },
    { id: "flow:x", source: "flow", source_label: "Flow", kind: "run_form", title: "Formular", link: "javascript:alert(1)" },
    { id: 3, title: "kaputt" },
  ],
};

describe("Meine Aufgaben", () => {
  it("shows the one list with its count, the module and the hint of a source that is down", async () => {
    const { fetcher } = api({ "GET /auth/tasks": { status: 200, body: LIST } });
    render(<TasksPage lang="de" fetcher={fetcher} />);
    // The frame names the page "Meine Aufgaben"; the page itself has no second heading (FLOW-051).
    expect(await screen.findByText("3 offen")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: /Meine Aufgaben/ })).toBeNull();
    expect(screen.getByRole("status").textContent).toContain("Studio ist gerade nicht erreichbar.");
    const flow = screen.getByRole("link", { name: "Freigabe im Ablauf „purchase“" });
    expect(flow.getAttribute("href")).toBe("/tasks/approvals/7");
    expect(screen.getByRole("link", { name: "Kennzahl prüfen" }).getAttribute("href")).toBe("https://data.example.test/kpis/1");
    expect(screen.getByText("Formular").closest("a")).toBeNull(); // no script address is followed
    expect(screen.getAllByText(/aus (Flow|Data)/)).toHaveLength(3);
    expect(screen.getByText("Formular ausfüllen")).toBeTruthy();
    expect(screen.getAllByText("ohne Fälligkeit")).toHaveLength(2);
    expect(document.querySelector("time")?.getAttribute("datetime")).toMatch(/^2026-12-01T/);
  });

  it("says when there is nothing to do and when the list cannot be read", async () => {
    const empty = api({ "GET /auth/tasks": { status: 200, body: { count: 0, hints: [], tasks: [] } } });
    render(<TasksPage lang="de" fetcher={empty.fetcher} />);
    expect(await screen.findByText("Sie haben keine offenen Aufgaben.")).toBeTruthy();
    cleanup();
    const down = api({});
    render(<TasksPage lang="en" fetcher={down.fetcher} />);
    expect((await screen.findByRole("alert")).textContent).toBe("Your tasks cannot be retrieved right now.");
  });

  it("reads only well-formed rows", () => {
    const list = readTaskList(LIST);
    expect(list.tasks.map((t) => t.id)).toEqual(["data:1", "flow:approval:7", "flow:x"]);
    expect(list.tasks[2]?.link).toBeNull();
    expect(readTaskList({}).count).toBe(0);
  });
});

const APPROVAL = {
  task: 7,
  run_id: 42,
  workflow: "purchase",
  title: "Bestellung freigeben",
  outcomes: ["approved", "rejected"],
  due_at: "2026-12-02T09:00:00+00:00",
  parameter_hash: "sha256:abc",
  parameters: { form: { schema: { type: "object", required: ["cost_centre"], properties: { cost_centre: { type: "string", title: "Kostenstelle" } } } } },
};

// A decision asks flow-api for the decision scope for this one call (SE-48 b,
// ADR 0147): the page sends what is decided to `/auth/decision`, follows the
// sign-in address flow-api answers and, back on the page, reads the result
// once by its id. The session token never carries the scope.
const REDIRECT = "https://issuer.example.test/authorize?client_id=flow-console&scope=openid+aud-flow+flow%3Aapproval.decide";

/** The page after flow-api decided: the result of `decision=r-1` and the approval. */
function returned(result: Route, approval: unknown = { ...APPROVAL, parameters: {} }) {
  return api({
    "GET /api/v1/approvals/7": { status: 200, body: approval },
    "GET /auth/decision/r-1": result,
  });
}

describe("an approval with a form step", () => {
  it("is asked for by Ben with the form values, the session token and one key", async () => {
    const { fetcher, calls } = api({
      "GET /api/v1/approvals/7": { status: 200, body: APPROVAL },
      "POST /auth/decision": { status: 200, body: { redirect: REDIRECT } },
    });
    const go = vi.fn();
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} go={go} />);
    const approve = await screen.findByRole("button", { name: "Genehmigen" });
    expect(approve.getAttribute("data-pk-variant")).toBe("primary");
    expect(screen.getByRole("button", { name: "Ablehnen" }).className).toBe("pk-btn");
    expect(screen.getByRole("button", { name: "Ablehnen" }).getAttribute("data-pk-variant")).toBe("secondary");
    fireEvent.click(approve);
    expect(await screen.findByText("Bitte füllen Sie „Kostenstelle“ aus.")).toBeTruthy();
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);
    fireEvent.change(screen.getByLabelText(/Kostenstelle/), { target: { value: "4711" } });
    fireEvent.click(approve);
    await act(async () => {});
    expect(go).toHaveBeenCalledWith(REDIRECT);
    // While the browser leaves for the sign-in, nothing is sent twice.
    expect(approve.hasAttribute("disabled")).toBe(true);
    const posts = calls.filter((c) => c.method === "POST");
    expect(posts.map((c) => c.path)).toEqual(["/auth/decision"]);
    const headers = posts[0]?.init?.headers as Record<string, string>;
    expect(headers["X-Flow-CSRF"]).toBe("tok");
    expect(headers["Idempotency-Key"]).toMatch(/^[0-9a-f-]{36}$/);
    expect(headers["Accept-Language"]).toBe("de");
    expect(JSON.parse(String(posts[0]?.init?.body))).toEqual({
      task: 7,
      outcome: "approved",
      parameter_hash: "sha256:abc",
      form: { cost_centre: "4711" },
    });
  });

  it("says who decided and when once the task is decided, and offers no decision", async () => {
    const { fetcher } = api({
      "GET /api/v1/approvals/7": {
        status: 200,
        body: { ...APPROVAL, state: "decided", parameters: null, decision: "approved", decided_at: "2026-12-24T20:15:00Z", decided_by: ["Ben Becker"] },
      },
    });
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} go={vi.fn()} />);
    expect(await screen.findByText(/^Bereits entschieden: genehmigt von Ben Becker am /)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Genehmigen" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Ablehnen" })).toBeNull();
  });

  it("names the editor's spelling of a decision in words too", async () => {
    const { fetcher } = api({
      "GET /api/v1/approvals/7": {
        status: 200,
        body: { ...APPROVAL, state: "decided", parameters: null, decision: "reject", decided_at: "2026-12-24T20:15:00Z", decided_by: [] },
      },
    });
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} go={vi.fn()} />);
    expect(await screen.findByText(/^Bereits entschieden: abgelehnt am /)).toBeTruthy();
  });

  it("says a task is no longer open when its run moved on", async () => {
    const { fetcher } = api({ "GET /api/v1/approvals/7": { status: 200, body: { ...APPROVAL, state: "cancelled", parameters: null } } });
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} go={vi.fn()} />);
    expect(await screen.findByText(/^Diese Freigabe ist nicht mehr offen\./)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Genehmigen" })).toBeNull();
  });

  it("says done once back from the sign-in and reads the result only once", async () => {
    const { fetcher, calls } = returned({ status: 200, body: { task: 7, status: 200, body: { decided: true } } });
    const forget = vi.fn();
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} decision="r-1" forget={forget} />);
    expect(await screen.findByText("Erledigt. Der Lauf geht weiter.")).toBeTruthy();
    expect(calls.filter((c) => c.path === "/auth/decision/r-1")).toHaveLength(1);
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);
    expect(forget).toHaveBeenCalledTimes(1);
  });

  it("reads as the workflow's title when the step has no name of its own", async () => {
    const { fetcher } = api({
      "GET /api/v1/approvals/7": { status: 200, body: { ...APPROVAL, title: "purchase", workflow_title: "Bestellung", parameters: {} } },
    });
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} />);
    expect(await screen.findByRole("heading", { name: "Bestellung" })).toBeTruthy();
  });

  it("says who started the run and since when the approval waits", async () => {
    const { fetcher } = api({
      "GET /api/v1/approvals/7": { status: 200, body: { ...APPROVAL, parameters: {}, started_by_name: "Anna Albrecht", since: "2026-12-01T09:00:00+00:00" } },
    });
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} />);
    expect(await screen.findByText("Anna Albrecht")).toBeTruthy();
    expect(screen.getByText("Gestartet von")).toBeTruthy();
    expect(screen.getByText("Wartet seit")).toBeTruthy();
  });

  it("leaves both out where flow-api names neither", async () => {
    const { fetcher } = api({ "GET /api/v1/approvals/7": { status: 200, body: { ...APPROVAL, parameters: {}, started_by_name: "" } } });
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} />);
    expect(await screen.findByRole("button", { name: "Genehmigen" })).toBeTruthy();
    expect(screen.queryByText("Gestartet von")).toBeNull();
    expect(screen.queryByText("Wartet seit")).toBeNull();
  });

  it("ignores a result id that is not one", async () => {
    const { fetcher, calls } = returned({ status: 200, body: { task: 7, status: 200, body: {} } });
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} decision="../x" forget={vi.fn()} />);
    expect(await screen.findByRole("button", { name: "Genehmigen" })).toBeTruthy();
    expect(calls.some((c) => c.path.startsWith("/auth/decision"))).toBe(false);
  });

  it("shows the approval again when the result is gone", async () => {
    const { fetcher } = returned({ status: 404, body: {} });
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} decision="r-1" forget={vi.fn()} />);
    expect(await screen.findByRole("button", { name: "Genehmigen" })).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("is not shown to a person who is not assigned", async () => {
    const { fetcher } = api({ "GET /api/v1/approvals/7": { status: 403, body: { code: "FLOW-APPROVAL-NOT-ASSIGNED" } } });
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} />);
    expect((await screen.findByRole("alert")).textContent).toBe(
      "Diese Seite gibt es nicht, oder Sie dürfen sie nicht sehen.",
    );
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("shows the refusal of flow-api in its words", async () => {
    const { fetcher } = returned({
      status: 200,
      body: { task: 7, status: 409, body: { code: "FLOW-APPROVAL-ALREADY-DECIDED", title: "Bereits entschieden.", cause: "", next: "" } },
    });
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} decision="r-1" forget={vi.fn()} />);
    expect((await screen.findByRole("alert")).textContent).toBe("Bereits entschieden.");
  });

  it("marks the fields flow-api refused", async () => {
    const { fetcher } = returned(
      {
        status: 200,
        body: {
          task: 7,
          status: 400,
          body: { code: "FLOW-API-INVALID-REQUEST", title: "Die Eingabe passt nicht.", errors: [{ field: "cost_centre", rule: "required" }] },
        },
      },
      APPROVAL,
    );
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} decision="r-1" forget={vi.fn()} />);
    expect(await screen.findByText("Bitte füllen Sie „Kostenstelle“ aus.")).toBeTruthy();
  });

  // A refused decision is said with the catalogue's text, cause and next
  // action on the page the person sees; only "not assigned" is "not found".
  const SCOPE_REQUIRED = {
    status: 403,
    code: "FLOW-APPROVAL-SCOPE-REQUIRED",
    title: "Freigaben entscheiden Sie in Flow oder mit einem Token, das dafür ausgestellt ist.",
    cause: "Dem Token fehlt die Berechtigung flow:approval.decide.",
    next: "Öffnen Sie die Aufgabe in Flow und melden Sie sich dort an.",
    detail: "scope missing",
  };

  it("says a decision refused for a missing scope in the catalogue's words", async () => {
    const { fetcher, calls } = returned({ status: 200, body: { task: 7, status: 403, body: SCOPE_REQUIRED } });
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} decision="r-1" forget={vi.fn()} />);
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain(SCOPE_REQUIRED.title);
    expect(alert.textContent).toContain(SCOPE_REQUIRED.cause);
    expect(alert.textContent).toContain(SCOPE_REQUIRED.next);
    expect(alert.textContent).not.toContain("Diese Seite gibt es nicht");
    expect(alert.textContent).not.toContain("scope missing"); // no technical detail
    // The page stays: the person sees what was asked and can try again.
    expect(await screen.findByRole("heading", { name: "Bestellung freigeben" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Genehmigen" })).toBeTruthy();
    const read = calls.find((c) => c.path === "/auth/decision/r-1")?.init?.headers as Record<string, string>;
    expect(read["Accept-Language"]).toBe("de");
  });

  it("says a four-eyes refusal in the catalogue's words", async () => {
    const { fetcher } = returned({
      status: 200,
      body: {
        task: 7,
        status: 403,
        body: { code: "FLOW-APPROVAL-SELF", title: "You do not approve your own run.", cause: "", next: "Ask another assigned person." },
      },
    });
    render(<ApprovalPage lang="en" taskId="7" csrf="tok" fetcher={fetcher} decision="r-1" forget={vi.fn()} />);
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toBe("You do not approve your own run.Ask another assigned person.");
  });

  it("treats a decision on an approval no longer assigned as not found", async () => {
    const { fetcher } = returned({
      status: 200,
      body: {
        task: 7,
        status: 403,
        body: { code: "FLOW-APPROVAL-NOT-ASSIGNED", title: "Diese Freigabe ist Ihnen nicht zugewiesen.", cause: "", next: "" },
      },
    });
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} decision="r-1" forget={vi.fn()} />);
    expect((await screen.findByRole("alert")).textContent).toBe(
      "Diese Seite gibt es nicht, oder Sie dürfen sie nicht sehen.",
    );
  });

  it("names a refused request, one without a catalogue text and an unreachable flow-api", async () => {
    const refused = api({
      "GET /api/v1/approvals/7": { status: 200, body: { ...APPROVAL, parameters: {} } },
      "POST /auth/decision": { status: 403, body: { code: "FLOW-API-FORBIDDEN", title: "Kein Zugriff.", cause: "", next: "" } },
    });
    const go = vi.fn();
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={refused.fetcher} go={go} />);
    fireEvent.click(await screen.findByRole("button", { name: "Genehmigen" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Kein Zugriff.");
    expect(go).not.toHaveBeenCalled();
    cleanup();
    const bare = returned({ status: 200, body: { task: 7, status: 403, body: {} } });
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={bare.fetcher} decision="r-1" forget={vi.fn()} />);
    expect((await screen.findByRole("alert")).textContent).toBe("Die Entscheidung wurde nicht angenommen.");
    cleanup();
    const down = api({ "GET /api/v1/approvals/7": { status: 200, body: { ...APPROVAL, parameters: {} } } });
    down.fetcher.mockImplementation(async (path: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        throw new TypeError("network");
      }
      return new Response(JSON.stringify({ ...APPROVAL, parameters: {} }), { status: 200 });
    });
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={down.fetcher} go={go} />);
    fireEvent.click(await screen.findByRole("button", { name: "Genehmigen" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Flow ist gerade nicht erreichbar.");
    // An answer without a sign-in address leaves the page where it is.
    cleanup();
    const odd = api({
      "GET /api/v1/approvals/7": { status: 200, body: { ...APPROVAL, parameters: {} } },
      "POST /auth/decision": { status: 200, body: { redirect: "javascript:alert(1)" } },
    });
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={odd.fetcher} go={go} />);
    fireEvent.click(await screen.findByRole("button", { name: "Genehmigen" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Flow ist gerade nicht erreichbar.");
    expect(go).not.toHaveBeenCalled();
  });
});


describe("the comment of a decision and an escalated approval (FLO-09-A1, A4)", () => {
  const plain = { ...APPROVAL, parameters: {} };

  it("sends the comment with an approval, trimmed", async () => {
    const { fetcher, calls } = api({
      "GET /api/v1/approvals/7": { status: 200, body: plain },
      "POST /auth/decision": { status: 200, body: { redirect: REDIRECT } },
    });
    const go = vi.fn();
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} go={go} />);
    const comment = await screen.findByLabelText("Kommentar (Pflicht bei Ablehnung)");
    expect(comment.getAttribute("maxlength")).toBe("1000");
    fireEvent.change(comment, { target: { value: "  Passt so, bitte bestellen. " } });
    fireEvent.click(screen.getByRole("button", { name: "Genehmigen" }));
    await act(async () => {});
    expect(go).toHaveBeenCalledWith(REDIRECT);
    const post = calls.find((c) => c.method === "POST");
    expect(JSON.parse(String(post?.init?.body))).toEqual({
      task: 7,
      outcome: "approved",
      parameter_hash: "sha256:abc",
      comment: "Passt so, bitte bestellen.",
    });
  });

  it("asks for a comment before a rejection is sent", async () => {
    const { fetcher, calls } = api({
      "GET /api/v1/approvals/7": { status: 200, body: plain },
      "POST /auth/decision": { status: 200, body: { redirect: REDIRECT } },
    });
    const go = vi.fn();
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} go={go} />);
    fireEvent.click(await screen.findByRole("button", { name: "Ablehnen" }));
    expect(await screen.findByText("Bitte begründen Sie die Ablehnung im Kommentar.")).toBeTruthy();
    const comment = screen.getByLabelText("Kommentar (Pflicht bei Ablehnung)");
    expect(comment.getAttribute("aria-invalid")).toBe("true");
    expect(comment.getAttribute("aria-describedby")).toBe("approval-comment-error");
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);
    fireEvent.change(comment, { target: { value: "Kostenstelle falsch" } });
    fireEvent.click(screen.getByRole("button", { name: "Ablehnen" }));
    await act(async () => {});
    const post = calls.find((c) => c.method === "POST");
    expect(JSON.parse(String(post?.init?.body))).toMatchObject({ outcome: "rejected", comment: "Kostenstelle falsch" });
  });

  it("says escalated and names the original due date", async () => {
    const { fetcher } = api({ "GET /api/v1/approvals/7": { status: 200, body: { ...plain, escalated: true } } });
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={fetcher} />);
    expect(await screen.findByText("Eskaliert")).toBeTruthy();
    const due = screen.getByText("Ursprünglich fällig");
    expect(due.parentElement?.querySelector("time")?.getAttribute("dateTime")).toMatch(/^2026-12-02T/);
    cleanup();
    const usual = api({ "GET /api/v1/approvals/7": { status: 200, body: plain } });
    render(<ApprovalPage lang="de" taskId="7" csrf="tok" fetcher={usual.fetcher} />);
    await screen.findByRole("button", { name: "Genehmigen" });
    expect(screen.queryByText("Eskaliert")).toBeNull();
    expect(screen.getByText("Fällig")).toBeTruthy();
  });

  it("lists an escalated task with its label and due date", async () => {
    const escalated = {
      count: 1,
      hints: [],
      tasks: [{ id: "flow:approval:7", source: "flow", source_label: "Flow", kind: "run_approval", title: "Eskaliert: Freigabe im Ablauf „purchase“", due_at: "2026-12-02T09:00:00+00:00", link: "/tasks/approvals/7" }],
    };
    const { fetcher } = api({ "GET /auth/tasks": { status: 200, body: escalated } });
    render(<TasksPage lang="de" fetcher={fetcher} />);
    expect(await screen.findByRole("link", { name: "Eskaliert: Freigabe im Ablauf „purchase“" })).toBeTruthy();
    expect(document.querySelector("time")?.getAttribute("datetime")).toMatch(/^2026-12-02T/);
  });
});

describe("a run that waits for a new sign-in", () => {
  it("continues with the person's sign-in", async () => {
    const { fetcher, calls } = api({ "POST /api/v1/runs/42/reauth": { status: 200, body: {} } });
    render(<ReauthPage lang="de" runId="42" csrf="tok" fetcher={fetcher} />);
    fireEvent.click(screen.getByRole("button", { name: "Anmelden und fortsetzen" }));
    expect(await screen.findByText("Erledigt. Der Lauf geht weiter.")).toBeTruthy();
    expect(calls[0]?.method).toBe("POST");
  });

  it("sends a person without a valid session to the sign-in first", async () => {
    const { fetcher } = api({ "POST /api/v1/runs/42/reauth": { status: 401, body: {} } });
    const go = vi.fn();
    render(<ReauthPage lang="de" runId="42" csrf="tok" fetcher={fetcher} go={go} />);
    fireEvent.click(screen.getByRole("button", { name: "Anmelden und fortsetzen" }));
    await act(async () => {});
    expect(go).toHaveBeenCalledWith("/auth/login?return_to=%2Ftasks%2Fruns%2F42");
  });

  it("names a refusal", async () => {
    const { fetcher } = api({ "POST /api/v1/runs/42/reauth": { status: 403, body: {} } });
    render(<ReauthPage lang="en" runId="42" csrf="tok" fetcher={fetcher} />);
    fireEvent.click(screen.getByRole("button", { name: "Sign in and continue" }));
    expect((await screen.findByRole("alert")).textContent).toBe("This page does not exist, or you may not see it.");
  });

  it("names any other refusal by its own words (issue 268)", async () => {
    const { fetcher } = api({ "POST /api/v1/runs/42/reauth": { status: 409, body: { title: "Der Lauf wartet nicht mehr.", next: "Laden Sie die Seite neu." } } });
    render(<ReauthPage lang="de" runId="42" csrf="tok" fetcher={fetcher} />);
    fireEvent.click(screen.getByRole("button", { name: "Anmelden und fortsetzen" }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Der Lauf wartet nicht mehr.");
    expect(alert.textContent).toContain("Laden Sie die Seite neu.");
    expect(alert.textContent).not.toContain("Diese Seite gibt es nicht");
  });
});

const FORMS = {
  forms: [
    {
      workflow: "travel-request",
      title: "Reise beantragen",
      description: "Für Dienstreisen",
      fields: [
        { name: "subject", label: "Betreff", kind: "text", required: true },
        { name: "amount", label: "Betrag", kind: "number", required: true, min: 1, max: 5000 },
        { name: "day", label: "Datum", kind: "date", required: false },
        { name: "kind", label: "Art", kind: "choice", required: false, options: ["travel", "training"] },
        { name: "urgent", label: "Eilig", kind: "boolean", required: false },
      ],
    },
    { workflow: "../bad", title: "x", fields: [] },
  ],
};

describe("built-in forms", () => {
  it("lists the forms a person may fill in", async () => {
    const { fetcher } = api({ "GET /api/v1/forms": { status: 200, body: FORMS } });
    render(<FormsPage lang="de" fetcher={fetcher} />);
    const link = await screen.findByRole("link", { name: "Reise beantragen" });
    expect(link.getAttribute("href")).toBe("/forms/travel-request");
    expect(screen.getAllByRole("link")).toHaveLength(1);
  });

  it("checks in the browser, shows the server's field errors and sends once", async () => {
    const { fetcher, calls } = api({
      "GET /api/v1/forms": { status: 200, body: FORMS },
      "POST /api/v1/forms/travel-request/submissions": {
        status: 422,
        body: { code: "FLOW-FORM-INVALID", errors: [{ field: "amount", rule: "range", min: 1, max: 5000 }] },
      },
    });
    render(<FormPage lang="de" name="travel-request" csrf="tok" fetcher={fetcher} />);
    const send = await screen.findByRole("button", { name: "Senden" });
    fireEvent.click(send);
    expect(await screen.findByText("Bitte füllen Sie „Betreff“ aus.")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("Ihre Eingaben sind erhalten.");
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);

    fireEvent.change(screen.getByLabelText(/Betreff/), { target: { value: "Messe" } });
    fireEvent.change(screen.getByLabelText(/Betrag/), { target: { value: "120" } });
    fireEvent.change(screen.getByLabelText(/Art/), { target: { value: "travel" } });
    fireEvent.click(screen.getByLabelText(/Eilig/));
    fireEvent.click(send);
    expect(await screen.findByText("„Betrag“ muss zwischen 1 und 5000 liegen.")).toBeTruthy();
    expect(screen.getByLabelText(/Betreff/).getAttribute("value")).toBe("Messe"); // entries are kept
    const post = calls.find((c) => c.method === "POST");
    expect(JSON.parse(String(post?.init?.body))).toEqual({
      input: { subject: "Messe", amount: 120, kind: "travel", urgent: true },
    });
  });

  it("says sent and where the run is", async () => {
    const { fetcher } = api({
      "GET /api/v1/forms": { status: 200, body: FORMS },
      "POST /api/v1/forms/travel-request/submissions": { status: 201, body: { run_id: 5 } },
    });
    render(<FormPage lang="de" name="travel-request" csrf="tok" fetcher={fetcher} />);
    fireEvent.change(await screen.findByLabelText(/Betreff/), { target: { value: "Messe" } });
    fireEvent.change(screen.getByLabelText(/Betrag/), { target: { value: "120" } });
    fireEvent.click(screen.getByRole("button", { name: "Senden" }));
    expect((await screen.findByRole("status")).textContent).toContain("Gesendet.");
  });

  it("starts a workflow started by hand over POST /runs", async () => {
    const manual = { forms: FORMS.forms.map((f) => ({ ...f, start: "manual" })) };
    const { fetcher, calls } = api({
      "GET /api/v1/forms": { status: 200, body: manual },
      "POST /api/v1/runs": { status: 201, body: { run_id: 9 } },
    });
    render(<FormPage lang="de" name="travel-request" csrf="tok" fetcher={fetcher} />);
    fireEvent.change(await screen.findByLabelText(/Betreff/), { target: { value: "Messe" } });
    fireEvent.change(screen.getByLabelText(/Betrag/), { target: { value: "120" } });
    fireEvent.click(screen.getByRole("button", { name: "Senden" }));
    expect((await screen.findByRole("status")).textContent).toContain("Gesendet.");
    const post = calls.find((c) => c.method === "POST");
    expect(post?.path).toBe("/api/v1/runs");
    expect(JSON.parse(String(post?.init?.body))).toEqual({ workflow: "travel-request", input: { subject: "Messe", amount: 120 } });
  });

  it("points a missing delegation to the grant page (FLOW-108)", async () => {
    const { fetcher } = api({
      "GET /api/v1/forms": { status: 200, body: FORMS },
      "POST /api/v1/forms/travel-request/submissions": { status: 409, body: { code: "FLOW-DELEGATION-REQUIRED" } },
    });
    render(<FormPage lang="de" name="travel-request" csrf="tok" fetcher={fetcher} />);
    fireEvent.change(await screen.findByLabelText(/Betreff/), { target: { value: "Messe" } });
    fireEvent.change(screen.getByLabelText(/Betrag/), { target: { value: "120" } });
    fireEvent.click(screen.getByRole("button", { name: "Senden" }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("„Vollmacht für Ihre Abläufe“");
    expect(alert.textContent).not.toContain("Diese Seite gibt es nicht");
    const link = screen.getByRole("link", { name: "Vollmacht erteilen" });
    expect(link.getAttribute("href")).toBe("/delegation");
    // The entries stay for the second try after the grant.
    expect(screen.getByLabelText(/Betreff/).getAttribute("value")).toBe("Messe");
  });

  it("keeps the old text for a refused send that is not a missing delegation", async () => {
    const { fetcher } = api({ "GET /api/v1/forms": { status: 200, body: FORMS } });
    render(<FormPage lang="de" name="travel-request" csrf="tok" fetcher={fetcher} />);
    fireEvent.change(await screen.findByLabelText(/Betreff/), { target: { value: "Messe" } });
    fireEvent.change(screen.getByLabelText(/Betrag/), { target: { value: "120" } });
    fireEvent.click(screen.getByRole("button", { name: "Senden" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Diese Seite gibt es nicht, oder Sie dürfen sie nicht sehen.");
    expect(screen.queryByRole("link", { name: "Vollmacht erteilen" })).toBeNull();
  });

  const fill = async () => {
    fireEvent.change(await screen.findByLabelText(/Betreff/), { target: { value: "Messe" } });
    fireEvent.change(screen.getByLabelText(/Betrag/), { target: { value: "120" } });
    fireEvent.click(screen.getByRole("button", { name: "Senden" }));
  };
  const SEND = "POST /api/v1/forms/travel-request/submissions";

  it("asks for a new sign-in and starts one run with the entries as they were (issue 268)", async () => {
    const out = api({ "GET /api/v1/forms": { status: 200, body: FORMS }, [SEND]: { status: 401, body: { code: "FLOW-API-UNAUTHENTICATED", title: "Nicht angemeldet.", next: "Token mitsenden." } } });
    const go = vi.fn();
    render(<FormPage lang="de" name="travel-request" csrf="old" person="anna" fetcher={out.fetcher} go={go} />);
    await fill();
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Ihre Anmeldung ist abgelaufen.");
    expect(alert.textContent).toContain("Ihre Eingaben sind erhalten.");
    expect(alert.textContent).not.toContain("Diese Seite gibt es nicht");
    expect(alert.textContent).not.toContain("Token"); // the words for a client of the API
    fireEvent.click(screen.getByRole("button", { name: "Erneut anmelden" }));
    expect(go).toHaveBeenCalledWith(expect.stringMatching(/^\/auth\/login\?return_to=/));
    cleanup(); // the sign-in leaves the page

    const back = api({ "GET /api/v1/forms": { status: 200, body: FORMS }, [SEND]: { status: 201, body: { run_id: 5 } } });
    render(<FormPage lang="de" name="travel-request" csrf="new" person="anna" fetcher={back.fetcher} />);
    expect((await screen.findByLabelText(/Betreff/)).getAttribute("value")).toBe("Messe");
    expect(screen.getByRole("status").textContent).toContain("Ihre Eingaben sind wieder da.");
    expect(back.calls.filter((c) => c.method === "POST")).toHaveLength(0); // nothing is sent by itself
    fireEvent.click(screen.getByRole("button", { name: "Senden" }));
    expect(await screen.findByText(/Gesendet\./)).toBeTruthy();
    // One key for both sends: flow-api starts one run for it.
    const key = (calls: typeof out.calls) => new Headers(calls.find((c) => c.method === "POST")?.init?.headers).get("idempotency-key");
    expect(key(out.calls)).toMatch(/^[0-9a-f-]{36}$/);
    expect(key(back.calls)).toBe(key(out.calls));
    expect(window.sessionStorage).toHaveLength(0);
  });

  it("takes a sign-in in another tab for what it is", async () => {
    const { fetcher } = api({ "GET /api/v1/forms": { status: 200, body: FORMS }, [SEND]: { status: 403, body: { code: "FLOW-API-FORBIDDEN", detail: "csrf or origin" } } });
    render(<FormPage lang="de" name="travel-request" csrf="old" person="anna" fetcher={fetcher} go={vi.fn()} />);
    await fill();
    expect(await screen.findByRole("button", { name: "Erneut anmelden" })).toBeTruthy();
  });

  it("shows kept entries to nobody else and keeps no secret one", async () => {
    const fields = [
      { name: "subject", label: "Betreff", kind: "text" as const, required: true },
      { name: "pin", label: "PIN", kind: "text" as const, required: true, secret: true },
    ];
    const key = crypto.randomUUID();
    keepDraft("travel-request", "anna", fields, { subject: "Messe", pin: "s3cret" }, key);
    expect(JSON.stringify({ ...window.sessionStorage })).not.toContain("s3cret");
    expect(readDraft("travel-request", "anna")).toEqual({ key, values: { subject: "Messe" }, secretsGone: true });
    const { fetcher } = api({ "GET /api/v1/forms": { status: 200, body: FORMS } });
    render(<FormPage lang="de" name="travel-request" csrf="tok" person="ben" fetcher={fetcher} />);
    expect((await screen.findByLabelText(/Betreff/)).getAttribute("value")).toBe("");
    expect(window.sessionStorage).toHaveLength(0); // gone for Anna, too
  });

  it.each([
    [409, { code: "FLOW-API-HALTED", title: "Flow ist angehalten.", next: "Warten Sie." }, ["Flow ist angehalten.", "Warten Sie.", "FLOW-API-HALTED"]],
    [429, {}, ["Im Moment gehen zu viele Anfragen ein.", "höchstens ein Lauf"]],
    [503, {}, ["nicht erreichbar", "höchstens ein Lauf"]],
    [409, {}, ["Das Formular wurde nicht angenommen."]],
  ])("names a refusal with status %i by its own words", async (status, body, words) => {
    const { fetcher } = api({ "GET /api/v1/forms": { status: 200, body: FORMS }, [SEND]: { status, body } });
    render(<FormPage lang="de" name="travel-request" csrf="tok" fetcher={fetcher} />);
    await fill();
    const alert = await screen.findByRole("alert");
    for (const word of words) {
      expect(alert.textContent).toContain(word);
    }
    expect(alert.textContent).toContain("Ihre Eingaben sind erhalten.");
    expect(alert.textContent).not.toContain("Diese Seite gibt es nicht");
    expect(screen.queryByRole("button", { name: "Erneut anmelden" })).toBeNull();
    expect(screen.getByLabelText(/Betreff/).getAttribute("value")).toBe("Messe");
  });

  it("says why the forms could not be read", async () => {
    const down = vi.fn(async () => Promise.reject(new Error("down")));
    render(<FormPage lang="de" name="travel-request" csrf="tok" fetcher={down} />);
    expect((await screen.findByRole("alert")).textContent).toContain("nicht erreichbar");
    cleanup();
    const { fetcher } = api({ "GET /api/v1/forms": { status: 401, body: {} } });
    render(<FormPage lang="de" name="travel-request" csrf="tok" fetcher={fetcher} go={vi.fn()} />);
    expect(await screen.findByRole("button", { name: "Erneut anmelden" })).toBeTruthy();
  });

  it("answers a form that is not shared like one that does not exist", async () => {
    const { fetcher } = api({ "GET /api/v1/forms": { status: 200, body: { forms: [] } } });
    render(<FormPage lang="de" name="travel-request" csrf="tok" fetcher={fetcher} />);
    expect((await screen.findByRole("alert")).textContent).toBe(
      "Diese Seite gibt es nicht, oder Sie dürfen sie nicht sehen.",
    );
  });
});

describe("routes of the console", () => {
  it("opens the task list at /tasks once signed in", async () => {
    const fetched = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ count: 0, hints: [], tasks: [] }), { status: 200 }),
    );
    render(
      <App lang="de" path="/tasks" go={vi.fn()} read={async () => ({ kind: "signed-in", name: "Ben", roles: [], csrf: "c" })} />,
    );
    expect(await screen.findByText("Sie haben keine offenen Aufgaben.")).toBeTruthy();
    expect(fetched).toHaveBeenCalledWith("/auth/tasks", expect.anything());
    fetched.mockRestore();
  });
});
