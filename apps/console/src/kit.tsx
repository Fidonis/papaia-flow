// The kit's patterns and components as React elements (FLOW-047). Each one
// draws the markup of the macro of the same name in the kit's
// pk/components.html, with the classes from @papaia/kit, so the console's
// pages look like the composed reference pages and the server-side pages.
// Values are rendered as text, never as markup.
import { classes, KIT_VERSION, type Language } from "@papaia/kit";
import { Children, useEffect, useId, useRef, useState, type FocusEvent, type KeyboardEvent, type MouseEvent, type ReactElement, type ReactNode, type Ref } from "react";
import { text } from "./i18n";

export type Tone = "neutral" | "info" | "success" | "warning" | "error";
export type Variant = "primary" | "secondary" | "ghost" | "danger";

// The symbol of each tone (contract/patterns, "Symbols"): the alert and
// the toast carry it first, a state badge may carry it.
const TONE_SYMBOLS: Readonly<Record<Exclude<Tone, "neutral">, string>> = {
  info: "info",
  success: "circle-check",
  warning: "warning",
  error: "circle-x",
};

// "go" is the kit's alias of the drawing chevron-down.
const ALIASES: Readonly<Record<string, string>> = { go: "chevron-down" };

export function Icon({ name, size, spin = false }: { readonly name: string; readonly size?: "sm" | "md" | "lg"; readonly spin?: boolean }): ReactElement {
  return (
    <svg
      className={classes.icon}
      data-pk-size={size}
      data-pk-spin={spin ? "" : undefined}
      aria-hidden="true"
      focusable="false"
      data-pk-symbol={name}
    >
      <use href={`/_kit/${KIT_VERSION}/icons/sprite.svg#pk-icon-${ALIASES[name] ?? name}`} />
    </svg>
  );
}

export function toneSymbol(tone: Tone): string | undefined {
  return tone === "neutral" ? undefined : TONE_SYMBOLS[tone];
}

/** A link drawn as a button of the kit. */
export function ButtonLink({ href, variant = "secondary", children }: { readonly href: string; readonly variant?: Variant; readonly children: ReactNode }) {
  return (
    <a className={classes.btn} data-pk-variant={variant} href={href}>
      {children}
    </a>
  );
}

/**
 * Help on demand (feedback 2026-12-29): a small button after a label or a
 * heading shows the explanation in place and hides it again. The text stays
 * in the page, so an input that names `id` in `aria-describedby` keeps its
 * description for a screen reader while the text is hidden.
 */
export function Help({ lang, id, about, children }: { readonly lang: Language; readonly id: string; readonly about: string; readonly children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        className={`${classes.btn} flow-help-toggle`}
        data-pk-variant="ghost"
        aria-expanded={open}
        aria-controls={id}
        aria-label={text(lang, "help.about", { name: about })}
        title={text(lang, "help.about", { name: about })}
        onClick={() => setOpen(!open)}
      >
        <Icon name="info" size="sm" />
      </button>
      <div id={id} className="flow-help-text" hidden={!open}>
        {children}
      </div>
    </>
  );
}

/** A label with its help on demand in one line; the help is `${htmlFor}-help`. */
export function HelpLabel({ lang, htmlFor, label, help }: { readonly lang: Language; readonly htmlFor: string; readonly label: string; readonly help: ReactNode }) {
  return (
    <span className="flow-help-head">
      <label htmlFor={htmlFor}>{label}</label>
      <Help lang={lang} id={`${htmlFor}-help`} about={label}>
        {help}
      </Help>
    </span>
  );
}

export function Lead({ children }: { readonly children: ReactNode }) {
  return <p className={classes.lead}>{children}</p>;
}

export interface SectionProps {
  readonly title: string;
  readonly id: string;
  /** The open items the section counts ("3 offen"). */
  readonly count?: number;
  readonly countText?: string;
  /** One secondary action in the head, such as "Alle Aufgaben". */
  readonly action?: ReactNode;
  readonly description?: string;
  /** What the section is for, shown on demand behind a button after the heading. */
  readonly about?: string;
  readonly lang?: Language;
  readonly children?: ReactNode;
}

