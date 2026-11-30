// papaia brand: the mark (four rotated squares, navy and gold) from the papaia
// Keycloak theme, the wordmark "papaia" with the product name and the tagline
// "by Fidonis" as in papaia-manager. An installation can rebrand: name,
// tagline, logo and primary colour (as the manager's branding settings allow).

import { createContext, useContext, useEffect, useState } from "react";
import { Icon } from "./Icon";

export interface Branding {
  name: string;
  product: string;
  tagline: string;
  /** Data URL of an uploaded logo; null shows the papaia mark. */
  logo: string | null;
  /** Primary colour of the light theme; null keeps papaia navy. */
  primary: string | null;
  /** Primary colour of the dark theme; null keeps the checked papaia pair. */
  primaryDark?: string | null;
  logoAlt?: string;
  sender?: string;
  imprint?: string;
  privacy?: string;
  /** Flow deviates from the suite branding set in Manager. */
  override?: boolean;
}

export const DEFAULT_BRANDING: Branding = {
  name: "papaia",
  product: "Flow",
  tagline: "by Fidonis",
  logo: null,
  primary: null,
  primaryDark: null,
  logoAlt: "papaia",
  sender: "flow@beispiel.de",
  imprint: "https://www.beispiel.de/impressum",
  privacy: "https://www.beispiel.de/datenschutz",
  override: false,
};

export const BrandingContext = createContext<Branding>(DEFAULT_BRANDING);
export const useBranding = () => useContext(BrandingContext);

/** The papaia mark: three navy squares and one gold square, turned by 22.5°. */
export function PapaiaMark({ size = 28 }: { size?: number }) {
  return (
    <svg className="papaia-mark" width={size} height={size} viewBox="0 0 72 72" aria-hidden="true" focusable="false">
      <rect x="43.5" y="19.5" width="18" height="18" rx="3" transform="rotate(22.5 52.5 28.5)" className="papaia-mark__gold" />
      <rect x="19.5" y="9.5" width="18" height="18" rx="3" transform="rotate(22.5 28.5 18.5)" className="papaia-mark__navy" />
      <rect x="9.5" y="33.5" width="18" height="18" rx="3" transform="rotate(22.5 18.5 42.5)" className="papaia-mark__navy" />
      <rect x="33.5" y="43.5" width="18" height="18" rx="3" transform="rotate(22.5 42.5 52.5)" className="papaia-mark__navy" />
    </svg>
  );
}

export function BrandLogo({ size = 28 }: { size?: number }) {
  const b = useBranding();
  return b.logo ? <img className="brand__logo" src={b.logo} width={size} height={size} alt="" /> : <PapaiaMark size={size} />;
}

/** Sidebar brand: mark, wordmark with product, tagline below. */
export function Brand({ compact, product, home = "#/" }: { compact: boolean; product?: string; home?: string }) {
  const b = { ...useBranding() };
  if (product) b.product = product;
  return (
    <a href={home} className="brand brand--papaia" aria-label={`${b.name} ${b.product}${b.tagline ? ` ${b.tagline}` : ""}, Übersicht`} data-testid="brand">
      <BrandLogo size={compact ? 28 : 32} />
      {!compact && (
        <span className="brand__words">
          <span className="brand__name">
            {b.name} <span className="brand__product">{b.product}</span>
          </span>
          {b.tagline && <span className="brand__tagline">{b.tagline}</span>}
        </span>
      )}
    </a>
  );
}

const hex = /^#[0-9a-f]{6}$/i;

const lum = (h: string) => {
  const c = [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16) / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * c[0]! + 0.7152 * c[1]! + 0.0722 * c[2]!;
};

/** Contrast ratio of two #rrggbb colours (WCAG 2.x). */
export const contrast = (a: string, b: string) => {
  const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
  return (x! + 0.05) / (y! + 0.05);
};

/** Apply a custom primary colour to the light theme (dark keeps its pair). */
export const applyBranding = (b: Branding) => {
  const id = "flow-branding";
  let el = document.getElementById(id) as HTMLStyleElement | null;
  if (!b.primary || !hex.test(b.primary)) {
    el?.remove();
    return;
  }
  if (!el) {
    el = document.createElement("style");
    el.id = id;
    document.head.appendChild(el);
  }
  el.textContent = `:root:not([data-theme="dark"]) { --color-primary: ${b.primary}; --color-primary-hover: ${b.primary}; --color-primary-text: ${b.primary}; --color-focus: ${b.primary}; --color-brand-navy: ${b.primary}; --color-primary-fill: ${b.primary}; --color-primary-fill-hover: ${b.primary}; }`;
};

