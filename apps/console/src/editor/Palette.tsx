// The block palette left of the canvas (oberflaeche 6.1 no. 1-2): search over
// name, description and link, grouped, each block with a kit symbol and its
// plain name; technical types never show. A block is dragged onto an insert
// point or chosen with Enter, which hands it to the editor.

import { classes, type Language } from "@papaia/kit";
import { useId, useState, type DragEvent, type ReactElement } from "react";
import { text, type TextKey } from "../i18n";
import { Alert, Message } from "../kit";
import { BLOCK_TYPE } from "./Canvas";
import { Icon } from "./Icon";
import { groupBlocks, searchBlocks, type Hidden } from "./catalog";
import { symbolOf } from "./look";
import type { BlockChoice } from "./structure";

export interface PaletteProps {
  readonly lang: Language;
  readonly blocks: readonly BlockChoice[];
  readonly hidden: readonly Hidden[];
  readonly onPick: (block: BlockChoice) => void;
  /** Folds the palette to a narrow rail, so the canvas takes the room. */
  readonly onHide?: () => void;
}

export function Palette({ lang, blocks, hidden, onPick, onHide }: PaletteProps): ReactElement {
  const [query, setQuery] = useState("");
  const id = useId();
  const groups = groupBlocks(searchBlocks(blocks, query));
  const start = (block: BlockChoice) => (event: DragEvent<HTMLButtonElement>) => {
    event.dataTransfer.setData(BLOCK_TYPE, block.type);
    event.dataTransfer.effectAllowed = "copyMove";
  };
  return (
    <aside className="flow-editor-palette" aria-label={text(lang, "editor.palette")}>
      <div className="flow-editor-palette-head">
        <p className="flow-editor-palette-title">{text(lang, "editor.palette")}</p>
        {onHide !== undefined && (
          <button
            type="button"
            className={`${classes.btn} flow-editor-icon-btn`}
            data-pk-variant="ghost"
            aria-label={text(lang, "editor.paletteHide")}
            title={text(lang, "editor.paletteHide")}
            onClick={onHide}
          >
            <Icon name="sidebar-collapse" />
          </button>
        )}
      </div>
      <p className="flow-editor-palette-hint">{text(lang, "editor.paletteHint")}</p>
      <div className={`${classes.field} flow-editor-palette-search`}>
        <label htmlFor={`${id}-search`}>{text(lang, "editor.search")}</label>
        <input id={`${id}-search`} type="search" maxLength={100} placeholder={text(lang, "editor.search")} value={query} onChange={(e) => setQuery(e.target.value)} />
      </div>
      {groups.length === 0 && <p role="status">{text(lang, "editor.noHits")}</p>}
      {groups.map(({ group, blocks: found }) => (
        <section key={group} aria-labelledby={`${id}-${group}`} data-group={group}>
          <h2 id={`${id}-${group}`}>{text(lang, `editor.group.${group}` as TextKey)}</h2>
          <ul>
            {found.map((block) => (
              <li key={block.type}>
                <button
                  type="button"
                  className={`${classes.btn} flow-editor-block`}
                  draggable
                  onDragStart={start(block)}
                  onClick={() => onPick(block)}
                  aria-describedby={block.description === undefined ? undefined : `${id}-${block.type}`}
                >
                  <span className="flow-editor-block-symbol">
                    <Icon name={symbolOf(block)} />
                  </span>
                  <span className="flow-editor-block-words">
                    <span className="flow-editor-block-name">{block.name}</span>
                    {block.description !== undefined && (
                      <span id={`${id}-${block.type}`} className="flow-editor-block-text" aria-hidden="true">
                        {block.description}
                      </span>
                    )}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      ))}
      {hidden.map(({ count, reason }) => (
        <Alert key={reason} tone="info">
          <Message>
            {count === 1
              ? text(lang, "editor.hiddenOne", { reason })
              : text(lang, "editor.hiddenMany", { n: String(count), reason })}
          </Message>
        </Alert>
      ))}
    </aside>
  );
}
