import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { VersionsPage } from "../src/Versions";
import { compareLines, listVersions, restore, restoreAs, type Version } from "../src/releaseApi";

afterEach(cleanup);

// Five versions, the oldest far older than 30 days (FLO-07-A4: no time limit).
const VERSIONS: Version[] = [
  { version: "1.4", active: true, changeNote: "", createdAt: "2026-11-20T09:00:00+00:00" },
  { version: "1.3", active: false, changeNote: "", createdAt: "2026-10-01T09:00:00+00:00" },
  { version: "1.2", active: false, changeNote: "", createdAt: "2026-06-01T09:00:00+00:00" },
  { version: "1.1", active: false, changeNote: "Betrag geprüft", createdAt: "2026-02-01T09:00:00+00:00" },
  { version: "1.0", active: false, changeNote: "", createdAt: "2025-01-01T09:00:00+00:00" },
];

function shown(bringBack = vi.fn(async () => ({ kind: "ok" as const, value: 31 })), versions: Version[] = VERSIONS) {
  const read = vi.fn(async () => ({ kind: "ok" as const, value: versions }));
  const definition = vi.fn(async (_w: string, v: string) => ({ kind: "ok" as const, value: `steps:\n  wait: ${v}\n` }));
  const next = vi.fn(async () => ({ kind: "ok" as const, value: "1.5" }));
  render(<VersionsPage lang="de" csrf="c" workflow="ra1" read={read} definition={definition} bringBack={bringBack} next={next} />);
  return { bringBack, definition, next };
}

