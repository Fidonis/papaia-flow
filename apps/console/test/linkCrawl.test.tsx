// No link of the console leads to the fallback page (FLOW-052). The crawl
// starts at every page of the page list (ui/pages.yaml, which flow-api's
// navigation equals) and at the pages with an id the stand-in data names,
// follows every link the pages show, and sends the form once to follow the
// link to its run. A path no page of the console takes shows only the line
// "Angemeldet als …": that is the fallback.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import type { SessionState } from "../src/session";

const SESSION: SessionState = {
  kind: "signed-in",
  name: "Dana Dietrich",
  roles: ["flow-member", "flow-author", "flow-admin"],
  csrf: "c",
};
const FALLBACK = "Angemeldet als Dana Dietrich";
// flow-api renders these pages itself; they are not pages of the bundle.
const OWN_PAGES = new Set(["/help", "/_kit/specimen"]);
const MAX_PAGES = 60;

function answer(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

const ROUTES: Readonly<Record<string, unknown>> = {
  "/auth/tasks": {
    tasks: [
      {
        id: "flow:approval:1",
        source: "flow",
        source_label: "Flow",
        kind: "run_approval",
        title: "Urlaubsantrag freigeben",
        due_at: "2026-12-02T09:00:00+00:00",
        link: "/tasks/approvals/1",
      },
    ],
    count: 1,
  },
  "/api/v1/runs": {
    runs: [{ run_id: 7, workflow: "leave-request", workflow_title: "Urlaubsantrag", state: "failed", started_at: "2026-11-20T08:00:00Z" }],
    next_before: null,
  },
  "/api/v1/runs/7": {
    run_id: 7,
    workflow: "leave-request",
    workflow_title: "Urlaubsantrag",
    state: "failed",
    payload_view: "full",
    steps: [],
    actions: [],
  },
  "/api/v1/forms": { forms: [{ workflow: "leave-request", title: "Urlaubsantrag", fields: [] }] },
  "/api/v1/library": {
    workflows: [
      {
        workflow: "leave-request",
        title: "Urlaubsantrag",
        description: "",
        status: "active",
        triggers: ["form@1"],
        last_run: { run_id: 7, state: "failed", started_at: "2026-11-20T08:00:00Z" },
        owner: "Dana Dietrich",
        folder: "personal",
      },
    ],
    folders: ["personal"],
  },
  "/api/v1/start/templates": { templates: [] },
};

beforeEach(() => {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: true,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, init?: RequestInit) => {
      const path = input.split("?", 1)[0] as string;
      if (init?.method === "POST" && path === "/api/v1/forms/leave-request/submissions") {
        return answer(201, { run_id: 7 });
      }
      return path in ROUTES ? answer(200, ROUTES[path]) : answer(404, { code: "FLOW-API-NOT-FOUND" });
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

/** Paths of the page list without an id in them. */
function listedPages(): string[] {
  // The tests run in apps/console (vitest's root).
  const yaml = readFileSync(resolve(process.cwd(), "../../ui/pages.yaml"), "utf-8");
  const paths = [...yaml.matchAll(/^\s+path: (\S+)$/gm)].map((m) => m[1] as string);
  return [...new Set(paths.filter((p) => !p.includes("{") && !OWN_PAGES.has(p)))];
}

async function settle(): Promise<void> {
  for (let i = 0; i < 6; i += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

/** Links of the console's own pages in what is shown. */
function links(container: HTMLElement): string[] {
  return [...container.querySelectorAll("a[href]")]
    .map((a) => a.getAttribute("href") as string)
    .filter((href) => href.startsWith("/") && !href.startsWith("//"))
    .filter((href) => !href.startsWith("/auth/") && !href.startsWith("/api/"))
    .filter((href) => !OWN_PAGES.has(href.split("?", 1)[0] as string));
}

async function open(address: string): Promise<{ fallback: boolean; found: string[] }> {
  const url = new URL(address, "https://flow.test");
  const { container } = render(<App lang="de" read={async () => SESSION} go={vi.fn()} path={url.pathname} search={url.search} />);
  await settle();
  const fallback = container.textContent === FALLBACK;
  const found = links(container);
  cleanup();
  return { fallback, found };
}

describe("links of the console", () => {
  it("lead to a page of the console, never to the fallback page", async () => {
    const queue = [...listedPages(), "/runs/7", "/forms/leave-request", "/workflows/leave-request/edit"];
    expect(queue).toContain("/runs");
    const seen = new Set<string>();
    const fallbacks: string[] = [];
    while (queue.length > 0 && seen.size < MAX_PAGES) {
      const address = queue.shift() as string;
      if (seen.has(address)) {
        continue;
      }
      seen.add(address);
      const { fallback, found } = await open(address);
      if (fallback) {
        fallbacks.push(address);
      }
      queue.push(...found.filter((f) => !seen.has(f)));
    }
    expect(fallbacks).toEqual([]);
    expect(seen.size).toBeGreaterThan(10);
    expect(seen).toContain("/runs");
  }, 60_000);

  it("follow the link of a sent form to a page of the console", async () => {
    const { container } = render(<App lang="de" read={async () => SESSION} go={vi.fn()} path="/forms/leave-request" search="" />);
    fireEvent.click(await screen.findByRole("button", { name: "Senden" }));
    await settle();
    const found = links(container);
    cleanup();
    expect(found.length).toBeGreaterThan(0);
    for (const address of found) {
      expect(await open(address), address).toMatchObject({ fallback: false });
    }
  });
});
