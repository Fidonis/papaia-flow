// Rule builder: "[Mail] muss [alle | eine] dieser Regeln erfüllen", rows of
// [Feld] [Operator] [Wert-Chips] (several chips = OR), one nested group level
// and "Außer wenn …". The same component edits the mailbox filter, the file
// filter and the condition of a branch ("Weg gilt, wenn …").

import { useEffect, useRef, useState } from "react";
import { Segmented } from "./Fields";
import { Icon } from "./Icon";
import { parseEml, SAMPLE_FILES, SAMPLE_MAILS, type SampleMail } from "./mails";
import { mailVerdict } from "./filter";
import {
  emptySet,
  evaluate,
  fieldOf,
  isGroup,
  newRule,
  NO_VALUE,
  OPS,
  rid,
  ruleProblem,
  type Item,
  type Rule,
  type RuleFieldDef,
  type RuleGroup,
  type RuleSet,
} from "./rules";
import type { Config } from "./types";

const MODES = ["alle", "eine"];

function Chips({ rule, def, onChange, idBase }: { rule: Rule; def: RuleFieldDef; onChange: (values: string[]) => void; idBase: string }) {
  const [draft, setDraft] = useState("");
  if (NO_VALUE.has(rule.op)) return null;
  if (def.kind === "time") {
    return (
      <span className="rule__time">
        <input
          className="input input--sm"
          aria-label="von (Uhrzeit)"
          placeholder="08:00"
          value={rule.values[0] ?? ""}
          onChange={(e) => onChange([e.target.value, rule.values[1] ?? ""])}
        />
        <span>und</span>
        <input
          className="input input--sm"
          aria-label="bis (Uhrzeit)"
          placeholder="17:00"
          value={rule.values[1] ?? ""}
          onChange={(e) => onChange([rule.values[0] ?? "", e.target.value])}
        />
        <span>Uhr</span>
      </span>
    );
  }
  if (def.kind === "choice" && def.options) {
    return (
      <span className="rule__choices" role="group" aria-label="Werte (einer davon genügt)">
        {def.options.map((o) => {
          const on = rule.values.includes(o);
          return (
            <button
              key={o}
              type="button"
              className={`chip chip--toggle${on ? " is-on" : ""}`}
              aria-pressed={on}
              onClick={() => onChange(on ? rule.values.filter((v) => v !== o) : [...rule.values, o])}
            >
              {o}
            </button>
          );
        })}
      </span>
    );
  }
  const add = () => {
    const parts = draft
      .split(/[,;]/)
      .map((x) => x.trim())
      .filter(Boolean);
    if (parts.length) onChange([...rule.values, ...parts.filter((p) => !rule.values.includes(p))]);
    setDraft("");
  };
  return (
    <span className="rule__chips">
      {rule.values.map((v) => (
        <span key={v} className="chip">
          {v}
          {def.unit ? ` ${def.unit}` : ""}
          <button type="button" aria-label={`${v} entfernen`} onClick={() => onChange(rule.values.filter((x) => x !== v))}>
            <Icon name="x" size={11} />
          </button>
        </span>
      ))}
      {(def.kind !== "number" || rule.values.length === 0) && (
        <input
          id={`${idBase}-v`}
          className="input input--sm rule__draft"
          aria-label={`Wert für ${def.label}${rule.values.length ? " (weiterer Wert heißt: oder)" : ""}`}
          placeholder={rule.values.length ? "oder …" : (def.placeholder ?? "Wert, Enter")}
          inputMode={def.kind === "number" ? "decimal" : undefined}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === ",") (e.preventDefault(), add());
            if (e.key === "Backspace" && !draft && rule.values.length) onChange(rule.values.slice(0, -1));
          }}
          onBlur={add}
        />
      )}
    </span>
  );
}

function Row({
  rule,
  fields,
  onChange,
  onRemove,
  showError,
}: {
  rule: Rule;
  fields: RuleFieldDef[];
  onChange: (r: Rule) => void;
  onRemove: () => void;
  showError: boolean;
}) {
  const def = fieldOf(fields, rule.field);
  const err = showError ? ruleProblem(rule) : null;
  const idBase = `rule-${rule.id}`;
  return (
    <div className={`rule${err ? " rule--error" : ""}`}>
      <div className="rule__line">
        <select
          className="select select--sm"
          aria-label="Feld"
          value={rule.field}
          onChange={(e) => {
            const nd = fieldOf(fields, e.target.value);
            onChange({ ...rule, field: e.target.value, op: OPS[nd.kind][0]!, values: [] });
          }}
        >
          {!rule.field && <option value="">Wert wählen …</option>}
          {fields.map((f) => (
            <option key={f.key} value={f.key}>
              {f.label}
            </option>
          ))}
        </select>
        <select className="select select--sm" aria-label="Vergleich" value={rule.op} onChange={(e) => onChange({ ...rule, op: e.target.value })}>
          {OPS[def.kind].map((o) => (
            <option key={o}>{o}</option>
          ))}
        </select>
        <Chips rule={rule} def={def} idBase={idBase} onChange={(values) => onChange({ ...rule, values })} />
        <button type="button" className="btn btn--ghost btn--icon btn--sm rule__remove" aria-label="Regel entfernen" onClick={onRemove}>
          <Icon name="x" size={14} />
        </button>
      </div>
      {err && (
        <p className="field__error" role="alert">
          <Icon name="warn" size={13} /> {err}
        </p>
      )}
    </div>
  );
}

