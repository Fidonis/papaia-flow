// The page a mail leads to (ADR 0113): the person's own notice with its text,
// marked as read, and a plain answer for one that is not theirs.
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { NoticePage } from "../src/NoticePage";
import { markRead, parseNotice, readNotice, type NoticeAnswer } from "../src/noticesApi";

afterEach(cleanup);

const ROW = {
  id: 7,
  kind: "step",
  urgency: "urgent",
  title: "Meter 12",
  text: "Reading of <b>meter</b> 12\n\nPlease check.",
  href: "/notifications/7",
  workflow: "meter-readings",
  created_at: "2026-12-01T09:00:00+00:00",
  read: false,
};

const answer = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });

function shown(found: NoticeAnswer, mark = vi.fn(async () => true), go = vi.fn()) {
  render(<NoticePage lang="de" id="7" csrf="c" read={async () => found} mark={mark} go={go} />);
  return { mark, go };
}

describe("one notice", () => {
  it("shows the text as plain text and marks it read", async () => {
    const { mark } = shown({ kind: "found", notice: parseNotice(ROW)! });
    expect(await screen.findByRole("heading", { name: "Meter 12" })).toBeTruthy();
    expect(screen.getByText("Reading of <b>meter</b> 12")).toBeTruthy();
    expect(screen.getByText("Please check.")).toBeTruthy();
    expect(screen.getByText("Dringend")).toBeTruthy();
    expect(screen.getByText(/„meter-readings“/)).toBeTruthy();
    expect(screen.getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual(["/notifications"]);
    await waitFor(() => expect(mark).toHaveBeenCalledWith(7, "c"));
    expect((await axe.run(document.body, { rules: { region: { enabled: false } } })).violations).toEqual([]);
  });

  it("does not mark a read one again and leads to the task it names", async () => {
    const { mark } = shown({ kind: "found", notice: parseNotice({ ...ROW, read: true, href: "/tasks/approvals/3", created_at: "x" })! });
    expect((await screen.findByRole("link", { name: "Aufgabe öffnen" })).getAttribute("href")).toBe("/tasks/approvals/3");
    expect(mark).not.toHaveBeenCalled();
  });

  it("tells the starter that it reached nobody, and shows no text that is held back", async () => {
    shown({ kind: "found", notice: parseNotice({ ...ROW, nobody_reached: true, withheld: true, text: "pointer" })! });
    expect(await screen.findByText("Dieser Bescheid hat niemanden erreicht. Sie sehen ihn, weil Sie den Ablauf gestartet haben.")).toBeTruthy();
    expect(screen.getByText("Der Inhalt wird Ihnen hier nicht angezeigt.")).toBeTruthy();
    expect(screen.queryByText("pointer")).toBeNull();
  });

  it("says plainly that a notice is not there for the person", async () => {
    const { mark } = shown({ kind: "hidden" });
    expect(await screen.findByText("Sie ist nicht an Sie gerichtet, oder sie wurde gelöscht.")).toBeTruthy();
    expect(mark).not.toHaveBeenCalled();
  });

  it("asks for the sign-in and offers a retry", async () => {
    const { go } = shown({ kind: "signed-out" });
    await waitFor(() => expect(go).toHaveBeenCalled());
    cleanup();
    const read = vi.fn<() => Promise<NoticeAnswer>>().mockResolvedValueOnce({ kind: "unreachable" }).mockResolvedValue({ kind: "hidden" });
    render(<NoticePage lang="en" id="7" csrf="c" read={read} />);
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByText("There is no such notification for you")).toBeTruthy();
  });

  it("follows no link out of the tasks", () => {
    expect(parseNotice({ ...ROW, href: "https://example.org/tasks/approvals/3" })?.target).toBeNull();
    expect(parseNotice({ ...ROW, href: "//example.org" })?.target).toBeNull();
    expect(parseNotice({ ...ROW, id: "7" })).toBeNull();
    expect(parseNotice([])).toBeNull();
  });

  it("TEL-16 leads from a request for debug to its release with one press", () => {
    const asked = { ...ROW, kind: "trace_debug", workflow: "offer", href: "/notifications/41" };
    expect(parseNotice(asked)?.target).toBe("/workflows/offer/debug");
    for (const workflow of ["../admin", "Offer", "//example.org", ""]) {
      expect(parseNotice({ ...asked, workflow })?.target).toBeNull();
    }
  });

  it("reads and marks through flow-api", async () => {
    expect((await readNotice("7", async () => answer(200, ROW))).kind).toBe("found");
    expect((await readNotice("7", async () => answer(404, {}))).kind).toBe("hidden");
    expect((await readNotice("7", async () => answer(401, {}))).kind).toBe("signed-out");
    expect((await readNotice("7", async () => answer(200, {}))).kind).toBe("unreachable");
    expect((await readNotice("7", async () => Promise.reject(new Error("down")))).kind).toBe("unreachable");
    const sent = vi.fn(async () => answer(200, {}));
    expect(await markRead(7, "c", sent)).toBe(true);
    expect(sent.mock.calls[0]?.[0 as never]).toBe("/api/v1/me/notifications/7/read");
    expect(await markRead(7, "c", async () => Promise.reject(new Error("down")))).toBe(false);
  });

  it("is a page of the console", async () => {
    render(<App lang="de" path="/notifications/7" search="" read={async () => ({ kind: "signed-in", name: "Anna", csrf: "c", roles: [] }) as never} />);
    await waitFor(() => expect(screen.queryByText("Diese Seite gibt es nicht")).toBeNull());
  });
});