describe("VersionsPage", () => {
  it("lists every version without a time limit and offers restore for the inactive ones", async () => {
    shown();
    const table = await screen.findByRole("table");
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((r) => within(r).getAllByRole("cell")[0]?.textContent)).toEqual([
      "Version 1.4",
      "Version 1.3",
      "Version 1.2",
      "Version 1.1",
      "Version 1.0",
    ]);
    expect(within(rows[0]!).queryByRole("button")).toBeNull();
    expect(within(rows[4]!).getByRole("button", { name: "Wiederherstellen" })).toBeTruthy();
  });

  it("restores a version as a new draft with its new number after the confirmation sentence", async () => {
    const { bringBack, next } = shown();
    const rows = within(await screen.findByRole("table")).getAllByRole("row").slice(1);
    await act(async () => {
      fireEvent.click(within(rows[3]!).getByRole("button", { name: "Wiederherstellen" }));
    });
    expect(next).toHaveBeenCalledWith("ra1", "1.1");
    const dialog = screen.getByRole("dialog");
    // FL-06: "Version <n> wird als neuer Entwurf <m> angelegt" (FLO-07-A3).
    expect(dialog.textContent).toContain(
      "Version 1.1 wird als neuer Entwurf 1.5 angelegt. Die aktive Version bleibt aktiv, bis 1.5 geprüft und aktiviert ist.",
    );
    expect(document.activeElement?.textContent).toBe("Abbrechen");
    await act(async () => {
      fireEvent.click(within(dialog).getByRole("button", { name: "Wiederherstellen" }));
    });
    expect(bringBack).toHaveBeenCalledWith("ra1", "1.1", "c");
    const link = screen.getByRole("link", { name: "Zur Prüfung" });
    expect(link.getAttribute("href")).toBe("/tasks/releases/31?slot=reviewer");
  });

  it("keeps the sentence without a number while the number is not known", async () => {
    const read = vi.fn(async () => ({ kind: "ok" as const, value: VERSIONS }));
    const next = vi.fn(async () => ({ kind: "refused" as const, status: 0, code: "" }));
    render(<VersionsPage lang="de" csrf="c" workflow="ra1" read={read} next={next} />);
    const rows = within(await screen.findByRole("table")).getAllByRole("row").slice(1);
    await act(async () => {
      fireEvent.click(within(rows[4]!).getByRole("button", { name: "Wiederherstellen" }));
    });
    expect(screen.getByRole("dialog").textContent).toContain("Version 1.0 wird als neuer Entwurf angelegt.");
  });

  it("shows a restored number as a draft with its origin and keeps the earlier versions", async () => {
    const restored: Version = {
      version: "1.5",
      active: false,
      changeNote: "restored from version 1.1",
      createdAt: "2026-11-21T09:00:00+00:00",
      restoredFrom: "1.1",
      draft: true,
    };
    shown(undefined, [restored, ...VERSIONS]);
    const rows = within(await screen.findByRole("table")).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(6);
    const cells = within(rows[0]!).getAllByRole("cell");
    expect(cells[1]?.textContent).toBe("Entwurf");
    // The default note of the server is not repeated next to the origin.
    expect(cells[2]?.textContent).toBe("Wiederhergestellt aus Version 1.1");
    // The draft waits for its review; it is not restored again from here.
    expect(within(rows[0]!).queryByRole("button")).toBeNull();
    expect(rows.slice(1).map((r) => within(r).getAllByRole("cell")[0]?.textContent)).toEqual([
      "Version 1.4",
      "Version 1.3",
      "Version 1.2",
      "Version 1.1",
      "Version 1.0",
    ]);
  });

  it("shows a rejected restore as rejected, not as a draft, and offers to restore its content", async () => {
    const rejected: Version = {
      version: "1.5",
      active: false,
      changeNote: "restored from version 1.1",
      createdAt: "2026-11-21T09:00:00+00:00",
      restoredFrom: "1.1",
      draft: false,
      rejected: true,
    };
    shown(undefined, [rejected, ...VERSIONS]);
    const rows = within(await screen.findByRole("table")).getAllByRole("row").slice(1);
    const cells = within(rows[0]!).getAllByRole("cell");
    expect(cells[1]?.textContent).toBe("Abgelehnt");
    expect(within(rows[0]!).getByRole("button", { name: "Wiederherstellen" })).toBeTruthy();
  });

  it("compares two versions line by line", async () => {
    const { definition } = shown();
    await screen.findByRole("table");
    fireEvent.change(screen.getByLabelText("Ältere Version"), { target: { value: "1.0" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Unterschiede zeigen" }));
    });
    expect(definition).toHaveBeenCalledWith("ra1", "1.0");
    expect(definition).toHaveBeenCalledWith("ra1", "1.4");
    expect(screen.getByLabelText("entfernt").textContent).toContain("wait: 1.0");
    expect(screen.getByLabelText("hinzugefügt").textContent).toContain("wait: 1.4");
  });

  it("names the steps that changed before the lines (ADR 0190)", async () => {
    const read = vi.fn(async () => ({ kind: "ok" as const, value: VERSIONS }));
    const definition = vi.fn(async (_w: string, v: string) => ({ kind: "ok" as const, value: `v: ${v}\n` }));
    const changes = vi.fn(async () => ({
      kind: "ok" as const,
      value: [
        { step: "pruefen", type: "validate@1", change: "changed" as const, fields: ["rules"], layoutOnly: false },
        { step: "titel", type: "set@1", change: "changed" as const, fields: ["title"], layoutOnly: true },
        { step: "mail", type: "notify@1", change: "added" as const, fields: [], layoutOnly: false },
      ],
    }));
    render(<VersionsPage lang="de" csrf="c" workflow="ra1" read={read} definition={definition} changes={changes} />);
    await screen.findByRole("table");
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Unterschiede zeigen" }));
    });
    expect(changes).toHaveBeenCalledWith("ra1", "1.3", "1.4");
    const list = within(screen.getByRole("region", { name: "Geänderte Schritte" }));
    expect(list.getByText(/rules/).textContent).toContain("geändert");
    expect(list.getByText(/nur Beschriftung oder Anordnung/)).toBeTruthy();
    expect(list.getAllByRole("listitem")[2]?.textContent).toBe("mail neu");
  });

  it("shows the evaluation cases on both versions (ADR 0191)", async () => {
    const read = vi.fn(async () => ({ kind: "ok" as const, value: VERSIONS }));
    const definition = vi.fn(async (_w: string, v: string) => ({ kind: "ok" as const, value: `v: ${v}\n` }));
    const changes = vi.fn(async () => ({ kind: "ok" as const, value: [] }));
    const evaluate = vi.fn(async () => ({
      kind: "ok" as const,
      value: [
        { name: "kleine Summe", change: "worse" as const, before: true, after: false },
        { name: "neu", change: "new" as const, before: null, after: true },
      ],
    }));
    render(<VersionsPage lang="de" csrf="c" workflow="ra1" read={read} definition={definition} changes={changes} evaluate={evaluate} />);
    await screen.findByRole("table");
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Unterschiede zeigen" }));
    });
    expect(evaluate).toHaveBeenCalledWith("ra1", "1.3", "1.4");
    const cases = within(screen.getByRole("region", { name: "Bewertungsfälle" }));
    const rows = cases.getAllByRole("row").map((r) => r.textContent);
    expect(rows[1]).toBe("kleine Summebestandennicht bestandenschlechter");
    expect(rows[2]).toBe("neu–bestandenneuer Fall");
  });

  it("asks for the model judge of the open checks (ADR 0191)", async () => {
    const read = vi.fn(async () => ({ kind: "ok" as const, value: VERSIONS }));
    const definition = vi.fn(async (_w: string, v: string) => ({ kind: "ok" as const, value: `v: ${v}\n` }));
    const changes = vi.fn(async () => ({ kind: "ok" as const, value: [] }));
    const evaluate = vi.fn(async () => ({
      kind: "ok" as const,
      value: [{ name: "höflich", change: "same" as const, before: true, after: true, pending: 2 }],
    }));
    const judge = vi.fn(async () => ({ kind: "ok" as const, value: "queued" as const }));
    render(<VersionsPage lang="de" csrf="c" workflow="ra1" read={read} definition={definition} changes={changes} evaluate={evaluate} judge={judge} />);
    await screen.findByRole("table");
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Unterschiede zeigen" }));
    });
    const cases = within(screen.getByRole("region", { name: "Bewertungsfälle" }));
    expect(cases.getAllByRole("row")[1]?.textContent).toContain("(Prüfung mit Modell offen)");
    expect(cases.getByText(/2 Prüfungen mit Modell/)).toBeTruthy();
    await act(async () => {
      fireEvent.click(cases.getByRole("button", { name: "Mit Modell prüfen lassen" }));
    });
    expect(judge).toHaveBeenCalledWith("ra1", "1.3", "1.4", "c");
    expect(cases.getByRole("status").textContent).toContain("Angefordert");
  });

  it("keeps lines both texts share and marks the others", () => {
    expect(compareLines("a\nb\nc", "a\nx\nc")).toEqual([
      { op: "=", text: "a" },
      { op: "-", text: "b" },
      { op: "+", text: "x" },
      { op: "=", text: "c" },
    ]);
  });

  it("reads versions and restores over the API, refusing odd names", async () => {
    const fetcher = vi.fn(async (path: string) =>
      path.endsWith("/restore")
        ? new Response(JSON.stringify({ id: 31 }), { status: 201 })
        : new Response(
            JSON.stringify({
              versions: [
                { version: "1.2", active: false, draft: false, rejected: true, restored_from: "1.0" },
                { version: "1.1", active: false, draft: true, restored_from: "1.0" },
                { version: "1.0", active: true, restored_from: "../x" },
                { version: "x" },
              ],
            }),
            { status: 200 },
          ),
    );
    const listed = await listVersions("ra1", fetcher);
    expect(listed).toEqual({
      kind: "ok",
      value: [
        { version: "1.2", active: false, changeNote: "", createdAt: "", restoredFrom: "1.0", draft: false, rejected: true },
        { version: "1.1", active: false, changeNote: "", createdAt: "", restoredFrom: "1.0", draft: true, rejected: false },
        { version: "1.0", active: true, changeNote: "", createdAt: "", restoredFrom: null, draft: false, rejected: false },
      ],
    });
    expect(await restore("ra1", "1.0", "c", fetcher)).toEqual({ kind: "ok", value: 31 });
    expect(fetcher.mock.calls[1]?.[0]).toBe("/api/v1/workflows/ra1/versions/1.0/restore");
    expect((await restore("ra1", "../1", "c", fetcher)).kind).toBe("refused");
    expect((await listVersions("a/b", fetcher)).kind).toBe("refused");
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it("reads the number a restore would create", async () => {
    const fetcher = vi.fn(async (_path: string) => new Response(JSON.stringify({ version: "1.0", restore_as: "1.5" }), { status: 200 }));
    expect(await restoreAs("ra1", "1.0", fetcher)).toEqual({ kind: "ok", value: "1.5" });
    expect(fetcher.mock.calls[0]?.[0]).toBe("/api/v1/workflows/ra1/versions/1.0");
    const odd = vi.fn(async () => new Response(JSON.stringify({ restore_as: "<b>" }), { status: 200 }));
    expect((await restoreAs("ra1", "1.0", odd)).kind).toBe("refused");
    expect((await restoreAs("ra1", "1.0/x", fetcher)).kind).toBe("refused");
  });
});
