// "Meine Benachrichtigungen" (ADR 0113): the list with its read mark, older
// notices on request, and plain words when something does not work.
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import axe from "axe-core";
import { afterEach, describe, expect, it, vi } from "vitest";
import { NoticesPage } from "../src/Notices";
import { PAGE_SIZE, parseNotice, readNotices, type Notice } from "../src/noticesApi";

afterEach(cleanup);

const row = (id: number, more: object = {}) => ({ id, title: `Meter ${id}`, text: "t", workflow: "meter-readings", urgency: "info", created_at: "2026-12-01T09:00:00+00:00", read: false, href: `/notifications/${id}`, ...more });
const notice = (id: number, more: object = {}) => parseNotice(row(id, more)) as Notice;
const answer = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });

describe("the notices of a person", () => {
  it("lists them, leads to each and marks one as read", async () => {
    const mark = vi.fn(async () => true);
    render(<NoticesPage lang="de" csrf="c" mark={mark} read={async () => ({ notices: [notice(2, { urgency: "urgent" }), notice(1, { read: true, nobody_reached: true })], older: false })} />);
    const list = within(await screen.findByRole("list", { name: "Meine Benachrichtigungen" }));
    expect(list.getByRole("link", { name: "Meter 2" }).getAttribute("href")).toBe("/notifications/2");
    expect(list.getAllByText("Neu")).toHaveLength(1);
    expect(list.getByText("Dringend")).toBeTruthy();
    expect(list.getAllByText(/Dieser Bescheid hat niemanden erreicht/)).toHaveLength(1);
    expect(screen.getByText("1 ungelesene Benachrichtigung in dieser Liste.")).toBeTruthy();
    expect((await axe.run(document.body, { rules: { region: { enabled: false } } })).violations).toEqual([]);
    await act(async () => {
      fireEvent.click(list.getByRole("button", { name: "Als gelesen markieren: Meter 2" }));
    });
    expect(mark).toHaveBeenCalledWith(2, "c");
    expect(screen.getByText("Alles gelesen.")).toBeTruthy();
    expect(screen.getByRole("status").textContent).toBe("„Meter 2“ ist als gelesen markiert.");
    expect(document.activeElement).toBe(list.getByRole("link", { name: "Meter 2" }));
  });

  it("keeps a notice unread when flow-api did not take the mark", async () => {
    render(<NoticesPage lang="de" csrf="c" mark={async () => false} read={async () => ({ notices: [notice(2)], older: false })} />);
    const button = await screen.findByRole("button", { name: /Als gelesen markieren/ });
    await act(async () => {
      fireEvent.click(button);
    });
    expect(screen.getByText(/konnte nicht als gelesen markiert werden/)).toBeTruthy();
    expect(screen.getByText("Neu")).toBeTruthy();
  });

  it("adds older ones and keeps what is shown when that fails", async () => {
    const read = vi
      .fn<typeof readNotices>()
      .mockResolvedValueOnce({ notices: [notice(9)], older: true })
      .mockResolvedValueOnce("failed")
      .mockResolvedValueOnce({ notices: [notice(3)], older: false });
    render(<NoticesPage lang="en" csrf="c" read={read} />);
    const button = await screen.findByRole("button", { name: "Show older" });
    await act(async () => {
      fireEvent.click(button);
    });
    expect(screen.getByRole("link", { name: "Meter 9" })).toBeTruthy();
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    });
    expect(read).toHaveBeenLastCalledWith(9);
    expect(screen.getByRole("link", { name: "Meter 3" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Show older" })).toBeNull();
  });

  it("says that there are none, and asks for the sign-in", async () => {
    render(<NoticesPage lang="de" csrf="c" read={async () => ({ notices: [], older: false })} />);
    expect(await screen.findByText("Sie haben keine Benachrichtigungen.")).toBeTruthy();
    cleanup();
    const go = vi.fn();
    await act(async () => {
      render(<NoticesPage lang="de" csrf="c" go={go} read={async () => "signed-out"} />);
    });
    expect(go).toHaveBeenCalled();
  });

  it("reads a page without the tasks and knows that there are more", async () => {
    const asked: string[] = [];
    const many = Array.from({ length: PAGE_SIZE + 1 }, (_, i) => row(100 - i));
    const found = await readNotices(7, async (path) => {
      asked.push(path);
      return answer(200, { notifications: many });
    });
    expect(asked).toEqual([`/api/v1/me/notifications?tasks=false&limit=${PAGE_SIZE + 1}&before=7`]);
    expect(typeof found === "string" ? found : [found.notices.length, found.older]).toEqual([PAGE_SIZE, true]);
    expect(await readNotices(null, async () => answer(401, {}))).toBe("signed-out");
    expect(await readNotices(null, async () => answer(200, {}))).toBe("failed");
    expect(await readNotices(null, async () => Promise.reject(new Error("down")))).toBe("failed");
  });
});
