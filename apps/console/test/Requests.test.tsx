// Requests for workflows (issue 290, ADR 0235): the inbox, the three
// decisions and the person's own requests.
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { RequestsPage } from "../src/Requests";
import { decide, readInbox, readMine, requestOf, type Inbox, type WorkflowRequest } from "../src/requestsApi";

afterEach(cleanup);

const RAW = {
  id: 4,
  title: "Eingangsrechnungen prüfen",
  description: "Jede Rechnung von Lieferanten.",
  app_ref: "purchase-app",
  origin: "Studio / Einkauf",
  state: "open",
  reason: null,
  workflow: null,
  created_at: "2026-12-30T08:00:00+00:00",
  decided_at: null,
  requested_by: "P-anna",
  requested_by_name: "Anna Berger",
  decided_by_name: "",
};

function row(extra: Record<string, unknown> = {}): WorkflowRequest {
  const read = requestOf({ ...RAW, ...extra });
  if (read === null) {
    throw new Error("fixture");
  }
  return read;
}

function answer(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

describe("the client", () => {
  it("reads a row and drops what is not one", () => {
    expect(row()).toMatchObject({ id: 4, appRef: "purchase-app", requestedBy: "Anna Berger", state: "open" });
    expect(requestOf({ ...RAW, state: "lost" })).toBeNull();
    expect(requestOf({ ...RAW, id: "4" })).toBeNull();
    expect(row({ workflow: { name: "invoice-in", title: "" } }).workflow).toEqual({ name: "invoice-in", title: "invoice-in" });
  });

  it("asks for the inbox and tells a refusal from a failure", async () => {
    const fetcher = vi.fn(async (_path: string) => answer(200, { requests: [RAW, { id: "x" }], open: 1 }));
    const got = await readInbox(true, fetcher);
    expect(fetcher.mock.calls[0]?.[0]).toBe("/api/v1/workflow-requests?state=all");
    expect(got.kind === "ok" && got.requests.length).toBe(1);
    expect((await readInbox(false, async () => answer(403, { code: "FLOW-ACCESS-NO-ROLE" }))).kind).toBe("refused");
    expect((await readInbox(false, async () => answer(500, {}))).kind).toBe("failed");
    expect(await readMine(async () => answer(200, { requests: [RAW] }))).toHaveLength(1);
  });

  it("sends a decision with its reason and a fresh key", async () => {
    const fetcher = vi.fn(async (_path: string, _init?: RequestInit) => answer(200, { id: 4, state: "declined" }));
    expect(await decide(4, "decline", { reason: "  Gibt es schon " }, "c", fetcher)).toEqual({ ok: true });
    const [path, init] = fetcher.mock.calls[0] ?? [];
    expect(path).toBe("/api/v1/workflow-requests/4/decision");
    expect(JSON.parse(String(init?.body))).toEqual({ decision: "decline", reason: "Gibt es schon" });
    expect(new Headers(init?.headers).get("Idempotency-Key")).not.toBe("");
    const closed = await decide(4, "accept", {}, "c", async () => answer(409, { code: "FLOW-REQUEST-CLOSED", title: "Bereits entschieden." }));
    expect(closed).toEqual({ ok: false, code: "FLOW-REQUEST-CLOSED", text: "Bereits entschieden." });
  });
});

function page(listed: Inbox, own: readonly WorkflowRequest[] = []) {
  const send = vi.fn(async () => ({ ok: true as const }));
  const inbox = vi.fn(async () => listed);
  render(
    <RequestsPage
      lang="de"
      csrf="c"
      inbox={inbox}
      mine={async () => own}
      workflows={async () => [{ workflow: "invoice-in", title: "Eingangsrechnungen" }]}
      send={send}
    />,
  );
  return { send, inbox };
}

describe("the page", () => {
  it("shows the inbox with the requester and accepts a request", async () => {
    const { send } = page({ kind: "ok", requests: [row()], open: 1 });
    const card = await screen.findByRole("article", { name: "Eingangsrechnungen prüfen" });
    expect(within(card).getByText("Anna Berger")).toBeTruthy();
    expect(within(card).getByText("Studio / Einkauf")).toBeTruthy();
    await act(async () => {
      fireEvent.click(within(card).getByRole("button", { name: "Annehmen" }));
    });
    expect(send).toHaveBeenCalledWith(4, "accept", {}, "c");
    expect(await screen.findByText("Anfrage „Eingangsrechnungen prüfen“ angenommen.")).toBeTruthy();
  });

  it("declines only with a reason", async () => {
    const { send } = page({ kind: "ok", requests: [row()], open: 1 });
    const card = await screen.findByRole("article", { name: "Eingangsrechnungen prüfen" });
    fireEvent.click(within(card).getByRole("button", { name: "Ablehnen" }));
    const dialog = await screen.findByTestId("request-dialog");
    await act(async () => {
      fireEvent.click(within(dialog).getByRole("button", { name: "Ablehnen" }));
    });
    expect(within(dialog).getByText("Bitte eine Begründung angeben.")).toBeTruthy();
    expect(send).not.toHaveBeenCalled();
    fireEvent.change(within(dialog).getByLabelText("Begründung"), { target: { value: "Gibt es schon" } });
    await act(async () => {
      fireEvent.click(within(dialog).getByRole("button", { name: "Ablehnen" }));
    });
    expect(send).toHaveBeenCalledWith(4, "decline", { reason: "Gibt es schon" }, "c");
  });

  it("links a workflow chosen from the library", async () => {
    const { send } = page({ kind: "ok", requests: [row({ state: "accepted" })], open: 0 });
    const card = await screen.findByRole("article", { name: "Eingangsrechnungen prüfen" });
    expect(within(card).queryByRole("button", { name: "Annehmen" })).toBeNull();
    fireEvent.click(within(card).getByRole("button", { name: "Ablauf verknüpfen" }));
    const dialog = await screen.findByTestId("request-dialog");
    const select = await within(dialog).findByLabelText("Ablauf");
    fireEvent.change(select, { target: { value: "invoice-in" } });
    await act(async () => {
      fireEvent.click(within(dialog).getByRole("button", { name: "Ablauf verknüpfen" }));
    });
    expect(send).toHaveBeenCalledWith(4, "link", { workflow: "invoice-in", reason: "" }, "c");
  });

  it("shows a person who does not build workflows her own requests only", async () => {
    page({ kind: "refused" }, [row({ state: "declined", reason: "Gibt es schon", decided_at: "2026-12-30T09:00:00+00:00" })]);
    const card = await screen.findByRole("article", { name: "Eingangsrechnungen prüfen" });
    expect(within(card).getByText("Abgelehnt")).toBeTruthy();
    expect(within(card).getByText("Gibt es schon")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Eingegangene Anfragen" })).toBeNull();
    expect(within(card).queryByRole("button")).toBeNull();
  });
});