export function RuleBuilder({
  value,
  fields,
  onChange,
  subject,
  showErrors,
  groups = true,
  lead,
  tail = "dieser Regeln erfüllen",
}: {
  value: RuleSet | undefined;
  fields: RuleFieldDef[];
  onChange: (s: RuleSet) => void;
  /** "Mail", "Datei" or "Der Weg". */
  subject: string;
  showErrors: boolean;
  groups?: boolean;
  lead?: string;
  tail?: string;
}) {
  const set = value ?? emptySet();
  const put = (patch: Partial<RuleSet>) => onChange({ ...set, ...patch });
  const setAt = (i: number, r: Rule | RuleGroup) => put({ rules: set.rules.map((x, j) => (j === i ? r : x)) });
  const removeAt = (i: number) => put({ rules: set.rules.filter((_, j) => j !== i) });
  return (
    <div className="rules">
      <div className="rules__head">
        <span>{lead ?? `${subject} muss`}</span>
        <Segmented small options={MODES} value={set.mode} onChange={(m) => put({ mode: m as RuleSet["mode"] })} />
        <span>{tail}</span>
      </div>
      {set.rules.length === 0 && <p className="muted small rules__empty">Noch keine Regel: Es zählt alles.</p>}
      {set.rules.map((r, i) =>
        isGroup(r) ? (
          <div key={r.id} className="rules__group">
            <div className="rules__head rules__head--group">
              <span>Gruppe: </span>
              <Segmented small options={MODES} value={r.mode} onChange={(m) => setAt(i, { ...r, mode: m as RuleGroup["mode"] })} />
              <span>davon</span>
              <button type="button" className="btn btn--ghost btn--sm" onClick={() => removeAt(i)}>
                Gruppe entfernen
              </button>
            </div>
            {r.rules.map((x, k) => (
              <Row
                key={x.id}
                rule={x}
                fields={fields}
                showError={showErrors}
                onChange={(nx) => setAt(i, { ...r, rules: r.rules.map((y, j) => (j === k ? nx : y)) })}
                onRemove={() => setAt(i, { ...r, rules: r.rules.filter((_, j) => j !== k) })}
              />
            ))}
            <button type="button" className="btn btn--ghost btn--sm" onClick={() => setAt(i, { ...r, rules: [...r.rules, newRule(fields)] })}>
              <Icon name="plus" size={14} /> Regel in der Gruppe
            </button>
          </div>
        ) : (
          <Row key={r.id} rule={r} fields={fields} showError={showErrors} onChange={(nr) => setAt(i, nr)} onRemove={() => removeAt(i)} />
        ),
      )}
      <div className="rules__actions">
        <button type="button" className="btn btn--secondary btn--sm" onClick={() => put({ rules: [...set.rules, newRule(fields)] })}>
          <Icon name="plus" size={14} /> Regel
        </button>
        {groups && (
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            onClick={() => put({ rules: [...set.rules, { id: rid(), mode: set.mode === "alle" ? "eine" : "alle", rules: [newRule(fields), newRule(fields)] }] })}
          >
            <Icon name="plus" size={14} /> Gruppe
          </button>
        )}
      </div>
      <div className="rules__except">
        <p className="rules__head">
          <span>Außer wenn …</span>
          <span className="muted small">(eine Ausnahme genügt, damit {subject === "Mail" ? "die Mail" : subject === "Datei" ? "die Datei" : "der Weg"} nicht zählt)</span>
        </p>
        {set.except.map((x, k) => (
          <Row
            key={x.id}
            rule={x}
            fields={fields}
            showError={showErrors}
            onChange={(nx) => put({ except: set.except.map((y, j) => (j === k ? nx : y)) })}
            onRemove={() => put({ except: set.except.filter((_, j) => j !== k) })}
          />
        ))}
        <button type="button" className="btn btn--ghost btn--sm" onClick={() => put({ except: [...set.except, newRule(fields)] })}>
          <Icon name="plus" size={14} /> Ausnahme
        </button>
      </div>
    </div>
  );
}

