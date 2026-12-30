// If/else in the browser, as the product owner put it: "Ist die Datei ein
// PDF? Dann den Text lesen, sonst mit Fehler abbrechen", and after the branch
// the run goes on in the main line. The first test builds exactly that from
// the defaults; the second lets the PDF lane rejoin the main line only at a
// later step by dragging the end of the lane onto that place; the third does
// it by keyboard and takes it back, guards a step and takes that back, and
// opens a shipped template with conditional ends. Every change is saved; an
// empty "Sonst" is left out of what is stored (a step list has at least one
// step), and the saves of complete drafts pass flow-api's own check, which the
// stand-in of e2e/server.py runs and reports as `test_issues`.
import { readFileSync } from "node:fs";
import { expect, test, type Locator, type Page, type Response } from "@playwright/test";

/** A picked block opens its settings; the test goes on in the canvas. */
async function closeSettings(page: Page): Promise<void> {
  const side = page.locator(".flow-editor-side");
  await expect(side).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(side).toBeHidden();
}

async function signIn(page: Page, path: string): Promise<void> {
  await page.goto(path);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: "Anna Albrecht" }).click();
}

type Step = { readonly id: string; readonly type: string; readonly [key: string]: unknown };
type Steps = readonly Step[];

function stepsOf(definition: string | undefined): Steps {
  const parsed = JSON.parse(definition ?? "{}") as { spec?: { steps?: Steps } };
  return parsed.spec?.steps ?? [];
}

/** The pointers of the empty lists of a stored definition (flow-api refuses each). */
function emptyLists(node: unknown, at = ""): string[] {
  if (Array.isArray(node)) {
    return node.length === 0 ? [at] : node.flatMap((item, index) => emptyLists(item, `${at}/${index}`));
  }
  if (node !== null && typeof node === "object") {
    return Object.entries(node).flatMap(([key, value]) => emptyLists(value, `${at}/${key}`));
  }
  return [];
}

/** What a save sent and what flow-api found in it. */
interface Saved {
  /** The empty lists of the stored definition; flow-api refuses each. */
  readonly empty: readonly string[];
  /** flow-api's findings of the stored definition (the stand-in runs its check). */
  readonly issues: readonly string[];
}

/** Waits for the save of the draft whose steps satisfy the test. */
async function savedWith(page: Page, wanted: (steps: Steps) => boolean): Promise<Saved> {
  const answer = await page.waitForResponse((r) => {
    if (r.request().method() !== "PUT" || !/\/workflows\/[^/]+\/draft$/.test(r.url()) || r.status() !== 200) {
      return false;
    }
    const body = JSON.parse(r.request().postData() ?? "{}") as { definition?: string };
    return wanted(stepsOf(body.definition));
  });
  const body = JSON.parse(answer.request().postData() ?? "{}") as { definition?: string };
  const issues = ((await answer.json()) as { test_issues: string[] }).test_issues;
  return { empty: emptyLists(stepsOf(body.definition), "/spec/steps"), issues };
}

/** A complete draft: nothing empty, and flow-api stores it as it is. */
const COMPLETE: Saved = { empty: [], issues: [] };

/** Picks a block in the block choice of an insert point. */
async function insertAt(page: Page, point: string, block: string, keepOpen = false): Promise<void> {
  await page.getByRole("button", { name: point }).click();
  const choice = page.getByRole("dialog", { name: "Baustein wählen" });
  const wanted = choice.getByRole("button", { name: block, exact: true });
  if (!(await wanted.isVisible())) {
    // A block that needs a file or data the workflow does not bring yet is listed under "Weitere Bausteine".
    await choice.locator("summary").click();
  }
  await wanted.click();
  if (keepOpen) {
    // The settings stay open; the workflow shows beside them.
    await page.getByRole("button", { name: "Ablauf daneben zeigen" }).click();
  } else {
    await closeSettings(page);
  }
}

/** Fills the settings of a step through its menu and gives the save of them. */
async function configure(page: Page, step: string, fill: (form: Locator) => Promise<void>): Promise<Saved> {
  await page.getByRole("button", { name: `Aktionen für ${step}` }).click();
  await page.getByRole("menuitem", { name: "Einstellungen …" }).click();
  const form = page.getByRole("form", { name: `Einstellungen für ${step}` });
  await fill(form);
  const saved = savedWith(page, () => true);
  await form.getByRole("button", { name: "Übernehmen" }).click();
  return saved;
}