export function Section({ title, id, count, countText, action, description, about, lang, children }: SectionProps) {
  return (
    <section aria-labelledby={id}>
      <div className={classes.sectionHead}>
        <h2 id={id}>{title}</h2>
        {about !== undefined && lang !== undefined && (
          <Help lang={lang} id={`${id}-about`} about={title}>
            <p>{about}</p>
          </Help>
        )}
        {count !== undefined && (
          <span className={classes.sectionCount}>
            <data value={String(count)}>{String(count)}</data>
            {countText === undefined ? "" : ` ${countText}`}
          </span>
        )}
        {action}
        {description !== undefined && <p className={classes.sectionDescription}>{description}</p>}
      </div>
      {children}
    </section>
  );
}

export interface CardProps {
  readonly title: ReactNode;
  readonly id: string;
  readonly action?: ReactNode;
  readonly foot?: string;
  /** 2 where the card stands right below the page heading, 3 below a section (PLT-75-A4). */
  readonly level?: 2 | 3;
  readonly children?: ReactNode;
}

export function Card({ title, id, action, foot, level = 3, children }: CardProps) {
  const Heading = level === 2 ? "h2" : "h3";
  return (
    <article className={classes.card} aria-labelledby={id}>
      <div className={classes.cardHead}>
        <Heading id={id}>{title}</Heading>
        {action}
      </div>
      {children !== undefined && <div className={classes.cardBody}>{children}</div>}
      {foot !== undefined && <p className={classes.cardFoot}>{foot}</p>}
    </article>
  );
}

export function Grid({ min = "md", children }: { readonly min?: "sm" | "md" | "lg"; readonly children: ReactNode }) {
  return (
    <div className={classes.grid} data-pk-min={min}>
      {children}
    </div>
  );
}

export function Cluster({ children }: { readonly children: ReactNode }) {
  return <div className={classes.cluster}>{children}</div>;
}

export function List({ label, children }: { readonly label: string; readonly children: ReactNode }) {
  return (
    <ul className={classes.list} aria-label={label}>
      {children}
    </ul>
  );
}

export interface ListRowProps {
  readonly primary: string;
  readonly href?: string | null;
  readonly symbol?: string;
  readonly meta?: ReactNode;
  readonly trail?: ReactNode;
}

export function ListRow({ primary, href = null, symbol, meta, trail }: ListRowProps) {
  return (
    <li className={classes.listRow} data-pk-linked={href === null ? undefined : ""}>
      {symbol !== undefined && (
        <span className={classes.listSymbol}>
          <Icon name={symbol} />
        </span>
      )}
      <div className={classes.listBody}>
        <p className={classes.listPrimary}>
          {href === null ? (
            primary
          ) : (
            <a className={classes.listLink} href={href}>
              {primary}
            </a>
          )}
        </p>
        {meta !== undefined && <p className={classes.listMeta}>{meta}</p>}
      </div>
      {trail !== undefined && <span className={classes.listTrail}>{trail}</span>}
    </li>
  );
}

export function Badge({ text: shown, tone = "neutral", symbol }: { readonly text: string; readonly tone?: Tone; readonly symbol?: string }) {
  return (
    <span className={classes.badge} data-pk-tone={tone}>
      {symbol !== undefined && <Icon name={symbol} />}
      {shown}
    </span>
  );
}

/** A description list: term and value, in this order. */
export function Dl({ items }: { readonly items: readonly (readonly [string, ReactNode])[] }) {
  return (
    <dl className={classes.dl}>
      {items.map(([term, value]) => (
        <DlPair key={term} term={term} value={value} />
      ))}
    </dl>
  );
}

function DlPair({ term, value }: { readonly term: string; readonly value: ReactNode }) {
  return (
    <>
      <dt>{term}</dt>
      <dd>{value}</dd>
    </>
  );
}

export function Empty({ text: shown, symbol = "inbox", action }: { readonly text: string; readonly symbol?: string; readonly action?: ReactNode }) {
  return (
    <div className={classes.empty} data-pk-state="empty">
      <Icon name={symbol} size="lg" />
      <p>{shown}</p>
      {action}
    </div>
  );
}

export function Loading({ lang }: { readonly lang: Language }) {
  return (
    <div className={classes.loading} data-pk-state="loading" aria-busy="true" role="status">
      <Icon name="loader" spin />
      <p>{text(lang, "loading")}</p>
    </div>
  );
}

