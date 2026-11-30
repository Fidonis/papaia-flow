// Forms: the form designer of the trigger "Formular wird abgeschickt"
// (fields, sections, help texts, limits, conditional fields, file upload,
// live preview), the list of released forms, the form as the person filling
// it in sees it, the "Veröffentlicht" panel (link, QR code, Studio tile,
// embed snippet, who may use it) and a preview of the papaia Studio catalog
// with Flow forms as tiles.

import { useId, useMemo, useState } from "react";
import { BrandLogo, useBranding } from "./brand";
import { Icon } from "./Icon";
import { FORMS, formUrl, studioUrl, type PublishedForm } from "./libraryData";
import { Modal } from "./Modal";
import type { ShareTarget } from "./LibraryScreen";
import { usePref } from "./prefs";
import { ViewSwitch } from "./ViewSwitch";
import { go } from "./Screens";
import type { FormFieldDef, FormFieldKind, Task, Workflow } from "./types";

const KINDS: { kind: FormFieldKind; label: string; hint: string }[] = [
  { kind: "Text", label: "Kurzer Text", hint: "Eine Zeile, z. B. ein Name" },
  { kind: "Langer Text", label: "Langer Text", hint: "Mehrere Zeilen, z. B. eine Begründung" },
  { kind: "Zahl", label: "Zahl", hint: "Mit Unter- und Obergrenze" },
  { kind: "Datum", label: "Datum", hint: "Mit Kalender" },
  { kind: "Auswahl", label: "Auswahl", hint: "Eine von mehreren Möglichkeiten" },
  { kind: "Ja/Nein", label: "Ja/Nein", hint: "Ein Häkchen" },
  { kind: "E-Mail", label: "E-Mail-Adresse", hint: "Wird auf Form geprüft" },
  { kind: "Datei", label: "Datei hochladen", hint: "Mit erlaubten Typen und Größe" },
  { kind: "Abschnitt", label: "Abschnitt", hint: "Überschrift, gliedert lange Formulare" },
];

const FILE_TYPES = ["PDF", "Bild", "Word", "Excel"];

// --- Field list in the inspector ------------------------------------------------------

export function FormFieldsField({ value, onChange, title }: { value: FormFieldDef[]; onChange: (v: FormFieldDef[]) => void; title?: string }) {
  const [open, setOpen] = useState(false);
  const fields = value.filter((f) => f.kind !== "Abschnitt");
  return (
    <div className="formfields" data-testid="formfields">
      {value.length === 0 ? (
        <p className="muted small">Noch keine Felder.</p>
      ) : (
        <ol className="formfields__list">
          {value.map((f, i) => (
            <li key={i} className={f.kind === "Abschnitt" ? "is-section" : ""}>
              {f.kind === "Abschnitt" ? <strong>{f.label || "Abschnitt"}</strong> : f.label || <span className="muted">ohne Bezeichnung</span>}
              {f.kind !== "Abschnitt" && (
                <span className="meta">
                  {" "}
                  · {KINDS.find((k) => k.kind === f.kind)?.label}
                  {f.required ? " · Pflicht" : ""}
                  {f.showIf ? " · bedingt" : ""}
                </span>
              )}
            </li>
          ))}
        </ol>
      )}
      <button type="button" className="btn btn--secondary btn--sm" onClick={() => setOpen(true)} data-testid="design-form">
        <Icon name="form" size={14} /> Formular gestalten{fields.length ? ` (${fields.length} Felder)` : ""}
      </button>
      {open && <FormDesigner title={title || "Formular"} value={value} onClose={() => setOpen(false)} onSave={(v) => (onChange(v), setOpen(false))} />}
    </div>
  );
}

// --- Designer --------------------------------------------------------------------------

