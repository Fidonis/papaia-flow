import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { Refusal } from "../src/releaseApi";
import { ReviewPage } from "../src/Review";
import { VersionsPage } from "../src/Versions";

afterEach(cleanup);

const HIDDEN = "Diese Seite gibt es nicht, oder Sie dürfen sie nicht sehen.";
const pages = {
  review: (r: Refusal) => {
    const read = async () => r;
    render(<ReviewPage lang="de" csrf="c" releaseId="12" slot="reviewer" read={read} />);
  },
  versions: (r: Refusal) => {
    const read = async () => r;
    render(<VersionsPage lang="de" csrf="c" workflow="ra1" read={read} />);
  },
};

describe.each(["review", "versions"] as const)("a refused load of the page %s", (page) => {
  it("offers a new sign-in after the end of the session", async () => {
    pages[page]({ kind: "refused", status: 401, code: "FLOW-API-UNAUTHENTICATED" });
    expect(await screen.findByText(/Ihre Anmeldung ist abgelaufen\./)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Erneut anmelden" }).getAttribute("href")).toMatch(/^\/auth\/login\?return_to=/);
    expect(screen.queryByText(HIDDEN)).toBeNull();
  });

  it.each([403, 404])("says that the page does not exist for %i", async (status) => {
    pages[page]({ kind: "refused", status, code: "FLOW-API-NOT-FOUND" });
    expect(await screen.findByText(HIDDEN)).toBeTruthy();
  });

  it("names every other refusal by its own words", async () => {
    pages[page]({ kind: "refused", status: 503, code: "FLOW-API-X", title: "Die Datenbank fehlt.", next: "Warten Sie kurz." });
    expect(await screen.findByText(/Die Datenbank fehlt\./)).toBeTruthy();
    expect(screen.getByText(/Warten Sie kurz\./)).toBeTruthy();
    expect(screen.queryByText(HIDDEN)).toBeNull();
  });

  it("says that Flow is not reachable", async () => {
    pages[page]({ kind: "refused", status: 0, code: "" });
    expect(await screen.findByText(/Flow ist gerade nicht erreichbar\./)).toBeTruthy();
  });
});