/** The inline alert (patterns 3 and 8): an error is announced at once, the others politely. */
export function Alert({ tone = "info", children }: { readonly tone?: Exclude<Tone, "neutral">; readonly children: ReactNode }) {
  return (
    <div className={classes.alert} role={tone === "error" ? "alert" : "status"} data-pk-tone={tone}>
      <Icon name={TONE_SYMBOLS[tone]} />
      {/* More than the message (a cause, a retry): one column beside the symbol, as in pattern 8. */}
      {Children.count(children) > 1 ? <div>{children}</div> : children}
    </div>
  );
}

/** The text of an alert in the kit's message paragraph. */
export function Message({ children }: { readonly children: ReactNode }) {
  return <p className={classes.messageText}>{children}</p>;
}

/** The reference of a message: "Kennung: <code>…</code>". */
export function Reference({ lang, id }: { readonly lang: Language; readonly id: string }) {
  const [before, after] = text(lang, "reference").split("{id}");
  return (
    <p data-pk-part="id">
      {before}
      <code>{id}</code>
      {after}
    </p>
  );
}

export interface ErrorParts {
  readonly what: string;
  readonly consequence: string;
  readonly todo: string;
  /** The reference without its label; empty when there is none. */
  readonly reference: string;
}

/** Pattern 8: what happened with its consequence, what to do, the reference. */
export function ErrorBlock({ lang, parts, children }: { readonly lang: Language; readonly parts: ErrorParts; readonly children?: ReactNode }) {
  return (
    <div className={classes.error} role="alert">
      <Icon name="circle-x" />
      <p data-pk-part="what">
        {parts.what}
        {parts.consequence !== "" && " "}
        {parts.consequence !== "" && <span data-pk-part="consequence">{parts.consequence}</span>}
      </p>
      <p data-pk-part="todo">{parts.todo}</p>
      {parts.reference !== "" && <Reference lang={lang} id={parts.reference} />}
      {children}
    </div>
  );
}

/** The state page (no access, not found) inside the content area, without its own h1. */
export function StatePage({
  lines,
  reference = "",
  lang,
  role,
  children,
}: {
  readonly lines: readonly string[];
  readonly reference?: string;
  readonly lang: Language;
  readonly role?: "alert";
  readonly children?: ReactNode;
}) {
  return (
    <div className={classes.statePage} role={role}>
      {children}
      {lines.map((line) => (
        <p key={line}>{line}</p>
      ))}
      {reference !== "" && <Reference lang={lang} id={reference} />}
    </div>
  );
}

export interface MenuItem {
  readonly label: string;
  readonly onSelect: () => void;
  readonly destructive?: boolean;
  /** Shown disabled (still focusable) with this reason beside it and as its description. */
  readonly disabledReason?: string;
}

/**
 * The keys of the kit's menus (pattern "menu"): Escape closes with the focus
 * back on the summary, the arrow keys, Home and End move between the items,
 * and the menu closes when the focus leaves it. The frame's script gives this
 * to the menus that are in the page when it loads; the console's menus come
 * later and bring it themselves (PLT-75-A2). Since kit 0.4 the frame's
 * script also takes the menus a page renders later; a key it has handled
 * (it prevents the default) is not moved a second time here.
 */
function menuKeys(event: KeyboardEvent<HTMLDetailsElement>): void {
  const details = event.currentTarget;
  if (!details.open || event.defaultPrevented) {
    return;
  }
  const items = [...details.querySelectorAll<HTMLElement>(":scope > ul button, :scope > ul a")];
  const index = items.indexOf(document.activeElement as HTMLElement);
  if (event.key === "Escape") {
    details.open = false;
    details.querySelector<HTMLElement>(":scope > summary")?.focus();
  } else if ((event.key === "ArrowDown" || event.key === "ArrowUp") && items.length > 0) {
    const step = event.key === "ArrowDown" ? 1 : -1;
    items[index < 0 ? 0 : (index + step + items.length) % items.length]?.focus();
  } else if ((event.key === "Home" || event.key === "End") && index >= 0) {
    items[event.key === "Home" ? 0 : items.length - 1]?.focus();
  } else {
    return;
  }
  event.preventDefault();
  event.stopPropagation();
}

