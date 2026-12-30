// What a page of a version shows when flow-api refused to read it: the end of
// the session with the way back, "does not exist" for 404 and 403 only, and
// every other refusal by its own words (issue 268).
import { classes, type Language } from "@papaia/kit";
import { text } from "./i18n";
import { ErrorBlock, StatePage } from "./kit";
import type { Refusal } from "./releaseApi";
import { signInAddress } from "./session";

export function RefusedLoad({ lang, refusal }: { readonly lang: Language; readonly refusal: Refusal }) {
  if (refusal.status === 401) {
    return (
      <ErrorBlock lang={lang} parts={{ what: text(lang, "forms.signedOut"), consequence: "", todo: text(lang, "forms.signIn"), reference: "" }}>
        <a className={classes.btn} data-pk-variant="primary" href={signInAddress()}>
          {text(lang, "trial.signIn")}
        </a>
      </ErrorBlock>
    );
  }
  if (refusal.status === 403 || refusal.status === 404) {
    return <StatePage lang={lang} lines={[text(lang, "run.notFound")]} />;
  }
  return (
    <ErrorBlock
      lang={lang}
      parts={{
        what: refusal.title ?? text(lang, "unreachable.text"),
        consequence: "",
        todo: refusal.next ?? text(lang, "forms.openLater"),
        reference: refusal.code,
      }}
    />
  );
}
