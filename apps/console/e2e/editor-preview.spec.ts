// FLO-10-A1 in the browser: the editor's preview of a form trigger shows the
// form as its page does. The draft `antrag` of the stand-in (e2e/server.py)
// has a form trigger with five fields; the form page is described from the
// same definition by flow-api's own code.
import { expect, test, type Locator, type Page } from "@playwright/test";

/** Per field: its label, the kind of control, whether it is required and its bounds. */
async function shape(root: Locator): Promise<string[]> {
  return root.locator(".pk-field").evaluateAll((fields) =>
    fields.map((field) => {
      const label = field.querySelector("label")?.textContent ?? "";
      const control = field.querySelector("input, select, textarea");
      const kind = control instanceof HTMLInputElement ? control.type : (control?.tagName.toLowerCase() ?? "");
      const bounds = `${control?.getAttribute("min") ?? ""}-${control?.getAttribute("max") ?? ""}`;
      return `${label}|${kind}|${control?.hasAttribute("required") ? "required" : ""}|${bounds}`;
    }),
  );
}

async function signIn(page: Page, path: string): Promise<void> {
  await page.goto(path);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: "Anna Albrecht" }).click();
}

test("FLO-10-A1: the preview in the editor is the form page", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await signIn(page, "/workflows/antrag/edit");
  await page.getByRole("button", { name: "Vorschau des Formulars „Antrag stellen“" }).click();
  const preview = page.getByRole("region", { name: "Vorschau" });
  await expect(preview.getByRole("heading", { name: "Antrag stellen" })).toBeVisible();
  const previewed = await shape(preview);
  expect(previewed).toHaveLength(5);

  // The narrow view of the preview keeps every field within 320 px.
  await preview.getByRole("button", { name: "Schmal (320 px)" }).click();
  const frame = page.locator(".flow-editor-preview-frame");
  expect((await frame.boundingBox())?.width ?? 999).toBeLessThanOrEqual(320);

  // Nothing is sent from the preview: the browser's checks answer.
  let sent = false;
  page.on("request", (r) => {
    sent ||= r.method() === "POST" && r.url().includes("/submissions");
  });
  await preview.getByRole("button", { name: "Senden" }).click();
  await expect(preview.getByText("Bitte füllen Sie „Betreff“ aus.")).toBeVisible();
  expect(sent).toBe(false);

  await page.goto("/forms/antrag");
  await expect(page.getByRole("heading", { name: "Antrag stellen" })).toBeVisible();
  expect(await shape(page.locator("main"))).toEqual(previewed);
});