const FILED = async (form: Locator): Promise<void> => {
  await form.getByRole("textbox", { name: "Inhalt" }).fill("PDF gelesen");
};

/** A new workflow with "Von Hand starten" and an if/else "Ist PDF?" with "PDF-Text lesen" in its case. */
async function pdfBranch(page: Page, title: string): Promise<void> {
  await page.setViewportSize({ width: 1440, height: 1000 });
  // From the library, as an author starts a new workflow.
  await signIn(page, "/workflows");
  await page.getByRole("link", { name: "Neuer Ablauf" }).click();
  await page.getByLabel("Titel", { exact: true }).fill(title);
  await page.getByLabel("Ordner", { exact: true }).selectOption("/finanzen");
  // Under a service account, as flow-api asks of a workflow of several steps (P-05).
  await page.getByRole("radio", { name: /Ein Dienstkonto/ }).check();
  // The list appears only when more than one account is usable.
  const accounts = page.getByLabel("Dienstkonto", { exact: true });
  if ((await accounts.count()) > 0) {
    await accounts.selectOption("svc-flow-office");
  }
  await page.getByRole("button", { name: "Ablauf anlegen" }).click();

  await insertAt(page, "Auslöser einfügen", "Von Hand starten");

  // A new branch comes with "Wenn" and "Sonst"; its settings ask for the
  // condition. The empty "Sonst" goes on after the branch and is not stored.
  // Still incomplete: the case lacks its condition and a step. flow-api
  // refuses to store an empty step list (422, "Noch nicht gespeichert"); the
  // stand-in stores it, so this save is not waited for.
  await insertAt(page, "Schritt nach Von Hand starten einfügen", "Verzweigung", true);
  const lanes = page.locator(".flow-editor-lane-name");
  await expect(lanes.filter({ hasText: "Fall 1: Bedingung fehlt" })).toBeVisible();
  await expect(lanes.filter({ hasText: /^Sonst: weiter$/ })).toBeVisible();
  const settings = page.locator(".flow-editor-side");
  await settings.getByRole("button", { name: "Als Text bearbeiten" }).click();
  await settings.getByLabel("Bedingung als Text", { exact: true }).fill(PDF);
  let saved = savedWith(page, (s) => (s[0]?.cases as { when: string }[] | undefined)?.[0]?.when === PDF);
  await settings.getByRole("button", { name: "Übernehmen" }).click();
  await saved;

  saved = savedWith(page, (s) => ((s[0]?.cases as { steps: Steps }[] | undefined)?.[0]?.steps.length ?? 0) === 1);
  await insertAt(page, "Schritt am Anfang von Zweig 1 in Verzweigung einfügen", "PDF-Text lesen");
  await saved;
  // The file the step reads, given directly from the start of the run.
  await configure(page, "PDF-Text lesen", async (form) => {
    await form.getByRole("textbox", { name: "Inhalt direkt angeben (Base64)" }).fill("${trigger.data.content}");
  });
}

/** Waits until a node keeps its place on the screen: a fit of the view has ended. */
async function steady(page: Page, node: Locator): Promise<void> {
  let last = "";
  await expect
    .poll(async () => {
      await page.waitForTimeout(150);
      const box = JSON.stringify(await node.boundingBox());
      const same = box === last;
      last = box;
      return same;
    })
    .toBe(true);
}

/** The lane names an edge runs through: points along every edge inside a name's box. */
async function crossedLabels(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const labels = [...document.querySelectorAll<HTMLElement>(".flow-editor-lane-name")].map((l) => ({ text: l.textContent ?? "", box: l.getBoundingClientRect() }));
    const hits = new Set<string>();
    for (const path of document.querySelectorAll<SVGPathElement>(".react-flow__edge-path")) {
      const matrix = path.getScreenCTM();
      if (matrix === null) {
        continue;
      }
      const length = path.getTotalLength();
      for (let at = 0; at <= length; at += 2) {
        const p = path.getPointAtLength(at).matrixTransform(matrix);
        for (const { text, box } of labels) {
          if (p.x > box.left + 1 && p.x < box.right - 1 && p.y > box.top + 1 && p.y < box.bottom - 1) {
            hits.add(text);
          }
        }
      }
    }
    return [...hits];
  });
}

