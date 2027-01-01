// The notice of debug above a form, a task and a run (ADR 0246): while debug can
// record what is entered there. One line that says so, the details on demand,
// and no way to close it. It counts as seen only once the whole line was visible,
// and it stays at the top while the page scrolls, so one that comes up later is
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
const ON_TOP: CSSProperties = { position: "sticky", insetBlockStart: 0, zIndex: 2 };
// The details scroll in themselves, so that they never take the whole page.
const DETAILS: CSSProperties = { maxBlockSize: "40vh", overflow: "auto" };
// Less than one pixel of a line may be lost to rounding.
const WHOLE = 0.98;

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

export function DebugNotice({ lang, target, fetcher }: DebugNoticeProps) {
  const answer = useNotice(target, fetcher);
  const notice = answer?.notice ?? null;
  const line = useRef<HTMLParagraphElement>(null);
  const ids = notice?.ids.join(",") ?? "";
  useEffect(() => {
    const element = line.current;
    if (ids === "" || element === null || typeof IntersectionObserver === "undefined") {
      return undefined;
    }
    const holder = {};
    const observer = new IntersectionObserver(
      (entries) => {
        if (!document.hidden && entries.some((e) => e.isIntersecting && e.intersectionRatio >= WHOLE)) {
          setSeen(holder, ids.split(",").map(Number));
          observer.disconnect();
        }
      },
      { threshold: [WHOLE, 1] },
    );
    observer.observe(element);
    return () => {
      observer.disconnect();
      setSeen(holder, []);
    };
  }, [ids]);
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
            <p ref={line} className={classes.messageText}>
              <strong>{text(lang, "debugNotice.line")}</strong>
            </p>
            <details>
              <summary>{text(lang, "debugNotice.about")}</summary>
              <div style={DETAILS} tabIndex={0} role="group" aria-label={text(lang, "debugNotice.about")}>
                <p>{text(lang, "debugNotice.what")}</p>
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
