// Shell in the papaia look: sidebar with the papaia brand ("by Fidonis") and
// an app switcher (Studio, Flow, Manager), navigation grouped by task like
// papaia Studio, theme switch and version at the bottom of the sidebar like
// papaia Manager, top bar with help and person switch, hash routing and
// an in-memory store of the workflows. Nothing is saved beyond this browser.

import { useCallback, useEffect, useState } from "react";
import { Directory, Governance, Licences, Settings } from "./Admin";
import { applyBranding, Brand, BrandingContext, BrandingSettings, BrandLogo, DEFAULT_BRANDING, type Branding } from "./brand";
import { ROLES, TEMPLATES, WORKFLOWS, roleById } from "./data";
import { Editor } from "./Editor";
import { FormFill, formOfFlow, Forms, StudioPreview } from "./Forms";
import { Icon } from "./Icon";
import { META, MORE_FLOWS, metaOf, type FlowMeta, type Share } from "./libraryData";
import { Library, ShareDialog, type ShareTarget } from "./LibraryScreen";
import type { IconName } from "./papaia/icons";
import { applyTheme, DEFAULT_LEVELS, initialTheme, LevelContext, resolvedTheme, RoleContext, usePref, type Level, type LevelStyle, type Theme } from "./prefs";
import { Overview, RunDetail, Runs, Tasks, Templates, go, tasksFor } from "./Screens";
import { MobileTasks } from "./Mobile";
import type { RoleId, Workflow } from "./types";