/** The steps, ends, lane frames and lane names that lie across the left or right edge of the canvas. */
async function clippedAcross(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const box = document.querySelector(".flow-editor-canvas")?.getBoundingClientRect();
    if (box === undefined) {
      return ["no canvas"];
    }
    return [...document.querySelectorAll<HTMLElement>(".react-flow__node-step, .react-flow__node-end, .react-flow__node-frame, .flow-editor-lane-name")]
      .filter((n) => {
        const r = n.getBoundingClientRect();
        return r.left < box.left - 1 || r.right > box.right + 1;
      })
      .map((n) => n.getAttribute("data-id") ?? n.textContent ?? "");
  });
}

/**
 * The scale of the canvas and the scale a fit after a change gives: the whole
 * width down to 0.6 (readable cards), the height down to 0.85, at most 1.
 */
async function scales(page: Page): Promise<{ now: number; fit: number }> {
  return page.evaluate(() => {
    const flow = document.querySelector<HTMLElement>(".flow-editor-flow");
    const view = document.querySelector<HTMLElement>(".flow-editor-canvas .react-flow__viewport");
    if (flow === null || view === null) {
      return { now: 0, fit: -1 };
    }
    const now = new DOMMatrix(getComputedStyle(view).transform).a;
    const rects = [...flow.querySelectorAll<HTMLElement>(".react-flow__node")].map((n) => n.getBoundingClientRect());
    const width = (Math.max(...rects.map((r) => r.right)) - Math.min(...rects.map((r) => r.left))) / now;
    const height = (Math.max(...rects.map((r) => r.bottom)) - Math.min(...rects.map((r) => r.top))) / now;
    const across = flow.clientWidth / (width * 1.3);
    const down = flow.clientHeight / (height * 1.3);
    return { now, fit: Math.max(0.6, Math.min(1, across, Math.max(down, 0.85))) };
  });
}

/** Waits until the canvas shows the workflow at the scale a fit gives, never below 0.6. */
async function fitted(page: Page): Promise<void> {
  await expect
    .poll(async () => {
      const { now, fit } = await scales(page);
      return now >= 0.6 - 0.005 && Math.abs(now - fit) < 0.03;
    })
    .toBe(true);
}

/** Reloads the page and gives the steps of the stored draft. */
async function reloaded(page: Page): Promise<Steps> {
  const loaded = page.waitForResponse((r: Response) => r.request().method() === "GET" && /\/workflows\/[^/]+\/draft$/.test(r.url()) && r.status() === 200);
  await page.reload();
  const stored = (await (await loaded).json()) as { definition: string };
  return stepsOf(stored.definition);
}

const PDF = "${trigger.data.content_type == 'application/pdf'}";
const CASE_END = "lane-end:/spec/steps/0/cases/0/steps";
const CASE_MENU = "Wie geht es nach Zweig „Art des Inhalts ist gleich ‚application/pdf‘“ weiter?";
const AFTER_BRANCH = "insert:/spec/steps:1";

