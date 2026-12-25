// The field for who decides or is told (round 2, no. 4): a name is typed,
// the directory's matches are offered, the id is stored and the name shown.
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Directory } from "../src/directoryApi";
import { PrincipalInput } from "../src/PrincipalInput";

afterEach(cleanup);

const ANNA = { id: "57e678de-690d-4783-9323-9e933ece3e02", display: "Anna Albrecht (anna)" };

function directory(): Directory {
  return {
    search: vi.fn(async (kind: string, text: string) => (kind === "persons" && "anna albrecht (anna)".includes(text.toLowerCase()) ? [ANNA] : [])),
    names: vi.fn(async (ids: readonly string[]) => (ids.includes(ANNA.id) ? [ANNA] : [])),
  };
}

describe("PrincipalInput", () => {
  it("offers the matches and stores the person's id, not the name", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<PrincipalInput id="who" lang="de" kind="persons" value="" onChange={onChange} directory={directory()} />);
    const field = screen.getByRole("combobox");
    await user.type(field, "Anna");
    await waitFor(() => expect(document.querySelectorAll("#who-directory option")).toHaveLength(1));
    await user.clear(field);
    await user.type(field, ANNA.display);
    expect(onChange).toHaveBeenLastCalledWith(ANNA.id);
    expect(screen.getByText("Gewählt: Anna Albrecht (anna). Gespeichert wird die Person, nicht der Name.")).toBeTruthy();
  });

  it("shows a stored id by its name, and keeps a value the directory does not know", async () => {
    const { unmount } = render(<PrincipalInput id="who" lang="de" kind="persons" value={ANNA.id} onChange={vi.fn()} directory={directory()} />);
    await waitFor(() => expect((screen.getByRole("combobox") as HTMLInputElement).value).toBe(ANNA.display));
    unmount();
    render(<PrincipalInput id="who" lang="de" kind="persons" value="${trigger.data.lead}" onChange={vi.fn()} directory={directory()} />);
    expect((screen.getByRole("combobox") as HTMLInputElement).value).toBe("${trigger.data.lead}");
    expect(screen.getByText("Namen eintippen und einen Vorschlag aus der Liste wählen.")).toBeTruthy();
  });
});