export function BrandingSettings({ value, onChange, allowed }: { value: Branding; onChange: (b: Branding) => void; allowed: boolean }) {
  const [draft, setDraft] = useState(value);
  const [saved, setSaved] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  useEffect(() => setDraft(value), [value]);
  if (!allowed) {
    return (
      <div className="empty">
        <Icon name="lock" size={28} />
        <p className="empty__title">Nur für die Administration</p>
        <p className="empty__text">Wechseln Sie oben rechts die Ansicht auf „Administration“, um diese Seite zu sehen.</p>
      </div>
    );
  }
  const colourProblem =
    draft.primary && !hex.test(draft.primary)
      ? "Bitte eine Farbe wie #0a2f4d angeben."
      : draft.primary && contrast(draft.primary, "#ffffff") < 4.5
        ? `Weiße Schrift auf dieser Farbe ist schwer lesbar (Kontrast ${contrast(draft.primary, "#ffffff").toFixed(1)} : 1, nötig sind 4,5 : 1). Bitte eine dunklere Farbe wählen.`
        : null;
  const nameProblem = !draft.name.trim() ? "Bitte einen Namen eingeben." : null;
  const darkProblem =
    draft.primaryDark && !hex.test(draft.primaryDark)
      ? "Bitte eine Farbe wie #8fb8de angeben."
      : draft.primaryDark && contrast(draft.primaryDark, "#16191f") < 4.5
        ? `Auf dunklem Grund schwer lesbar (Kontrast ${contrast(draft.primaryDark, "#16191f").toFixed(1)} : 1, nötig sind 4,5 : 1). Bitte eine hellere Farbe wählen.`
        : null;
  const urlProblem = (v?: string) => (v && !/^https:\/\//.test(v) ? "Bitte eine Adresse mit https:// angeben." : null);
  const upload = (f: File | undefined) => {
    if (!f) return;
    if (!/^image\/(svg\+xml|png)$/.test(f.type)) return setUploadError("Bitte eine SVG- oder PNG-Datei wählen.");
    setUploadError(null);
    const r = new FileReader();
    r.onload = () => setDraft((d) => ({ ...d, logo: String(r.result) }));
    r.readAsDataURL(f);
  };
  return (
    <section className="card card--pad stack" aria-labelledby="branding-h" data-testid="branding">
      <h2 id="branding-h" className="card__title">Erscheinungsbild</h2>
      <div className="callout callout--info small" data-testid="brand-central">
        <Icon name="info" size={14} /> Das Erscheinungsbild legen Sie zentral in papaia Manager für alle Produkte fest. Hier können Sie für Flow davon abweichen.{" "}
        <a href="#/manager" className="btn btn--link">
          In Manager öffnen
        </a>
      </div>
      <label className="field field--switch">
        <input type="checkbox" checked={!!draft.override} onChange={(e) => setDraft({ ...draft, override: e.target.checked })} data-testid="brand-override" />
        <span className="field__label">Für Flow abweichen</span>
      </label>
      <p className="muted small">
        Name, Zusatz, Logo und Hauptfarbe dieser Installation. Standard ist das papaia-Zeichen mit „by Fidonis“. Eine eigene Hauptfarbe gilt für die helle Darstellung; die dunkle behält ihr geprüftes Farbpaar.
      </p>
      <div className="branding-grid">
        <div className="stack-sm">
          <label className="field">
            <span className="field__label">Name</span>
            <input
              className="input"
              value={draft.name}
              aria-invalid={!!nameProblem}
              aria-describedby={nameProblem ? "brand-name-err" : undefined}
              onChange={(e) => setDraft({ ...draft, name: e.target.value })}
              data-testid="brand-name"
            />
            {nameProblem && (
              <span id="brand-name-err" className="field__error">
                {nameProblem}
              </span>
            )}
          </label>
          <label className="field">
            <span className="field__label">Produkt</span>
            <input className="input" value={draft.product} onChange={(e) => setDraft({ ...draft, product: e.target.value })} />
          </label>
          <label className="field">
            <span className="field__label">Zusatz unter dem Namen</span>
            <input className="input" value={draft.tagline} onChange={(e) => setDraft({ ...draft, tagline: e.target.value })} placeholder="by Fidonis" />
            <span className="field__help">Leer lassen, um keinen Zusatz zu zeigen.</span>
          </label>
          <div className="field">
            <span className="field__label" id="brand-primary-l">
              Hauptfarbe (hell)
            </span>
            <span className="row">
              <input type="color" aria-label="Hauptfarbe (hell) wählen" value={draft.primary ?? "#0a2f4d"} onChange={(e) => setDraft({ ...draft, primary: e.target.value })} />
              <input
                className="input mono"
                aria-label="Hauptfarbe (hell) als Hex-Wert"
                value={draft.primary ?? ""}
                placeholder="#0a2f4d (papaia)"
                aria-invalid={!!colourProblem}
                aria-describedby={colourProblem ? "brand-primary-err" : undefined}
                onChange={(e) => setDraft({ ...draft, primary: e.target.value || null })}
              />
            </span>
            {colourProblem && (
              <span id="brand-primary-err" className="field__error">
                {colourProblem}
              </span>
            )}
          </div>
          <div className="field">
            <span className="field__label">Hauptfarbe (dunkel)</span>
            <span className="row">
              <input type="color" aria-label="Hauptfarbe (dunkel) wählen" value={draft.primaryDark ?? "#8fb8de"} onChange={(e) => setDraft({ ...draft, primaryDark: e.target.value })} />
              <input
                className="input mono"
                aria-label="Hauptfarbe (dunkel) als Hex-Wert"
                value={draft.primaryDark ?? ""}
                placeholder="#8fb8de (papaia)"
                aria-invalid={!!darkProblem}
                aria-describedby={darkProblem ? "brand-dark-err" : undefined}
                onChange={(e) => setDraft({ ...draft, primaryDark: e.target.value || null })}
              />
            </span>
            {darkProblem && (
              <span id="brand-dark-err" className="field__error">
                {darkProblem}
              </span>
            )}
          </div>
          <div className="field">
            <span className="field__label">Logo</span>
            <span className="row">
              <label className="btn btn--secondary">
                <Icon name="upload" size={16} /> SVG oder PNG wählen
                <input type="file" accept="image/svg+xml,image/png" className="visually-hidden" onChange={(e) => upload(e.target.files?.[0])} />
              </label>
              {draft.logo && (
                <button type="button" className="btn btn--ghost" onClick={() => setDraft({ ...draft, logo: null })}>
                  papaia-Zeichen verwenden
                </button>
              )}
            </span>
            {uploadError && <span className="field__error">{uploadError}</span>}
            <span className="field__help">Für die dunkle Darstellung, das Browser-Symbol (Favicon) und die Anmeldeseite lädt Manager eigene Fassungen.</span>
          </div>
          <label className="field">
            <span className="field__label">Alternativtext des Logos</span>
            <input className="input" value={draft.logoAlt ?? ""} onChange={(e) => setDraft({ ...draft, logoAlt: e.target.value })} />
          </label>
          <label className="field">
            <span className="field__label">Absender von Mails</span>
            <input className="input" value={draft.sender ?? ""} onChange={(e) => setDraft({ ...draft, sender: e.target.value })} />
            <span className="field__help">Für Benachrichtigungen und Aufgaben. Die Vorlagen der Mails pflegt Manager.</span>
          </label>
          {(["imprint", "privacy"] as const).map((k) => (
            <label key={k} className="field">
              <span className="field__label">{k === "imprint" ? "Impressum" : "Datenschutzerklärung"}</span>
              <input
                className="input"
                value={draft[k] ?? ""}
                aria-invalid={!!urlProblem(draft[k])}
                aria-describedby={urlProblem(draft[k]) ? `brand-${k}-err` : undefined}
                onChange={(e) => setDraft({ ...draft, [k]: e.target.value })}
              />
              {urlProblem(draft[k]) && (
                <span id={`brand-${k}-err`} className="field__error">
                  {urlProblem(draft[k])}
                </span>
              )}
            </label>
          ))}
        </div>
        <div className="branding-preview" aria-label="Vorschau">
          <p className="small muted">Vorschau Seitenleiste</p>
          <BrandingContext.Provider value={draft}>
            <div className="branding-preview__bar">
              <Brand compact={false} />
            </div>
          </BrandingContext.Provider>
        </div>
      </div>
      <div className="row">
        <button
          type="button"
          className="btn btn--primary"
          disabled={!!colourProblem || !!nameProblem || !!darkProblem || !!urlProblem(draft.imprint) || !!urlProblem(draft.privacy)}
          onClick={() => (onChange(draft), setSaved(true), window.setTimeout(() => setSaved(false), 3000))}
          data-testid="brand-save"
        >
          Speichern
        </button>
        <button type="button" className="btn btn--ghost" onClick={() => setDraft(DEFAULT_BRANDING)}>
          Auf papaia zurücksetzen
        </button>
        {saved && (
          <span className="small success-text" role="status">
            Gespeichert. Die Änderung steht im Protokoll.
          </span>
        )}
      </div>
    </section>
  );
}
