// Side panel: the form of the selected step in three tiers (basics, option
// sections with a summary line, per-field "fx" for experts), or the settings
// of the whole flow when nothing is selected. Errors show after a field was
// left, or after "Testen" or "Einreichen".

import { startCount } from "./filterCount";
import { useState } from "react";
import { BLOCK, blockOf, outputsOf } from "./catalogue";
import { FormFieldsField, RolesField, Segmented, SmartField, Switch } from "./Fields";
import { Icon } from "./Icon";
import type { Available, Problem } from "./model";
import { allValues, ruleFieldsFor, rulesOf, setupProgress, stepLabel } from "./model";
import { RuleBuilder, RuleTest } from "./RuleBuilder";
import type { RuleFieldDef, RuleSet } from "./rules";
import { extraFields, sectionSummary, valueOf, WORKFLOW_FIELDS, workflowSummary } from "./settings";
import type { Branch, Config, ConfigValue, Field, FormFieldDef, Step, Workflow } from "./types";

interface FieldCtx {
  idBase: string;
  config: Config;
  values: Available[];
  errorOf: (key: string) => string | undefined;
  set: (key: string, v: ConfigValue) => void;
  touch: (key: string) => void;
  expert: boolean;
  showAll: boolean;
}

function FieldRow({ f, ctx }: { f: Field; ctx: FieldCtx }) {
  const [help, setHelp] = useState(false);
  const id = `${ctx.idBase}-${f.key}`;
  const labelId = `${id}-label`;
  const err = ctx.errorOf(f.key);
  const desc = `${id}-help${err ? ` ${id}-err` : ""}`;
  const v = valueOf(f, ctx.config);
  const blur = () => ctx.touch(f.key);
  let input: React.ReactNode;
  switch (f.type) {
    case "text":
    case "time":
      input = (
        <input
          id={id}
          className="input"
          type={f.type === "time" ? "time" : "text"}
          value={String(v ?? "")}
          placeholder={f.placeholder}
          aria-invalid={!!err}
          aria-describedby={desc}
          onBlur={blur}
          onChange={(e) => ctx.set(f.key, e.target.value)}
        />
      );
      break;
    case "number":
      input = (
        <span className="input-unit">
          <input
            id={id}
            className="input"
            inputMode="numeric"
            value={v === undefined ? "" : String(v)}
            placeholder={f.placeholder}
            aria-invalid={!!err}
            aria-describedby={desc}
            onBlur={blur}
            onChange={(e) => ctx.set(f.key, e.target.value === "" ? undefined : e.target.value)}
          />
          {f.unit && <span className="muted">{f.unit}</span>}
        </span>
      );
      break;
    case "textarea":
      input = (
        <textarea
          id={id}
          className="textarea"
          rows={3}
          value={String(v ?? "")}
          placeholder={f.placeholder}
          aria-invalid={!!err}
          aria-describedby={desc}
          onBlur={blur}
          onChange={(e) => ctx.set(f.key, e.target.value)}
        />
      );
      break;
    case "select":
    case "duration":
    case "connection":
      // Segmented only when it fits on one line; long choices stay a list.
      if (f.options && f.options.length <= 4 && f.type !== "connection" && f.options.join("").length <= 44 && f.options.every((o) => o.length <= 18)) {
        input = <Segmented id={id} labelId={labelId} options={f.options} value={String(v ?? "")} onChange={(x) => (ctx.set(f.key, x), blur())} />;
      } else {
        input = (
          <select
            id={id}
            className="select"
            value={String(v ?? "")}
            aria-invalid={!!err}
            aria-describedby={desc}
            onBlur={blur}
            onChange={(e) => ctx.set(f.key, e.target.value || undefined)}
          >
            {(f.required || f.type === "connection") && <option value="">Bitte wählen …</option>}
            {f.options?.map((o) => (
              <option key={o}>{o}</option>
            ))}
          </select>
        );
      }
      break;
    case "toggle":
      return (
        <div className="field field--switch">
          <Switch id={id} checked={!!v} labelId={labelId} onChange={(x) => ctx.set(f.key, x)} />
          <div>
            <label id={labelId} htmlFor={id} className="field__label">
              {f.label}
            </label>
            {f.help && (
              <p id={`${id}-help`} className="field__hint field__hint--always">
                {f.help}
              </p>
            )}
          </div>
        </div>
      );
    case "roles":
      input = (
        <RolesField id={id} value={(v as string[]) ?? []} choices={f.options} onChange={(x) => ctx.set(f.key, x)} invalid={!!err} describedBy={desc} onBlur={blur} />
      );
      break;
    case "data":
    case "template":
      input = (
        <SmartField
          id={id}
          labelId={labelId}
          value={v as string}
          values={ctx.values}
          onChange={(x) => ctx.set(f.key, x)}
          onBlur={blur}
          multiline={f.type === "template" && (f.key === "text" || f.key === "inhalt" || f.key === "titel")}
          invalid={!!err}
          describedBy={desc}
          placeholder={f.placeholder}
          expert={ctx.expert}
        />
      );
      break;
    case "formfields":
      input = <FormFieldsField value={(v as FormFieldDef[]) ?? []} onChange={(x) => ctx.set(f.key, x)} title={String(ctx.config.titel ?? "")} />;
      break;
    case "rules":
      return <RulesField f={f} ctx={ctx} />;
    default:
      input = null;
  }
  return (
    <div className={`field${err ? " field--error" : ""}${help ? " help-open" : ""}`}>
      <div className="field__top">
        {f.type === "data" || f.type === "template" || f.type === "select" || f.type === "duration" ? (
          <span id={labelId} className="field__label" onClick={() => document.getElementById(id)?.focus()}>
            {f.label}
            {f.required && <span className="field__req"> · Pflicht</span>}
          </span>
        ) : (
          <label id={labelId} htmlFor={id} className="field__label">
            {f.label}
            {f.required && <span className="field__req"> · Pflicht</span>}
          </label>
        )}
        {f.help && (
          <button
            type="button"
            className="info-btn"
            aria-label={`Hilfe zu ${f.label}`}
            aria-expanded={help}
            aria-controls={`${id}-help`}
            onClick={() => setHelp((h) => !h)}
          >
            i
          </button>
        )}
      </div>
      {input}
      {f.help && (
        <p id={`${id}-help`} className="field__hint">
          {f.help}
        </p>
      )}
      {err && (
        <p id={`${id}-err`} className="field__error" role="alert">
          <Icon name="warn" size={14} /> {err}
        </p>
      )}
      {!err && f.warn?.(v) && (
        <p className="field__warn" data-testid={`warn-${f.key}`}>
          <Icon name="warn" size={14} /> {f.warn(v)}
        </p>
      )}
    </div>
  );
}

