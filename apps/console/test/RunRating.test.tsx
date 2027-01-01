import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Fetch } from "../src/api";
import { RunRating } from "../src/RunRating";

afterEach(cleanup);

/** flow-api with the rating of run 7; `refuse` is the status of every change. */
function api(start: Record<string, unknown> | null, refuse?: number) {
  let rating = start?.rating ?? null;
  return vi.fn(async (_path: string, init?: RequestInit) => {
    if (init?.method === "PUT") {
      if (refuse !== undefined) {
        return Response.json({}, { status: refuse });
      }
      const sent = (JSON.parse(String(init.body)) as { rating: string }).rating;
      rating = sent === "withdrawn" ? null : sent;
    }
    return start === null ? Response.json({}, { status: 503 }) : Response.json({ run_id: 7, rateable: true, ...start, rating });
  });
}

async function shown(fetcher: Fetch, lang: "de" | "en" = "de") {
  let out: ReturnType<typeof render> | undefined;
  await act(async () => {
    out = render(<RunRating lang={lang} runId={7} csrf="c" fetcher={fetcher} />);
  });
  return out!;
}

const pressed = (name: string) => screen.getByRole("button", { name }).getAttribute("aria-pressed");

describe("the rating of a run", () => {
  it.each([[{ rateable: false }], [null]])("TEL-11 is not there when the run cannot be rated: %o", async (answer) => {
    const { container } = await shown(api(answer));
    expect(container.innerHTML).toBe("");
  });

  it("TEL-11 is not there when the result is not the person's to judge (404)", async () => {
    const fetcher = vi.fn(async () => Response.json({ code: "FLOW-API-NOT-FOUND" }, { status: 404 }));
    const { container } = await shown(fetcher);
    expect(fetcher).toHaveBeenCalledOnce();
    expect(container.innerHTML).toBe("");
  });

  it("TEL-11 sets, changes and takes back a thumb with the keyboard, and only thanks", async () => {
    const fetcher = api({ rating: null });
    await shown(fetcher);
    const user = userEvent.setup();
    await user.tab();
    await user.keyboard("{Enter}");
    expect([pressed("Hilfreich"), pressed("Nicht hilfreich")]).toEqual(["true", "false"]);
    expect(screen.getByRole("status").textContent).toBe("Danke für Ihre Rückmeldung.");
    expect(document.body.textContent).not.toMatch(/gespeichert/i);
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Hilfreich" }));
    await user.tab();
    await user.keyboard(" ");
    expect([pressed("Hilfreich"), pressed("Nicht hilfreich")]).toEqual(["false", "true"]);
    // The same thumb again, such as by a second person, stays.
    await user.keyboard(" ");
    expect([pressed("Hilfreich"), pressed("Nicht hilfreich")]).toEqual(["false", "true"]);
    await user.tab();
    await user.keyboard("{Enter}");
    expect([pressed("Hilfreich"), pressed("Nicht hilfreich")]).toEqual(["false", "false"]);
    expect(screen.queryByRole("button", { name: "Zurücknehmen" })).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Hilfreich" }));
    expect(screen.getByRole("status").textContent).toBe("");
    const changes = fetcher.mock.calls.filter(([, init]) => init?.method === "PUT");
    expect(changes.map(([path, init]) => [path, String(init?.body)])).toEqual(
      ["up", "down", "down", "withdrawn"].map((rating) => ["/api/v1/runs/7/rating", JSON.stringify({ rating })]),
    );
  });

  it("TEL-11 keeps the thumb when a change is refused and says so", async () => {
    await shown(api({ rating: "up" }, 503));
    await userEvent.click(screen.getByRole("button", { name: "Nicht hilfreich" }));
    expect([pressed("Hilfreich"), pressed("Nicht hilfreich")]).toEqual(["true", "false"]);
    expect(screen.getByRole("status").textContent).toContain("nicht angenommen");
  });

  it("TEL-11 goes away when the traces were switched off meanwhile", async () => {
    const { container } = await shown(api({ rating: "up" }, 404));
    await userEvent.click(screen.getByRole("button", { name: "Hilfreich" }));
    expect(container.innerHTML).toBe("");
  });

  it.each(["de", "en"] as const)("explains on demand and has no accessibility finding (%s)", async (lang) => {
    const { container } = await shown(api({ rating: "down" }), lang);
    const help = screen.getByRole("button", { expanded: false });
    await userEvent.click(help);
    expect(help.getAttribute("aria-expanded")).toBe("true");
    const found = await axe.run(container, { rules: { region: { enabled: false }, "color-contrast": { enabled: false } } });
    expect(found.violations).toEqual([]);
  });
});