test("Anna reads a PDF in the case, ends \"Sonst\" with a failure, and the run goes on after the branch", async ({ page }) => {
  await pdfBranch(page, "PDF-Eingang");

  // "Sonst" ends the run with a failure, through the menu at its end.
  let saved = savedWith(page, (s) => ((s[0]?.default as Steps | undefined)?.at(-1)?.type ?? "") === "end@1");
  await page.getByRole("button", { name: "Wie geht es nach Zweig „Sonst“ weiter?" }).click();
  await page.getByRole("menuitem", { name: "Ablauf hier mit Fehler beenden" }).click();
  await saved;
  await expect(page.locator(".flow-editor-step[data-end='failed']")).toContainText("Ablauf endet mit Fehler");
  // The message is asked for in the focus view; the canvas beside it is a
  // column of context at a readable scale (ADR 0213). Closed again, the
  // canvas shows every lane across its whole width.
  await expect(page.getByRole("textbox", { name: "Meldung" })).toBeFocused();
  await expect.poll(async () => (await scales(page)).now).toBeGreaterThanOrEqual(0.92 - 0.005);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("textbox", { name: "Meldung" })).toHaveCount(0);
  await fitted(page);
  // The whole width shows, unless it would take a scale below 0.6.
  if ((await scales(page)).fit > 0.6) {
    expect(await clippedAcross(page)).toEqual([]);
  }

  // A step after the branch: the main line goes on there.
  saved = savedWith(page, (s) => s.length === 2);
  await insertAt(page, "Schritt nach Verzweigung einfügen", "Zwischenergebnis ablegen");
  await saved;
  // flow-api accepts the draft as it is stored.
  expect(await configure(page, "Zwischenergebnis ablegen", FILED)).toEqual(COMPLETE);

  // Nothing is out of reach; the step after the branch is reached only from
  // the PDF lane, at the point where the lanes come together.
  const shown = async (): Promise<void> => {
    await expect(page.locator(".flow-editor-step[data-unreachable]")).toHaveCount(0);
    await expect(page.getByText("Wird nie erreicht")).toHaveCount(0);
    await expect(page.locator(`[data-testid^="rf__edge-"][data-testid$=">${AFTER_BRANCH}"]`)).toHaveCount(1);
    await expect(page.getByTestId(`rf__edge-${CASE_END}>${AFTER_BRANCH}`)).toHaveCount(1);
    // The edges between nodes that were there before the last changes are
    // still drawn (they were lost once a node was built anew).
    await expect(page.getByTestId("rf__edge-trigger:manual>insert:/spec/steps:0")).toHaveCount(1);
    await expect(page.getByTestId("rf__edge-step:switch>insert:/spec/steps/0/default:0")).toHaveCount(1);
    await expect(page.locator(`[data-id="${AFTER_BRANCH}"] .flow-editor-join`)).toHaveCount(1);
    await expect(page.locator(".flow-editor-end")).toHaveText("Ende · erfolgreich");
    // No edge runs through the name of a lane.
    expect(await crossedLabels(page)).toEqual([]);
    // The editor's own check blocks nothing either. A start by hand without
    // start fields brings no data, so the reads of the file's type and
    // content are named as warnings only: the change stays saved.
    await expect(page.getByText(/Einreichen ist gesperrt/)).toHaveCount(0);
  };
  await shown();

  // Once Anna scales the view herself, a new size of the canvas keeps her
  // scale (only a change of the structure fits the view again).
  const scale = (): Promise<number> =>
    page.locator(".flow-editor-canvas .react-flow__viewport").evaluate((v) => new DOMMatrix(getComputedStyle(v).transform).a);
  const before = await scale();
  await page.locator(".flow-editor-canvas .react-flow__controls-zoomin").click();
  await page.locator(".flow-editor-canvas .react-flow__controls-zoomin").click();
  await expect.poll(scale).toBeGreaterThan(before * 1.3);
  const chosen = await scale();
  const size = page.viewportSize();
  if (size !== null) {
    await page.setViewportSize({ width: size.width - 200, height: size.height });
    await page.waitForTimeout(400);
    expect(await scale()).toBeCloseTo(chosen, 3);
    await page.setViewportSize(size);
  }

  const steps = await reloaded(page);
  expect(steps.map((s) => s.type)).toEqual(["switch@1", "artifact.put@1"]);
  const branch = steps[0] as Step & { cases: { when: string; steps: Steps }[]; default: Steps };
  expect(branch.cases).toHaveLength(1);
  expect(branch.cases[0]?.when).toBe(PDF);
  expect(branch.cases[0]?.steps.map((s) => s.type)).toEqual(["docs/pdf_text@1"]);
  expect(branch.default).toHaveLength(1);
  expect(branch.default[0]).toMatchObject({ type: "end@1", outcome: "failed" });
  await expect(page.locator(".flow-editor-step[data-end='failed']")).toContainText("Ablauf endet mit Fehler");
  await shown();
});

