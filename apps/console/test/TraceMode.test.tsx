import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TraceModeCard } from "../src/TraceMode";

afterEach(cleanup);

/** flow-api, answering the reads with `body` and every write with the mode it was sent. */
function api(body: Record<string, unknown> | null, refuse = false) {
  return vi.fn(async (_path: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      const sent = JSON.parse(String(init.body)) as Record<string, unknown>;
      return refuse ? Response.json({ title: "Nicht erlaubt." }, { status: 403 }) : Response.json({ ...body, ...sent });
    }
    return body === null ? Response.json({}, { status: 404 }) : Response.json(body);
  });
}

async function shown(fetcher: ReturnType<typeof api>, props: { csrf?: string; workflow?: string } = { csrf: "c" }) {
  let out: ReturnType<typeof render> | undefined;
  await act(async () => {
    out = render(<TraceModeCard lang="de" fetcher={fetcher} {...props} />);
  });
  return out!;
}

describe("the mode of the traces", () => {
  it("TEL-10 is not there without a collector of traces", async () => {
    const { container } = await shown(api(null));
    expect(container.innerHTML).toBe("");
  });

  it("TEL-10 switches a workflow off", async () => {
    const fetcher = api({ workflow: "ra1", mode: "quality", installation: "quality", may_change: true });
    await shown(fetcher, { csrf: "c", workflow: "ra1" });
    const save = screen.getByRole("button", { name: "Speichern" }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Modus"), { target: { value: "off" } });
    await act(async () => {
      fireEvent.click(save);
    });
    const [path, init] = fetcher.mock.calls.at(-1)!;
    expect(path).toBe("/api/v1/workflows/ra1/trace-mode");
    expect(JSON.parse(String(init?.body))).toEqual({ mode: "off" });
    expect(screen.getByText("Gespeichert.")).toBeTruthy();
  });

  it("TEL-10 says that the whole installation is off", async () => {
    await shown(api({ mode: "quality", installation: "off", may_change: true }), { csrf: "c", workflow: "ra1" });
    expect(screen.getByText("Für die ganze Installation ausgeschaltet.")).toBeTruthy();
  });

  it("only shows the mode to who may not change it", async () => {
    await shown(api({ mode: "off", installation: "quality", may_change: false }), { csrf: "c", workflow: "ra1" });
    expect(screen.getByText("Aus")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Speichern" })).toBeNull();
  });

  it("TEL-08 says how many deletions are open, and nothing without one", async () => {
    await shown(api({ mode: "quality", open_deletions: 3 }));
    expect(screen.getByText(/noch nicht abgeschlossen ist: 3\./)).toBeTruthy();
    cleanup();
    await shown(api({ mode: "quality" }));
    expect(screen.queryByText(/noch nicht abgeschlossen/)).toBeNull();
  });

  it("explains on demand and repeats why it was refused", async () => {
    await shown(api({ mode: "quality" }, true));
    const help = screen.getByRole("button", { name: "Hilfe zu „Modus“" });
    expect(help.getAttribute("aria-expanded")).toBe("false");
    fireEvent.change(screen.getByLabelText("Modus"), { target: { value: "off" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Speichern" }));
    });
    expect(screen.getByText("Nicht erlaubt.")).toBeTruthy();
  });

  it("TEL-10 says that switching off takes a moment, also to a screen reader", async () => {
    let answer: (value: Response) => void = () => undefined;
    const fetcher = vi.fn(async (_path: string, init?: RequestInit) =>
      init?.method === "POST" ? new Promise<Response>((done) => (answer = done)) : Response.json({ mode: "quality" }),
    );
    await shown(fetcher);
    const live = screen.getByRole("status");
    expect(live.textContent).toBe("");
    fireEvent.change(screen.getByLabelText("Modus"), { target: { value: "off" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Speichern" }));
    });
    expect(live.textContent).toBe("Wird gespeichert, das dauert etwa 5 Sekunden.");
    await act(async () => {
      answer(Response.json({ mode: "off" }));
    });
    expect(live.textContent).toBe("");
  });
});
