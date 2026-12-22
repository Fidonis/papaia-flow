// Outline view of the editor (interface spec 6.1 no. 9; FLO-13, PLT-75-A8):
// the workflow as nested lists in its order, with the same insert points, step
// menus and notes as the canvas. Assistive technology reads the structure here;
// every change still goes through the editor's actions.

import { useMemo, type ReactElement } from "react";
import { text } from "../i18n";
import { EditorActions, LaneEndButton, PointButton, StepBody, type CanvasActions } from "./Canvas";
import { ifElseLane, insertPoints, listEnds, MAIN, nestedLists, TRIGGERS, triggersOf, type Definition, type InsertPoint } from "./structure";

type Item = Readonly<Record<string, unknown>>;

function isItem(value: unknown): value is Item {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export function Outline({ definition, actions }: { readonly definition: Definition; readonly actions: CanvasActions }) {
  const points = useMemo(() => new Map(insertPoints(definition).map((p) => [`${p.list}:${p.index}`, p])), [definition]);
  const lang = actions.lang;

  const point = (list: string, index: number): ReactElement | null => {
    const found: InsertPoint | undefined = points.get(`${list}:${index}`);
    if (found === undefined || actions.pointLabel(found) === null) {
      return null;
    }
    return (
      <li key={`point:${index}`}>
        <PointButton point={found} compact={false} />
      </li>
    );
  };

  const steps = (items: readonly unknown[], list: string): (ReactElement | null)[] => {
    const out: (ReactElement | null)[] = [point(list, 0)];
    items.forEach((item, index) => {
      if (!isItem(item)) {
        return;
      }
      const id = String(item.id ?? "");
      const nested = nestedLists(item, `${list}/${index}`);
      out.push(
        <li key={`step:${id}`}>
          <StepBody stepId={id} trigger={false} />
          {nested.map(([nestedItems, at], n) => (
            <ol key={at} aria-label={text(lang, "editor.outlineBranch", { n: String(n + 1) })}>
              {steps(nestedItems, at)}
              {/* Where an if/else lane goes on, with the same menu as on the canvas. */}
              {ifElseLane(definition, at) !== null && !listEnds(nestedItems) && (
                <li key="lane-end">
                  <LaneEndButton list={at} compact={false} />
                </li>
              )}
            </ol>
          ))}
        </li>,
      );
      out.push(point(list, index + 1));
    });
    return out;
  };

  const spec = definition.spec;
  const main = isItem(spec) && Array.isArray(spec.steps) ? spec.steps : [];
  const triggers = triggersOf(definition);
  return (
    <EditorActions value={actions}>
      <section className="flow-editor-outline" aria-label={text(lang, "editor.outlineView")}>
        <ol aria-label={text(lang, "editor.outlineTriggers")}>
          {triggers.length === 0
            ? point(TRIGGERS, 0)
            : triggers.map((trigger) => {
                const id = String(trigger.id ?? "");
                return (
                  <li key={`trigger:${id}`}>
                    <StepBody stepId={id} trigger />
                  </li>
                );
              })}
        </ol>
        <ol aria-label={text(lang, "editor.outlineSteps")}>
          {steps(main, MAIN)}
          {!listEnds(main) && (
            <li key="end" className="flow-editor-outline-end">
              {text(lang, "editor.end.main")}
            </li>
          )}
        </ol>
      </section>
    </EditorActions>
  );
}
