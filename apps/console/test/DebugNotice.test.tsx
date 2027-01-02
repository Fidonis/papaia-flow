import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { postJson, type Fetch } from "../src/api";
import { DebugNotice } from "../src/DebugNotice";
import type { NoticeTarget } from "../src/debugNoticeApi";

const LINE = "Debug ist an: Was eingegeben wird, kann gelesen werden.";
const ON = { ids: [7, 9], until: "2027-01-08T12:00:00+00:00", seconds_left: 3600, max_class: "internal" };

/** How much of the line is visible, from its top; something else covers the rest. */
let visible = 0;
const see = (ratio: number) => {
  visible = ratio;
};

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  visible = 0;
  // The sentence in two lines, as on a phone.
  const lines = [
    { left: 10, top: 100, width: 300, height: 20 },
    { left: 10, top: 120, width: 120, height: 20 },
  ] as DOMRect[];
  vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue(lines as unknown as DOMRectList);
  document.elementFromPoint = (_x, y) => (y <= 100 + 40 * visible ? document.querySelector("section strong") : document.body);
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  Reflect.deleteProperty(document, "elementFromPoint");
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
/** The whole line is visible long enough. */
const seen = async () => {
  see(1);
  await later(2_500);
};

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

  it("TEL-16 counts as shown only after two seconds of the whole line on end", async () => {
    await shown(api({ notice: ON }).fetcher);
    expect(screen.getByRole("region", { name: "Hinweis auf Debug" }).textContent).toContain(LINE);
    expect(await named()).toBeUndefined();
    see(0.6);
    await later(3_000);
    expect(await named()).toBeUndefined();
    see(1);
    await later(1_500);
    see(0.5); // covered in part: it begins anew
    await later(300);
    see(1);
    await later(1_700);
    expect(await named()).toBeUndefined();
    await later(900);
    expect(await named()).toBe("7,9");
  });

  it("TEL-16 does not count while a part of the sentence is covered, however narrow", async () => {
    await shown(api({ notice: ON }).fetcher);
    see(1);
    const whole = document.elementFromPoint.bind(document);
    document.elementFromPoint = (x, y) => (y > 120 && x > 60 && x < 90 ? document.body : whole(x, y));
    await later(5_000);
    expect(await named()).toBeUndefined();
  });

  it("TEL-16 stays seen below the keyboard of a phone, also over new answers", async () => {
    await shown(api({ notice: ON }).fetcher);
    await seen();
    see(0);
    await later(61_000);
    expect(await named()).toBe("7,9");
  });

  it.each([
    ["end", { until: "2027-01-07T12:00:00+00:00" }],
    ["limit", { max_class: "personal" }],
  ])("TEL-16 has to be seen anew with another %s", async (_what, change) => {
    const { state, fetcher } = api({ notice: ON });
    await shown(fetcher);
    await seen();
    see(0);
    state.answer = { ...state.answer, notice: { ...ON, ...change } };
    await later(30_000);
    expect(await named()).toBeUndefined();
    await seen();
    expect(await named()).toBe("7,9");
  });

  it.each([
    [29, "7,9"],
    [30, undefined],
  ])("TEL-16 after %d minutes in the background", async (minutes, expected) => {
    await shown(api({ notice: { ...ON, seconds_left: 86_400 } }).fetcher);
    await seen();
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    await later(minutes * 60_000);
    hidden.mockReturnValue(false);
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    // Right away, before anything else of the page.
    expect(await named()).toBe(expected);
    await seen();
    expect(await named()).toBe("7,9");
  });

  it("TEL-16 is not named once it was taken off the page or hidden in it", async () => {
    const { container } = await shown(api({ notice: ON }).fetcher);
    await seen();
    const sentence = container.querySelector("strong")!;
    vi.mocked(HTMLElement.prototype.getClientRects).mockReturnValue([] as unknown as DOMRectList);
    expect(await named()).toBeUndefined();
    vi.mocked(HTMLElement.prototype.getClientRects).mockReturnValue([{}] as unknown as DOMRectList);
    expect(await named()).toBe("7,9");
    const parent = sentence.parentElement!;
    sentence.remove();
    expect(await named()).toBeUndefined();
    parent.append(sentence); // as React left it, for the clean-up
  });

  it.each([
    ["another workflow", { workflow: "invoice" }],
    ["a task", { task: "7" }],
    ["a run", { run: "7" }],
  ] as const)("TEL-16 has to be seen anew for %s with the same release", async (_what, target) => {
    const { fetcher } = api({ notice: ON });
    const { rerender } = await shown(fetcher);
    await seen();
    see(0);
    await act(async () => rerender(<DebugNotice lang="de" target={target} fetcher={fetcher} />));
    await later(3_000);
    expect(screen.getByRole("region")).toBeTruthy();
    expect(await named()).toBeUndefined();
    await seen();
    expect(await named()).toBe("7,9");
  });

  it("TEL-16 has to be seen anew when it says something else", async () => {
    const { fetcher } = api({ notice: ON });
    const { rerender } = await shown(fetcher);
    await seen();
    see(0);
    await act(async () => rerender(<DebugNotice lang="en" target={{ workflow: "offer" }} fetcher={fetcher} />));
    expect(await named()).toBeUndefined();
  });

  it("TEL-16 counts the time away by the clock, not by timers that may sleep", async () => {
    await shown(api({ notice: { ...ON, seconds_left: 86_400 } }).fetcher);
    await seen();
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    // The device slept: the clock went on, no timer ran.
    vi.setSystemTime(Date.now() + 31 * 60_000);
    hidden.mockReturnValue(false);
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    expect(await named()).toBeUndefined();
  });

  it("TEL-16 does not count the time a page is hidden", async () => {
    await shown(api({ notice: ON }).fetcher);
    see(1);
    await later(1_000);
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
    await later(5_000);
    expect(await named()).toBeUndefined();
    hidden.mockReturnValue(false);
    await later(1_500);
    expect(await named()).toBeUndefined();
    await later(1_100);
    expect(await named()).toBe("7,9");
    hidden.mockRestore();
  });

  it("TEL-16 comes up in an open page and goes with an end by hand within 30 seconds", async () => {
    const { state, fetcher } = api({});
    await shown(fetcher);
    state.answer = { ...state.answer, notice: ON };
    await later(30_000);
    expect(screen.getAllByText(LINE)).toHaveLength(2); // once for the eye, once as a message
    await seen();
    state.answer = { ...state.answer, notice: null };
    await later(30_000);
    expect(screen.queryByText(LINE)).toBeNull();
    expect(await named()).toBeUndefined();
  });

  it("TEL-16 goes to the second with the end by time, also without an answer", async () => {
    const { state, fetcher } = api({ notice: { ...ON, seconds_left: 20 } });
    await shown(fetcher);
    await seen();
    state.status = 503;
    await later(16_000);
    expect(await named()).toBe("7,9");
    await later(2_000);
    expect(screen.queryByText(LINE)).toBeNull();
    expect(await named()).toBeUndefined();
  });

  it("TEL-16 a later release has to be seen anew", async () => {
    const { state, fetcher } = api({ notice: ON });
    await shown(fetcher);
    await seen();
    state.answer = { ...state.answer, notice: { ...ON, ids: [12] } };
    await later(30_000);
    expect(await named()).toBeUndefined();
    await seen();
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
    for (const part of ["Anweisungen an das Modell", "Ergebnisse von Funktionen", "keine Zugangsdaten ein", "Zugang zur Telemetrie", "können aber Namen stehen", "08.01.2027", "nach 14 Tagen gelöscht, in Sicherungen erst mit deren Ablauf."]) {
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