function menuLeft(event: FocusEvent<HTMLDetailsElement>): void {
  const next = event.relatedTarget;
  if (next instanceof Node && !event.currentTarget.contains(next)) {
    event.currentTarget.open = false;
  }
}

/** "Weitere Aktionen": the kit's menu of further actions of a row or a page. */
export function Menu({ label, items }: { readonly label: string; readonly items: readonly MenuItem[] }) {
  const id = useId();
  return (
    <details className={classes.menu} onKeyDown={menuKeys} onBlur={menuLeft}>
      <summary className={classes.btn} data-pk-variant="ghost" data-pk-icon-only="" aria-label={label}>
        <Icon name="ellipsis" />
      </summary>
      <ul className={classes.menuPanel}>
        {items.map((item, index) => {
          const why = item.disabledReason;
          const whyId = why === undefined ? undefined : `${id}-why-${index}`;
          return (
            <li key={item.label}>
              <button
                type="button"
                className={classes.menuItem}
                data-pk-destructive={item.destructive === true ? "" : undefined}
                aria-disabled={why === undefined ? undefined : true}
                aria-describedby={whyId}
                onClick={(event) => {
                  if (why !== undefined) {
                    return;
                  }
                  const details = event.currentTarget.closest("details");
                  details?.removeAttribute("open");
                  // The focus waits on the summary: a dialog the item opens gives it back there.
                  details?.querySelector<HTMLElement>(":scope > summary")?.focus();
                  item.onSelect();
                }}
              >
                {item.label}
              </button>
              {why !== undefined && (
                <span id={whyId} className={classes.listMeta}>
                  {why}
                </span>
              )}
            </li>
          );
        })}
      </ul>
    </details>
  );
}

/** Pattern 2: the summary of the invalid fields, each a link to its field. */
export function ErrorSummary({
  intro,
  errors,
  summaryRef,
}: {
  readonly intro: string;
  readonly errors: readonly { readonly id: string; readonly label: string }[];
  readonly summaryRef?: Ref<HTMLDivElement>;
}) {
  return (
    <div className={classes.errorSummary} role="alert" tabIndex={-1} ref={summaryRef}>
      <p>{intro}</p>
      {errors.length > 0 && (
        <ul>
          {errors.map((e) => (
            <li key={e.id}>
              <a href={`#${e.id}`}>{e.label}</a>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export interface DialogProps {
  readonly labelledBy: string;
  readonly onCancel: () => void;
  readonly testId?: string;
  readonly attributes?: Readonly<Record<`data-${string}`, string>>;
  readonly children: ReactNode;
}

/**
 * The kit's dialog (patterns 2, 4, 5): a native modal `dialog`. Escape, the
 * native cancel and a click beside the dialog cancel; nothing is changed
 * until the person confirms. Where the browser has no modal dialog (the unit
 * tests), it is shown open in place.
 */
export function Dialog({ labelledBy, onCancel, testId, attributes = {}, children }: DialogProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const node = dialog.current;
    // The control that opened the dialog gets the focus back when it closes
    // (PLT-75-A2). The page removes the dialog instead of closing it, so the
    // browser's own return of the focus does not happen.
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (node !== null && !node.open) {
      if (typeof node.showModal === "function") {
        node.showModal();
      } else {
        node.setAttribute("open", "");
      }
    }
    return () => {
      if (opener !== null && opener !== document.body && opener.isConnected) {
        opener.focus();
      }
    };
  }, []);
  const beside = (event: MouseEvent<HTMLElement>) => {
    if (event.target !== event.currentTarget) {
      return;
    }
    const box = event.currentTarget.getBoundingClientRect();
    const inside =
      event.currentTarget === dialog.current &&
      box.width > 0 &&
      event.clientX >= box.left &&
      event.clientX <= box.right &&
      event.clientY >= box.top &&
      event.clientY <= box.bottom;
    if (!inside) {
      onCancel();
    }
  };
  return (
    <div data-testid={testId} onClick={beside}>
      <dialog
        ref={dialog}
        className={classes.dialog}
        aria-modal="true"
        aria-labelledby={labelledBy}
        {...attributes}
        onClick={beside}
        onCancel={(event) => {
          event.preventDefault();
          onCancel();
        }}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            event.stopPropagation();
            onCancel();
          }
        }}
      >
        {children}
      </dialog>
    </div>
  );
}
