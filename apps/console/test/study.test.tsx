// The five most asked changes of the study with 100 persons (#66).
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { auditQuery } from "../src/adminApi";
import { approvalOf, byDue, isOverdue, TasksPage, type TaskRow } from "../src/Tasks";
import { Terms } from "../src/Start";

afterEach(cleanup);

const NOW = new Date("2026-12-18T10:00:00Z");

function task(id: string, dueAt: string | null, extra: Partial<TaskRow> = {}): TaskRow {
  return { id, source: "flow", sourceLabel: "Flow", kind: "", title: id, subject: null, dueAt, link: null, ...extra };
}

describe("tasks to decide (study, 16 of 100)", () => {
  it("puts the earliest due first, the overdue among them, and those without a due date last", () => {
    const later = task("later", "2026-12-20T09:00:00Z");
    const none = task("none", null);
    const overdue = task("overdue", "2026-12-01T09:00:00Z");
    const soon = task("soon", "2026-12-19T09:00:00Z");
    expect(byDue([later, none, overdue, soon]).map((t) => t.id)).toEqual(["overdue", "soon", "later", "none"]);
    expect(isOverdue(overdue, NOW)).toBe(true);
    expect(isOverdue(soon, NOW)).toBe(false);
    expect(isOverdue(none, NOW)).toBe(false);
  });

  it("decides an approval of Flow in the list only", () => {
    expect(approvalOf(task("a", null, { kind: "run_approval", link: "/tasks/approvals/7" }))).toBe("7");
    expect(approvalOf(task("b", null, { kind: "run_form", link: "/tasks/forms/7" }))).toBeNull();
    expect(approvalOf(task("c", null, { kind: "run_approval", link: "https://elsewhere/tasks/approvals/7" }))).toBeNull();
  });

  it("marks an overdue task and opens its approval in place, loading it only then", async () => {
    const body = {
      count: 1,
      hints: [],
      tasks: [{ id: "flow:approval:7", source: "flow", source_label: "Flow", kind: "run_approval", title: "Urlaub von Ben", due_at: "2026-12-01T09:00:00Z", link: "/tasks/approvals/7" }],
    };
    const fetcher = vi.fn(async (path: string) =>
      path === "/auth/tasks" ? new Response(JSON.stringify(body), { status: 200 }) : new Response(JSON.stringify({ code: "FLOW-NOT-FOUND" }), { status: 404 }),
    );
    render(<TasksPage lang="de" csrf="c" fetcher={fetcher} now={() => NOW} />);
    const row = (await screen.findByRole("link", { name: "Urlaub von Ben" })).closest("li");
    expect(row?.textContent).toContain("Überfällig");
    const decide = screen.getByText("Urlaub von Ben: Angaben ansehen und entscheiden");
    expect(fetcher.mock.calls.map((c) => c[0])).toEqual(["/auth/tasks"]);
    const details = decide.closest("details") as HTMLDetailsElement;
    details.open = true;
    fireEvent(details, new Event("toggle"));
    await vi.waitFor(() => expect(fetcher.mock.calls.map((c) => c[0])).toContain("/api/v1/approvals/7"));
  });

  it("only links the tasks where no session can decide them", async () => {
    const body = { count: 1, hints: [], tasks: [{ id: "x", source: "flow", kind: "run_approval", title: "A", due_at: null, link: "/tasks/approvals/7" }] };
    render(<TasksPage lang="de" fetcher={vi.fn(async () => new Response(JSON.stringify(body), { status: 200 }))} />);
    await screen.findByRole("link", { name: "A" });
    expect(screen.queryByText(/entscheiden$/)).toBeNull();
  });
});

describe("the period of the audit (study, 14 of 100)", () => {
  it("sends whole days of the browser's time zone as instants and leaves empty fields out", () => {
    const query = auditQuery({ action: "run.started", actor: " ", run: "", from: "2026-10-01", to: "2026-12-31" });
    expect([...query.keys()]).toEqual(["action", "since", "until"]);
    expect(new Date(query.get("since") ?? "").getTime()).toBe(new Date(2026, 9, 1, 0, 0, 0, 0).getTime());
    expect(new Date(query.get("until") ?? "").getTime()).toBe(new Date(2026, 11, 31, 23, 59, 59, 999).getTime());
    expect(auditQuery({ action: "", actor: "", run: "", from: "2026-02-30", to: "" }).toString()).toBe("");
  });
});

describe("the terms (study, 13 of 100)", () => {
  it("says each word of Flow in one sentence, in a section of its own", () => {
    render(<Terms lang="de" />);
    const details = screen.getByRole("region", { name: "Was bedeuten die Begriffe?" });
    expect(within(details).getAllByRole("term").map((t) => t.textContent)).toEqual(["Ablauf", "Lauf", "Auslöser", "Schritt", "Freigabe", "Version", "Aufgabe"]);
    expect(within(details).getAllByRole("definition").every((d) => (d.textContent ?? "").endsWith("."))).toBe(true);
  });
});
