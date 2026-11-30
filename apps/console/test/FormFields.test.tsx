import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { fieldsOf, readFields } from "../src/fieldRules";
import { FormFields } from "../src/FormFields";

afterEach(cleanup);

// A field marked "geheim" (FLO-53-A6): `writeOnly: true` in the schema,
// `secret: true` as flow-api lists it.
describe("a secret form field", () => {
  it("is read from flow-api and from the schema", () => {
    const listed = readFields([
      { name: "pin", label: "PIN", kind: "text", required: true, secret: true },
      { name: "note", label: "Notiz", kind: "text", secret: "yes" },
    ]);
    expect(listed.map((f) => [f.name, f.secret])).toEqual([
      ["pin", true],
      ["note", false],
    ]);
    const derived = fieldsOf({
      properties: { pin: { type: "string", writeOnly: true }, note: { type: "string" } },
    });
    expect(derived.map((f) => [f.name, f.secret])).toEqual([
      ["pin", true],
      ["note", false],
    ]);
  });

  it("is masked while it is filled in and not offered for autofill", () => {
    const fields = readFields([
      { name: "pin", label: "PIN", kind: "text", required: true, secret: true },
      { name: "note", label: "Notiz", kind: "text" },
    ]);
    render(<FormFields lang="de" fields={fields} values={{ pin: "1234", note: "x" }} errors={[]} onChange={() => undefined} />);
    const pin = screen.getByLabelText(/PIN/) as HTMLInputElement;
    expect(pin.type).toBe("password");
    expect(pin.autocomplete).toBe("off");
    const note = screen.getByLabelText(/Notiz/) as HTMLInputElement;
    expect(note.type).toBe("text");
  });
});