test("Anna lets the PDF lane of an if/else rejoin later by drag and drop", async ({ page }) => {
  await pdfBranch(page, "PDF-Eingang später");

  // After the branch "Benachrichtigen", then "Zwischenergebnis ablegen".
  let saved = savedWith(page, (s) => s.length === 2);
  await insertAt(page, "Schritt nach Verzweigung einfügen", "Benachrichtigen");
  await saved;
  saved = savedWith(page, (s) => s.length === 3);
  await insertAt(page, "Schritt nach Benachrichtigen einfügen", "Zwischenergebnis ablegen");
  await saved;
  await configure(page, "Benachrichtigen", async (form) => {
    await form.getByLabel("Art von „Empfänger“", { exact: true }).selectOption({ label: "Gruppe" });
    await form.getByRole("combobox", { name: "Empfänger", exact: true }).fill("office");
    await form.getByRole("textbox", { name: "Nachricht" }).fill("Ein PDF ist da.");
  });
  await configure(page, "Zwischenergebnis ablegen", FILED);

  // Every way ends visibly: the main line with its end.
  await expect(page.locator(".flow-editor-end")).toHaveText("Ende · erfolgreich");

  // The end of the PDF lane is dragged onto the place after "Benachrichtigen":
  // the lane rejoins there, and "Benachrichtigen" runs only in "Sonst".
  const caseEnd = page.locator(`[data-focus="${CASE_END}"]`);
  saved = savedWith(page, (s) => s.length === 2 && ((s[0]?.default as Steps | undefined)?.[0]?.type ?? "") === "notify@1");
  // The view settles first (it fits again when the settings column closes).
  await steady(page, caseEnd);
  await caseEnd.dragTo(page.locator('[data-focus="point:/spec/steps:2"]'));
  await saved;
  await expect(page.getByRole("status").filter({ hasText: "läuft jetzt nur noch" })).toHaveText("„Benachrichtigen“ läuft jetzt nur noch im Zweig „Sonst“.");

  // "Sonst" ends the run with an error, through the menu at its end.
  saved = savedWith(page, (s) => ((s[0]?.default as Steps | undefined)?.at(-1)?.type ?? "") === "end@1");
  await page.getByRole("button", { name: "Wie geht es nach Zweig „Sonst“ weiter?" }).click();
  await page.getByRole("menuitem", { name: "Ablauf hier mit Fehler beenden" }).click();
  expect(await saved).toEqual(COMPLETE);
  await expect(page.locator(".flow-editor-step[data-end='failed']")).toContainText("Ablauf endet mit Fehler");
  // An ended lane has no end to drag any more, and the PDF lane cannot skip
  // steps that "Sonst" would then never run.
  await expect(page.getByRole("button", { name: "Wie geht es nach Zweig „Sonst“ weiter?" })).toHaveCount(0);

  // The stored draft has that shape after a reload.
  const steps = await reloaded(page);
  expect(steps.map((s) => s.type)).toEqual(["switch@1", "artifact.put@1"]);
  const branch = steps[0] as Step & { cases: { when: string; steps: Steps }[]; default: Steps };
  expect(branch.cases).toHaveLength(1);
  expect(branch.cases[0]?.when).toBe(PDF);
  expect(branch.cases[0]?.steps.map((s) => s.type)).toEqual(["docs/pdf_text@1"]);
  expect(branch.default.map((s) => s.type)).toEqual(["notify@1", "end@1"]);
  expect(branch.default[1]).toMatchObject({ type: "end@1", outcome: "failed" });
  await expect(page.locator(".flow-editor-step[data-end='failed']")).toContainText("Ablauf endet mit Fehler");
  await expect(page.locator(".flow-editor-end")).toHaveText("Ende · erfolgreich");
});

