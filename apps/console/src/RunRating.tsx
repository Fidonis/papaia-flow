// Thumbs up and down on the result of a run (ADR 0245), on the page of a run
// that used a model. Not there while the run cannot be rated.
import { useEffect, useRef, useState } from "react";
import { classes, type Language } from "@papaia/kit";
import type { Fetch } from "./api";
import { text } from "./i18n";
import { Help } from "./kit";
import { readRating, saveRating, type Thumb } from "./ratingApi";

export interface RunRatingProps {
  readonly lang: Language;
  readonly runId: number;
  readonly csrf: string;
  readonly fetcher?: Fetch | undefined;
}

/** How long the thanks stand. */
const THANKS_MS = 6000;

// The kit's sprite has no thumb: drawn here in its style, 24 x 24 with lines of 2.
function ThumbSymbol({ thumb, filled }: { readonly thumb: Thumb; readonly filled: boolean }) {
  return (
    <svg
      className={classes.icon}
      viewBox="0 0 24 24"
      fill={filled ? "currentColor" : "none"}
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <g transform={thumb === "down" ? "rotate(180 12 12)" : undefined}>
        <path d="M4 10h3v10H4z" />
        <path d="M7 11l4-7a2.5 2.5 0 0 1 2.5 2.5V10h4.6a2 2 0 0 1 2 2.4l-1.3 6a2 2 0 0 1-2 1.6H7" />
      </g>
    </svg>
  );
}

export function RunRating({ lang, runId, csrf, fetcher }: RunRatingProps) {
  // undefined: not to be rated, or not known yet.
  const [thumb, setThumb] = useState<Thumb | null | undefined>(undefined);
  const [note, setNote] = useState<"thanks" | "failed" | null>(null);
  const [sending, setSending] = useState(false);
  const timer = useRef<number>(undefined);
  const first = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    let live = true;
    setThumb(undefined);
    setNote(null);
    void readRating(runId, fetcher).then((found) => {
      if (live) {
        setThumb(found?.thumb ?? (found === null ? undefined : null));
      }
    });
    return () => {
      live = false;
      window.clearTimeout(timer.current);
    };
  }, [runId, fetcher]);
  if (thumb === undefined || csrf === "") {
    return null;
  }
  const send = async (next: Thumb | null) => {
    if (sending) {
      return;
    }
    window.clearTimeout(timer.current);
    setSending(true);
    setNote(null);
    const answer = await saveRating(runId, next, csrf, fetcher);
    setSending(false);
    if (answer === "gone") {
      setThumb(undefined);
    } else if (answer === "failed") {
      setNote("failed");
    } else {
      setThumb(answer.thumb);
      if (answer.thumb !== null) {
        setNote("thanks");
        timer.current = window.setTimeout(() => setNote(null), THANKS_MS);
      } else {
        // The button that was pressed goes away.
        first.current?.focus();
      }
    }
  };
  return (
    <div className="flow-run-rating">
      <span id="run-rating">{text(lang, "run.rate")}</span>
      <span role="group" aria-labelledby="run-rating">
        {(["up", "down"] as const).map((each) => (
          // Never `disabled` while it is sent: the button would lose the focus.
          <button
            key={each}
            ref={each === "up" ? first : undefined}
            type="button"
            className={classes.btn}
            data-pk-variant="ghost"
            data-pk-icon-only=""
            aria-label={text(lang, `run.rate.${each}`)}
            title={text(lang, `run.rate.${each}`)}
            aria-pressed={thumb === each}
            aria-disabled={sending || undefined}
            onClick={() => void send(each)}
          >
            <ThumbSymbol thumb={each} filled={thumb === each} />
          </button>
        ))}
      </span>
      {thumb !== null && (
        <button
          type="button"
          className={classes.btn}
          data-pk-variant="ghost"
          data-pk-size="sm"
          aria-disabled={sending || undefined}
          onClick={() => void send(null)}
        >
          {text(lang, "run.rate.withdraw")}
        </button>
      )}
      <Help lang={lang} id="run-rating-help" about={text(lang, "run.rate")}>
        <p>{text(lang, "run.rate.about")}</p>
        <p>{text(lang, "run.rate.person")}</p>
      </Help>
      <span role="status">{note === null ? "" : text(lang, `run.rate.${note}`)}</span>
    </div>
  );
}
