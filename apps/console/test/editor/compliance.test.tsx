import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ComplianceFields, withCompliance } from "../../src/editor/ComplianceFields";
import { canJump, complianceField, fitPanel } from "../../src/editor/jump";
import type { Definition } from "../../src/editor/structure";

afterEach(cleanup);

const BASE: Definition = { apiVersion: "flow.papaia/v1beta1", kind: "Workflow", metadata: { name: "w" }, spec: { steps: [] } };

describe("the category under Regulation (EU) 2024/1689 in the settings of the workflow", () => {
  it("stores the category and asks for the area of a high-risk use", () => {
    const onApply = vi.fn();
    const { rerender } = render(<ComplianceFields lang="de" definition={BASE} readOnly={false} onApply={onApply} />);
    const category = screen.getByRole("combobox", { name: "Einstufung nach der KI-Verordnung" }) as HTMLSelectElement;
    expect(category.value).toBe("");
    // A prohibited practice is never offered: it is never released.
    expect([...category.options].map((o) => o.value)).toEqual(["", "minimal", "transparency", "high_risk", "not_ai"]);
    fireEvent.change(category, { target: { value: "minimal" } });
    expect((onApply.mock.calls[0]?.[0] as { spec: { compliance: unknown } }).spec.compliance).toEqual({ ai_act: "minimal" });
    const high = withCompliance(BASE, { ai_act: "high_risk" });
    rerender(<ComplianceFields lang="de" definition={high} readOnly={false} onApply={onApply} />);
    expect(screen.getByRole("combobox", { name: "Bereich nach Anhang III" })).toBeTruthy();
    const told = withCompliance(BASE, { ai_act: "transparency" });
    rerender(<ComplianceFields lang="de" definition={told} readOnly={false} onApply={onApply} />);
    fireEvent.click(screen.getByRole("checkbox", { name: /Die Betroffenen werden darauf hingewiesen/ }));
    expect((onApply.mock.calls.at(-1)?.[0] as { spec: { compliance: unknown } }).spec.compliance).toEqual({ ai_act: "transparency", ai_disclosure: true });
  });

  it("drops the area and the notice that no longer fit, and an empty block", () => {
    const full = withCompliance(BASE, { ai_act: "high_risk", annex_iii_area: "education", purpose: "x" });
    const onApply = vi.fn();
    render(<ComplianceFields lang="de" definition={full} readOnly={false} onApply={onApply} />);
    fireEvent.change(screen.getByRole("combobox", { name: "Einstufung nach der KI-Verordnung" }), { target: { value: "minimal" } });
    expect((onApply.mock.calls[0]?.[0] as { spec: { compliance: unknown } }).spec.compliance).toEqual({ ai_act: "minimal", purpose: "x" });
    expect((withCompliance(withCompliance(BASE, { ai_act: "minimal" }), { ai_act: "" }).spec as Record<string, unknown>).compliance).toBeUndefined();
  });
});

describe("where a finding of the release check is fixed", () => {
  it("maps the findings of the regulation to their fields", () => {
    expect(complianceField({ code: "FLOW-COMPLIANCE-CATEGORY-MISSING", path: "/spec" })).toBe("flow-ai-act");
    expect(complianceField({ code: "FLOW-COMPLIANCE-ANNEX-AREA", path: "/spec/compliance" })).toBe("flow-ai-annex");
    expect(complianceField({ code: "FLOW-COMPLIANCE-DISCLOSURE", path: "/spec/compliance" })).toBe("flow-ai-disclosure");
    expect(complianceField({ code: "FLOW-COMPLIANCE-DPIA-MISSING", path: "/spec/compliance" })).toBe("flow-compliance");
    expect(canJump({ code: "FLOW-COMPLIANCE-CATEGORY-MISSING", path: "/spec" })).toBe(true);
    expect(canJump({ code: "FLOW-SCHEDULE-NO-SA", path: "" })).toBe(true);
    expect(canJump({ code: "FLOW-X", path: "/spec/steps/2/input/text" })).toBe(true);
    expect(canJump({ code: "FLOW-X", path: "" })).toBe(false);
  });

  it("keeps a panel inside the window", () => {
    const panel = document.createElement("div");
    let left = -40;
    panel.getBoundingClientRect = () => ({ left, right: left + 400, top: 0, bottom: 0, width: 400, height: 0, x: left, y: 0, toJSON: () => ({}) });
    fitPanel(panel, 1000);
    expect(panel.style.left).toBe("0px");
    left = 700;
    fitPanel(panel, 1000);
    expect(panel.style.left).toBe("-116px");
  });
});
