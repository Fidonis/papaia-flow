import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { postJson, type Fetch } from "../src/api";
import { DebugNotice } from "../src/DebugNotice";
import type { NoticeTarget } from "../src/debugNoticeApi";

const LINE = "Debug ist an: Was eingegeben wird, kann gelesen werden.";
const ON = { ids: [7, 9], until: "2027-01-08T12:00:00+00:00", seconds_left: 3600, max_class: "internal" };

/** The observers of the page; `see` says how much of the line is visible. */
let observed: IntersectionObserverCallback[] = [];
const see = (ratio: number) =>
  act(() => {
    for (const call of observed) {
      call([{ isIntersecting: ratio > 0, intersectionRatio: ratio } as IntersectionObserverEntry], {} as IntersectionObserver);
    }
  });

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  observed = [];
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      constructor(private readonly call: IntersectionObserverCallback) {
        observed.push(call);
      }
      observe() {}
      disconnect() {
        observed = observed.filter((c) => c !== this.call);
      }
    },
  );
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function api(answer: Record<string, unknown>) {
  const state = { answer: { notice: null, content: null, again_s: 30, ...answer } as Record<string, unknown>, status: 200 };
  const fetcher = vi.fn<Fetch>(async () => Response.json(state.answer, { status: state.status }));
  return { state, fetcher };
}

async function shown(fetcher: Fetch, target: NoticeTarget = { workflow: "offer" }, lang: "de" | "en" = "de") {
  let out: ReturnType<typeof render> | undefined;
  await act(async () => {
    out = render(<DebugNotice lang={lang} target={target} fetcher={fetcher} />);
  });
  return out!;
}

const later = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

/** What a change of the page names as shown. */
async function named(): Promise<string | undefined> {
  const sent = vi.fn<Fetch>(async () => Response.json({}));
  await postJson("/api/v1/runs", {}, "c", "k", sent);
  return (sent.mock.calls[0]?.[1]?.headers as Record<string, string>)["X-Flow-Debug-Notice"];
}

describe("the notice of debug", () => {
  it("TEL-16 is not there without debug, and asks no more without the add-on", async () => {
    const { fetcher } = api({ again_s: null });
    await shown(fetcher);
    await later(120_000);
    expect(screen.queryByRole("region")).toBeNull();
    expect(fetcher).toHaveBeenCalledOnce();
    expect(await named()).toBeUndefined();
  });

  it("TEL-16 counts as shown only once the whole line was visible", async () => {
    await shown(api({ notice: ON }).fetcher);
    expect(screen.getByRole("region", { name: "Hinweis auf Debug" }).textContent).toContain(LINE);
    expect(await named()).toBeUndefined();
    see(0.6);
    expect(await named()).toBeUndefined();
    see(1);
    expect(await named()).toBe("7,9");
  });

  it("TEL-16 comes up in an open page and goes with an end by hand within 30 seconds", async () => {
    const { state, fetcher } = api({});
    await shown(fetcher);
    state.answer = { ...state.answer, notice: ON };
    await later(30_000);
    expect(screen.getAllByText(LINE)).toHaveLength(2); // once for the eye, once as a message
    see(1);
    state.answer = { ...state.answer, notice: null };
    await later(30_000);
    expect(screen.queryByText(LINE)).toBeNull();
    expect(await named()).toBeUndefined();
  });

  it("TEL-16 goes to the second with the end by time, also without an answer", async () => {
    const { state, fetcher } = api({ notice: { ...ON, seconds_left: 20 } });
    await shown(fetcher);
    see(1);
    state.status = 503;
    await later(19_000);
    expect(await named()).toBe("7,9");
    await later(1_500);
    expect(screen.queryByText(LINE)).toBeNull();
    expect(await named()).toBeUndefined();
  });

  it("TEL-16 a later release has to be seen anew", async () => {
    const { state, fetcher } = api({ notice: ON });
    await shown(fetcher);
    see(1);
    state.answer = { ...state.answer, notice: { ...ON, ids: [12] } };
    await later(30_000);
    expect(await named()).toBeUndefined();
    see(1);
    expect(await named()).toBe("12");
  });

  it("TEL-16 cannot be closed and says on demand what, who, until when and for how long", async () => {
    vi.useRealTimers();
    await shown(api({ notice: ON }).fetcher);
    const region = screen.getByRole("region");
    expect(region.querySelectorAll("button")).toHaveLength(0);
    const details = region.querySelector("details")!;
    expect(details.open).toBe(false);
    await userEvent.click(screen.getByText("Was wird aufgezeichnet?"));
    expect(details.open).toBe(true);
    for (const part of ["Anweisungen an das Modell", "Ergebnisse von Funktionen", "Zugang zur Telemetrie", "können aber Namen stehen", "08.01.2027", "nach 14 Tagen gelöscht"]) {
      expect(details.textContent).toContain(part);
    }
  });

  it.each(["internal", "personal", "public"])("TEL-16 promises no level of confidentiality, whatever the limit is (%s)", async (limit) => {
    const { container } = await shown(api({ notice: { ...ON, max_class: limit } }).fetcher);
    expect(container.textContent).toContain("Je nach Vertraulichkeit werden Texte vorher geschwärzt.");
    expect(container.textContent).not.toMatch(/intern|persönlich|öffentlich|alle Mails|immer geschwärzt/i);
  });

  it.each([
    [true, "Dieser Lauf wird mit Inhalten aufgezeichnet."],
    [false, "Von diesem Lauf werden nur Messwerte aufgezeichnet, keine Inhalte."],
  ])("TEL-16 a run says what is recorded of it: %s", async (content, said) => {
    await shown(api({ notice: ON, content }).fetcher, { run: "7" });
    expect(screen.getByText(said)).toBeTruthy();
  });

  it.each(["de", "en"] as const)("TEL-16 has no accessibility finding (%s)", async (lang) => {
    vi.useRealTimers();
    const { container } = await shown(api({ notice: ON, content: true }).fetcher, { run: "7" }, lang);
    container.querySelector("details")!.open = true;
    const found = await axe.run(container, { rules: { region: { enabled: false }, "color-contrast": { enabled: false } } });
    expect(found.violations).toEqual([]);
  });
});
