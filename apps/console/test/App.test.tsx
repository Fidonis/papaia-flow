import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import type { SessionState } from "../src/session";

afterEach(cleanup);

function shown(state: SessionState, extra: Partial<Parameters<typeof App>[0]> = {}) {
  const go = vi.fn();
  render(<App lang="de" read={async () => state} go={go} {...extra} />);
  return { go };
}

describe("App", () => {
  it("shows the person's name and leaves heading and sign-out to the frame", async () => {
    shown({ kind: "signed-in", name: "Anna Albrecht", roles: ["flow-member"], csrf: "c" });
    expect(await screen.findByText("Angemeldet als Anna Albrecht")).toBeTruthy();
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
    expect(screen.queryByRole("button", { name: "Abmelden" })).toBeNull();
  });

  it("says a path no page takes is not found and leads back", async () => {
    shown({ kind: "signed-in", name: "Anna", roles: ["flow-member"], csrf: "c" }, { path: "/workflows/gibt-es-nicht" });
    expect(await screen.findByRole("heading", { name: "Seite nicht gefunden" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Zur Übersicht" }).getAttribute("href")).toBe("/");
    expect(screen.getByRole("link", { name: "Zu den Abläufen" }).getAttribute("href")).toBe("/workflows");
  });

  it("renders a name as text, never as markup", async () => {
    shown({ kind: "signed-in", name: "<img src=x onerror=alert(1)>", roles: [], csrf: "c" });
    expect(await screen.findByText("Angemeldet als <img src=x onerror=alert(1)>")).toBeTruthy();
    expect(document.querySelector("img")).toBeNull();
  });

  it("explains Kein Zugang with the contact and the reference", async () => {
    shown({ kind: "no-access", name: "Carla", contact: "IT-Service", reference: "k-1", csrf: "c" });
    expect(await screen.findByText("Sie haben keinen Zugang zu Flow.")).toBeTruthy();
    expect(screen.getByText("Zugang erhalten Sie über IT-Service.")).toBeTruthy();
    expect(document.querySelector('[data-pk-part="id"]')?.textContent).toBe("Kennung: k-1");
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
  });

  it("says when no contact point is set", async () => {
    shown({ kind: "no-access", name: "Carla", contact: null, reference: "", csrf: "c" });
    expect(await screen.findByText("Ansprechstelle nicht hinterlegt.")).toBeTruthy();
    expect(screen.queryByText(/Kennung/)).toBeNull();
  });

  it("sends a person without a session to the sign-in", async () => {
    const { go } = shown({ kind: "signed-out" });
    await act(async () => {});
    expect(go).toHaveBeenCalledWith(expect.stringMatching(/^\/auth\/login\?return_to=/));
    expect(screen.getByRole("status").textContent).toBe("Flow wird geladen …");
  });

  it("offers a retry with the kit's button when flow-api is unreachable", async () => {
    const read = vi
      .fn<() => Promise<SessionState>>()
      .mockResolvedValueOnce({ kind: "unreachable" })
      .mockResolvedValueOnce({ kind: "signed-in", name: "Anna", roles: [], csrf: "c" });
    render(<App lang="en" read={read} go={vi.fn()} />);
    const retry = await screen.findByRole("button", { name: "Try again" });
    expect(retry.className).toBe("pk-btn");
    expect(screen.getByRole("alert").textContent).toContain("Flow is currently not reachable.");
    fireEvent.click(retry);
    expect(await screen.findByText("Signed in as Anna")).toBeTruthy();
  });

  it("opens the run view on the path of a run, reading it with the session", async () => {
    const fetcher = vi.fn(async () => new Response("{}", { status: 404 }));
    vi.stubGlobal("fetch", fetcher);
    try {
      shown({ kind: "signed-in", name: "Anna", roles: [], csrf: "c" }, { path: "/runs/42" });
      expect(await screen.findByText("Diese Seite gibt es nicht, oder Sie dürfen sie nicht sehen.")).toBeTruthy();
      expect(fetcher).toHaveBeenCalledWith("/api/v1/runs/42", expect.objectContaining({ credentials: "same-origin" }));
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("reads the result of a decision once when the approval page comes back from the sign-in", async () => {
    const fetcher = vi.fn(async (path: string) =>
      path === "/auth/decision/r-1"
        ? new Response(JSON.stringify({ task: 7, status: 200, body: { decided: true } }), { status: 200 })
        : new Response("{}", { status: 404 }),
    );
    vi.stubGlobal("fetch", fetcher);
    try {
      shown({ kind: "signed-in", name: "Ben", roles: ["flow-member"], csrf: "c" }, { path: "/tasks/approvals/7", search: "?decision=r-1" });
      expect(await screen.findByText("Erledigt. Der Lauf geht weiter.")).toBeTruthy();
      expect(fetcher).toHaveBeenCalledWith("/auth/decision/r-1", expect.objectContaining({ credentials: "same-origin" }));
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