export function FormDesigner({ title, value, onClose, onSave }: { title: string; value: FormFieldDef[]; onClose: () => void; onSave: (v: FormFieldDef[]) => void }) {
  const [fields, setFields] = useState<FormFieldDef[]>(value.length ? value : [{ label: "", kind: "Text", required: true }]);
  const [sel, setSel] = useState(0);
  const [tab, setTab] = useState<"felder" | "vorschau">("felder");
  const base = useId();
  const f = fields[sel];
  const set = (patch: Partial<FormFieldDef>) => setFields((x) => x.map((y, j) => (j === sel ? { ...y, ...patch } : y)));
  const add = (kind: FormFieldKind) => {
    const k = KINDS.find((x) => x.kind === kind)!;
    setFields((x) => [...x, { label: kind === "Abschnitt" ? "Neuer Abschnitt" : "", kind, required: false, ...(kind === "Auswahl" ? { options: ["Erste Möglichkeit", "Zweite Möglichkeit"] } : {}), ...(kind === "Datei" ? { accept: ["PDF"], max: 10 } : {}) }]);
    setSel(fields.length);
    void k;
  };
  const move = (from: number, to: number) => {
    if (to < 0 || to >= fields.length) return;
    setFields((x) => {
      const y = [...x];
      const [it] = y.splice(from, 1);
      y.splice(to, 0, it!);
      return y;
    });
    setSel(to);
  };
  const problems = fields.flatMap((x, i) => {
    const out: string[] = [];
    if (x.kind !== "Abschnitt" && !x.label.trim()) out.push(`Feld ${i + 1}: Bitte eine Bezeichnung eingeben.`);
    if (x.kind === "Auswahl" && (x.options ?? []).filter((o) => o.trim()).length < 2) out.push(`„${x.label || `Feld ${i + 1}`}“: Eine Auswahl braucht mindestens zwei Möglichkeiten.`);
    if (x.min !== undefined && x.max !== undefined && x.min > x.max) out.push(`„${x.label}“: Die Untergrenze ist größer als die Obergrenze.`);
    if (x.showIf && !fields.some((y) => y.label === x.showIf!.field)) out.push(`„${x.label}“: Das Feld, von dem es abhängt, gibt es nicht mehr.`);
    return out;
  });
  const others = fields.filter((x, i) => i !== sel && x.kind !== "Abschnitt" && x.label.trim() && (x.kind === "Auswahl" || x.kind === "Ja/Nein"));
  return (
    <Modal
      title={`Formular gestalten: ${title}`}
      onClose={onClose}
      wide
      footer={
        <>
          {problems.length > 0 && (
            <span className="small danger-text" role="status">
              {problems.length === 1 ? problems[0] : `${problems.length} Angaben fehlen noch.`}
            </span>
          )}
          <button type="button" className="btn btn--ghost" onClick={onClose}>
            Abbrechen
          </button>
          <button type="button" className="btn btn--primary" onClick={() => onSave(fields)} disabled={problems.length > 0} data-testid="form-save">
            Übernehmen
          </button>
        </>
      }
    >
      <div className="segmented" role="tablist" aria-label="Ansicht">
        <button type="button" role="tab" aria-selected={tab === "felder"} className={tab === "felder" ? "is-on" : ""} onClick={() => setTab("felder")}>
          Felder
        </button>
        <button type="button" role="tab" aria-selected={tab === "vorschau"} className={tab === "vorschau" ? "is-on" : ""} onClick={() => setTab("vorschau")} data-testid="form-preview-tab">
          <Icon name="eye" size={14} /> Vorschau
        </button>
      </div>
      {tab === "vorschau" ? (
        <div className="form-preview-wrap">
          <FormView title={title} fields={fields} preview />
        </div>
      ) : (
        <div className="designer" data-testid="form-designer">
          <div className="designer__list">
            <ol className="designer__fields" aria-label="Felder">
              {fields.map((x, i) => (
                <li key={i}>
                  <button type="button" className={`designer__field${i === sel ? " is-on" : ""}${x.kind === "Abschnitt" ? " is-section" : ""}`} onClick={() => setSel(i)} aria-current={i === sel}>
                    <span className="designer__name">{x.label || (x.kind === "Abschnitt" ? "Abschnitt" : "ohne Bezeichnung")}</span>
                    <span className="meta">
                      {KINDS.find((k) => k.kind === x.kind)?.label}
                      {x.required ? " · Pflicht" : ""}
                      {x.showIf ? " · bedingt" : ""}
                    </span>
                  </button>
                </li>
              ))}
            </ol>
            <details className="designer__add" open={fields.length < 2}>
              <summary className="btn btn--secondary btn--sm">
                <Icon name="plus" size={14} /> Feld hinzufügen
              </summary>
              <ul className="designer__kinds">
                {KINDS.map((k) => (
                  <li key={k.kind}>
                    <button type="button" className="designer__kind" onClick={() => add(k.kind)} data-testid={`add-${k.kind}`}>
                      <strong>{k.label}</strong>
                      <span className="meta">{k.hint}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </details>
          </div>
          {f && (
            <div className="designer__edit stack-sm" aria-label="Feld bearbeiten">
              <div className="row row--between">
                <span className="badge badge--neutral">{KINDS.find((k) => k.kind === f.kind)?.label}</span>
                <span className="row">
                  <button type="button" className="btn btn--ghost btn--icon btn--sm" aria-label="Nach oben" onClick={() => move(sel, sel - 1)} disabled={sel === 0}>
                    <Icon name="arrowDown" size={14} className="flip" />
                  </button>
                  <button type="button" className="btn btn--ghost btn--icon btn--sm" aria-label="Nach unten" onClick={() => move(sel, sel + 1)} disabled={sel === fields.length - 1}>
                    <Icon name="arrowDown" size={14} />
                  </button>
                  <button
                    type="button"
                    className="btn btn--ghost btn--icon btn--sm"
                    aria-label="Feld entfernen"
                    onClick={() => (setFields((x) => x.filter((_, j) => j !== sel)), setSel(Math.max(0, sel - 1)))}
                  >
                    <Icon name="trash" size={14} />
                  </button>
                </span>
              </div>
              <label className="field">
                <span className="field__label">{f.kind === "Abschnitt" ? "Überschrift" : "Bezeichnung"}</span>
                <input id={`${base}-label`} className="input" value={f.label} onChange={(e) => set({ label: e.target.value })} placeholder={f.kind === "Abschnitt" ? "z. B. Angaben zur Person" : "z. B. Betrag in Euro"} data-testid="field-label" />
              </label>
              <label className="field">
                <span className="field__label">Hilfetext (optional)</span>
                <input className="input" value={f.help ?? ""} onChange={(e) => set({ help: e.target.value })} placeholder="Erscheint unter dem Feld" />
              </label>
              {f.kind !== "Abschnitt" && (
                <label className="check">
                  <input type="checkbox" checked={f.required} onChange={(e) => set({ required: e.target.checked })} /> Pflichtfeld
                </label>
              )}
              {f.kind === "Auswahl" && (
                <label className="field">
                  <span className="field__label">Möglichkeiten (eine pro Zeile)</span>
                  <textarea className="textarea" rows={4} value={(f.options ?? []).join("\n")} onChange={(e) => set({ options: e.target.value.split("\n") })} />
                </label>
              )}
              {(f.kind === "Zahl" || f.kind === "Text" || f.kind === "Langer Text") && (
                <div className="row">
                  <label className="field">
                    <span className="field__label">{f.kind === "Zahl" ? "Mindestens" : "Mindestens Zeichen"}</span>
                    <input className="input" type="number" value={f.min ?? ""} onChange={(e) => set({ min: e.target.value === "" ? undefined : Number(e.target.value) })} />
                  </label>
                  <label className="field">
                    <span className="field__label">{f.kind === "Zahl" ? "Höchstens" : "Höchstens Zeichen"}</span>
                    <input className="input" type="number" value={f.max ?? ""} onChange={(e) => set({ max: e.target.value === "" ? undefined : Number(e.target.value) })} />
                  </label>
                </div>
              )}
              {f.kind === "Datei" && (
                <>
                  <fieldset className="field">
                    <legend className="field__label">Erlaubte Dateitypen</legend>
                    <div className="chips">
                      {FILE_TYPES.map((t) => (
                        <label key={t} className="check">
                          <input type="checkbox" checked={(f.accept ?? []).includes(t)} onChange={(e) => set({ accept: e.target.checked ? [...(f.accept ?? []), t] : (f.accept ?? []).filter((x) => x !== t) })} /> {t}
                        </label>
                      ))}
                    </div>
                  </fieldset>
                  <label className="field">
                    <span className="field__label">Höchstens MB je Datei</span>
                    <input className="input" type="number" value={f.max ?? 10} onChange={(e) => set({ max: Number(e.target.value) })} />
                    <span className="field__help">Dateien werden vor der Weitergabe auf Schadsoftware geprüft.</span>
                  </label>
                </>
              )}
              {f.kind !== "Abschnitt" && (
                <fieldset className="field">
                  <legend className="field__label">Nur zeigen, wenn …</legend>
                  {others.length === 0 ? (
                    <p className="small muted">Möglich, sobald es ein Auswahl- oder Ja/Nein-Feld gibt.</p>
                  ) : (
                    <div className="row">
                      <select
                        className="select"
                        aria-label="Feld"
                        value={f.showIf?.field ?? ""}
                        onChange={(e) => set({ showIf: e.target.value ? { field: e.target.value, value: f.showIf?.value ?? "" } : undefined })}
                        data-testid="show-if"
                      >
                        <option value="">immer zeigen</option>
                        {others.map((o) => (
                          <option key={o.label} value={o.label}>
                            {o.label}
                          </option>
                        ))}
                      </select>
                      {f.showIf && (
                        <>
                          <span className="small">ist</span>
                          <select className="select" aria-label="Wert" value={f.showIf.value} onChange={(e) => set({ showIf: { ...f.showIf!, value: e.target.value } })}>
                            <option value="">bitte wählen</option>
                            {(fields.find((y) => y.label === f.showIf!.field)?.kind === "Ja/Nein" ? ["Ja", "Nein"] : (fields.find((y) => y.label === f.showIf!.field)?.options ?? [])).map((o) => (
                              <option key={o}>{o}</option>
                            ))}
                          </select>
                        </>
                      )}
                    </div>
                  )}
                </fieldset>
              )}
            </div>
          )}
          <div className="designer__preview" aria-label="Vorschau">
            <p className="small muted">Vorschau</p>
            <FormView title={title} fields={fields} preview compact />
          </div>
        </div>
      )}
    </Modal>
  );
}

// --- The form as people see it ---------------------------------------------------------

const visibleFields = (fields: FormFieldDef[], values: Record<string, string>) =>
  fields.filter((f) => !f.showIf || values[f.showIf.field] === f.showIf.value);

export function FormView({
  title,
  description,
  fields,
  preview,
  compact,
  confirmation,
  onSubmitted,
}: {
  title: string;
  description?: string;
  fields: FormFieldDef[];
  preview?: boolean;
  compact?: boolean;
  confirmation?: string;
  onSubmitted?: () => void;
}) {
  const [values, setValues] = useState<Record<string, string>>({});
  const [touched, setTouched] = useState(false);
  const [sent, setSent] = useState(false);
  const base = useId();
  const shown = visibleFields(fields, values);
  const errorOf = (f: FormFieldDef): string | null => {
    const v = values[f.label] ?? "";
    if (f.kind === "Abschnitt") return null;
    if (f.required && !v.trim()) return f.kind === "Datei" ? "Bitte eine Datei anhängen." : "Bitte ausfüllen.";
    if (!v) return null;
    if (f.kind === "Zahl") {
      const n = Number(v.replace(",", "."));
      if (Number.isNaN(n)) return "Bitte eine Zahl eingeben, z. B. 1200.";
      if (f.min !== undefined && n < f.min) return `Mindestens ${f.min}.`;
      if (f.max !== undefined && n > f.max) return `Höchstens ${f.max}. Darüber bitte den Einkauf direkt fragen.`;
    }
    if (f.kind === "E-Mail" && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(v)) return "Bitte eine E-Mail-Adresse wie name@firma.de eingeben.";
    if ((f.kind === "Text" || f.kind === "Langer Text") && f.max !== undefined && v.length > f.max) return `Höchstens ${f.max} Zeichen (jetzt ${v.length}).`;
    return null;
  };
  const errors = shown.map(errorOf).filter(Boolean);
  if (sent) {
    return (
      <div className={`formview card${compact ? " formview--compact" : ""}`} role="status" data-testid="form-sent">
        <Icon name="circleCheck" size={32} className="success-text" />
        <h2>Danke, Ihr Antrag ist eingegangen.</h2>
        <p>{confirmation || "Sie bekommen eine Nachricht, sobald entschieden ist. Den Stand sehen Sie jederzeit unter „Meine Anträge“."}</p>
        <p className="meta">Vorgangsnummer A-2026-0417</p>
        {!preview && (
          <button type="button" className="btn btn--secondary" onClick={() => (setSent(false), setValues({}), setTouched(false))}>
            Weiteren Antrag stellen
          </button>
        )}
      </div>
    );
  }
  return (
    <form
      className={`formview card${compact ? " formview--compact" : ""}`}
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        setTouched(true);
        if (errors.length === 0) {
          setSent(true);
          onSubmitted?.();
        }
      }}
      data-testid="formview"
    >
      <h2 className="formview__title">{title}</h2>
      {description && <p className="muted">{description}</p>}
      {shown.map((f, i) => {
        const id = `${base}-${i}`;
        const err = touched ? errorOf(f) : null;
        if (f.kind === "Abschnitt")
          return (
            <h3 key={i} className="formview__section">
              {f.label}
            </h3>
          );
        const common = {
          id,
          "aria-invalid": !!err,
          "aria-describedby": err ? `${id}-e` : f.help ? `${id}-h` : undefined,
          value: values[f.label] ?? "",
          onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) => setValues((v) => ({ ...v, [f.label]: e.target.value })),
        };
        return (
          <div key={i} className={`field${err ? " field--error" : ""}`}>
            {f.kind === "Ja/Nein" ? (
              <label className="check">
                <input type="checkbox" checked={values[f.label] === "Ja"} onChange={(e) => setValues((v) => ({ ...v, [f.label]: e.target.checked ? "Ja" : "Nein" }))} /> {f.label}
                {f.required && <span className="field__req"> · Pflicht</span>}
              </label>
            ) : (
              <label htmlFor={id} className="field__label">
                {f.label}
                {f.required && <span className="field__req"> · Pflicht</span>}
              </label>
            )}
            {f.kind === "Langer Text" ? (
              <textarea className="textarea" rows={compact ? 2 : 4} {...common} />
            ) : f.kind === "Auswahl" ? (
              <select className="select" {...common}>
                <option value="">Bitte wählen …</option>
                {(f.options ?? []).filter(Boolean).map((o) => (
                  <option key={o}>{o}</option>
                ))}
              </select>
            ) : f.kind === "Datei" ? (
              <label className="dropfile">
                <Icon name="upload" size={18} />
                <span>
                  {values[f.label] || "Datei hierher ziehen oder auswählen"}
                  <span className="meta"> {(f.accept ?? ["PDF"]).join(", ")}, bis {f.max ?? 10} MB</span>
                </span>
                <input type="file" className="visually-hidden" id={id} onChange={(e) => setValues((v) => ({ ...v, [f.label]: e.target.files?.[0]?.name ?? "" }))} />
              </label>
            ) : f.kind === "Ja/Nein" ? null : (
              <input className="input" type={f.kind === "Datum" ? "date" : f.kind === "E-Mail" ? "email" : "text"} inputMode={f.kind === "Zahl" ? "decimal" : undefined} placeholder={f.placeholder} {...common} />
            )}
            {f.help && !err && (
              <span id={`${id}-h`} className="field__help">
                {f.help}
              </span>
            )}
            {err && (
              <span id={`${id}-e`} className="field__error">
                {err}
              </span>
            )}
          </div>
        );
      })}
      {touched && errors.length > 0 && (
        <p className="callout callout--warning small" role="alert">
          <Icon name="warn" size={14} /> {errors.length === 1 ? "Ein Feld braucht noch Ihre Angabe." : `${errors.length} Felder brauchen noch Ihre Angabe.`}
        </p>
      )}
      <div className="row">
        <button type="submit" className="btn btn--primary" data-testid="form-submit">
          Abschicken
        </button>
        {preview && <span className="small muted">Vorschau: Es wird nichts gespeichert.</span>}
      </div>
    </form>
  );
}