const useHash = () => {
  const [hash, setHash] = useState(window.location.hash || "#/");
  useEffect(() => {
    const on = () => setHash(window.location.hash || "#/");
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return hash;
};

const blank = (id: string, guided: boolean): Workflow => ({
  id,
  name: guided ? "Mein erster Ablauf" : "Neuer Ablauf",
  folder: "Meine Abläufe",
  description: "",
  status: "entwurf",
  dataClass: "intern",
  version: 0,
  trigger: null,
  steps: [],
  owner: "",
  lastChange: "heute",
});

const newId = () => `neu-${Date.now().toString(36)}`;

const ALL_FLOWS = [...WORKFLOWS, ...MORE_FLOWS];

type NavItem = { id: string; href: string; icon: IconName; label: string; count?: number };

type AppId = "studio" | "flow" | "manager";

/** papaia products the person can switch to (the product links them via the IdP). */
const APPS: { id: AppId; name: string; text: string; href: string; admin?: boolean }[] = [
  { id: "studio", name: "Studio", text: "Apps bauen und nutzen", href: "#/studio" },
  { id: "flow", name: "Flow", text: "Abläufe und Formulare", href: "#/" },
  { id: "manager", name: "Manager", text: "Betrieb, Benutzer und Erscheinungsbild der ganzen Suite", href: "#/manager", admin: true },
];

export function App() {
  const hash = useHash();
  const [role, setRole] = usePref<RoleId>("role", "sachbearbeitung");
  const [theme, setThemePref] = usePref<Theme>("theme", initialTheme());
  const [levels, setLevels] = usePref<Record<Level, LevelStyle>>("levels", DEFAULT_LEVELS);
  const [branding, setBranding] = usePref<Branding>("branding", DEFAULT_BRANDING);
  const [welcome, setWelcome] = usePref<boolean>("welcome", true);
  const [favourites, setFavourites] = usePref<string[]>(`fav.${role}`, ["r1"]);
  const [store, setStore] = useState<Record<string, Workflow>>(() => Object.fromEntries(ALL_FLOWS.map((w) => [w.id, w])));
  const [meta, setMeta] = useState<Record<string, FlowMeta>>(() => ({ ...META }));
  const [share, setShare] = useState<ShareTarget | null>(null);
  const [done, setDone] = useState<Set<string>>(new Set());
  const [notice, setNotice] = useState<string | null>(null);
  const [menu, setMenu] = useState<"help" | "user" | "apps" | null>(null);
  const [dark, setDark] = useState(resolvedTheme(theme) === "dark");
  const r = roleById(role);
  const [path, query] = hash.slice(1).split("?");
  const parts = (path ?? "/").split("/").filter(Boolean).map(decodeURIComponent);

  useEffect(() => {
    applyTheme(theme);
    setDark(resolvedTheme(theme) === "dark");
    const mq = window.matchMedia?.("(prefers-color-scheme: dark)");
    const on = () => setDark(resolvedTheme(theme) === "dark");
    mq?.addEventListener("change", on);
    return () => mq?.removeEventListener("change", on);
  }, [theme]);

  useEffect(() => applyBranding(branding), [branding]);

  useEffect(() => {
    if (!menu) return;
    const on = (e: MouseEvent) => !(e.target as HTMLElement).closest(".menu-anchor") && setMenu(null);
    const key = (e: KeyboardEvent) => e.key === "Escape" && setMenu(null);
    window.addEventListener("mousedown", on);
    window.addEventListener("keydown", key);
    return () => (window.removeEventListener("mousedown", on), window.removeEventListener("keydown", key));
  }, [menu]);

  useEffect(() => {
    if (!notice) return;
    const t = window.setTimeout(() => setNotice(null), 5000);
    return () => window.clearTimeout(t);
  }, [notice]);

  useEffect(() => {
    if (parts[0] !== "editor") document.getElementById("main")?.focus({ preventScroll: true });
    window.scrollTo(0, 0);
    setMenu(null);
  }, [path]); // eslint-disable-line react-hooks/exhaustive-deps

  const save = useCallback((wf: Workflow) => setStore((s) => ({ ...s, [wf.id]: { ...wf, lastChange: "gerade eben" } })), []);
  const newFlow = (guided: boolean) => go(`#/editor/${newId()}${guided ? "?gefuehrt" : ""}`);
  const useTemplate = (id: string) => {
    const src = TEMPLATES.find((t) => t.id === id)?.workflow ?? store[id] ?? WORKFLOWS[0]!;
    const copy: Workflow = { ...structuredClone(src), id: `${id}-${Date.now().toString(36)}`, status: "entwurf", version: 0, name: `${src.name} (Kopie)`, lastChange: "gerade eben" };
    setStore((s) => ({ ...s, [copy.id]: copy }));
    go(`#/editor/${copy.id}`);
  };
  const restartTour = () => {
    setWelcome(true);
    setMenu(null);
    go("#/");
  };
  const metaFor = (w: Workflow) => meta[w.id] ?? metaOf(w);
  const duplicate = (id: string) => {
    const src = store[id];
    if (!src) return;
    const copy: Workflow = { ...structuredClone(src), id: `${id}-kopie-${Date.now().toString(36)}`, status: "entwurf", version: 0, name: `${src.name} (Kopie)`, lastChange: "gerade eben" };
    setStore((s) => ({ ...s, [copy.id]: copy }));
    setMeta((m) => ({ ...m, [copy.id]: { ...metaFor(src), shares: [], lastRun: "noch nie", runs7d: 0, health: "keine", healthText: "Entwurf", archived: false, recent: 0.5 } }));
    setNotice(`„${src.name}“ dupliziert. Die Kopie ist ein Entwurf und gehört Ihnen.`);
  };
  const move = (id: string, to: string) => {
    setMeta((m) => ({ ...m, [id]: { ...metaFor(store[id]!), path: to } }));
    setNotice(`Verschoben nach „${to}“. Es gelten jetzt die Rechte dieses Ordners.`);
  };
  const archive = (id: string, archived: boolean) => {
    setMeta((m) => ({ ...m, [id]: { ...metaFor(store[id]!), archived } }));
    setNotice(archived ? "Archiviert. Der Ablauf startet nicht mehr; Läufe und Protokoll bleiben erhalten." : "Wiederhergestellt als Entwurf. Zum Aktivieren bitte erneut einreichen.");
  };
  const saveShare = (t: ShareTarget, shares: Share[]) => {
    if (t.kind === "flow") setMeta((m) => ({ ...m, [t.id]: { ...metaFor(store[t.id]!), shares } }));
    setShare(null);
    setNotice(`Freigaben für „${t.name}“ gespeichert. Die Änderung steht im Protokoll.`);
  };

  let main: React.ReactNode;
  let section = "start";
  let bare = false;
  if (parts[0] === "editor") {
    section = "editor";
    const id = parts[1] ?? newId();
    const guided = query === "gefuehrt";
    const wf = store[id] ?? (id.startsWith("neu-") ? blank(id, guided) : undefined);
    main = wf ? (
      <Editor
        key={`${wf.id}-${role}`}
        initial={wf}
        active={ALL_FLOWS.find((w) => w.id === wf.id && w.status === "aktiv") ?? null}
        role={r}
        guided={guided}
        dark={dark}
        onSave={save}
        onSubmit={save}
        onTemplate={useTemplate}
        onRestartTour={restartTour}
        published={wf.trigger?.kind === "formular-ausloeser" ? formOfFlow(wf) : undefined}
        onShare={setShare}
      />
    ) : (
      <div className="main__inner">Ablauf nicht gefunden.</div>
    );
  } else if (parts[0] === "pruefen") {
    section = "editor";
    const wf = store[parts[1] ?? ""];
    main = wf ? (
      <Editor
        key={`review-${wf.id}-${role}`}
        initial={wf}
        active={null}
        role={r}
        guided={false}
        dark={dark}
        onSave={() => undefined}
        onSubmit={() => undefined}
        onTemplate={() => undefined}
        onRestartTour={restartTour}
        onShare={setShare}
        review
      />
    ) : (
      <div className="main__inner">Ablauf nicht gefunden.</div>
    );
  } else if (parts[0] === "ablaeufe") {
    section = "ablaeufe";
    main = (
      <Library
        role={r}
        workflows={Object.values(store)}
        meta={metaFor}
        favourites={favourites}
        onFavourite={(id) => setFavourites((f) => (f.includes(id) ? f.filter((x) => x !== id) : [...f, id]))}
        onDuplicate={duplicate}
        onMove={move}
        onArchive={archive}
        onShare={setShare}
        onNew={() => newFlow(false)}
      />
    );
  } else if (parts[0] === "formulare") {
    section = "formulare";
    main = <Forms workflows={Object.values(store)} onShare={setShare} />;
  } else if (parts[0] === "formular") {
    section = "formulare";
    bare = true;
    main = <FormFill id={parts[1] ?? ""} workflows={Object.values(store)} />;
  } else if (parts[0] === "mobil") {
    section = "aufgaben";
    bare = true;
    main = <MobileTasks role={role} done={done} id={parts[1]} onDone={(id) => setDone((d) => new Set(d).add(id))} />;
  } else if (parts[0] === "studio") {
    const tab = parts[1] === "meine" ? "meine" : parts[1] === "aufgaben" ? "aufgaben" : "katalog";
    section = `studio-${tab}`;
    main = <StudioPreview tab={tab} tasks={tasksFor(role, done)} />;
  } else if (parts[0] === "laeufe") {
    section = "laeufe";
    main = parts[1] ? <RunDetail id={parts[1]} role={role} /> : <Runs role={role} />;
  } else if (parts[0] === "aufgaben") {
    section = "aufgaben";
    main = (
      <Tasks
        role={r}
        done={done}
        selectedId={parts[1]}
        onDone={(id, msg) => {
          setDone((d) => new Set(d).add(id));
          setNotice(msg);
          // No auto-advance into another decision: show what is next instead.
          go(`#/aufgaben/erledigt-${id}`);
        }}
      />
    );
  } else if (parts[0] === "vorlagen") {
    section = "vorlagen";
    main = <Templates onUse={useTemplate} onNew={newFlow} />;
  } else if (parts[0] === "einstellungen") {
    section = "einstellungen";
    main = (
      <div className="main__inner stack-lg">
        <header className="page-header">
          <h1 className="page-header__title">Einstellungen</h1>
          <p className="page-header__intro">Für die ganze Organisation. Nur die Administration sieht diese Seite.</p>
        </header>
        <BrandingSettings value={branding} onChange={setBranding} allowed={role === "admin"} />
        {role === "admin" && <Settings levels={levels} onChange={setLevels} allowed />}
        {role === "admin" && <Directory />}
        {role === "admin" && <Governance />}
      </div>
    );
  } else if (parts[0] === "manager") {
    section = "manager";
    main = (
      <div className="main__inner">
        <div className="empty" data-testid="manager-placeholder">
          <BrandLogo size={36} />
          <p className="empty__title">
            {branding.name} Manager
          </p>
          <p className="empty__text">
            Hier öffnet sich papaia Manager: Betrieb, Benutzer und das Erscheinungsbild für alle Produkte der Suite. In diesem Entwurf ist Manager nicht enthalten.
          </p>
          <a className="btn btn--secondary" href="#/">
            Zurück zu Flow
          </a>
        </div>
      </div>
    );
  } else if (parts[0] === "lizenzen") {
    section = "lizenzen";
    main = <Licences />;
  } else {
    main = <Overview role={r} workflows={Object.values(store)} done={done} welcome={welcome} onDismissWelcome={() => setWelcome(false)} onNew={newFlow} />;
  }

  const open = tasksFor(role, done).length;
  const sections: { id: string; label: string; items: NavItem[] }[] = [
    {
      id: "work",
      label: "Arbeiten",
      items: [
        { id: "start", href: "#/", icon: "home", label: "Übersicht" },
        { id: "aufgaben", href: "#/aufgaben", icon: "inbox", label: "Aufgaben", count: open },
        { id: "formulare", href: "#/formulare", icon: "form", label: "Formulare" },
      ],
    },
    {
      id: "build",
      label: "Bauen",
      items: [
        { id: "ablaeufe", href: "#/ablaeufe", icon: "workflow", label: "Abläufe" },
        { id: "vorlagen", href: "#/vorlagen", icon: "templates", label: "Vorlagen" },
      ],
    },
    {
      id: "watch",
      label: "Prüfen",
      items: [{ id: "laeufe", href: "#/laeufe", icon: "activity", label: "Läufe" }],
    },
    ...(role === "admin"
      ? [{ id: "admin", label: "Verwaltung", items: [{ id: "einstellungen", href: "#/einstellungen", icon: "settings" as IconName, label: "Einstellungen" }] }]
      : []),
  ];
  const app: AppId = section.startsWith("studio") ? "studio" : section === "manager" ? "manager" : "flow";
  const product = APPS.find((a) => a.id === app)!.name;
  if (app === "studio") {
    // The design's stand-in for papaia Studio: its own navigation, Flow's forms in its catalogue.
    sections.splice(0, sections.length, {
      id: "studio",
      label: "Apps",
      items: [
        { id: "studio-katalog", href: "#/studio", icon: "grid", label: "Katalog" },
        { id: "studio-meine", href: "#/studio/meine", icon: "appWindow", label: "Meine Apps" },
        { id: "studio-aufgaben", href: "#/studio/aufgaben", icon: "inbox", label: "Aufgaben", count: open },
      ],
    });
  } else if (app === "manager") {
    sections.splice(0, sections.length);
  }
  // Like papaia Manager: one row at the bottom of the sidebar, light or dark;
  // the first visit follows the system setting.
  const toggleTheme = () => setThemePref(dark ? "light" : "dark");
  const compact = section === "editor";

  const overlays = (
    <>
      {share && <ShareDialog target={share} role={r} onClose={() => setShare(null)} onSave={(s) => saveShare(share, s)} />}
      {notice && (
        <div className="toasts">
          <div className="toast toast--success" role="status">
            <Icon name="check" size={16} className="toast__icon" />
            <div className="toast__body">
              <p className="toast__message">{notice}</p>
            </div>
          </div>
        </div>
      )}
    </>
  );

  if (bare) {
    return (
      <BrandingContext.Provider value={branding}>
        <main id="main" tabIndex={-1} className="main main--bare">
          {main}
        </main>
        {overlays}
      </BrandingContext.Provider>
    );
  }

  return (
    <BrandingContext.Provider value={branding}>
      <RoleContext.Provider value={role}>
        <LevelContext.Provider value={levels}>
          <a href="#main" className="skip-link">
            Zum Inhalt springen
          </a>
          <div className={`shell${compact ? " shell--collapsed shell--editor" : ""}`}>
            <aside className="sidebar" aria-label="Navigation">
              <div className="sidebar__top">
                <Brand compact={compact} product={product} home={app === "studio" ? "#/studio" : app === "manager" ? "#/manager" : "#/"} />
              </div>
              {!compact && (
                <div className="menu-anchor app-switch">
                  <button
                    type="button"
                    className="app-switch__btn"
                    aria-haspopup="menu"
                    aria-expanded={menu === "apps"}
                    onClick={() => setMenu((m) => (m === "apps" ? null : "apps"))}
                    data-testid="app-switch"
                  >
                    <Icon name="grid" size={16} />
                    <span>
                      {branding.name} {product}
                    </span>
                    <Icon name="chevronDown" size={14} />
                  </button>
                  {menu === "apps" && (
                    <div className="menu" role="menu" aria-label="papaia wechseln">
                      {APPS.filter((a) => !a.admin || role === "admin").map((a) => (
                        <a key={a.id} role="menuitem" className="menu__item" href={a.href} aria-current={a.id === app ? "page" : undefined} onClick={() => setMenu(null)} data-testid={`app-${a.id}`}>
                          <BrandLogo size={18} />
                          <span className="menu__text">
                            <span className="menu__label">
                              {branding.name} {a.name}
                            </span>
                            <span className="menu__description">{a.text}</span>
                          </span>
                          {a.id === app && <Icon name="check" size={14} />}
                        </a>
                      ))}
                    </div>
                  )}
                </div>
              )}
              <nav className="sidebar__nav" aria-label="Hauptnavigation">
                {sections.map((sec) => (
                  <div key={sec.id} className="sidebar__section">
                    {!compact && <p className="sidebar__heading">{sec.label}</p>}
                    <ul>
                      {sec.items.map((n) => (
                        <li key={n.id}>
                          <a
                            href={n.href}
                            className={`sidebar__link${section === n.id ? " is-active" : ""}`}
                            aria-current={section === n.id ? "page" : undefined}
                            title={compact ? n.label : undefined}
                            aria-label={n.count ? `${n.label}, ${n.count} neu` : undefined}
                            data-testid={`nav-${n.id}`}
                          >
                            <Icon name={n.icon} size={18} className="sidebar__icon" />
                            <span className={compact ? "visually-hidden" : "sidebar__label"}>{n.label}</span>
                            {n.count ? (
                              <span className="sidebar__count" aria-hidden="true">
                                {n.count}
                              </span>
                            ) : null}
                          </a>
                        </li>
                      ))}
                    </ul>
                  </div>
                ))}
              </nav>
              <div className="sidebar__bottom">
                {!compact && app === "flow" && (
                  <a href="#/studio" className="sidebar__link sidebar__link--muted" data-testid="nav-studio">
                    <Icon name="appWindow" size={18} className="sidebar__icon" />
                    <span className="sidebar__label">In Studio ansehen</span>
                  </a>
                )}
                {!compact && app !== "flow" && (
                  <a href="#/" className="sidebar__link sidebar__link--muted" data-testid="nav-flow">
                    <Icon name="workflow" size={18} className="sidebar__icon" />
                    <span className="sidebar__label">Zurück zu Flow</span>
                  </a>
                )}
                <button
                  type="button"
                  role="switch"
                  aria-checked={dark}
                  className="sidebar__link sidebar__link--muted sidebar__theme"
                  onClick={toggleTheme}
                  title={compact ? (dark ? "Heller Modus" : "Dunkler Modus") : undefined}
                  data-testid="theme"
                >
                  <Icon name={dark ? "sun" : "moon"} size={18} className="sidebar__icon" />
                  <span className={compact ? "visually-hidden" : "sidebar__label"}>{dark ? "Heller Modus" : "Dunkler Modus"}</span>
                </button>
                <p className="sidebar__version" data-testid="version" title={`${branding.name} ${product}, Version ${__FLOW_VERSION__}${__FLOW_COMMIT__ ? `, Stand ${__FLOW_COMMIT__}` : ""}`}>
                  {compact ? (
                    `v${__FLOW_VERSION__}`
                  ) : (
                    <>
                      Version {__FLOW_VERSION__}
                      {__FLOW_COMMIT__ && <span className="sidebar__commit"> · Stand {__FLOW_COMMIT__}</span>}
                    </>
                  )}
                </p>
              </div>
            </aside>
            <div className="shell__body">
              <header className="topbar">
                {section === "editor" ? (
                  <nav className="breadcrumbs" aria-label="Pfad">
                    <a href="#/ablaeufe">Abläufe</a>
                    <span className="breadcrumbs__sep" aria-hidden="true">
                      /
                    </span>
                    <span aria-current="page">Bearbeiten</span>
                  </nav>
                ) : (
                  <span className="topbar__tenant">
                    <Icon name="lock" size={14} /> Entwurf mit Beispieldaten
                  </span>
                )}
                <div className="topbar__tools">
                  <div className="menu-anchor">
                    <button type="button" className="btn btn--ghost btn--icon" aria-label="Hilfe" aria-expanded={menu === "help"} onClick={() => setMenu((m) => (m === "help" ? null : "help"))} data-testid="help">
                      <Icon name="help" size={18} />
                    </button>
                    {menu === "help" && (
                      <div className="menu menu--end" role="menu" aria-label="Hilfe">
                        <button type="button" role="menuitem" className="menu__item" onClick={restartTour} data-testid="restart-tour">
                          <Icon name="rocket" size={16} /> Einführung wieder anzeigen
                        </button>
                        <button type="button" role="menuitem" className="menu__item" onClick={() => (setMenu(null), newFlow(true))}>
                          <Icon name="lightbulb" size={16} /> Geführt einen Ablauf bauen
                        </button>
                        <a role="menuitem" className="menu__item" href="#/lizenzen" onClick={() => setMenu(null)}>
                          <Icon name="info" size={16} /> Lizenzen
                        </a>
                      </div>
                    )}
                  </div>
                  <div className="menu-anchor">
                    <button
                      type="button"
                      className="btn btn--ghost topbar__user"
                      aria-expanded={menu === "user"}
                      aria-label={`Ansicht als ${r.person}, ${r.label}. Person wechseln`}
                      onClick={() => setMenu((m) => (m === "user" ? null : "user"))}
                      data-testid="role"
                    >
                      <span className={`avatar avatar--sm avatar--${role === "sachbearbeitung" ? "a" : role === "pruefung" ? "c" : "e"}`} aria-hidden="true">
                        {r.person
                          .split(" ")
                          .map((x) => x[0])
                          .join("")}
                      </span>
                      <span className="topbar__user-name">{r.person}</span>
                      <Icon name="chevronDown" size={14} />
                    </button>
                    {menu === "user" && (
                      <div className="menu menu--end" role="menu" aria-label="Ansicht als">
                        <p className="menu__header small muted">Ansicht als (für den Entwurf)</p>
                        {ROLES.map((x) => (
                          <button
                            key={x.id}
                            type="button"
                            role="menuitemradio"
                            aria-checked={x.id === role}
                            className="menu__item"
                            onClick={() => (setRole(x.id), setMenu(null))}
                            data-testid={`role-${x.id}`}
                          >
                            <span className="menu__check">{x.id === role ? <Icon name="check" size={14} /> : null}</span>
                            <span className="menu__text">
                              <span className="menu__label">{x.person}</span>
                              <span className="menu__description">{x.label}</span>
                            </span>
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              </header>
              <main id="main" tabIndex={-1} className={section === "editor" ? "main main--editor" : "main"}>
                {main}
              </main>
            </div>
          </div>
          {overlays}
        </LevelContext.Provider>
      </RoleContext.Provider>
    </BrandingContext.Provider>
  );
}


