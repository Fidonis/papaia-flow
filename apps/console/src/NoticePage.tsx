// One notice of a workflow to the person who is signed in: the page the link
// of a mail leads to (/notifications/{id}, ADR 0113). The mail may hold the
// text back; this page shows it after the sign-in. Opening it marks it read.
import { useCallback, useEffect, useState, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text } from "./i18n";
import { Alert, Badge, ButtonLink, Lead, Loading, Message } from "./kit";
import { markRead, readNotice, type Notice, type NoticeAnswer } from "./noticesApi";
import { formatWhen } from "./labels";
import { signInAddress } from "./session";

export interface NoticePageProps {
  readonly lang: Language;
  readonly id: string;
  readonly csrf: string;
  readonly read?: (id: string) => Promise<NoticeAnswer>;
  readonly mark?: (id: number, csrf: string) => Promise<boolean>;
  readonly go?: (address: string) => void;
}

/** The text of a notice line by line: plain text, never markup. */
export function NoticeText({ lang, notice }: { readonly lang: Language; readonly notice: Notice }): ReactElement {
  if (notice.withheld) {
    return <p>{text(lang, "notice.withheld")}</p>;
  }
  return (
    <>
      {notice.text
        .split("\n")
        .filter((line) => line.trim() !== "")
        .map((line, i) => (
          <p key={i}>{line}</p>
        ))}
    </>
  );
}

export function NoticePage({ lang, id, csrf, read = readNotice, mark = markRead, go = (a) => window.location.assign(a) }: NoticePageProps): ReactElement {
  const [answer, setAnswer] = useState<NoticeAnswer | null>(null);
  const load = useCallback(() => {
    setAnswer(null);
    void read(id).then((found) => {
      setAnswer(found);
      if (found.kind === "found" && !found.notice.read) {
        void mark(found.notice.id, csrf);
      }
    });
  }, [read, mark, id, csrf]);
  useEffect(load, [load]);
  useEffect(() => {
    if (answer?.kind === "signed-out") {
      go(signInAddress());
    }
  }, [answer, go]);

  if (answer === null || answer.kind === "signed-out") {
    return <Loading lang={lang} />;
  }
  if (answer.kind === "unreachable") {
    return (
      <Alert tone="error">
        <Message>{text(lang, "unreachable.text")}</Message>
        <button type="button" className={classes.btn} onClick={load}>
          {text(lang, "unreachable.retry")}
        </button>
      </Alert>
    );
  }
  const toList = (
    <p>
      <ButtonLink href="/notifications">{text(lang, "notice.all")}</ButtonLink>
    </p>
  );
  if (answer.kind === "hidden") {
    return (
      <section aria-labelledby="notice-title" className={classes.stack}>
        <h2 id="notice-title">{text(lang, "notice.hidden")}</h2>
        <p>{text(lang, "notice.hiddenText")}</p>
        {toList}
      </section>
    );
  }
  const notice = answer.notice;
  return (
    <article aria-labelledby="notice-title" className={classes.stack}>
      <h2 id="notice-title">{notice.title}</h2>
      {notice.urgent && (
        <p>
          <Badge tone="warning" text={text(lang, "notice.urgent")} />
        </p>
      )}
      {notice.nobody && (
        <Alert tone="warning">
          <Message>{text(lang, "notice.nobody")}</Message>
        </Alert>
      )}
      <NoticeText lang={lang} notice={notice} />
      <Lead>
        {notice.createdAt === null
          ? text(lang, "notice.from", { name: notice.workflow })
          : text(lang, "notice.fromAt", { name: notice.workflow, at: formatWhen(lang, notice.createdAt) })}
      </Lead>
      {notice.target !== null && (
        <p>
          <ButtonLink href={notice.target} variant="primary">
            {text(lang, "notice.open")}
          </ButtonLink>
        </p>
      )}
      {toList}
    </article>
  );
}