function RulesField({ f, ctx }: { f: Field; ctx: FieldCtx }) {
  const [testing, setTesting] = useState(false);
  const fields: RuleFieldDef[] = ruleFieldsFor(f.ruleSource);
  const subject = f.ruleSource === "file" ? "Datei" : "Mail";
  return (
    <div className="field">
      <RuleBuilder
        value={ctx.config[f.key] as RuleSet | undefined}
        fields={fields}
        subject={subject}
        showErrors={ctx.showAll}
        onChange={(s) => ctx.set(f.key, s)}
      />
      <div className="row ruletest__head">
        <button type="button" className="btn btn--secondary btn--sm" aria-expanded={testing} onClick={() => setTesting((t) => !t)} data-testid="mailcheck">
          <Icon name="play" size={14} />{" "}
          {testing ? "Prüfung schließen" : f.ruleSource === "file" ? "Mit den letzten Dateien prüfen" : "Mit den letzten 20 Mails prüfen"}
        </button>
        {f.ruleSource !== "file" && (
          <span className="small muted" data-testid="mailcheck-inline">
            {startCount(ctx.config)} von 20 würden starten
          </span>
        )}
      </div>
      {testing && <RuleTest set={ctx.config[f.key] as RuleSet | undefined} fields={fields} source={f.ruleSource ?? "mail"} config={ctx.config} />}
    </div>
  );
}

