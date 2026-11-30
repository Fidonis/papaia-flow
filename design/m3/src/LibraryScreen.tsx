// "Abläufe": the library of all flows the person may see. Folder tree (the
// folder RBAC of M2), search, filters, list and card view, favourites and
// recently used, and the actions open, duplicate, move, share, archive.
// Plus the share dialog, used for flows, folders and forms.

import { useMemo, useState } from "react";
import { blockOf } from "./catalogue";
import { Icon } from "./Icon";
import {
  FOLDERS,
  MAX_GRANT,
  ME,
  PRINCIPALS,
  SHARE_ROLES,
  folderOf,
  inheritedShares,
  rankOf,
  type FlowMeta,
  type Share,
  type ShareRole,
} from "./libraryData";
import { useLevels } from "./prefs";
import { go } from "./Screens";
import type { Role, RoleId, Workflow } from "./types";
import { Modal } from "./Modal";

const STATUS: Record<string, { label: string; badge: string }> = {
  aktiv: { label: "Aktiv", badge: "success" },
  entwurf: { label: "Entwurf", badge: "neutral" },
  pruefung: { label: "In Prüfung", badge: "info" },
  archiviert: { label: "Archiviert", badge: "neutral" },
};

const HEALTH: Record<FlowMeta["health"], { label: string; cls: string }> = {
  gut: { label: "In Ordnung", cls: "ok" },
  warnung: { label: "Mit Hinweisen", cls: "warn" },
  fehler: { label: "Fehler", cls: "bad" },
  keine: { label: "Noch keine Läufe", cls: "none" },
};

const TONE_CLASS = { gruen: "success", blau: "info", gelb: "warning", rot: "danger", grau: "neutral" } as const;

export const statusOf = (w: Workflow, m: FlowMeta) => (m.archived ? "archiviert" : w.status);

/** Whether the viewer sees a flow: via a folder share, a direct share or as owner. */
const visible = (role: RoleId, w: Workflow, m: FlowMeta) => {
  if (role === "admin") return true;
  const me = ME[role];
  const groups = role === "sachbearbeitung" ? ["g-vertrieb", "g-alle"] : ["g-alle", "g-leitung"];
  const mine = (s: Share) => s.principal === me || groups.includes(s.principal);
  return inheritedShares(m.path).some(mine) || m.shares.some(mine) || w.owner === (role === "sachbearbeitung" ? "Ulla Beispiel" : "");
};

type View = "liste" | "karten";

