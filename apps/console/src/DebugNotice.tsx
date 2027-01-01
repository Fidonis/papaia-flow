// The notice of debug above a form, a task and a run (ADR 0246): while debug can
// record what is entered there. One line that says so, the details on demand,
// and no way to close it. It counts as seen only once the whole line was visible for
// two seconds on end; what is sent before is sent at once and names no notice. It
// stays at the top while the page scrolls, so one that comes up later is
// seen too.
import { useEffect, useRef, useState, type CSSProperties } from "react";
import { classes, type Language } from "@papaia/kit";
import type { Fetch } from "./api";
import { readNotice, type NoticeAnswer, type NoticeTarget } from "./debugNoticeApi";
import { text } from "./i18n";
import { formatWhen } from "./labels";
import { Icon } from "./kit";
import { setSeen } from "./shownNotices";

export interface DebugNoticeProps {
  readonly lang: Language;
  readonly target: NoticeTarget;
  readonly fetcher?: Fetch | undefined;
}

// These pages carry the kit's stylesheet alone.
// Below the header of the frame, which sticks to the top as well.
const ON_TOP: CSSProperties = { position: "sticky", insetBlockStart: "var(--pk-page-header-height, 0px)", zIndex: 2 };
// The details scroll in themselves, so that they never take the whole page.
const DETAILS: CSSProperties = { maxBlockSize: "40vh", overflow: "auto" };
// How long the whole line has to be visible without a break, and how often that
// is looked at.
const SEEN_MS = 2000;
const LOOK_MS = 250;
// Away for so long by the clock, somebody has to see it anew.
const AWAY_MS = 30 * 60 * 1000;

// Points looked at across each line of the text, and down it.
const ACROSS = Array.from({ length: 13 }, (_, i) => i / 12);
const DOWN = [0.25, 0.5, 0.75];

/** Whether nothing covers, clips or scrolls away any part of the sentence: what lies
 * on top at points all over each line of its text, also of the header, a dialog or a
 * message. The text is measured, not its paragraph, which is wider. */
function uncovered(sentence: HTMLElement): boolean {
  const lines = [...sentence.getClientRects()].filter((r) => r.width >= 2 && r.height >= 2);
  if (document.hidden || lines.length === 0 || typeof document.elementFromPoint !== "function") {
    return false;
  }
  return lines.every((r) =>
    ACROSS.every((x) => DOWN.every((y) => sentence.contains(document.elementFromPoint(r.left + 1 + x * (r.width - 2), r.top + y * r.height)))),
  );
}

/** The answer for `target`, asked again while the page is visible. */
function useNotice(target: NoticeTarget, fetcher: Fetch | undefined): NoticeAnswer | null {
  const [answer, setAnswer] = useState<NoticeAnswer | null>(null);
  const key = JSON.stringify(target);
  useEffect(() => {
    let live = true;
    let again: number | undefined;
    let end: number | undefined;
    const ask = async () => {
      window.clearTimeout(again);
      const found = await readNotice(JSON.parse(key) as NoticeTarget, fetcher);
      if (!live) {
        return;
      }
      if (found !== undefined) {
        setAnswer(found);
        window.clearTimeout(end);
        if (found?.notice) {
          // An end by time takes it away to the second, whatever the clock here says.
          end = window.setTimeout(() => setAnswer((now) => now && { ...now, notice: null, content: null }), Math.min(found.notice.secondsLeft * 1000, 2 ** 31 - 1));
        }
        wait = found?.againS ?? null;
      }
      next();
    };
    let wait: number | null = 30;
    const next = () => {
      window.clearTimeout(again);
      if (wait !== null && !document.hidden) {
        again = window.setTimeout(() => void ask(), wait * 1000);
      }
    };
    const back = () => {
      if (!document.hidden && wait !== null) {
        void ask();
      }
    };
    setAnswer(null);
    void ask();
    document.addEventListener("visibilitychange", back);
    return () => {
      live = false;
      window.clearTimeout(again);
      window.clearTimeout(end);
      document.removeEventListener("visibilitychange", back);
    };
  }, [key, fetcher]);
  return answer;
}

// Everything the notice says about what can be read.
const WORDS = ["debugNotice.line", "debugNotice.what", "debugNotice.credentials", "debugNotice.who", "debugNotice.names", "debugNotice.from"] as const;

export function DebugNotice({ lang, target, fetcher }: DebugNoticeProps) {
  const answer = useNotice(target, fetcher);
  const notice = answer?.notice ?? null;
  const sentence = useRef<HTMLElement>(null);
  const ids = notice?.ids.join(",") ?? "";
  // What it says and for what: another end, limit, wording, workflow, run or task
  // makes it another notice, also with the same ids.
  const words = WORDS.map((key) => text(lang, key)).join("\n");
  const says = notice === null ? "" : JSON.stringify([ids, notice.until, notice.maxClass, words, target]);
  // Seen once, it stays seen while this page is open, also below the keyboard of a
  // phone or a dialog that comes up later.
  useEffect(() => {
    const element = sentence.current;
    if (says === "" || element === null) {
      return undefined;
    }
    let looks = 0;
    let look: number | undefined;
    const begin = () => {
      window.clearInterval(look);
      setSeen(element, []);
      looks = 0;
      look = window.setInterval(() => {
        looks = uncovered(element) ? looks + 1 : 0;
        // The first look begins the time.
        if (looks > SEEN_MS / LOOK_MS) {
          window.clearInterval(look);
          setSeen(element, ids.split(",").map(Number));
        }
      }, LOOK_MS);
    };
    let left: number | null = document.hidden ? Date.now() : null;
    const away = () => {
      if (document.hidden) {
        left ??= Date.now();
      } else {
        if (left !== null && Date.now() - left >= AWAY_MS) {
          begin();
        }
        left = null;
      }
    };
    begin();
    document.addEventListener("visibilitychange", away);
    return () => {
      window.clearInterval(look);
      document.removeEventListener("visibilitychange", away);
      setSeen(element, []);
    };
  }, [says, ids]);
  const state = answer?.content ?? null;
  return (
    <>
      {/* On the page from the start and empty at first: only then a screen reader says what comes up later. */}
      <p role="status" className={classes.srOnly}>
        {notice !== null && text(lang, "debugNotice.line")}
      </p>
      {notice !== null && (
        <section className={classes.alert} data-pk-tone="warning" aria-label={text(lang, "debugNotice.label")} style={ON_TOP}>
          <Icon name="warning" />
          <div>
            <p className={classes.messageText}>
              <strong ref={sentence}>{text(lang, "debugNotice.line")}</strong>
            </p>
            <details>
              <summary>{text(lang, "debugNotice.about")}</summary>
              <div style={DETAILS} tabIndex={0} role="group" aria-label={text(lang, "debugNotice.about")}>
                <p>{text(lang, "debugNotice.what")}</p>
                <p>{text(lang, "debugNotice.credentials")}</p>
                <p>{text(lang, "debugNotice.who")}</p>
                <p>{text(lang, "debugNotice.names")}</p>
                <p>{text(lang, "debugNotice.until", { when: formatWhen(lang, notice.until) })}</p>
                <p>{text(lang, "debugNotice.from")}</p>
              </div>
            </details>
          </div>
        </section>
      )}
      {state !== null && <p>{text(lang, state ? "debugNotice.run.content" : "debugNotice.run.measurements")}</p>}
    </>
  );
}