function Section({ title, summary, children, defaultOpen }: { title: string; summary: string; children: React.ReactNode; defaultOpen?: boolean }) {
  return (
    <details className="opt" open={defaultOpen}>
      <summary>
        <span className="opt__title">{title}</span>
        <span className="opt__summary">{summary}</span>
        <Icon name="chevronDown" size={16} className="opt__chev" />
      </summary>
      <div className="opt__body">{children}</div>
    </details>
  );
}

export function StepPanel({
  step,
  isTrigger,
  values,
  problems,
  touched,
  touch,
  showAll,
  expert,
  onChange,
  onClose,
  onTestStep,
  onSuggest,
  onFocusBranch,
  personStart = true,
}: {
  step: Step;
  isTrigger: boolean;
  /** The flow starts with the rights of a person (form or by hand). */
  personStart?: boolean;
  values: Available[];
  problems: Problem[];
  touched: Set<string>;
  touch: (key: string) => void;
  showAll: boolean;
  expert: boolean;
  onChange: (fn: (s: Step) => void, label: string) => void;
  onClose: () => void;
  onTestStep: () => void;
  onSuggest: (kind: string) => void;
  onFocusBranch?: number;
}) {
  const b = blockOf(step.kind);
  const visible = (key: string) => showAll || touched.has(`${step.id}:${key}`);
  const errorOf = (key: string) => (visible(key) ? problems.find((p) => p.field === key)?.message : undefined);
  const general = problems.filter((p) => !p.field);
  const ctx: FieldCtx = {
    idBase: `f-${step.id}`,
    config: step.config,
    values,
    errorOf,
    set: (key, v) => onChange((s) => void (s.config[key] = v), `„${stepLabel(step)}“ geändert`),
    touch: (key) => touch(`${step.id}:${key}`),
    expert,
    showAll,
  };
  const basics = b.fields.filter((f) => !f.section);
  const sections = new Map<string, Field[]>();
  for (const f of [...b.fields.filter((x) => x.section), ...extraFields(b)]) {
    const list = sections.get(f.section!) ?? [];
    list.push(f);
    sections.set(f.section!, list);
  }
  const primary = new Set(b.primary ?? []);
  const primaryList = [...sections.entries()].filter(([t]) => primary.has(t));
  const moreList = [...sections.entries()].filter(([t]) => !primary.has(t));
  const changedCount = moreList
    .flatMap(([, fs]) => fs)
    .filter(
      (f) => step.config[f.key] !== undefined && step.config[f.key] !== "" && JSON.stringify(step.config[f.key]) !== JSON.stringify(f.default ?? null),
    ).length;
  const renderSections = (list: [string, Field[]][], open: boolean) => (
    <>
      {list.map(([title, fields]) => (
        <Section key={title} title={title} summary={sectionSummary(b, title, step.config)} defaultOpen={open || fields.some((f) => errorOf(f.key))}>
          {fields.map((f) => (
            <FieldRow key={f.key} f={f} ctx={ctx} />
          ))}
          {title === "Bei Fehler" && b.effect === "send" && (
            <p className="field__hint field__hint--always">
              <Icon name="shield" size={14} /> Wiederholt wird nur, wenn sicher ist, dass nichts rausging. Ist das nach einer Zeitüberschreitung unklar, hält
              der Lauf an und fragt nach, statt eine zweite Mail zu riskieren.
            </p>
          )}
        </Section>
      ))}
    </>
  );
  const prog = setupProgress(step);
  const outs = outputsOf(step.kind, step.config);
  const next = (b.next ?? []).filter((k) => BLOCK[k]);
  const ruleFields = values.map((v) => ({
    key: v.ref,
    label: `${v.output} (${v.step})`,
    kind: "text" as const,
  }));

  return (
    <section className="panel-inner" aria-labelledby="panel-title">
      <header className="panel-head">
        <span className={`node-icon tone-${b.group}`}>
          <Icon name={b.icon} />
        </span>
        <div className="panel-head__text">
          <label htmlFor={`title-${step.id}`} className="sr-only">
            Name des Schritts
          </label>
          <input
            id={`title-${step.id}`}
            className="title-input"
            value={step.title ?? ""}
            placeholder={b.label}
            onChange={(e) => onChange((s) => void (s.title = e.target.value), "Umbenannt")}
          />
          <p id="panel-title" className="panel-kind">
            {isTrigger ? "Auslöser" : "Schritt"} · {b.label}
            {step.disabled && " · deaktiviert"}
          </p>
        </div>
        <button type="button" className="btn btn--ghost btn--icon btn--sm" aria-label="Seitenleiste schließen" onClick={onClose}>
          <Icon name="x" size={18} />
        </button>
      </header>
      {step.review && (
        <div className="alert alert--info">
          <Icon name="info" size={16} />
          <div className="alert__body">
            Aus Ihrer Beschreibung entworfen: bitte prüfen.
            <button type="button" className="btn btn--link" onClick={() => onChange((s) => void delete s.review, "Geprüft")}>
              Passt so
            </button>
          </div>
        </div>
      )}
      {step.kind === "wissen" &&
        (personStart ? (
          <p className="setup-line" data-testid="lookup-identity">
            <Icon name="users" size={14} /> Sucht mit den Rechten der Person, die den Ablauf startet. Was sie nicht sehen darf, findet auch der Ablauf nicht.
          </p>
        ) : (
          <div className="alert alert--warning" data-testid="lookup-identity">
            <Icon name="warn" size={16} />
            <div className="alert__body">
              Dieser Ablauf startet nicht durch eine Person. Die Wissenslandkarte antwortet bisher nur mit den Rechten einer Person; so lässt sich der Ablauf nicht
              freigeben. Starten Sie ihn über ein Formular oder lassen Sie das Nachschlagen weg.
            </div>
          </div>
        ))}
      {prog.total > 0 && prog.done < prog.total && (
        <p className="setup-line">
          <span className="setup-chip">
            Einrichten · {prog.done} von {prog.total}
          </span>{" "}
          Noch {prog.total - prog.done} {prog.total - prog.done === 1 ? "Angabe" : "Angaben"}, dann ist dieser Schritt fertig.
        </p>
      )}
      {general.map((p, i) =>
        showAll ? (
          <p key={i} className="field__error" role="alert">
            <Icon name="warn" size={14} /> {p.message}
          </p>
        ) : null,
      )}
      {basics.map((f) => (
        <FieldRow key={f.key} f={f} ctx={ctx} />
      ))}
      {b.container && step.branches && (
        <BranchEditor
          step={step}
          ruleFields={ruleFields}
          showAll={showAll}
          errorOf={(k) => (showAll || touched.has(`${step.id}:${k}`) ? problems.find((p) => p.field === k)?.message : undefined)}
          onChange={onChange}
          focus={onFocusBranch}
        />
      )}
      {renderSections(primaryList, true)}
      {moreList.length > 0 && (
        <details className="opt-group" open={moreList.some(([, fs]) => fs.some((f) => errorOf(f.key)))} data-testid="enterprise">
          <summary>
            <span className="opt__title">Unternehmenseinstellungen</span>
            <span className="opt__summary">{changedCount ? `${changedCount} geändert` : "alle wie vorgegeben"}</span>
            <Icon name="chevronDown" size={16} className="opt__chev" />
          </summary>
          <p className="field__hint field__hint--always">Voreinstellungen der Administration passen meistens. Ändern Sie hier nur, was Sie brauchen.</p>
          {renderSections(moreList, false)}
        </details>
      )}
      {outs.length > 0 && (
        <Section title="Das liefert dieser Schritt" summary={outs.map((o) => o.label).join(", ")}>
          <ul className="outputs">
            {outs.map((o) => (
              <li key={o.key}>
                <span className="token-swatch">{o.label}</span> <span className="value-sample">z. B. {o.sample}</span>
              </li>
            ))}
          </ul>
        </Section>
      )}
      {next.length > 0 && !isTrigger && (
        <div className="suggest">
          <span className="muted small">Häufig danach:</span>
          {next.map((k) => (
            <button key={k} type="button" className="chip chip--action" onClick={() => onSuggest(k)}>
              <Icon name={BLOCK[k]!.icon} size={13} /> {BLOCK[k]!.label}
            </button>
          ))}
        </div>
      )}
      {isTrigger && next.length > 0 && (
        <div className="suggest">
          <span className="muted small">Als ersten Schritt:</span>
          {next.map((k) => (
            <button key={k} type="button" className="chip chip--action" onClick={() => onSuggest(k)}>
              <Icon name={BLOCK[k]!.icon} size={13} /> {BLOCK[k]!.label}
            </button>
          ))}
        </div>
      )}
      <div className="panel-foot">
        <button type="button" className="btn btn--secondary btn--sm" onClick={onTestStep}>
          <Icon name="play" size={14} /> Diesen Schritt testen
        </button>
      </div>
    </section>
  );
}

