// Form widgets of the side panel: the smart text field (type, "@" or "{ }"
// inserts values of earlier steps as tokens), segmented choices, role chips,
// the form field list and the value list. No expression has to be typed;
// people with the expert right can switch a field to "fx".

import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { ROLE_CHOICES } from "./catalogue";
import { Icon } from "./Icon";
import { fill } from "./logic";
import type { Available } from "./model";
import { isRef } from "./model";
import type { DataRef, FormFieldDef } from "./types";

// --- Value list ----------------------------------------------------------------

/** Listbox of the values available at a step, grouped by step. */
export function ValueList({ values, onPick, onClose }: { values: Available[]; onPick: (v: Available) => void; onClose: () => void }) {
  const [q, setQ] = useState("");
  const [active, setActive] = useState(0);
  const list = values.filter((v) => `${v.step} ${v.output}`.toLowerCase().includes(q.trim().toLowerCase()));
  const steps = [...new Set(list.map((v) => v.step))];
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const onDown = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && onClose();
    window.addEventListener("mousedown", onDown);
    return () => window.removeEventListener("mousedown", onDown);
  }, [onClose]);
  return (
    <div ref={ref} className="popover value-list" role="dialog" aria-label="Wert aus einem früheren Schritt einfügen">
      <input
        className="input input--sm"
        autoFocus
        placeholder="Wert suchen …"
        aria-label="Wert suchen"
        value={q}
        onChange={(e) => (setQ(e.target.value), setActive(0))}
        onKeyDown={(e) => {
          if (e.key === "Escape") (e.preventDefault(), e.stopPropagation(), onClose());
          if (e.key === "ArrowDown") (e.preventDefault(), setActive((a) => Math.min(a + 1, list.length - 1)));
          if (e.key === "ArrowUp") (e.preventDefault(), setActive((a) => Math.max(a - 1, 0)));
          if (e.key === "Enter" && list[active]) (e.preventDefault(), onPick(list[active]!));
        }}
      />
      {values.length === 0 && <p className="muted small">Vor diesem Schritt gibt es noch keine Werte.</p>}
      <div role="listbox" aria-label="Werte">
        {steps.map((s) => (
          <div key={s} className="value-group">
            <div className="value-group-title">{s}</div>
            {list
              .filter((v) => v.step === s)
              .map((v) => (
                <button
                  key={v.ref}
                  type="button"
                  role="option"
                  aria-selected={list[active] === v}
                  className={`value-item${list[active] === v ? " is-active" : ""}`}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => onPick(v)}
                >
                  <span className="token-swatch">{v.output}</span>
                  <span className="value-sample">z. B. {v.sample}</span>
                </button>
              ))}
          </div>
        ))}
      </div>
    </div>
  );
}

// --- Smart text field ------------------------------------------------------------

const TOKEN_RE = /\{\{([a-z0-9-]+\.[a-z0-9-]+)\}\}/g;

const asString = (v: string | DataRef | undefined) => (isRef(v) ? `{{${v.ref}}}` : String(v ?? ""));

/** "{{t.absender}}" ↔ "${trigger.data.absender}" for the fx view. */
export const toExpr = (s: string) =>
  s.replace(TOKEN_RE, (_, ref: string) => {
    const [id, key] = ref.split(".");
    return id === "t" ? `\${trigger.data.${key}}` : id === "const" ? `\${env.${key}}` : `\${steps.${id}.output.${key}}`;
  });
const fromExpr = (s: string) =>
  s
    .replace(/\$\{trigger\.data\.([a-z0-9-]+)\}/g, "{{t.$1}}")
    .replace(/\$\{env\.([a-z0-9-]+)\}/g, "{{const.$1}}")
    .replace(/\$\{steps\.([a-z0-9-]+)\.output\.([a-z0-9-]+)\}/g, "{{$1.$2}}");

const render = (el: HTMLElement, text: string, values: Available[]) => {
  el.textContent = "";
  let last = 0;
  for (const m of text.matchAll(TOKEN_RE)) {
    if (m.index! > last) el.append(document.createTextNode(text.slice(last, m.index)));
    el.append(tokenEl(m[1]!, values));
    last = m.index! + m[0].length;
  }
  if (last < text.length) el.append(document.createTextNode(text.slice(last)));
};