// --- "Veröffentlicht" panel ------------------------------------------------------------

/** A decorative QR-like pattern; the product renders a real code of the link. */
function QrMock({ seed }: { seed: string }) {
  const cells = useMemo(() => {
    let h = 0;
    for (const c of seed) h = (h * 31 + c.charCodeAt(0)) >>> 0;
    return Array.from({ length: 21 * 21 }, (_, i) => {
      const x = i % 21;
      const y = Math.floor(i / 21);
      const finder = (x < 7 && y < 7) || (x > 13 && y < 7) || (x < 7 && y > 13);
      if (finder) {
        const fx = x > 13 ? x - 14 : x;
        const fy = y > 13 ? y - 14 : y;
        return fx === 0 || fx === 6 || fy === 0 || fy === 6 || (fx >= 2 && fx <= 4 && fy >= 2 && fy <= 4);
      }
      h = (h * 1103515245 + 12345) >>> 0;
      return (h >>> 16) % 2 === 0;
    });
  }, [seed]);
  return (
    <svg className="qr" viewBox="0 0 21 21" width="112" height="112" role="img" aria-label="QR-Code des Links (Muster im Entwurf)">
      <rect width="21" height="21" fill="#fff" />
      {cells.map((on, i) => (on ? <rect key={i} x={i % 21} y={Math.floor(i / 21)} width="1" height="1" fill="#0a2f4d" /> : null))}
    </svg>
  );
}

