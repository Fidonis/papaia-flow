// "Firmenwissen mitgeben" of a model step in the browser (ADR 0219): a new
// step has it on, and the form names a later mail that sends the result.
import { expect, test } from "@playwright/test";

test("a new model step uses the company memory and names the step that sends its result", async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 1700 });
  await page.goto("/workflows");
  await page.getByRole("button", { name: "Anna Albrecht" }).click();
  await page.getByRole("link", { name: "Neuer Ablauf" }).click();
  await page.getByLabel("Titel", { exact: true }).fill("Antwort mit Firmenwissen");
  await page.getByLabel("Ordner", { exact: true }).selectOption("/personal");
  await page.getByRole("button", { name: "Ablauf anlegen" }).click();

  const insert = async (point: string, block: string): Promise<void> => {
    await page.getByRole("button", { name: point }).click();
    await page.getByRole("dialog", { name: "Baustein wählen" }).getByRole("button", { name: block, exact: true }).click();
  };
  await insert("Auslöser einfügen", "Formular");
  await page.keyboard.press("Escape");
  await insert("Schritt nach Formular einfügen", "Modell befragen");
  const form = page.getByRole("form", { name: "Einstellungen für Modell befragen" });
  const box = form.getByRole("checkbox", { name: "Firmenwissen mitgeben" });
  await expect(box).toBeChecked();
  await expect(form.getByText(/gibt das Ergebnis nach außen/)).toHaveCount(0);
  await page.keyboard.press("Escape");

  await insert("Schritt nach Modell befragen einfügen", "Mail senden");
  const mail = page.getByRole("form", { name: "Einstellungen für Mail senden" });
  await mail.getByRole("textbox", { name: "Text", exact: true }).fill("${steps.llm.output.text}");
  await mail.getByRole("button", { name: "Übernehmen" }).click();

  await page.getByRole("button", { name: "Aktionen für Modell befragen" }).click();
  await page.getByRole("menuitem", { name: "Einstellungen …" }).click();
  await expect(form.getByText("Der Schritt „Mail senden“ gibt das Ergebnis nach außen.")).toBeVisible();
  await box.scrollIntoViewIfNeeded();
  await page.screenshot({ animations: "disabled", path: info.outputPath("company-memory.png") });
  await box.uncheck();
  await expect(form.getByText(/gibt das Ergebnis nach außen/)).toHaveCount(0);
});