const tokenEl = (ref: string, values: Available[]) => {
  const v = values.find((x) => x.ref === ref);
  const span = document.createElement("span");
  span.className = `token${v ? "" : " token--bad"}${ref.startsWith("const.") ? " token--const" : ""}`;
  span.contentEditable = "false";
  span.dataset.ref = ref;
  span.textContent = v ? v.output : "unbekannter Wert";
  span.title = v ? `${v.step} › ${v.output}, z. B. ${v.sample}` : "Dieser Wert ist hier nicht verfügbar. Bitte entfernen und neu einfügen.";
  return span;
};

const serialize = (el: HTMLElement): string => {
  let out = "";
  const walk = (n: Node, first: boolean) => {
    if (n.nodeType === Node.TEXT_NODE) out += n.textContent ?? "";
    else if (n instanceof HTMLElement) {
      if (n.dataset.ref) out += `{{${n.dataset.ref}}}`;
      else if (n.tagName === "BR") out += "\n";
      else {
        if ((n.tagName === "DIV" || n.tagName === "P") && !first) out += "\n";
        n.childNodes.forEach((c, i) => walk(c, i === 0));
      }
    }
  };
  el.childNodes.forEach((c, i) => walk(c, i === 0 && true));
  return out.replace(/ /g, " ");
};

export function SmartField({
  id,
  labelId,
  value,
  values,
  onChange,
  onBlur,
  multiline,
  invalid,
  describedBy,
  placeholder,
  expert,
}: {
  id: string;
  labelId: string;
  value: string | DataRef | undefined;
  values: Available[];
  onChange: (v: string) => void;
  onBlur?: () => void;
  multiline?: boolean;
  invalid?: boolean;
  describedBy?: string;
  placeholder?: string;
  expert?: boolean;
}) {
  const el = useRef<HTMLDivElement>(null);
  const last = useRef<string | null>(null);
  const range = useRef<Range | null>(null);
  const [open, setOpen] = useState(false);
  const [fx, setFx] = useState(false);
  const text = asString(value);

  useLayoutEffect(() => {
    if (fx || !el.current || text === last.current) return;
    render(el.current, text, values);
    last.current = text;
  }, [text, values, fx]);

  const emit = () => {
    if (!el.current) return;
    const s = serialize(el.current);
    last.current = s;
    onChange(s);
  };
  const remember = () => {
    const sel = window.getSelection();
    if (sel && sel.rangeCount && el.current?.contains(sel.anchorNode)) range.current = sel.getRangeAt(0).cloneRange();
    else range.current = null;
  };
  const insert = (v: Available) => {
    const node = el.current;
    if (!node) return;
    const t = tokenEl(v.ref, values);
    const space = document.createTextNode(" ");
    let r = range.current;
    if (!r) {
      r = document.createRange();
      r.selectNodeContents(node);
      r.collapse(false);
    }
    r.deleteContents();
    r.insertNode(space);
    r.insertNode(t);
    const after = document.createRange();
    after.setStartAfter(space);
    after.collapse(true);
    const sel = window.getSelection();
    sel?.removeAllRanges();
    sel?.addRange(after);
    setOpen(false);
    node.focus();
    emit();
  };
  const samples = Object.fromEntries(values.map((v) => [v.ref, v.sample]));
  const hasTokens = text.includes("{{");

  return (
    <div className="smart">
      {fx ? (
        <textarea
          id={id}
          className="textarea textarea--mono"
          rows={multiline ? 4 : 2}
          value={toExpr(text)}
          aria-labelledby={labelId}
          aria-describedby={describedBy}
          onChange={(e) => onChange(fromExpr(e.target.value))}
          onBlur={onBlur}
        />
      ) : (
        <div
          id={id}
          ref={el}
          className={`smart__input${multiline ? " smart__input--multi" : ""}`}
          contentEditable
          suppressContentEditableWarning
          role="textbox"
          aria-multiline={multiline}
          aria-labelledby={labelId}
          aria-describedby={describedBy}
          aria-invalid={invalid}
          data-placeholder={placeholder ?? (values.length ? "Text eingeben, mit @ einen Wert einfügen" : "Text eingeben")}
          tabIndex={0}
          onInput={emit}
          onBlur={() => (remember(), onBlur?.())}
          onKeyDown={(e) => {
            if (e.key === "@" && values.length) {
              e.preventDefault();
              remember();
              setOpen(true);
            } else if (e.key === "Enter" && !multiline) e.preventDefault();
          }}
          onPaste={(e) => {
            e.preventDefault();
            const t = e.clipboardData.getData("text/plain");
            const sel = window.getSelection();
            if (!sel?.rangeCount) return;
            const r = sel.getRangeAt(0);
            r.deleteContents();
            r.insertNode(document.createTextNode(multiline ? t : t.replace(/\n/g, " ")));
            r.collapse(false);
            emit();
          }}
        />
      )}
      <div className="smart__bar">
        {!fx && values.length > 0 && (
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            onMouseDown={(e) => (e.preventDefault(), remember())}
            onClick={() => setOpen((o) => !o)}
            aria-expanded={open}
            aria-label="Wert aus einem früheren Schritt einfügen"
            title="Wert einfügen (oder @ tippen)"
          >
            <span className="mono">{"{ }"}</span> Wert einfügen
          </button>
        )}
        {expert && (
          <button
            type="button"
            className={`btn btn--ghost btn--sm fx${fx ? " is-on" : ""}`}
            aria-pressed={fx}
            title="Als Ausdruck bearbeiten (für Fachleute)"
            onClick={() => setFx((f) => !f)}
          >
            <span className="mono">fx</span>
          </button>
        )}
      </div>
      {open && <ValueList values={values} onPick={insert} onClose={() => setOpen(false)} />}
      {hasTokens && !fx && (
        <p className="preview">
          <span className="preview-label">Mit Beispieldaten:</span> {fill(text, samples)}
        </p>
      )}
    </div>
  );
}

