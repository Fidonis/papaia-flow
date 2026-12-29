// Values in a text field stand out (feedback 2026-12-29): every `${…}` of the
// field is marked in place, a value the step cannot reach in another colour,
// and below the field the values it reads are named in words. The marks lie
// over the field without catching the pointer; they follow its scrolling and
// take its font and padding, so they cover the very characters of a value.
import { useEffect, useRef, type ReactElement, type ReactNode } from "react";
import type { Language } from "@papaia/kit";
import { text } from "../i18n";
import type { Source } from "./form";

export type Segment = { readonly text: string } | { readonly reference: string; readonly source: Source | undefined };

const VALUE = /\$\{[^}]*\}/g;

/** A name with values in it as placeholders a person reads:
 * "Antrag: ${trigger.data.subject}" becomes "Antrag: ‹subject›". */
export function readable(name: string): string {
  return name.replace(VALUE, (v) => "‹" + (v.slice(2, -1).trim().split(".").pop() || "…") + "›");
}

/** The text split into plain parts and the values it reads, each with its source when one is known. */
export function segments(typed: string, sources: readonly Source[]): readonly Segment[] {
  const out: Segment[] = [];
  let at = 0;
  for (const match of typed.matchAll(VALUE)) {
    const start = match.index ?? 0;
    if (start > at) {
      out.push({ text: typed.slice(at, start) });
    }
    const reference = match[0];
    out.push({ reference, source: sources.find((s) => s.reference === reference.replace(/\s+/g, "")) });
    at = start + reference.length;
  }
  if (at < typed.length) {
    out.push({ text: typed.slice(at) });
  }
  return out;
}

const COPIED = [
  "fontFamily",
  "fontSize",
  "fontWeight",
  "fontStyle",
  "letterSpacing",
  "lineHeight",
  "textIndent",
  "tabSize",
  "paddingTop",
  "paddingRight",
  "paddingBottom",
  "paddingLeft",
  "borderTopWidth",
  "borderRightWidth",
  "borderBottomWidth",
  "borderLeftWidth",
] as const;

/** Wraps an input or textarea and marks the values of `value` over it. */
export function Highlighted({ value, sources, children }: { readonly value: string; readonly sources: readonly Source[]; readonly children: ReactNode }): ReactElement {
  const box = useRef<HTMLDivElement>(null);
  const marks = useRef<HTMLDivElement>(null);
  const parts = segments(value, sources);
  const any = parts.some((p) => "reference" in p);
  useEffect(() => {
    const control = box.current?.querySelector<HTMLInputElement | HTMLTextAreaElement>("input, textarea");
    const layer = marks.current;
    if (control === null || control === undefined || layer === null) {
      return undefined;
    }
    const style = getComputedStyle(control);
    for (const key of COPIED) {
      layer.style[key] = style[key];
    }
    layer.style.whiteSpace = control instanceof HTMLTextAreaElement ? "pre-wrap" : "pre";
    const follow = () => {
      layer.scrollTop = control.scrollTop;
      layer.scrollLeft = control.scrollLeft;
    };
    follow();
    control.addEventListener("scroll", follow);
    return () => control.removeEventListener("scroll", follow);
  });
  return (
    <div ref={box} className="flow-editor-hl">
      {children}
      {any && (
        <div ref={marks} className="flow-editor-hl-marks" aria-hidden="true">
          {parts.map((p, i) =>
            "reference" in p ? (
              <mark key={i} className="flow-editor-var" data-unknown={p.source === undefined ? "" : undefined}>
                {p.reference}
              </mark>
            ) : (
              <span key={i}>{p.text}</span>
            ),
          )}
          {/* A last line break needs a character after it to take its height. */}
          {value.endsWith("\n") ? " " : null}
        </div>
      )}
    </div>
  );
}

/** The values a text reads, in words, once each; a value without a known source says so. */
export function UsedValues({ id, lang, value, sources }: { readonly id: string; readonly lang: Language; readonly value: string; readonly sources: readonly Source[] }): ReactElement | null {
  const seen = new Set<string>();
  const used: { key: string; label: string; unknown: boolean }[] = [];
  for (const p of segments(value, sources)) {
    if (!("reference" in p) || seen.has(p.reference)) {
      continue;
    }
    seen.add(p.reference);
    const named = p.source?.origin ?? p.source?.label;
    const label = named === undefined ? undefined : readable(named);
    used.push(label === undefined ? { key: p.reference, label: text(lang, "editor.valueUnknown", { value: p.reference }), unknown: true } : { key: p.reference, label, unknown: false });
  }
  if (used.length === 0) {
    return null;
  }
  return (
    <p id={id} className="flow-editor-origin">
      {text(lang, "editor.originHead")}{" "}
      {used.map((u, i) => (
        <span key={u.key}>
          <mark className="flow-editor-var" data-unknown={u.unknown ? "" : undefined}>
            {u.label}
          </mark>
          {i < used.length - 1 ? " " : ""}
        </span>
      ))}
    </p>
  );
}
