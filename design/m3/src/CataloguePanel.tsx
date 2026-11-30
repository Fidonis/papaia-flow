// Block catalogue as an icon rail: "+" or "/" opens the search, a group icon
// opens its blocks in a flyout. Blocks are dragged onto the canvas or clicked
// to insert after the selected step. Descriptions show in search results and
// on hover. Only blocks the person may use are listed (FA-05).

import { useEffect, useMemo, useRef, useState } from "react";
import { BLOCKS, GROUPS } from "./catalogue";
import { Icon } from "./Icon";
import type { IconName } from "./papaia/icons";
import type { BlockType, GroupId, RoleId } from "./types";

export const visibleBlocks = (role: RoleId) => BLOCKS.filter((b) => b.allowed.includes(role));

const GROUP_ICON: Record<GroupId, IconName> = {
  ausloeser: "clock",
  menschen: "users",
  ki: "spark",
  systeme: "network",
  ablauf: "branch",
};

const GROUP_SHORT: Record<GroupId, string> = {
  ausloeser: "Start",
  menschen: "Menschen",
  ki: "KI",
  systeme: "Systeme",
  ablauf: "Ablauf",
};

export function BlockItem({ b, onPick, onDragKind, showDesc }: { b: BlockType; onPick: (b: BlockType) => void; onDragKind: (k: string | null) => void; showDesc?: boolean }) {
  return (
    <button
      type="button"
      className="block-item"
      draggable
      data-testid={`block-${b.kind}`}
      title={showDesc ? undefined : b.description}
      onDragStart={(e) => {
        e.dataTransfer.setData("application/x-flow-block", b.kind);
        e.dataTransfer.effectAllowed = "copy";
        onDragKind(b.kind);
      }}
      onDragEnd={() => onDragKind(null)}
      onClick={() => onPick(b)}
    >
      <span className={`node-icon node-icon--sm tone-${b.group}`}>
        <Icon name={b.icon} size={15} />
      </span>
      <span className="block-item__text">
        <span className="block-item__label">{b.label}</span>
        {showDesc && <span className="block-item__desc">{b.description}</span>}
      </span>
    </button>
  );
}

export function CatalogueRail({
  role,
  insertHint,
  onPick,
  onDragKind,
  onSearch,
}: {
  role: RoleId;
  insertHint: string;
  onPick: (b: BlockType) => void;
  onDragKind: (kind: string | null) => void;
  onSearch: () => void;
}) {
  const [open, setOpen] = useState<GroupId | null>(null);
  const [dragging, setDragging] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const visible = useMemo(() => visibleBlocks(role), [role]);
  const hidden = BLOCKS.filter((b) => !b.allowed.includes(role));
  useEffect(() => {
    if (!open) return;
    const on = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && setOpen(null);
    const key = (e: KeyboardEvent) => e.key === "Escape" && setOpen(null);
    window.addEventListener("mousedown", on);
    window.addEventListener("keydown", key);
    return () => (window.removeEventListener("mousedown", on), window.removeEventListener("keydown", key));
  }, [open]);
  const items = open ? visible.filter((b) => b.group === open) : [];
  return (
    <div className="rail-wrap" ref={ref}>
      <nav className="rail" aria-label="Bausteine">
        <button type="button" className="rail__btn rail__btn--add" onClick={onSearch} data-testid="rail-add" title="Baustein suchen und einfügen (/)">
          <Icon name="plus" size={20} />
          <span>Einfügen</span>
        </button>
        <span className="rail__sep" aria-hidden="true" />
        {GROUPS.map((g) => (
          <button
            key={g.id}
            type="button"
            className={`rail__btn${open === g.id ? " is-open" : ""}`}
            aria-expanded={open === g.id}
            aria-controls="rail-flyout"
            data-testid={`rail-${g.id}`}
            title={g.label}
            onClick={() => setOpen((o) => (o === g.id ? null : g.id))}
          >
            <span className={`rail__icon tone-${g.id}`}>
              <Icon name={GROUP_ICON[g.id]} size={18} />
            </span>
            <span>{GROUP_SHORT[g.id]}</span>
          </button>
        ))}
      </nav>
      {open && (
        <div id="rail-flyout" className={`flyout${dragging ? " is-dragging" : ""}`} role="region" aria-label={GROUPS.find((g) => g.id === open)?.label}>
          <div className="flyout__head">
            <h2>{GROUPS.find((g) => g.id === open)?.label}</h2>
            <button type="button" className="btn btn--ghost btn--icon btn--sm" aria-label="Schließen" onClick={() => setOpen(null)}>
              <Icon name="x" size={16} />
            </button>
          </div>
          <p className="flyout__hint">Auf die Fläche ziehen, oder klicken: kommt {insertHint}.</p>
          <ul className="flyout__list">
            {items.map((b) => (
              <li key={b.kind}>
                <BlockItem
                  b={b}
                  onDragKind={(k) => {
                    onDragKind(k);
                    setDragging(!!k);
                    if (!k) setOpen(null);
                  }}
                  onPick={(x) => (onPick(x), setOpen(null))}
                />
              </li>
            ))}
          </ul>
          {hidden.some((b) => b.group === open) && (
            <details className="hidden-note">
              <summary>{hidden.filter((b) => b.group === open).length} weitere sind für Sie nicht freigeschaltet</summary>
              <ul>
                {hidden
                  .filter((b) => b.group === open)
                  .map((b) => (
                    <li key={b.kind}>
                      <strong>{b.label}</strong>: {b.hiddenReason}. Fragen Sie die Administration.
                    </li>
                  ))}
              </ul>
            </details>
          )}
        </div>
      )}
    </div>
  );
}
