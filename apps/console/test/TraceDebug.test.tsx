import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TraceDebugCard } from "../src/TraceDebug";
import { ENDED } from "../src/traceDebugApi";

afterEach(cleanup);

const OPEN = {
  id: 7,
  state: "open",
  reason: "Der Schritt fragt doppelt",
  requested_by: "Anna Muster",
  requested_at: "2027-01-01T10:00:00+00:00",
  approved_by: null,
  approved_at: null,
  self_approved: false,
  expires_at: null,
  approved_version: null,
  ended_at: null,
  ended: null,
};
const ACTIVE = { ...OPEN, state: "active", approved_by: "Ben Beispiel", approved_at: "2027-01-01T11:00:00+00:00", expires_at: "2027-01-08T11:00:00+00:00", approved_version: "1.2" };
const BASE = { workflow: "ra1", available: true, four_eyes: true, may_request: true, may_approve: false, version: "1.2", latest: null };
/** The answer to a change: it names neither the reason nor a person. */
const CHANGED = { workflow: "ra1", id: 7, state: "open" };

/** flow-api with these answers, one after the other; the last one stays. */
function api(...answers: { status?: number; body: Record<string, unknown> }[]) {
  const left = [...answers];
  return vi.fn(async (_path: string, _init?: RequestInit) => {
    const { status = 200, body } = left.length > 1 ? left.shift()! : left[0]!;
    return Response.json(body, { status });
  });
}

async function shown(fetcher: ReturnType<typeof api>) {
  let out: ReturnType<typeof render> | undefined;
  await act(async () => {
    out = render(<TraceDebugCard lang="de" csrf="c" workflow="ra1" fetcher={fetcher} />);
  });
  return out!;
}

async function press(name: string) {
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name }));
  });
}

describe("debug of a workflow", () => {
  it.each([404, 403])("TEL-05 is not there when flow-api answers %i", async (status) => {
    const { container } = await shown(api({ status, body: {} }));
    expect(container.innerHTML).toBe("");
  });

  it("TEL-15 is asked for with a reason that names nobody", async () => {
    const fetcher = api({ body: BASE }, { status: 201, body: CHANGED }, { body: { ...BASE, latest: OPEN } });
    await shown(fetcher);
    const field = screen.getByLabelText("Begründung");
    expect(document.getElementById(field.getAttribute("aria-describedby") ?? "")?.textContent).toBe("Bitte keine Namen nennen.");
    expect((screen.getByRole("button", { name: "Freigabe beantragen" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(field, { target: { value: " Der Schritt fragt doppelt " } });
    await press("Freigabe beantragen");
    const [path, init] = fetcher.mock.calls[1]!;
    expect(path).toBe("/api/v1/workflows/ra1/trace-debug");
    expect(JSON.parse(String(init?.body))).toEqual({ reason: "Der Schritt fragt doppelt" });
    expect(screen.getByText("Wartet auf die Freigabe")).toBeTruthy();
    // The person who asked does not release it, but may withdraw it.
    expect(screen.queryByRole("button", { name: "Freigeben" })).toBeNull();
    expect(screen.getByRole("button", { name: "Zurückziehen" })).toBeTruthy();
  });

  it("TEL-15 is released by who may, or turned down", async () => {
    const fetcher = api({ body: { ...BASE, may_approve: true, latest: OPEN } }, { body: CHANGED }, { body: { ...BASE, latest: { ...ACTIVE, self_approved: true } } });
    await shown(fetcher);
    expect(screen.getByRole("button", { name: "Ablehnen" })).toBeTruthy();
    await press("Freigeben");
    expect(fetcher.mock.calls[1]![0]).toBe("/api/v1/workflows/ra1/trace-debug/7/approval");
    expect(screen.getByText(/^Läuft bis /)).toBeTruthy();
    expect(screen.getByText(/selbst freigegeben$/)).toBeTruthy();
  });

  it("TEL-05 ends by hand, and says what flow-api refused", async () => {
    const fetcher = api({ body: { ...BASE, latest: ACTIVE } }, { status: 409, body: { title: "Schon entschieden." } }, { body: { ...BASE, latest: { ...ACTIVE, state: "ended", ended: "expired" } } });
    await shown(fetcher);
    await press("Beenden");
    expect(JSON.parse(String(fetcher.mock.calls[1]![1]?.body))).toEqual({ released: true });
    expect(screen.getByText("Schon entschieden.")).toBeTruthy();
    // It reads the state again: somebody else was faster.
    expect(screen.getByText("Nach Ablauf der Frist beendet")).toBeTruthy();
  });

  it.each(ENDED)("TEL-05 says why it ended: %s", async (ended) => {
    await shown(api({ body: { ...BASE, latest: { ...ACTIVE, state: ended === "declined" ? "declined" : "ended", reason: null, requested_by: null, ended } } }));
    expect(screen.queryByText("Wartet auf die Freigabe")).toBeNull();
    expect(screen.getByText("Stand")).toBeTruthy();
    expect(screen.getByText(/^gelöschte Person/)).toBeTruthy();
  });

  it("TEL-05 says that it goes on with a new version", async () => {
    const { unmount } = await shown(api({ body: { ...BASE, latest: ACTIVE } }));
    expect(screen.queryByText("Version")).toBeNull();
    unmount();
    await shown(api({ body: { ...BASE, version: "1.3", latest: ACTIVE } }));
    expect(screen.getByText("Gilt jetzt für 1.3, freigegeben bei 1.2")).toBeTruthy();
  });

  it("TEL-05 cannot be asked for while the traces are off", async () => {
    await shown(api({ body: { ...BASE, available: false } }));
    expect(screen.getByText("Im Modus „Aus“ gibt es kein Debug.")).toBeTruthy();
    expect(screen.queryByLabelText("Begründung")).toBeNull();
  });
});