export function PublishedPanel({ form, onShare }: { form: PublishedForm; onShare: () => void }) {
  const [copied, setCopied] = useState<string | null>(null);
  const url = formUrl(form.id);
  const embed = `<iframe src="${url}?eingebettet" title="${form.title}" width="100%" height="640"></iframe>`;
  const copy = (what: string, text: string) => {
    void navigator.clipboard?.writeText(text).catch(() => undefined);
    setCopied(what);
    window.setTimeout(() => setCopied(null), 2500);
  };
  return (
    <section className="published card" aria-labelledby="pub-h" data-testid="published">
      <h3 id="pub-h" className="card__title">
        <Icon name="globe" size={16} /> Veröffentlicht seit {form.since}
      </h3>
      <p className="small muted">So finden Kolleginnen und Kollegen das Formular. Nur wer es nutzen darf, kann es öffnen.</p>
      <div className="published__grid">
        <div className="stack-sm">
          <div className="field">
            <span className="field__label">Link (nur im Firmennetz)</span>
            <span className="row">
              <code className="published__url">{url}</code>
              <button type="button" className="btn btn--ghost btn--sm" onClick={() => copy("link", url)}>
                <Icon name="copy" size={14} /> {copied === "link" ? "Kopiert" : "Kopieren"}
              </button>
            </span>
          </div>
          <div className="field">
            <span className="field__label">In papaia Studio</span>
            <span className="small">
              {form.inStudio ? (
                <>
                  Als Kachel im <strong>Katalog</strong> und unter <strong>Meine Apps</strong>.{" "}
                  <a href="#/studio" data-testid="to-studio">
                    Vorschau ansehen
                  </a>
                </>
              ) : (
                "Nicht im Katalog."
              )}
            </span>
          </div>
          <details className="field">
            <summary className="field__label">In eine Intranetseite einbetten</summary>
            <code className="published__embed">{embed}</code>
            <button type="button" className="btn btn--ghost btn--sm" onClick={() => copy("embed", embed)}>
              <Icon name="copy" size={14} /> {copied === "embed" ? "Kopiert" : "Code kopieren"}
            </button>
          </details>
          <div className="field">
            <span className="field__label">Wer darf es ausfüllen?</span>
            <span className="row">
              <span className="small">{form.audience.join(", ")}</span>
              <button type="button" className="btn btn--ghost btn--sm" onClick={onShare} data-testid="form-share">
                <Icon name="share" size={14} /> Ändern
              </button>
            </span>
          </div>
          <a className="btn btn--secondary btn--sm" href={`#/formular/${form.id}`}>
            <Icon name="externalLink" size={14} /> Formular öffnen
          </a>
        </div>
        <div className="published__qr">
          <QrMock seed={url} />
          <span className="meta">Für Aushang oder Infoscreen</span>
        </div>
      </div>
    </section>
  );
}