export function Library({
  role,
  workflows,
  meta,
  favourites,
  onFavourite,
  onDuplicate,
  onMove,
  onArchive,
  onShare,
  onNew,
}: {
  role: Role;
  workflows: Workflow[];
  meta: (w: Workflow) => FlowMeta;
  favourites: string[];
  onFavourite: (id: string) => void;
  onDuplicate: (id: string) => void;
  onMove: (id: string, path: string) => void;
  onArchive: (id: string, archived: boolean) => void;
  onShare: (target: ShareTarget) => void;
  onNew: () => void;
}) {
  const levels = useLevels();
  const [folder, setFolder] = useState("/");
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("alle");
  const [owner, setOwner] = useState("alle");
  const [trigger, setTrigger] = useState("alle");
  const [level, setLevel] = useState("alle");
  const [shared, setShared] = useState(false);
  const [showArchived, setShowArchived] = useState(false);
  const [view, setView] = useState<View>("liste");
  const [menu, setMenu] = useState<string | null>(null);
  const [moving, setMoving] = useState<Workflow | null>(null);

  const all = workflows.filter((w) => visible(role.id, w, meta(w)));
  const owners = [...new Set(all.map((w) => w.owner || "Ohne Verantwortung"))];
  const triggers = [...new Set(all.map((w) => (w.trigger ? blockOf(w.trigger.kind).label : "Noch kein Auslöser")))];
  const list = all.filter((w) => {
    const m = meta(w);
    const st = statusOf(w, m);
    if (!showArchived && st === "archiviert" && status !== "archiviert") return false;
    if (folder !== "/" && !(m.path === folder || m.path.startsWith(`${folder}/`))) return false;
    if (q && !`${w.name} ${w.description} ${w.owner}`.toLowerCase().includes(q.toLowerCase())) return false;
    if (status !== "alle" && st !== status) return false;
    if (owner !== "alle" && (w.owner || "Ohne Verantwortung") !== owner) return false;
    if (trigger !== "alle" && (w.trigger ? blockOf(w.trigger.kind).label : "Noch kein Auslöser") !== trigger) return false;
    if (level !== "alle" && m.level !== level) return false;
    if (shared && !(m.sharedWith?.includes(role.id) || m.shares.some((s) => s.principal === ME[role.id]))) return false;
    return true;
  });
  const favs = all.filter((w) => favourites.includes(w.id));
  const recent = all
    .filter((w) => (meta(w).recent ?? 0) > 0)
    .sort((a, b) => (meta(a).recent ?? 0) - (meta(b).recent ?? 0))
    .slice(0, 4);
  const count = (path: string) => all.filter((w) => path === "/" || meta(w).path === path || meta(w).path.startsWith(`${path}/`)).length;
  const activeFilters = [status, owner, trigger, level].filter((x) => x !== "alle").length + (shared ? 1 : 0) + (q ? 1 : 0);
  const reset = () => (setQ(""), setStatus("alle"), setOwner("alle"), setTrigger("alle"), setLevel("alle"), setShared(false));

  const actions = (w: Workflow) => {
    const m = meta(w);
    return (
      <div className="menu-anchor">
        <button
          type="button"
          className="btn btn--ghost btn--icon btn--sm"
          aria-label={`Aktionen für „${w.name}“`}
          aria-expanded={menu === w.id}
          onClick={() => setMenu((x) => (x === w.id ? null : w.id))}
          data-testid={`lib-menu-${w.id}`}
        >
          <Icon name="ellipsis" size={16} />
        </button>
        {menu === w.id && (
          <div className="menu menu--end" role="menu" aria-label={`Aktionen für „${w.name}“`} onMouseLeave={() => setMenu(null)}>
            <a role="menuitem" className="menu__item" href={`#/editor/${w.id}`}>
              <Icon name="pencil" size={16} /> Öffnen
            </a>
            <button type="button" role="menuitem" className="menu__item" onClick={() => (setMenu(null), onDuplicate(w.id))} data-testid={`lib-dup-${w.id}`}>
              <Icon name="copy" size={16} /> Duplizieren
            </button>
            <button type="button" role="menuitem" className="menu__item" onClick={() => (setMenu(null), setMoving(w))}>
              <Icon name="folder" size={16} /> In Ordner verschieben …
            </button>
            <button
              type="button"
              role="menuitem"
              className="menu__item"
              onClick={() => (setMenu(null), onShare({ kind: "flow", id: w.id, name: w.name, path: m.path, shares: m.shares }))}
              data-testid={`lib-share-${w.id}`}
            >
              <Icon name="share" size={16} /> Teilen …
            </button>
            <button type="button" role="menuitem" className="menu__item" onClick={() => (setMenu(null), onArchive(w.id, !m.archived))}>
              <Icon name="archive" size={16} /> {m.archived ? "Wiederherstellen" : w.status === "aktiv" ? "Stilllegen und archivieren" : "Archivieren"}
            </button>
          </div>
        )}
      </div>
    );
  };

  const star = (w: Workflow) => (
    <button
      type="button"
      className={`star${favourites.includes(w.id) ? " is-on" : ""}`}
      aria-pressed={favourites.includes(w.id)}
      aria-label={favourites.includes(w.id) ? `„${w.name}“ aus Favoriten entfernen` : `„${w.name}“ zu Favoriten`}
      onClick={() => onFavourite(w.id)}
      data-testid={`fav-${w.id}`}
    >
      <Icon name="star" size={16} />
    </button>
  );

  const health = (m: FlowMeta) => (
    <span className={`health-pill health-pill--${HEALTH[m.health].cls}`} title={m.healthText}>
      <span className="health__dot" aria-hidden="true" /> {HEALTH[m.health].label}
    </span>
  );

  const levelBadge = (m: FlowMeta) => <span className={`badge badge--${TONE_CLASS[levels[m.level].tone]}`}>Risiko {levels[m.level].label}</span>;

  return (
    <div className="main__inner stack-lg">
      <header className="page-header">
        <div className="page-header__row">
          <div className="page-header__text">
            <h1 className="page-header__title">Abläufe</h1>
            <p className="page-header__intro">Alle Abläufe, die Sie sehen dürfen: Ihre eigenen, die Ihrer Ordner und die mit Ihnen geteilten.</p>
          </div>
          <div className="page-header__actions">
            <button
              type="button"
              className="btn btn--secondary"
              onClick={() => onShare({ kind: "folder", id: folder, name: folderOf(folder)?.name ?? folder, path: folder, shares: folderOf(folder)?.shares ?? [] })}
              data-testid="share-folder"
              disabled={folder === "/"}
              title={folder === "/" ? "Erst links einen Ordner wählen" : undefined}
            >
              <Icon name="share" size={16} /> Ordner teilen
            </button>
            <button type="button" className="btn btn--primary" onClick={onNew}>
              <Icon name="plus" size={16} /> Neuer Ablauf
            </button>
          </div>
        </div>
      </header>

      {(favs.length > 0 || recent.length > 0) && folder === "/" && activeFilters === 0 && (
        <div className="lib-strips">
          {favs.length > 0 && (
            <section aria-labelledby="h-fav" className="lib-strip">
              <h2 id="h-fav" className="lib-strip__title">
                <Icon name="star" size={16} /> Favoriten
              </h2>
              <ul className="chip-links">
                {favs.map((w) => (
                  <li key={w.id}>
                    <a href={`#/editor/${w.id}`}>{w.name}</a>
                  </li>
                ))}
              </ul>
            </section>
          )}
          {recent.length > 0 && (
            <section aria-labelledby="h-recent" className="lib-strip">
              <h2 id="h-recent" className="lib-strip__title">
                <Icon name="history" size={16} /> Zuletzt geöffnet
              </h2>
              <ul className="chip-links">
                {recent.map((w) => (
                  <li key={w.id}>
                    <a href={`#/editor/${w.id}`}>{w.name}</a>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      )}

      <div className="lib">
        <nav className="lib__tree" aria-label="Ordner">
          <p className="sidebar__heading">Ordner</p>
          <ul role="tree" aria-label="Ordner">
            {FOLDERS.map((f) => {
              const depth = f.path === "/" ? 0 : f.path.split("/").filter(Boolean).length;
              return (
                <li key={f.path} role="treeitem" aria-selected={folder === f.path} style={{ paddingInlineStart: `${depth * 14}px` }}>
                  <button type="button" className={`tree-item${folder === f.path ? " is-active" : ""}`} onClick={() => setFolder(f.path)} data-testid={`folder-${f.name}`}>
                    <Icon name={f.path === "/" ? "layers" : "folder"} size={16} />
                    <span className="tree-item__label">{f.name}</span>
                    <span className="tree-item__count">{count(f.path)}</span>
                  </button>
                </li>
              );
            })}
          </ul>
          <p className="small muted lib__tree-note">
            Rechte gelten für einen Ordner und alles darunter. Wer hier etwas sieht, legt die Administration fest oder wer den Ordner teilt.
          </p>
        </nav>

        <section className="lib__main" aria-label="Liste der Abläufe">
          <div className="lib__toolbar">
            <label className="search">
              <Icon name="search" size={16} />
              <span className="visually-hidden">Abläufe durchsuchen</span>
              <input className="input" type="search" placeholder="Name, Beschreibung oder Person" value={q} onChange={(e) => setQ(e.target.value)} data-testid="lib-search" />
            </label>
            <div className="segmented" role="radiogroup" aria-label="Darstellung">
              <button type="button" role="radio" aria-checked={view === "liste"} className={view === "liste" ? "is-on" : ""} onClick={() => setView("liste")}>
                <Icon name="list" size={14} /> Liste
              </button>
              <button type="button" role="radio" aria-checked={view === "karten"} className={view === "karten" ? "is-on" : ""} onClick={() => setView("karten")} data-testid="view-cards">
                <Icon name="grid" size={14} /> Karten
              </button>
            </div>
          </div>
          <div className="filters" role="group" aria-label="Filter">
            <Select label="Status" value={status} onChange={setStatus} options={[["alle", "Alle"], ["aktiv", "Aktiv"], ["entwurf", "Entwurf"], ["pruefung", "In Prüfung"], ["archiviert", "Archiviert"]]} testId="f-status" />
            <Select label="Verantwortlich" value={owner} onChange={setOwner} options={[["alle", "Alle"], ...owners.map((o) => [o, o] as [string, string])]} />
            <Select label="Auslöser" value={trigger} onChange={setTrigger} options={[["alle", "Alle"], ...triggers.map((o) => [o, o] as [string, string])]} />
            <Select label="Risikostufe" value={level} onChange={setLevel} options={[["alle", "Alle"], ...(["G", "T", "H", "K"] as const).map((l) => [l, levels[l].label] as [string, string])]} />
            <label className="check">
              <input type="checkbox" checked={shared} onChange={(e) => setShared(e.target.checked)} data-testid="f-shared" /> Mit mir geteilt
            </label>
            <label className="check">
              <input type="checkbox" checked={showArchived} onChange={(e) => setShowArchived(e.target.checked)} /> Archivierte zeigen
            </label>
            {activeFilters > 0 && (
              <button type="button" className="btn btn--ghost btn--sm" onClick={reset}>
                Filter zurücksetzen
              </button>
            )}
          </div>
          <p className="small muted" role="status" data-testid="lib-count">
            {list.length} {list.length === 1 ? "Ablauf" : "Abläufe"}
            {folder !== "/" ? ` in „${folderOf(folder)?.name}“` : ""}
          </p>
          {list.length === 0 ? (
            <div className="empty">
              <Icon name="search" size={28} />
              <p className="empty__title">Kein Ablauf passt</p>
              <p className="empty__text">Ändern Sie die Suche oder die Filter. Abläufe, die Sie nicht sehen dürfen, erscheinen hier nie.</p>
            </div>
          ) : view === "liste" ? (
            <div className="table-wrap">
              <table className="table lib-table" data-testid="lib-table">
                <thead>
                  <tr>
                    <th scope="col">
                      <span className="visually-hidden">Favorit</span>
                    </th>
                    <th scope="col">Name</th>
                    <th scope="col">Status</th>
                    <th scope="col">Letzter Lauf</th>
                    <th scope="col">Zustand</th>
                    <th scope="col">Ordner und Verantwortung</th>
                    <th scope="col">
                      <span className="visually-hidden">Aktionen</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {list.map((w) => {
                    const m = meta(w);
                    const st = statusOf(w, m);
                    return (
                      <tr key={w.id} data-testid={`lib-row-${w.id}`}>
                        <td>{star(w)}</td>
                        <td>
                          <a className="row-link" href={`#/editor/${w.id}`}>
                            {w.trigger && <Icon name={blockOf(w.trigger.kind).icon} size={14} />} {w.name}
                          </a>
                          <div className="meta">
                            {levelBadge(m)} {m.shares.length > 0 && <span className="meta-shared"><Icon name="users" size={12} /> geteilt mit {m.shares.length}</span>}
                          </div>
                        </td>
                        <td>
                          <span className={`badge badge--${STATUS[st]!.badge}`}>{STATUS[st]!.label}</span>
                        </td>
                        <td className="tabular nowrap">
                          {m.lastRun}
                          {m.runs7d > 0 && <div className="meta">{m.runs7d} Läufe / 7 Tage</div>}
                        </td>
                        <td>{health(m)}</td>
                        <td>
                          <span className="mono-path">{m.path}</span>
                          <div className="meta">{w.owner || "ohne Verantwortung"}</div>
                        </td>
                        <td>{actions(w)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <ul className="lib-cards" data-testid="lib-cards">
              {list.map((w) => {
                const m = meta(w);
                const st = statusOf(w, m);
                return (
                  <li key={w.id} className="card card--pad-md lib-card">
                    <div className="lib-card__head">
                      <span className={`node-icon tone-${w.trigger ? blockOf(w.trigger.kind).group : "ablauf"}`}>
                        <Icon name={w.trigger ? blockOf(w.trigger.kind).icon : "workflow"} size={16} />
                      </span>
                      <a className="lib-card__title" href={`#/editor/${w.id}`}>
                        {w.name}
                      </a>
                      {star(w)}
                      {actions(w)}
                    </div>
                    <p className="muted small">{w.description}</p>
                    <div className="lib-card__facts">
                      <span className={`badge badge--${STATUS[st]!.badge}`}>{STATUS[st]!.label}</span>
                      {levelBadge(m)}
                      {health(m)}
                    </div>
                    <p className="meta">
                      {m.path} · {w.owner || "ohne Verantwortung"} · zuletzt {m.lastRun}
                    </p>
                  </li>
                );
              })}
            </ul>
          )}
        </section>
      </div>

      {moving && (
        <MoveDialog
          wf={moving}
          current={meta(moving).path}
          onClose={() => setMoving(null)}
          onMove={(p) => {
            onMove(moving.id, p);
            setMoving(null);
          }}
        />
      )}
    </div>
  );
}

function Select({ label, value, onChange, options, testId }: { label: string; value: string; onChange: (v: string) => void; options: [string, string][]; testId?: string }) {
  return (
    <label className="filter">
      <span className="filter__label">{label}</span>
      <select className="select select--sm" value={value} onChange={(e) => onChange(e.target.value)} data-testid={testId}>
        {options.map(([v, l]) => (
          <option key={v} value={v}>
            {l}
          </option>
        ))}
      </select>
    </label>
  );
}

function MoveDialog({ wf, current, onClose, onMove }: { wf: Workflow; current: string; onClose: () => void; onMove: (p: string) => void }) {
  const [to, setTo] = useState(current);
  const changesRights = to !== current;
  return (
    <Modal
      title={`„${wf.name}“ verschieben`}
      onClose={onClose}
      footer={
        <>
          <button type="button" className="btn btn--ghost" onClick={onClose}>
            Abbrechen
          </button>
          <button type="button" className="btn btn--primary" disabled={!changesRights} onClick={() => onMove(to)}>
            Verschieben
          </button>
        </>
      }
    >
      <fieldset className="stack-sm">
        <legend className="field__label">Neuer Ordner</legend>
        {FOLDERS.filter((f) => f.path !== "/").map((f) => (
          <label key={f.path} className="radio-row">
            <input type="radio" name="to" checked={to === f.path} onChange={() => setTo(f.path)} /> <span className="mono-path">{f.path}</span>
          </label>
        ))}
      </fieldset>
      {changesRights && (
        <p className="callout callout--info small">
          <Icon name="info" size={14} /> Im neuen Ordner gelten dessen Rechte. Wer den Ablauf bisher über „{current}“ sah, sieht ihn danach vielleicht nicht mehr. Die Verschiebung steht im Protokoll.
        </p>
      )}
    </Modal>
  );
}

// --- Share dialog ----------------------------------------------------------------------

export interface ShareTarget {
  kind: "flow" | "folder" | "form";
  id: string;
  name: string;
  path: string;
  shares: Share[];
}

const KIND_TEXT = { flow: "Ablauf", folder: "Ordner", form: "Formular" } as const;

export function ShareDialog({ target, role, onClose, onSave }: { target: ShareTarget; role: Role; onClose: () => void; onSave: (shares: Share[], note: string) => void }) {
  const [shares, setShares] = useState<Share[]>(target.shares);
  const [pick, setPick] = useState("");
  const [as, setAs] = useState<ShareRole>(target.kind === "form" ? "ausfuehren" : "ansehen");
  const [until, setUntil] = useState("");
  const [note, setNote] = useState("");
  const [requested, setRequested] = useState(false);
  const [query, setQuery] = useState("");
  const max = MAX_GRANT[role.id];
  const inherited = useMemo(
    () => (target.kind === "folder" ? inheritedShares(target.path).filter((s) => s.from !== (folderOf(target.path)?.name ?? "")) : inheritedShares(target.path)),
    [target],
  );
  const roles = target.kind === "form" ? SHARE_ROLES.filter((r) => r.id === "ausfuehren") : SHARE_ROLES;
  const over = !!max && rankOf(as) > rankOf(max);
  const candidates = PRINCIPALS.filter((p) => !shares.some((s) => s.principal === p.id)).filter(
    (p) => !query.trim() || `${p.name} ${p.detail}`.toLowerCase().includes(query.trim().toLowerCase()),
  );
  const sizeOf = (id: string) => Number(/(\d+) Personen/.exec(PRINCIPALS.find((p) => p.id === id)?.detail ?? "")?.[1] ?? 1);
  const big = pick && sizeOf(pick) >= 50;
  // Expiry policy of the administration: at most twelve months ahead.
  const maxUntil = "2027-11-17";
  const name = (id: string) => PRINCIPALS.find((p) => p.id === id)?.name ?? id;
  const changed = JSON.stringify(shares) !== JSON.stringify(target.shares);
  const add = () => {
    if (!pick || over) return;
    setShares((s) => [...s, { principal: pick, role: as, ...(until ? { until } : {}) }]);
    setPick("");
    setUntil("");
  };
  const label = (r: ShareRole) => (target.kind === "form" ? "Darf ausfüllen" : SHARE_ROLES.find((x) => x.id === r)!.label);
  return (
    <Modal
      title={`${KIND_TEXT[target.kind]} „${target.name}“ teilen`}
      onClose={onClose}
      wide
      footer={
        <>
          <button type="button" className="btn btn--ghost" onClick={onClose}>
            Abbrechen
          </button>
          <button type="button" className="btn btn--primary" disabled={!changed} onClick={() => onSave(shares, note)} data-testid="share-save">
            Speichern
          </button>
        </>
      }
    >
      <div className="stack" data-testid="share-dialog">
        <p className="muted small">
          {target.kind === "form"
            ? "Wer das Formular ausfüllen und abschicken darf. Das ist getrennt davon, wer den Ablauf bearbeiten darf."
            : target.kind === "folder"
              ? "Rechte an einem Ordner gelten für alle Abläufe darin und in seinen Unterordnern."
              : "Rechte nur für diesen Ablauf, zusätzlich zu denen seines Ordners."}
        </p>
        <div className="share-add">
          <label className="field">
            <span className="field__label">Suchen</span>
            <input className="input" type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Name, Team oder Aufgabe" data-testid="share-search" />
          </label>
          <label className="field">
            <span className="field__label">Person oder Gruppe</span>
            <select className="select" value={pick} onChange={(e) => setPick(e.target.value)} data-testid="share-pick">
              <option value="">Bitte wählen …</option>
              {candidates.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.kind === "gruppe" ? "Gruppe: " : ""}
                  {p.name} – {p.detail}
                  {p.kind === "gruppe" ? " · aus Keycloak" : ""}
                </option>
              ))}
            </select>
          </label>
          {target.kind !== "form" && (
            <label className="field">
              <span className="field__label">Darf</span>
              <select className="select" value={as} onChange={(e) => setAs(e.target.value as ShareRole)} data-testid="share-role">
                {roles.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.label}
                  </option>
                ))}
              </select>
            </label>
          )}
          <label className="field">
            <span className="field__label">Bis (optional)</span>
            <input className="input" type="date" value={until} max={maxUntil} onChange={(e) => setUntil(e.target.value)} aria-describedby="share-until-help" />
            <span id="share-until-help" className="field__help">
              Höchstens 12 Monate (Vorgabe der Administration).
            </span>
          </label>
          <button type="button" className="btn btn--secondary share-add__btn" onClick={add} disabled={!pick || over} data-testid="share-add">
            <Icon name="plus" size={16} /> Hinzufügen
          </button>
        </div>
        {target.kind !== "form" && <p className="field__help">{SHARE_ROLES.find((r) => r.id === as)?.text}</p>}
        {big && (
          <div className="callout callout--warning small" role="alert" data-testid="share-big">
            <Icon name="warn" size={14} /> „{name(pick)}“ sind {sizeOf(pick)} Personen. Alle bekommen dieses Recht. Ist das so gewollt?
          </div>
        )}
        {over && (
          <div className="callout callout--warning small" role="alert" data-testid="share-over">
            <Icon name="lock" size={14} /> Sie können nur Rechte weitergeben, die Sie selbst haben. „{label(as)}“ vergeben die Besitzer des Ordners und die Administration.
            <button type="button" className="btn btn--link" onClick={() => setRequested(true)} disabled={requested}>
              {requested ? "Anfrage gestellt" : "Bei der Administration anfragen"}
            </button>
          </div>
        )}

        <h3 className="field__label">Direkt geteilt mit</h3>
        {shares.length === 0 ? (
          <p className="muted small">Noch niemand. Es gelten nur die Rechte {target.kind === "folder" ? "der Ordner darüber" : "des Ordners"}.</p>
        ) : (
          <ul className="share-list" data-testid="share-list">
            {shares.map((s) => (
              <li key={s.principal} className="share-row">
                <span className="avatar avatar--sm avatar--b" aria-hidden="true">
                  {name(s.principal)
                    .split(" ")
                    .map((x) => x[0])
                    .join("")
                    .slice(0, 2)}
                </span>
                <span className="share-row__who">
                  {name(s.principal)}
                  {s.until && <span className="meta"> · bis {s.until}</span>}
                </span>
                {target.kind === "form" ? (
                  <span className="badge badge--info">{label(s.role)}</span>
                ) : (
                  <select
                    className="select select--sm"
                    aria-label={`Recht von ${name(s.principal)}`}
                    value={s.role}
                    onChange={(e) => setShares((x) => x.map((y) => (y === s ? { ...y, role: e.target.value as ShareRole } : y)))}
                  >
                    {roles
                      .filter((r) => r.id === s.role || !max || rankOf(r.id) <= rankOf(max))
                      .map((r) => (
                        <option key={r.id} value={r.id}>
                          {r.label}
                        </option>
                      ))}
                  </select>
                )}
                <button type="button" className="btn btn--ghost btn--icon btn--sm" aria-label={`Freigabe für ${name(s.principal)} entfernen`} onClick={() => setShares((x) => x.filter((y) => y !== s))}>
                  <Icon name="x" size={14} />
                </button>
              </li>
            ))}
          </ul>
        )}

        {inherited.length > 0 && (
          <details className="share-inherited">
            <summary>
              Geerbt von Ordnern ({inherited.length}) <span className="meta">nur im Ordner änderbar</span>
            </summary>
            <ul className="share-list">
              {inherited.map((s, i) => (
                <li key={i} className="share-row is-inherited">
                  <Icon name="folder" size={14} />
                  <span className="share-row__who">{name(s.principal)}</span>
                  <span className="badge badge--neutral">{label(s.role)}</span>
                  <span className="meta">
                    aus „{s.from}“{s.until ? ` · bis ${s.until}` : " · unbefristet"}
                  </span>
                </li>
              ))}
            </ul>
          </details>
        )}

        <details className="share-inherited" data-testid="share-effective">
          <summary>Wer hat Zugriff und warum?</summary>
          <ul className="share-list">
            {[...shares.map((s) => ({ ...s, why: "direkt geteilt" })), ...inherited.map((s) => ({ ...s, why: `über den Ordner „${s.from}“` }))].map((s, i) => (
              <li key={i} className="share-row">
                <span className="share-row__who">{name(s.principal)}</span>
                <span className="badge badge--neutral">{label(s.role)}</span>
                <span className="meta">{s.why}</span>
              </li>
            ))}
          </ul>
          <p className="field__help">
            Die Administration prüft alle 6 Monate, ob diese Rechte noch nötig sind (Rezertifizierung). Niemand gibt eigene Änderungen frei, auch die
            Administration nicht.
          </p>
        </details>

        <label className="field">
          <span className="field__label">Notiz für das Protokoll (optional)</span>
          <input className="input" value={note} onChange={(e) => setNote(e.target.value)} placeholder="z. B. Vertretung während der Elternzeit" />
          <span className="field__help">
            Jede Änderung an Rechten steht mit Person, Zeit und Notiz im Protokoll. Jeder Eintrag enthält den Prüfwert des vorigen; wird einer nachträglich
            geändert, fällt das auf.{" "}
            <a href="#/einstellungen" className="btn btn--link">
              Protokoll ansehen und exportieren
            </a>
          </span>
        </label>
      </div>
    </Modal>
  );
}