// --- Trying rules on the last mails or files ----------------------------------------

const highlight = (text: string, hit?: string) => {
  if (!hit) return text;
  const i = text.toLowerCase().indexOf(hit.toLowerCase());
  if (i < 0) return text;
  return (
    <>
      {text.slice(0, i)}
      <mark>{text.slice(i, i + hit.length)}</mark>
      {text.slice(i + hit.length)}
    </>
  );
};

export function RuleTest({ set, fields, source, config }: { set: RuleSet | undefined; fields: RuleFieldDef[]; source: "mail" | "file"; config: Config }) {
  const [extra, setExtra] = useState<SampleMail[]>([]);
  const [paste, setPaste] = useState(false);
  const [raw, setRaw] = useState("");
  const file = useRef<HTMLInputElement>(null);
  const items: Item[] = source === "mail" ? [...extra, ...SAMPLE_MAILS] : SAMPLE_FILES;
  const rs = set ?? emptySet();
  const results = items.map((it) => {
    const v = source === "mail" ? mailVerdict({ ...config, filter: rs }, it) : evaluate(rs, it, fields);
    return { it, v };
  });
  const hits = results.filter((r) => r.v.ok).length;
  const countRef = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    countRef.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    if (source === "mail") window.dispatchEvent(new CustomEvent("flow:mailcheck"));
  }, [hits, source]);
  const noun = source === "mail" ? "Mails" : "Dateien";
  const addEml = (text: string) => {
    if (!text.trim()) return;
    setExtra((x) => [parseEml(text, `eml-${x.length + 1}`), ...x]);
    setRaw("");
    setPaste(false);
  };
  return (
    <section className="ruletest" aria-label={`Regeln mit den letzten ${items.length} ${noun} prüfen`}>
      <p className="ruletest__count" role="status" ref={countRef} data-testid="mailcheck-count">
        Von {items.length} {noun} {hits === 1 ? "hätte" : "hätten"} <strong>{hits}</strong> den Ablauf gestartet.
      </p>
      <ul className="ruletest__list">
        {results.map(({ it, v }) => (
          <li key={String(it.id)} className={v.ok ? "is-hit" : "is-miss"}>
            <span className={`ruletest__mark ${v.ok ? "ok" : "no"}`} aria-label={v.ok ? "startet" : "startet nicht"}>
              {v.ok ? "✓" : "✗"}
            </span>
            <span className="ruletest__body">
              <span className="ruletest__title">
                {source === "mail"
                  ? highlight(String(it.betreff), v.matched?.field === "betreff" ? v.matched.text : undefined)
                  : highlight(String(it.name), v.matched?.field === "name" ? v.matched.text : undefined)}
              </span>
              <span className="ruletest__meta">
                {source === "mail"
                  ? highlight(String(it.absender), v.matched?.field === "absender" ? v.matched.text : undefined)
                  : `${String(it.ordner)} · ${String(it.typ)}`}
                {source === "mail" && v.matched?.field === "text" && <> · „{highlight(String(it.text).slice(0, 80), v.matched.text)}“</>}
              </span>
              <span className="ruletest__why">{v.because}</span>
            </span>
          </li>
        ))}
      </ul>
      {source === "mail" && (
        <div className="ruletest__eml">
          {paste ? (
            <>
              <label htmlFor="eml-raw" className="field__label">
                Mail als Quelltext (.eml) einfügen
              </label>
              <textarea id="eml-raw" className="textarea textarea--mono" rows={5} value={raw} onChange={(e) => setRaw(e.target.value)} placeholder={"From: Name <name@firma.de>\nSubject: …\n\nText …"} />
              <div className="btn-row">
                <button type="button" className="btn btn--primary btn--sm" onClick={() => addEml(raw)}>
                  Als Beispiel prüfen
                </button>
                <button type="button" className="btn btn--ghost btn--sm" onClick={() => setPaste(false)}>
                  Abbrechen
                </button>
              </div>
            </>
          ) : (
            <div className="btn-row">
              <button type="button" className="btn btn--ghost btn--sm" onClick={() => setPaste(true)}>
                Mail einfügen
              </button>
              <button type="button" className="btn btn--ghost btn--sm" onClick={() => file.current?.click()}>
                .eml hochladen
              </button>
              <input
                ref={file}
                type="file"
                accept=".eml,message/rfc822"
                hidden
                onChange={async (e) => {
                  const f = e.target.files?.[0];
                  if (f) addEml(await f.text());
                  e.target.value = "";
                }}
              />
              <span className="muted small">Bleibt in diesem Browser; nichts wird hochgeladen.</span>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