// --- Segmented choice (2–4 options) ------------------------------------------------

export function Segmented({
  id,
  labelId,
  options,
  value,
  onChange,
  small,
}: {
  id?: string;
  labelId?: string;
  options: string[];
  value: string;
  onChange: (v: string) => void;
  small?: boolean;
}) {
  return (
    <div id={id} className={`segmented${small ? " segmented--sm" : ""}`} role="radiogroup" aria-labelledby={labelId}>
      {options.map((o) => (
        <button
          key={o}
          type="button"
          role="radio"
          aria-checked={value === o}
          className={value === o ? "is-on" : ""}
          onClick={() => onChange(o)}
          onKeyDown={(e) => {
            const i = options.indexOf(value);
            if (e.key === "ArrowRight" || e.key === "ArrowDown") (e.preventDefault(), onChange(options[(i + 1) % options.length]!));
            if (e.key === "ArrowLeft" || e.key === "ArrowUp")
              (e.preventDefault(), onChange(options[(i - 1 + options.length) % options.length]!));
          }}
          tabIndex={value === o || (!options.includes(value) && o === options[0]) ? 0 : -1}
        >
          {o}
        </button>
      ))}
    </div>
  );
}

export function Switch({ id, checked, onChange, labelId }: { id: string; checked: boolean; onChange: (v: boolean) => void; labelId?: string }) {
  return (
    <button id={id} type="button" role="switch" aria-checked={checked} aria-labelledby={labelId} className="switch" onClick={() => onChange(!checked)}>
      <span className="switch__thumb" />
    </button>
  );
}

// --- Roles ----------------------------------------------------------------------

export function RolesField({
  id,
  value,
  choices,
  onChange,
  invalid,
  describedBy,
  onBlur,
}: {
  id: string;
  value: string[];
  /** Other choices than roles and people, e.g. pinned sources. */
  choices?: string[];
  onChange: (v: string[]) => void;
  invalid?: boolean;
  describedBy?: string;
  onBlur?: () => void;
}) {
  const rest = (choices ?? ROLE_CHOICES).filter((r) => !value.includes(r));
  return (
    <div className="roles">
      {value.length > 0 && (
        <ul className="chips" aria-label="Gewählt">
          {value.map((r) => (
            <li key={r} className="chip">
              <Icon name={choices ? "book" : "users"} size={13} />
              {r}
              <button type="button" aria-label={`${r} entfernen`} onClick={() => onChange(value.filter((x) => x !== r))}>
                <Icon name="x" size={12} />
              </button>
            </li>
          ))}
        </ul>
      )}
      <select
        id={id}
        className="select"
        value=""
        aria-invalid={invalid}
        aria-describedby={describedBy}
        onBlur={onBlur}
        onChange={(e) => e.target.value && onChange([...value, e.target.value])}
      >
        <option value="">{value.length ? "Weitere hinzufügen …" : choices ? "Quelle wählen …" : "Rolle oder Person wählen …"}</option>
        {rest.map((r) => (
          <option key={r}>{r}</option>
        ))}
      </select>
    </div>
  );
}

// --- Form fields ------------------------------------------------------------------

export { FormFieldsField } from "./Forms";
