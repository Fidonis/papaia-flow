// A choice of the frame that the platform could not store: the page says so
// once, in words, and takes the marker out of the address.
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { App, FRAME_UNSAVED } from "../src/App";

afterEach(cleanup);

describe("a frame choice that was not stored", () => {
  it("shows a sentence instead of an error document", async () => {
    const read = () => Promise.resolve({ kind: "signed-in", csrf: "c", name: "Anna", roles: [], contact: null } as never);
    render(<App lang="de" read={read} path="/somewhere-unknown" search={`?${FRAME_UNSAVED}`} go={() => undefined} />);
    expect(await screen.findByText(/Die Einstellung wurde nicht gespeichert/)).toBeTruthy();
  });
});