test("Anna rejoins by keyboard and takes it back, guards a step and takes that back, and opens a template with conditional ends", async ({ page }) => {
  await pdfBranch(page, "PDF-Eingang Tastatur");
  let saved = savedWith(page, (s) => s.length === 2);
  await insertAt(page, "Schritt nach Verzweigung einfügen", "Benachrichtigen");
  await saved;
  saved = savedWith(page, (s) => s.length === 3);
  await insertAt(page, "Schritt nach Benachrichtigen einfügen", "Zwischenergebnis ablegen");
  await saved;

  // By keyboard: the menu at the end of the PDF lane, the first place to rejoin.
  await page.getByRole("button", { name: CASE_MENU }).focus();
  await page.keyboard.press("Enter");
  const menu = page.getByRole("menu", { name: CASE_MENU });
  await expect(menu.getByRole("menuitem").first()).toBeFocused();
  saved = savedWith(page, (s) => s.length === 2 && ((s[0]?.default as Steps | undefined)?.[0]?.type ?? "") === "notify@1");
  await page.keyboard.press("Enter");
  await saved;
  await expect(page.getByRole("status").filter({ hasText: "läuft jetzt nur noch" })).toHaveText("„Benachrichtigen“ läuft jetzt nur noch im Zweig „Sonst“.");

  // Undone, "Benachrichtigen" is back in the main line, and "Sonst" is empty again.
  saved = savedWith(page, (s) => s.length === 3 && !("default" in (s[0] ?? {})));
  await page.getByRole("button", { name: "Rückgängig" }).click();
  await saved;
  await expect(page.locator(".flow-editor-lane-name").filter({ hasText: /^Sonst: weiter$/ })).toBeVisible();

  // "PDF-Text lesen" is guarded: on a failure the run ends with a failure.
  await page.getByRole("button", { name: "Aktionen für PDF-Text lesen" }).click();
  await page.getByRole("menuitem", { name: "Bei Fehler absichern …" }).click();
  const guard = page.getByRole("dialog", { name: "„PDF-Text lesen“ bei Fehler absichern?" });
  await expect(guard.getByLabel("Ablauf mit Fehler beenden", { exact: true })).toBeChecked();
  saved = savedWith(page, (s) => ((s[0]?.cases as { steps: Steps }[] | undefined)?.[0]?.steps[0]?.type ?? "") === "try@1");
  await guard.getByRole("button", { name: "Absichern" }).click();
  // Stored without an empty list ("Benachrichtigen" still lacks its settings).
  expect((await saved).empty).toEqual([]);
  await expect(page.getByRole("button", { name: "Aktionen für Abgesichert: PDF-Text lesen" })).toBeVisible();
  // The canvas grew: the view fits again, no step or lane lies across its
  // sides (a long workflow goes on below, at the least scale), and no edge
  // runs through a lane's name.
  await expect(page.locator(".react-flow__node-step")).not.toHaveCount(0);
  await expect(page.locator(".react-flow__edge-path")).not.toHaveCount(0);
  await fitted(page);
  // The whole width shows, unless it would take a scale below 0.6.
  if ((await scales(page)).fit > 0.6) {
    expect(await clippedAcross(page)).toEqual([]);
  }
  await expect(page.locator(".flow-editor-lane-name").filter({ hasText: /^Sonst: weiter$/ })).toBeInViewport();
  expect(await crossedLabels(page)).toEqual([]);

  // Taken back from the guarded step itself.
  await page.getByRole("button", { name: "Aktionen für PDF-Text lesen" }).click();
  await expect(page.getByRole("menuitem", { name: "Bei Fehler absichern …" })).toHaveCount(0);
  await page.getByRole("menuitem", { name: "Absicherung aufheben" }).click();
  const unguard = page.getByRole("dialog", { name: "Absicherung von „PDF-Text lesen“ aufheben?" });
  await expect(unguard).toContainText("Der Schritt in „Bei Fehler“ oder „Zum Schluss“ wird entfernt.");
  saved = savedWith(page, (s) => ((s[0]?.cases as { steps: Steps }[] | undefined)?.[0]?.steps[0]?.type ?? "") === "docs/pdf_text@1");
  await unguard.getByRole("button", { name: "Absicherung aufheben" }).click();
  await saved;
  // Smaller again, the workflow is drawn larger again.
  await fitted(page);

  // A shipped template through the source: its conditional ends end the run
  // only when their condition holds, so every step is reached.
  const shipped = JSON.parse(readFileSync(new URL("../test/fixtures/templates.json", import.meta.url), "utf8")) as Record<string, { spec: Record<string, unknown> }>;
  const onboarding = shipped["a2-onboarding"]!;
  await page.getByRole("button", { name: "Code-Ansicht" }).click();
  const source = page.getByRole("textbox", { name: "Definition als Text" });
  // What the source shows is what is stored: no empty "Sonst".
  expect(await source.inputValue()).not.toContain('"default": []');
  const current = JSON.parse(await source.inputValue()) as { spec: Record<string, unknown> };
  await source.fill(JSON.stringify({ ...current, spec: { ...onboarding.spec, run_as: current.spec.run_as } }, null, 2));
  saved = savedWith(page, (s) => s.some((step) => step.id === "withdrawn"));
  await page.getByRole("button", { name: "Übernehmen" }).click();
  await saved;
  await page.getByRole("button", { name: "Code-Ansicht" }).click();
  await expect(page.locator(".flow-editor-step[data-unreachable]")).toHaveCount(0);
  await expect(page.getByText("Wird nie erreicht")).toHaveCount(0);
  await expect(page.locator(".flow-editor-step[data-end-when]").first()).toContainText(", wenn ");
  await expect(page.locator(`[data-testid^="rf__edge-step:withdrawn>"]`)).toHaveCount(1);
  await expect(page.locator(".flow-editor-end")).toHaveText("Ende · erfolgreich");
});