export const formOfFlow = (wf: Workflow) => FORMS.find((f) => f.flowId === wf.id || f.flowId === wf.id.replace(/-flow$/, ""));

// --- Forms list ---------------------------------------------------------------------------

export function Forms({ workflows, onShare }: { workflows: Workflow[]; onShare: (t: ShareTarget) => void }) {
  const [q, setQ] = useState("");
  const [view, setView] = usePref<"karten" | "liste">("view.forms", "karten");
  const [how, setHow] = useState(false);
  const list = FORMS.filter((f) => !q || `${f.title} ${f.description}`.toLowerCase().includes(q.toLowerCase()));
  const share = (f: PublishedForm) =>
    onShare({ kind: "form", id: f.id, name: f.title, path: f.path, shares: [{ principal: "g-alle", role: "ausfuehren" }] });
  const access = (f: PublishedForm) => (
    <span className="meta-shared">
      <Icon name="lock" size={12} /> Nur angemeldet · {f.audience.join(", ")}
    </span>
  );
  return (
    <div className="main__inner stack-lg">
      <header className="page-header">
        <div className="page-header__row">
          <div className="page-header__text">
            <h1 className="page-header__title">Formulare</h1>
            <p className="page-header__intro">Freigegebene Formulare, die Sie ausfüllen oder betreuen. Jedes startet beim Abschicken seinen Ablauf.</p>
          </div>
          <div className="page-header__actions">
            <button type="button" className="btn btn--ghost" aria-expanded={how} onClick={() => setHow((h) => !h)} data-testid="forms-how">
              <Icon name="info" size={16} /> Wo liegen die Formulare, wer darf sie nutzen?
            </button>
          </div>
        </div>
      </header>
      {how && (
        <section className="card card--pad-md stack" aria-labelledby="forms-how-title" data-testid="forms-how-panel">
          <h2 id="forms-how-title" className="card__title">
            So hängen Formulare, Flow und Studio zusammen
          </h2>
          <dl className="data">
            <div>
              <dt>Wo das Formular liegt</dt>
              <dd>In Flow. Flow speichert die Felder, prüft die Eingaben und startet beim Abschicken den Ablauf. Es gibt keine Kopie in Studio.</dd>
            </div>
            <div>
              <dt>In Studio</dt>
              <dd>
                Studio zeigt eine Kachel im Katalog und unter „Meine Apps“. „Starten“ öffnet das Formular von Flow im Rahmen von Studio. Abschalten können Sie das
                je Formular mit „Auch in papaia Studio zeigen“.
              </dd>
            </div>
            <div>
              <dt>Wer es öffnen darf</dt>
              <dd>
                Nur angemeldete Personen (Anmeldung über papaia, also Keycloak). Wer ausfüllen darf, legen Sie mit „Teilen“ fest: Personen oder Gruppen aus dem
                Verzeichnis. Das ist getrennt davon, wer den Ablauf bearbeiten darf.
              </dd>
            </div>
            <div>
              <dt>Wer prüft</dt>
              <dd>
                Flow prüft das Recht beim Öffnen und noch einmal beim Abschicken, auch wenn das Formular aus Studio kommt. Studio blendet nur aus, was Sie nicht
                dürfen; entscheiden tut Flow.
              </dd>
            </div>
            <div>
              <dt>Ohne Anmeldung</dt>
              <dd>
                Nur als eigene Einstellung der Administration. Ein solcher Ablauf hat mindestens Risikostufe „{"H"}“, alle Eingaben gelten als nicht vertrauenswürdig
                und hochgeladene Dateien kommen erst in Quarantäne.
              </dd>
            </div>
          </dl>
        </section>
      )}
      <div className="lib__toolbar">
        <label className="search">
          <Icon name="search" size={16} />
          <span className="visually-hidden">Formulare durchsuchen</span>
          <input className="input" type="search" placeholder="Formular suchen" value={q} onChange={(e) => setQ(e.target.value)} />
        </label>
        <ViewSwitch value={view} onChange={setView} testId="forms-view" />
      </div>
      {view === "liste" ? (
        <div className="table-wrap">
          <table className="table" data-testid="forms-table">
            <thead>
              <tr>
                <th scope="col">Formular</th>
                <th scope="col">Wer darf ausfüllen</th>
                <th scope="col">In Studio</th>
                <th scope="col">Eingänge / 7 Tage</th>
                <th scope="col">Seit</th>
                <th scope="col">
                  <span className="visually-hidden">Aktionen</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {list.map((f) => {
                const wf = workflows.find((w) => w.id === f.flowId);
                return (
                  <tr key={f.id} data-testid={`form-row-${f.id}`}>
                    <td>
                      <a className="row-link" href={`#/formular/${f.id}`}>
                        <Icon name="form" size={14} /> {f.title}
                      </a>
                      <div className="meta">
                        <span className="mono-path">{f.path}</span>
                        {wf && (
                          <>
                            {" · "}
                            <a href={`#/editor/${wf.id}`}>Ablauf ansehen</a>
                          </>
                        )}
                      </div>
                    </td>
                    <td>{access(f)}</td>
                    <td>{f.inStudio ? <span className="badge badge--info">ja</span> : <span className="badge badge--neutral">nein</span>}</td>
                    <td className="tabular">{f.submissions7d}</td>
                    <td className="tabular nowrap">{f.since}</td>
                    <td className="nowrap">
                      <a className="btn btn--primary btn--sm" href={`#/formular/${f.id}`}>
                        Ausfüllen
                      </a>{" "}
                      <button type="button" className="btn btn--ghost btn--sm" onClick={() => share(f)}>
                        <Icon name="users" size={14} /> Teilen
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <ul className="lib-cards" data-testid="forms">
          {list.map((f) => {
            const wf = workflows.find((w) => w.id === f.flowId);
            return (
              <li key={f.id} className="card card--pad-md lib-card">
                <div className="lib-card__head">
                  <span className="node-icon tone-ausloeser">
                    <Icon name="form" size={16} />
                  </span>
                  <a className="lib-card__title" href={`#/formular/${f.id}`} data-testid={`form-${f.id}`}>
                    {f.title}
                  </a>
                </div>
                <p className="muted small">{f.description}</p>
                <p className="meta">{access(f)}</p>
                <p className="meta">
                  {f.submissions7d} in 7 Tagen · {f.inStudio ? "auch in papaia Studio" : "nur hier"}
                </p>
                <div className="row">
                  <a className="btn btn--primary btn--sm" href={`#/formular/${f.id}`}>
                    Ausfüllen
                  </a>
                  {wf && (
                    <a className="btn btn--ghost btn--sm" href={`#/editor/${wf.id}`}>
                      Ablauf ansehen
                    </a>
                  )}
                  <button type="button" className="btn btn--ghost btn--sm" onClick={() => share(f)}>
                    <Icon name="users" size={14} /> Teilen
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

/** The form as the person filling it in sees it (own page, papaia frame). */
export function FormFill({ id, workflows }: { id: string; workflows: Workflow[] }) {
  const b = useBranding();
  const form = FORMS.find((f) => f.id === id);
  const wf = form && workflows.find((w) => w.id === form.flowId);
  const fields = (wf?.trigger?.config.felder as FormFieldDef[] | undefined) ?? [];
  if (!form || !wf) return <div className="main__inner">Formular nicht gefunden.</div>;
  return (
    <div className="formpage" data-testid="formpage">
      <div className="formpage__brand">
        <BrandLogo size={24} />
        <span>
          {b.name} <span className="muted">Formulare</span>
        </span>
      </div>
      <FormView
        title={form.title}
        description={form.description}
        fields={fields}
        confirmation={(wf.trigger?.config.bestaetigung as string | undefined) || undefined}
      />
      <p className="small muted formpage__foot">
        Ihre Angaben gehen an den Ablauf „{wf.name}“ und werden nach den Regeln Ihrer Organisation aufbewahrt. <a href="#/formulare">Alle Formulare</a>
      </p>
    </div>
  );
}

// --- papaia Studio preview ------------------------------------------------------------------

const STUDIO_APPS = [
  { id: "reisekosten", name: "Reisekosten erfassen", team: "Verwaltung", description: "Belege fotografieren, Kilometer eintragen, abschicken.", tier: "mittel", kind: "app" as const },
  { id: "wissen-vertrieb", name: "Vertriebswissen fragen", team: "Vertrieb", description: "Antworten aus Handbuch und Preislisten, mit Quelle.", tier: "gering", kind: "app" as const },
  { id: "dienstplan", name: "Dienstplan ansehen", team: "Personal", description: "Wer arbeitet wann, Tausch anfragen.", tier: "gering", kind: "app" as const },
];

export function StudioPreview({ tab, tasks }: { tab: "katalog" | "meine" | "aufgaben"; tasks: Task[] }) {
  const flowForms = FORMS.filter((f) => f.inStudio);
  const title = { katalog: "Katalog", meine: "Meine Apps", aufgaben: "Aufgaben" }[tab];
  const intro = {
    katalog: "Apps Ihrer Organisation, die für Sie freigegeben sind, und Ihre eigenen Entwürfe. Suchen Sie nach Abteilung, Datenquelle oder Zweck.",
    meine: "Ihre Entwürfe und Apps, für die Sie verantwortlich sind – auch Formulare aus Flow.",
    aufgaben: "Eine Liste für alles, was auf Sie wartet: Prüfungen aus Studio und Freigaben aus Flow. Flow-Aufgaben öffnen sich in Flow.",
  }[tab];
  return (
    <div className="main__inner stack-lg">
      <div className="callout callout--info" data-testid="studio-preview">
        <Icon name="info" size={16} /> Vorschau: So erscheinen Flow-Formulare und Flow-Aufgaben in papaia Studio. Studio selbst ist nicht Teil dieses Entwurfs; der Wechsel geht über das Produktmenü oben links.
      </div>
      <header className="page-header">
        <p className="page-header__eyebrow">papaia Studio</p>
        <h1 className="page-header__title">{title}</h1>
        <p className="page-header__intro">{intro}</p>
      </header>
      {tab === "aufgaben" ? (
        <div className="table-wrap">
          <table className="table" data-testid="studio-inbox">
            <thead>
              <tr>
                <th scope="col">Aufgabe</th>
                <th scope="col">Aus</th>
                <th scope="col">Fällig</th>
                <th scope="col">
                  <span className="visually-hidden">Öffnen</span>
                </th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td>Prüfen: App „Reisekosten erfassen“, Version 3</td>
                <td>
                  <span className="badge badge--neutral">Studio</span>
                </td>
                <td className="tabular">22.11.</td>
                <td>
                  <span className="muted small">in Studio</span>
                </td>
              </tr>
              {tasks.map((t) => (
                <tr key={t.id}>
                  <td>
                    {t.title}
                    <div className="meta">{t.detail}</div>
                  </td>
                  <td>
                    <span className="badge badge--info">Flow</span>
                  </td>
                  <td className={`tabular${t.overdue ? " overdue" : ""}`}>{t.due}</td>
                  <td>
                    <a className="btn btn--secondary btn--sm" href={`#/aufgaben/${t.id}`} data-testid={`studio-task-${t.id}`}>
                      In Flow öffnen
                    </a>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <ul className="studio-grid">
          {flowForms.map((f) => (
            <li key={f.id} className="app-card" data-testid={`studio-tile-${f.id}`}>
              <div className="app-card__head">
                <span className="app-card__mark app-card__mark--flow" aria-hidden="true">
                  <Icon name="form" size={18} />
                </span>
                <div>
                  <h3 className="app-card__title">
                    <a href={`#/formular/${f.id}`}>{f.title}</a>
                  </h3>
                  <p className="app-card__team">{f.path.slice(1)} · Formular aus Flow</p>
                </div>
                <span className="badge badge--success">Freigegeben</span>
              </div>
              <p className="app-card__description">{f.description}</p>
              <div className="row">
                <span className="badge badge--info">
                  <Icon name="workflow" size={12} /> startet einen Ablauf
                </span>
                <a className="btn btn--primary btn--sm" href={`#/formular/${f.id}`}>
                  Starten
                </a>
                {tab === "meine" && (
                  <a className="btn btn--ghost btn--sm" href="#/studio/aufgaben">
                    Meine Anträge
                  </a>
                )}
              </div>
              <p className="meta">Studio-Adresse: {studioUrl(f.id)}</p>
            </li>
          ))}
          {tab === "katalog" &&
            STUDIO_APPS.map((a) => (
              <li key={a.id} className="app-card">
                <div className="app-card__head">
                  <span className="app-card__mark" aria-hidden="true">
                    {a.name.slice(0, 1)}
                  </span>
                  <div>
                    <h3 className="app-card__title">{a.name}</h3>
                    <p className="app-card__team">{a.team}</p>
                  </div>
                  <span className="badge badge--success">Freigegeben</span>
                </div>
                <p className="app-card__description">{a.description}</p>
                <div className="row">
                  <span className="badge badge--neutral">Risiko {a.tier}</span>
                </div>
              </li>
            ))}
        </ul>
      )}
      <p className="small muted">
        Läufe und Aufgaben eines Formulars öffnen sich aus Studio heraus in Flow (<a href="#/laeufe">Läufe</a>, <a href="#/aufgaben">Aufgaben</a>). Konzept:{" "}
        <code>docs/m3/studio-integration.md</code>.
      </p>
      <button type="button" className="btn btn--ghost" onClick={() => go("#/formulare")}>
        Zurück zu Flow
      </button>
    </div>
  );
}
