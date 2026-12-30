// Help on demand (feedback 2026-12-29): explanations are hidden at first,
// open in place with a small button, and stay the description of their input.
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import { Help, HelpLabel, Section } from "../src/kit";

afterEach(cleanup);

describe("help on demand", () => {
  it("is hidden at first and opens and closes with its button", async () => {
    const user = userEvent.setup();
    render(
      <Help lang="de" id="h" about="Ordner">
        <p>Der Ordner bestimmt, wer den Ablauf sieht.</p>
      </Help>,
    );
    const button = screen.getByRole("button", { name: "Hilfe zu „Ordner“" });
    const body = document.getElementById("h");
    expect(button.getAttribute("aria-controls")).toBe("h");
    expect(button.getAttribute("aria-expanded")).toBe("false");
    expect(body?.hidden).toBe(true);
    await user.click(button);
    expect(button.getAttribute("aria-expanded")).toBe("true");
    expect(body?.hidden).toBe(false);
    await user.click(button);
    expect(body?.hidden).toBe(true);
  });

  it("keeps the hidden help as the description of its input", () => {
    render(
      <div>
        <HelpLabel lang="de" htmlFor="f" label="Ordner" help={<p>Wer den Ablauf sieht.</p>} />
        <select id="f" aria-describedby="f-help" />
      </div>,
    );
    const input = screen.getByRole("combobox", { name: "Ordner" });
    expect(document.getElementById("f-help")?.hidden).toBe(true);
    // Hidden but referenced: a screen reader still reads it with the input.
    const described = document.getElementById(input.getAttribute("aria-describedby") ?? "");
    expect(described?.textContent).toBe("Wer den Ablauf sieht.");
  });

  it("puts what a section is for behind a button after its heading, and keeps a plain description visible", () => {
    render(
      <>
        <Section lang="de" title="Verbindungen" id="c" about="Ziele außerhalb des Katalogs." />
        <Section title="Fragen" id="q" description="Frage 2 von 5" />
      </>,
    );
    expect(document.getElementById("c-about")?.hidden).toBe(true);
    expect(screen.getByRole("button", { name: "Hilfe zu „Verbindungen“" })).toBeTruthy();
    expect(screen.getByText("Frage 2 von 5").closest("[hidden]")).toBeNull();
  });
});
