// "Meine Benachrichtigungen": what workflows told the person who is signed in
// (ADR 0113), the newest first. What waits for a decision is on "Meine
// Aufgaben" and not repeated here. The title leads to the notice with its
// whole text; a notice can be marked as read without opening it.
import { useCallback, useEffect, useState, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text } from "./i18n";
import { Alert, Badge, Empty, Lead, List, ListRow, Loading, Message } from "./kit";
import { formatWhen } from "./labels";
import { markRead, readNotices, type Notice } from "./noticesApi";
import { signInAddress } from "./session";

export interface NoticesPageProps {
  readonly lang: Language;
  readonly csrf: string;
  readonly read?: typeof readNotices;
  readonly mark?: (id: number, csrf: string) => Promise<boolean>;
  readonly go?: (address: string) => void;
}

// One function for every render: the page loads again when it changes.
const leave = (address: string) => window.location.assign(address);

export function NoticesPage({ lang, csrf, read = readNotices, mark = markRead, go = leave }: NoticesPageProps): ReactElement {
  const [rows, setRows] = useState<readonly Notice[] | null>(null);
  const [older, setOlder] = useState(false);
  const [problem, setProblem] = useState<"load" | "mark" | null>(null);
  // Said to assistive technology after a notice was marked.
  const [said, setSaid] = useState("");

  const load = useCallback(
    async (before: number | null) => {
      setProblem(null);
      const found = await read(before);
      if (found === "signed-out") {
        go(signInAddress());
        return;
      }
      if (found === "failed") {
        setProblem("load");
        return;
      }
      setRows((now) => (before === null ? found.notices : [...(now ?? []), ...found.notices]));
      setOlder(found.older);
    },
    [read, go],
  );
  useEffect(() => {
    void load(null);
  }, [load]);

  const done = async (notice: Notice) => {
    const kept = await mark(notice.id, csrf);
    setProblem(kept ? null : "mark");
    if (kept) {
      setRows((now) => (now ?? []).map((n) => (n.id === notice.id ? { ...n, read: true } : n)));
      setSaid(text(lang, "notices.marked", { title: notice.title }));
      // The button is gone: the focus stays at its notice.
      document.querySelector<HTMLElement>(`a[href="/notifications/${notice.id}"]`)?.focus();
    }
  };

  const failed = problem !== null && (
    <Alert tone="error">
      <Message>{text(lang, problem === "load" ? "unreachable.text" : "notices.markFailed")}</Message>
      {problem === "load" && (
        <button type="button" className={classes.btn} onClick={() => void load(rows === null ? null : (rows[rows.length - 1]?.id ?? null))}>
          {text(lang, "unreachable.retry")}
        </button>
      )}
    </Alert>
  );
  if (rows === null) {
    return problem === null ? <Loading lang={lang} /> : <>{failed}</>;
  }
  const unread = rows.filter((n) => !n.read).length;
  return (
    <div className={classes.stack}>
      <Lead>{text(lang, "notices.lead")}</Lead>
      <p role="status" className={classes.srOnly}>
        {said}
      </p>
      {failed}
      {rows.length === 0 ? (
        <Empty text={text(lang, "notices.empty")} symbol="bell" />
      ) : (
        <>
          <p>{unread === 0 ? text(lang, "notices.allRead") : text(lang, unread === 1 ? "notices.oneUnread" : "notices.unread", { n: String(unread) })}</p>
          <List label={text(lang, "notices.title")}>
            {rows.map((notice) => (
              <ListRow
                key={notice.id}
                primary={notice.title}
                href={`/notifications/${notice.id}`}
                symbol={notice.read ? "mail-open" : "mail"}
                meta={
                  <>
                    {!notice.read && (
                      <>
                        <Badge text={text(lang, "notices.new")} tone="info" />{" "}
                      </>
                    )}
                    {notice.nobody && <span>{text(lang, "notice.nobody")} </span>}
                    {notice.urgent && (
                      <>
                        <Badge text={text(lang, "notice.urgent")} tone="warning" />{" "}
                      </>
                    )}
                    <span>
                      {notice.createdAt === null
                        ? text(lang, "notice.from", { name: notice.workflow })
                        : text(lang, "notice.fromAt", { name: notice.workflow, at: formatWhen(lang, notice.createdAt) })}
                    </span>
                  </>
                }
                trail={
                  notice.read ? undefined : (
                    <button type="button" className={classes.btn} data-pk-variant="ghost" aria-label={text(lang, "notices.markOf", { title: notice.title })} onClick={() => void done(notice)}>
                      {text(lang, "notices.mark")}
                    </button>
                  )
                }
              />
            ))}
          </List>
        </>
      )}
      {older && (
        <p>
          <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={() => void load(rows[rows.length - 1]?.id ?? null)}>
            {text(lang, "notices.older")}
          </button>
        </p>
      )}
    </div>
  );
}
