import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ServiceAccountsPage } from "../src/Admin";
import type { Directory } from "../src/directoryApi";
import { AccountUseDialog, accountRightOps, type AccountRight, type AccountRightOps } from "../src/ServiceAccountUse";

afterEach(cleanup);

const ANNA: AccountRight = { id: 4, right: "assign", kind: "person", subject: "P-anna" };
const DISPO: AccountRight = { id: 5, right: "use", kind: "group", subject: "/dispo" };

const DIRECTORY: Directory = {
  search: async () => [],
  names: async (ids) => (ids.includes("P-anna") ? [{ id: "P-anna", display: "Anna Muster (anna)" }] : []),
};

function ops(rows: readonly AccountRight[] | null = [ANNA, DISPO]): AccountRightOps {
  const kept = [...(rows ?? [])];
  return {
    list: vi.fn(async () => (rows === null ? null : [...kept])),
    grant: vi.fn(async () => ({ ok: true as const })),
    revoke: vi.fn(async (id: number) => {
      kept.splice(kept.findIndex((r) => r.id === id), 1);
      return { ok: true as const };
    }),
  };
}

describe("who may use a service account", () => {
  it("lists the rights by name and in words", async () => {
    render(<AccountUseDialog lang="de" account="svc-flow-events" ops={ops()} close={() => undefined} directory={DIRECTORY} />);
    const dialog = within(await screen.findByRole("dialog", { name: "Wer darf svc-flow-events verwenden?" }));
    const anna = within(await dialog.findByRole("row", { name: /Anna Muster \(anna\)/ }));
    expect(anna.getByText("Freigaben verantworten")).toBeTruthy();
    const dispo = within(dialog.getByRole("row", { name: /\/dispo/ }));
    expect(dispo.getByText("Gruppe")).toBeTruthy();
    expect(dispo.getByText("Verwenden")).toBeTruthy();
    expect(dialog.queryByText("assign")).toBeNull();
  });

  it("gives the use to a person and offers a person only to answer for releases", async () => {
    const rights = ops([]);
    render(<AccountUseDialog lang="de" account="svc-flow-events" ops={rights} close={() => undefined} directory={DIRECTORY} />);
    const dialog = within(await screen.findByRole("dialog"));
    expect(await dialog.findByText("Noch niemand darf dieses Dienstkonto verwenden.")).toBeTruthy();
    fireEvent.change(dialog.getByLabelText("Person"), { target: { value: "P-ben" } });
    await act(async () => {
      fireEvent.click(dialog.getByRole("button", { name: "Recht erteilen" }));
    });
    expect(rights.grant).toHaveBeenCalledWith("svc-flow-events", "use", "person", "P-ben");
    expect(dialog.getByText("Das Recht „Verwenden“ ist erteilt. Es gilt ab der nächsten Anfrage.")).toBeTruthy();
    fireEvent.change(dialog.getByLabelText("Teilen mit"), { target: { value: "group" } });
    fireEvent.change(dialog.getByLabelText("Recht"), { target: { value: "assign" } });
    // Answering for releases is a person's: no choice of a group.
    expect(dialog.queryByLabelText("Teilen mit")).toBeNull();
    fireEvent.change(dialog.getByLabelText("Person"), { target: { value: "P-cem" } });
    await act(async () => {
      fireEvent.click(dialog.getByRole("button", { name: "Recht erteilen" }));
    });
    expect(rights.grant).toHaveBeenLastCalledWith("svc-flow-events", "assign", "person", "P-cem");
  });

  it("asks before it takes a right away and shows a refusal", async () => {
    const rights = ops();
    render(<AccountUseDialog lang="de" account="svc-flow-events" ops={rights} close={() => undefined} directory={DIRECTORY} />);
    const dialog = within(await screen.findByRole("dialog"));
    fireEvent.click(await dialog.findByRole("button", { name: "/dispo: Recht „Verwenden“ entziehen" }));
    expect(rights.revoke).not.toHaveBeenCalled();
    await act(async () => {
      fireEvent.click(dialog.getByRole("button", { name: "Wirklich entziehen" }));
    });
    expect(rights.revoke).toHaveBeenCalledWith(5);
    expect(dialog.getByText("/dispo hat das Recht „Verwenden“ nicht mehr.")).toBeTruthy();
    expect(dialog.queryByRole("row", { name: /\/dispo/ })).toBeNull();
    cleanup();
    const refusing = { ...ops([]), grant: vi.fn(async () => ({ ok: false as const, text: "Das Recht gibt es schon." })) };
    render(<AccountUseDialog lang="de" account="svc-flow-events" ops={refusing} close={() => undefined} directory={DIRECTORY} />);
    const again = within(await screen.findByRole("dialog"));
    await act(async () => {
      fireEvent.click(again.getByRole("button", { name: "Recht erteilen" }));
    });
    expect(again.getByText("Bitte eine Person oder Gruppe wählen.")).toBeTruthy();
    fireEvent.change(again.getByLabelText("Person"), { target: { value: "P-ben" } });
    await act(async () => {
      fireEvent.click(again.getByRole("button", { name: "Recht erteilen" }));
    });
    expect(again.getByText("Das Recht gibt es schon.")).toBeTruthy();
  });

  it("opens from the list of accounts when the page may change", async () => {
    const accounts = vi.fn(async () => new Response(JSON.stringify({ service_accounts: [{ account: "svc-flow-hr", purpose: "hr", responsible: [], targets: [], workflows: [] }] }), { status: 200 }));
    const rightOps = vi.fn(() => ops([DISPO]));
    render(<ServiceAccountsPage lang="de" fetcher={accounts} csrf="c-7" rightOps={rightOps} />);
    fireEvent.click(await screen.findByRole("button", { name: "svc-flow-hr: wer es verwenden darf" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Wer darf svc-flow-hr verwenden?" }));
    expect(await dialog.findByRole("row", { name: /\/dispo/ })).toBeTruthy();
    expect(rightOps).toHaveBeenCalledWith("c-7");
  });
});

describe("the calls for rights on a service account", () => {
  const answer = (status: number, body: unknown) => vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => new Response(JSON.stringify(body), { status }));

  it("reads, gives and takes away", async () => {
    const read = answer(200, { account: "svc-flow-hr", rights: [{ ...DISPO, environment: "prod" }, { id: 9, right: "own", kind: "person", subject: "x" }] });
    expect(await accountRightOps("c", read).list("svc-flow-hr")).toEqual([{ ...DISPO, environment: "prod" }]);
    expect(read.mock.calls[0]?.[0]).toBe("/api/v1/service-accounts/svc-flow-hr/rights");
    expect(await accountRightOps("c", answer(403, {})).list("svc-flow-hr")).toBeNull();
    const given = answer(201, { id: 3 });
    expect(await accountRightOps("c-1", given).grant("svc-flow-hr", "use", "group", "/dispo")).toEqual({ ok: true });
    const sent = given.mock.calls[0] as [string, RequestInit];
    expect(sent[0]).toBe("/api/v1/service-accounts/svc-flow-hr/rights");
    expect(JSON.parse(String(sent[1].body))).toEqual({ right: "use", kind: "group", subject: "/dispo" });
    const taken = answer(200, { id: 3, revoked: true });
    expect(await accountRightOps("c-1", taken).revoke(3)).toEqual({ ok: true });
    expect(taken.mock.calls[0]?.[0]).toBe("/api/v1/service-account-rights/3/revoke");
    expect(await accountRightOps("c", answer(409, { title: "Das Recht gibt es schon." })).grant("svc-flow-hr", "use", "person", "P-1")).toEqual({ ok: false, text: "Das Recht gibt es schon." });
  });
});
