// Command palette (Strg+K) and block search ("/" or "+"): one list, typed
// to filter, arrow keys and Enter. Blocks show their description here.

import { useMemo, useState } from "react";
import { Icon } from "./Icon";
import type { IconName } from "./papaia/icons";
import type { BlockType } from "./types";

export interface Command {
  id: string;
  label: string;
  hint?: string;
  icon: IconName;
  run: () => void;
}

export function Palette({
  title,
  blocks,
  commands,
  onPick,
  onClose,
  hiddenNote,
}: {
  title: string;
  blocks: BlockType[];
  commands: Command[];
  onPick: (b: BlockType) => void;
  onClose: () => void;
  hiddenNote?: string;
}) {
  const [q, setQ] = useState("");
  const [active, setActive] = useState(0);
  const rows = useMemo(() => {
    const n = q.trim().toLowerCase();
    const match = (s: string) => !n || s.toLowerCase().includes(n);
    return [
      ...commands.filter((c) => match(`${c.label} ${c.hint ?? ""}`)).map((c) => ({ type: "cmd" as const, c })),
      ...blocks.filter((b) => match(`${b.label} ${b.description}`)).map((b) => ({ type: "block" as const, b })),
    ];
  }, [q, blocks, commands]);
  const run = (i: number) => {
    const r = rows[i];
    if (!r) return;
    onClose();
    if (r.type === "cmd") r.c.run();
    else onPick(r.b);
  };
  return (
    <div className="backdrop backdrop--top" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="palette palette-box" role="dialog" aria-modal="true" aria-label={title}>
        <div className="palette__search">
          <Icon name="search" size={18} className="palette__search-icon" />
          <input
            autoFocus
            className="palette__input"
            role="combobox"
            aria-expanded="true"
            aria-controls="palette-list"
            aria-activedescendant={rows[active] ? `pal-${active}` : undefined}
            aria-label={title}
            placeholder={commands.length ? "Befehl oder Baustein suchen …" : "Baustein suchen, z. B. Mail, Freigabe, Wenn"}
            value={q}
            onChange={(e) => (setQ(e.target.value), setActive(0))}
            onKeyDown={(e) => {
              if (e.key === "Escape") (e.preventDefault(), onClose());
              if (e.key === "ArrowDown") (e.preventDefault(), setActive((a) => Math.min(a + 1, rows.length - 1)));
              if (e.key === "ArrowUp") (e.preventDefault(), setActive((a) => Math.max(a - 1, 0)));
              if (e.key === "Enter") (e.preventDefault(), run(active));
            }}
          />
          <kbd className="kbd">Esc</kbd>
        </div>
        <ul id="palette-list" className="palette__list" role="listbox" aria-label="Treffer">
          {rows.map((r, i) => (
            <li
              key={r.type === "cmd" ? `c-${r.c.id}` : `b-${r.b.kind}`}
              id={`pal-${i}`}
              role="option"
              aria-selected={i === active}
              className={`palette__option${i === active ? " is-active" : ""}`}
              onMouseEnter={() => setActive(i)}
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => run(i)}
            >
              {r.type === "cmd" ? (
                <>
                  <span className="node-icon node-icon--sm tone-neutral">
                    <Icon name={r.c.icon} size={15} />
                  </span>
                  <span className="palette__text">
                    <span className="palette__label">{r.c.label}</span>
                    {r.c.hint && <span className="palette__desc">{r.c.hint}</span>}
                  </span>
                </>
              ) : (
                <>
                  <span className={`node-icon node-icon--sm tone-${r.b.group}`}>
                    <Icon name={r.b.icon} size={15} />
                  </span>
                  <span className="palette__text">
                    <span className="palette__label">{r.b.label}</span>
                    <span className="palette__desc">{r.b.description}</span>
                  </span>
                </>
              )}
            </li>
          ))}
          {rows.length === 0 && <li className="palette__empty">Nichts gefunden für „{q}“.</li>}
        </ul>
        <div className="palette__footer">
          <span>
            <kbd className="kbd">↑</kbd>
            <kbd className="kbd">↓</kbd> auswählen
          </span>
          <span>
            <kbd className="kbd">Enter</kbd> einfügen
          </span>
          {hiddenNote && <span>{hiddenNote}</span>}
        </div>
      </div>
    </div>
  );
}
