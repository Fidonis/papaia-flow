// The block palette left of the canvas (oberflaeche 6.1 no. 1-2): search over
// name, description and link, grouped, each block with a kit symbol and its
// plain name; technical types never show. A block is dragged onto an insert
// point or chosen with Enter, which hands it to the editor.

import { classes, type Language } from "@papaia/kit";
import { useId, useState, type DragEvent, type ReactElement } from "react";
import { text, type TextKey } from "../i18n";
import { Alert, Help, Message } from "../kit";
import { BLOCK_TYPE } from "./Canvas";
import { Icon } from "./Icon";
import { groupBlocks, searchBlocks, type Hidden } from "./catalog";
import { symbolOf } from "./look";
import type { Later, Need } from "./fitting";
import type { BlockChoice } from "./structure";

export interface PaletteProps {
  readonly lang: Language;
  readonly blocks: readonly BlockChoice[];
  readonly hidden: readonly Hidden[];
  /** Blocks that need something the workflow does not bring yet; listed last, with what is missing. */
  readonly later?: readonly Later[];
  readonly onPick: (block: BlockChoice) => void;
  /** Folds the palette to a narrow rail, so the canvas takes the room. */
  readonly onHide?: () => void;
}

export function Palette({ lang, blocks, hidden, later = [], onPick, onHide }: PaletteProps): ReactElement {
  const [query, setQuery] = useState("");
  const id = useId();
  const groups = groupBlocks(searchBlocks(blocks, query));
  const [laterOpen, setLaterOpen] = useState(false);
  const laterHits = searchBlocks(later.map((l) => l.block), query);
  const needs = (["file", "data"] as const).filter((need) => later.some((l) => l.need === need && laterHits.includes(l.block)));
  const start = (block: BlockChoice) => (event: DragEvent<HTMLButtonElement>) => {
    event.dataTransfer.setData(BLOCK_TYPE, block.type);
    event.dataTransfer.effectAllowed = "copyMove";
  };
  // The description and the platform mark describe the button; its name stays the block's name.
  const described = (block: BlockChoice): string | undefined => {
    const ids = [block.description === undefined ? null : `${id}-${block.type}`, block.group === "connections" ? `${id}-${block.type}-platform` : null].filter(
      (x): x is string => x !== null,
    );
    return ids.length === 0 ? undefined : ids.join(" ");
  };
  const entry = (block: BlockChoice) => (
    <li key={block.type}>
                <button
                  type="button"
                  className={`${classes.btn} flow-editor-block`}
                  draggable
                  onDragStart={start(block)}
                  onClick={() => onPick(block)}
                  aria-describedby={described(block)}
                  title={block.description}
                >
                  <span className="flow-editor-block-symbol">
                    <Icon name={symbolOf(block)} />
                  </span>
                  <span className="flow-editor-block-words">
                    <span className="flow-editor-block-line">
                      <span className="flow-editor-block-name">{block.name}</span>
                      {block.group === "connections" && (
                        <span id={`${id}-${block.type}-platform`} className="flow-editor-block-kind" aria-hidden="true">
                          {text(lang, block.kind === "trigger" ? "editor.kindTrigger" : "editor.kindAction")}
                        </span>
                      )}
                    </span>
                    {block.description !== undefined && (
                      <span id={`${id}-${block.type}`} className="flow-editor-block-text" aria-hidden="true">
                        {block.description}
                      </span>
                    )}
                  </span>
                </button>
    </li>
  );
  return (
    <aside className="flow-editor-palette" aria-label={text(lang, "editor.palette")}>
      <div className="flow-editor-palette-head">
        <p className="flow-editor-palette-title">{text(lang, "editor.palette")}</p>
        <Help lang={lang} id={`${id}-palette-help`} about={text(lang, "editor.palette")}>
          <p>{text(lang, "editor.paletteHint")}</p>
        </Help>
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
      <div className={`${classes.field} flow-editor-palette-search`}>
        <label htmlFor={`${id}-search`}>{text(lang, "editor.search")}</label>
        <input id={`${id}-search`} type="search" maxLength={100} placeholder={text(lang, "editor.search")} value={query} onChange={(e) => setQuery(e.target.value)} />
      </div>
      {groups.length === 0 && laterHits.length === 0 && <p role="status">{text(lang, "editor.noHits")}</p>}
      {groups.map(({ group, source, blocks: found }) => (
        <section key={`${group}-${source ?? ""}`} aria-labelledby={`${id}-${group}-${source ?? ""}`} data-group={group}>
          <h2 id={`${id}-${group}-${source ?? ""}`}>{source === undefined ? text(lang, `editor.group.${group}` as TextKey) : sourceHeading(lang, source)}</h2>
          <ul>
            {found.map(entry)}
          </ul>
        </section>
      ))}
      {laterHits.length > 0 && (
        <details className="flow-editor-palette-later" open={laterOpen || query.trim() !== ""} onToggle={(e) => setLaterOpen(e.currentTarget.open)}>
          <summary>{text(lang, "editor.later.title", { n: String(laterHits.length) })}</summary>
          {needs.map((need: Need) => (
            <section key={need} aria-labelledby={`${id}-later-${need}`} data-need={need}>
              <p id={`${id}-later-${need}`} className="flow-editor-palette-hint">
                {text(lang, `editor.later.${need}` as TextKey)}
              </p>
              <ul>{later.filter((l) => l.need === need && laterHits.includes(l.block)).map((l) => entry(l.block))}</ul>
            </section>
          ))}
        </details>
      )}
      {hidden.map(({ count, reason, tools }) => (
        <Alert key={tools === true ? "tools" : reason} tone="info">
          <Message>
            {tools === true
              ? text(lang, "editor.hiddenTools")
              : count === 1
                ? text(lang, "editor.hiddenOne", { reason })
                : text(lang, "editor.hiddenMany", { n: String(count), reason })}
          </Message>
        </Alert>
      ))}
    </aside>
  );
}

// The providers Flow ships, by the name a person knows them by.
const SHIPPED = new Set(["docs", "files", "http", "mail", "modbus", "mqtt", "schedule", "soap", "sql", "webhook"]);

/** The heading of a connected source: a shipped provider by its plain name, an add-on as "Aus …". */
export function sourceHeading(lang: Language, source: string): string {
  return SHIPPED.has(source) ? text(lang, `editor.sourceName.${source}` as TextKey) : text(lang, "editor.group.source", { name: source });
}