function BranchEditor({
  step,
  ruleFields,
  showAll,
  errorOf,
  onChange,
  focus,
}: {
  step: Step;
  ruleFields: RuleFieldDef[];
  showAll: boolean;
  errorOf: (key: string) => string | undefined;
  onChange: (fn: (s: Step) => void, label: string) => void;
  focus?: number;
}) {
  const c = blockOf(step.kind).container!;
  const setBranch = (i: number, patch: Partial<Branch>) =>
    onChange((s) => {
      const br = s.branches?.[i];
      if (br) Object.assign(br, patch);
    }, "Weg geändert");
  const noun = c === "decision" ? "Weg" : c === "parallel" ? "Strang" : c === "outcome" ? "Ausgang" : "Bereich";
  return (
    <div className="branches">
      <h3 className="branches__title">{c === "decision" ? "Wege" : c === "parallel" ? "Stränge" : c === "loop" ? "Wiederholt wird" : c === "outcome" ? "Ausgänge" : "Bereiche"}</h3>
      {c === "outcome" && (
        <p className="field__hint field__hint--always">
          Feste Ausgänge der Wissenslandkarte. Legen Sie fest, was passiert, wenn nichts gefunden wird; der Ablauf rät nicht.
        </p>
      )}
      {step.branches!.map((br, i) => {
        const err = errorOf(`branch:${br.id}`);
        return (
          <div key={br.id} className={`branch-edit${err ? " field--error" : ""}${focus === i ? " is-focus" : ""}`} id={`branch-${br.id}`}>
            <div className="field">
              <label htmlFor={`bl-${br.id}`} className="field__label">
                Name des {noun}s
              </label>
              <input
                id={`bl-${br.id}`}
                className="input"
                value={br.label}
                autoFocus={focus === i}
                disabled={c === "try" || c === "loop" || c === "outcome" || br.otherwise}
                onChange={(e) => setBranch(i, { label: e.target.value })}
              />
            </div>
            {c === "decision" && !br.otherwise && (
              <RuleBuilder
                value={rulesOf(br)}
                fields={ruleFields}
                subject="Der Weg"
                lead={`„${br.label}“ gilt, wenn`}
                tail="dieser Regeln zutreffen"
                groups={false}
                showErrors={showAll}
                onChange={(set) => setBranch(i, { rules: set, condition: undefined })}
              />
            )}
            {c === "decision" && br.otherwise && <p className="field__hint field__hint--always">Gilt, wenn keiner der Wege davor passt.</p>}
            {err && (
              <p className="field__error" role="alert">
                <Icon name="warn" size={14} /> {err}
              </p>
            )}
            {(c === "decision" || c === "parallel") && !br.otherwise && step.branches!.filter((x) => !x.otherwise).length > (c === "decision" ? 1 : 2) && (
              <button type="button" className="btn btn--ghost btn--sm" onClick={() => onChange((s) => void s.branches?.splice(i, 1), `${noun} entfernt`)}>
                {noun} entfernen
              </button>
            )}
          </div>
        );
      })}
      {(c === "decision" || c === "parallel") && (
        <button
          type="button"
          className="btn btn--secondary btn--sm"
          onClick={() =>
            onChange((s) => {
              const n = s.branches?.length ?? 0;
              const nb: Branch =
                c === "decision"
                  ? {
                      id: `w-${Date.now()}`,
                      label: `Weg ${n}`,
                      steps: [],
                      rules: { mode: "alle", rules: [], except: [] },
                    }
                  : {
                      id: `w-${Date.now()}`,
                      label: `Strang ${n + 1}`,
                      steps: [],
                    };
              if (c === "decision") s.branches?.splice(n - 1, 0, nb);
              else s.branches?.push(nb);
            }, `${noun} hinzugefügt`)
          }
        >
          <Icon name="plus" size={14} /> {noun} hinzufügen
        </button>
      )}
    </div>
  );
}

