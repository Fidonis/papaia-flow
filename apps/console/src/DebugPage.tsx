// Debug of one workflow on its own page (ADR 0246): a notice leads here who can
// release it, also a data protection officer without a role in the folder.
import type { Language } from "@papaia/kit";
import { text } from "./i18n";
import { Lead, StatePage } from "./kit";
import { TraceDebugCard } from "./TraceDebug";
import type { Fetch } from "./api";

export function DebugPage({ lang, csrf, workflow, fetcher }: { readonly lang: Language; readonly csrf: string; readonly workflow: string; readonly fetcher?: Fetch | undefined }) {
  return (
    <>
      <Lead>{workflow}</Lead>
      <TraceDebugCard lang={lang} csrf={csrf} workflow={workflow} fetcher={fetcher} missing={<StatePage lang={lang} lines={[text(lang, "debug.missing")]} />} />
    </>
  );
}