// --- Whole flow -------------------------------------------------------------------

export function WorkflowPanel({
  wf,
  passed,
  problems,
  showAll,
  onChange,
  onShow,
  nameOf,
  onClose,
}: {
  wf: Workflow;
  passed: boolean;
  problems: Problem[];
  showAll: boolean;
  onChange: (fn: (w: Workflow) => void, label: string) => void;
  onShow: (stepId: string) => void;
  nameOf: (stepId: string) => string;
  onClose: () => void;
}) {
  const settings = wf.settings ?? {};
  const ctx: FieldCtx = {
    idBase: "wf",
    config: settings,
    values: [],
    errorOf: () => undefined,
    set: (key, v) => onChange((w) => void ((w.settings ??= {})[key] = v), "Einstellung geändert"),
    touch: () => undefined,
    expert: false,
    showAll,
  };
  const constProblem = (i: number) => problems.find((p) => p.field === `const:${i}`)?.message;
  const sections = ["Benachrichtigungen", "Laufzeit"];
  return (
    <section className="panel-inner" aria-labelledby="panel-title">
      <header className="panel-head">
        <span className="node-icon tone-ablauf">
          <Icon name="workflow" />
        </span>
        <div className="panel-head__text">
          <h2 id="panel-title" className="panel-title">
            Ablauf
          </h2>
          <p className="panel-kind">Einstellungen für den ganzen Ablauf</p>
        </div>
        <button type="button" className="btn btn--ghost btn--icon btn--sm" aria-label="Seitenleiste schließen" onClick={onClose}>
          <Icon name="x" size={18} />
        </button>
      </header>
      {problems.length > 0 && (
        <div className="progress-box" role="status" data-testid="checklist">
          <p className="progress-box__title">Das fehlt noch:</p>
          <ul>
            {[...new Set(problems.map((p) => p.stepId))].slice(0, 6).map((id) => {
              const mine = problems.filter((p) => p.stepId === id);
              return (
                <li key={id}>
                  {nameOf(id) ? (
                    <>
                      <button type="button" className="btn btn--link" onClick={() => onShow(id)}>
                        {nameOf(id)}
                      </button>
                      {mine.length > 1 ? ` (${mine.length} Angaben)` : ""}
                      {showAll ? `: ${mine.map((p) => p.message).join(" ")}` : ""}
                    </>
                  ) : (
                    mine.map((p) => p.message).join(" ")
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
      <div className="field">
        <label htmlFor="wf-name" className="field__label">
          Name
        </label>
        <input id="wf-name" className="input" value={wf.name} onChange={(e) => onChange((w) => void (w.name = e.target.value), "Umbenannt")} />
      </div>
      <div className="field">
        <label htmlFor="wf-desc" className="field__label">
          Wozu dient der Ablauf?
        </label>
        <textarea
          id="wf-desc"
          className="textarea"
          rows={2}
          value={wf.description}
          onChange={(e) => onChange((w) => void (w.description = e.target.value), "Beschreibung geändert")}
        />
      </div>
      <div className="field">
        <label htmlFor="wf-folder" className="field__label">
          Ordner
        </label>
        <select id="wf-folder" className="select" value={wf.folder} onChange={(e) => onChange((w) => void (w.folder = e.target.value), "Ordner geändert")}>
          {["Vertrieb", "Einkauf", "Personal", "Meine Abläufe"].map((f) => (
            <option key={f}>{f}</option>
          ))}
        </select>
        <p className="field__hint field__hint--always">Der Ordner bestimmt, wer den Ablauf sieht, bearbeitet und freigibt.</p>
      </div>
      <div className="field">
        <span id="wf-class-label" className="field__label">
          Welche Daten verarbeitet der Ablauf?
        </span>
        <Segmented
          labelId="wf-class-label"
          options={["intern", "personenbezogen", "Beschäftigtendaten", "vertraulich"]}
          value={wf.dataClass}
          onChange={(v) => onChange((w) => void (w.dataClass = v as Workflow["dataClass"]), "Datenklasse geändert")}
        />
        <p className="field__hint field__hint--always">
          Bestimmt, wer Inhalte von Läufen sehen darf und wie streng die Freigabe ist. Im Zweifel die höhere Stufe.
        </p>
      </div>
      {sections.map((title) => (
        <Section key={title} title={title} summary={workflowSummary(title, wf)}>
          {WORKFLOW_FIELDS.filter((f) => f.section === title).map((f) => (
            <FieldRow key={f.key} f={f} ctx={ctx} />
          ))}
        </Section>
      ))}
      <Section title="Feste Werte" summary={workflowSummary("Feste Werte", wf)} defaultOpen={(wf.constants ?? []).some((_, i) => constProblem(i))}>
        <p className="field__hint field__hint--always">
          Werte, die mehrere Schritte brauchen, etwa eine Signatur oder eine Frist. Einfügen wie andere Werte mit @.
        </p>
        {(wf.constants ?? []).map((c, i) => (
          <div key={i} className={`const-row${constProblem(i) ? " field--error" : ""}`}>
            <input
              className="input"
              aria-label={`Name von festem Wert ${i + 1}`}
              placeholder="Name, z. B. Signatur"
              value={c.name}
              onChange={(e) => onChange((w) => void (w.constants![i]!.name = e.target.value), "Fester Wert geändert")}
            />
            <input
              className="input"
              aria-label={`Inhalt von ${c.name || `festem Wert ${i + 1}`}`}
              placeholder="Inhalt"
              value={c.value}
              onChange={(e) => onChange((w) => void (w.constants![i]!.value = e.target.value), "Fester Wert geändert")}
            />
            <button
              type="button"
              className="btn btn--ghost btn--icon btn--sm"
              aria-label="Festen Wert entfernen"
              onClick={() => onChange((w) => void w.constants!.splice(i, 1), "Fester Wert entfernt")}
            >
              <Icon name="trash" size={15} />
            </button>
            {constProblem(i) && (
              <p className="field__error">
                <Icon name="warn" size={14} /> {constProblem(i)}
              </p>
            )}
          </div>
        ))}
        <button
          type="button"
          className="btn btn--secondary btn--sm"
          onClick={() => onChange((w) => void (w.constants ??= []).push({ name: "", value: "" }), "Fester Wert hinzugefügt")}
        >
          <Icon name="plus" size={14} /> Fester Wert
        </button>
      </Section>
      <p className="muted small">{allValues(wf).length} Werte stehen den Schritten zur Verfügung.</p>
    </section>
  );
}
