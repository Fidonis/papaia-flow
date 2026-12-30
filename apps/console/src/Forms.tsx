// Built-in forms (FL-09): the forms a person may fill in, and one form page.
// The browser checks first; flow-api checks again and answers 422 per field.
import { useEffect, useRef, useState, type ReactNode, type Ref } from "react";
import { classes, type Language } from "@papaia/kit";
import { getJson, postJson, type Answer, type Fetch } from "./api";
import { FormFields } from "./FormFields";
import { dropDraft, keepDraft, readDraft } from "./formDraft";
import { checkFields, readErrors, readFields, valuesToSend, type Field, type FieldError, type Values } from "./fieldRules";
import { text } from "./i18n";
import { Alert, Empty, ErrorBlock, ErrorSummary, Lead, List, ListRow, Loading, Message, Section, type ErrorParts } from "./kit";
import { signInAddress } from "./session";

export interface FormEntry {
  /** "manual": the start by hand of a workflow, started over POST /runs; else its form trigger. */
  readonly start: "form" | "manual";
  readonly workflow: string;
  readonly title: string;
  readonly description: string | null;
  readonly fields: readonly Field[];
}

const NAME = /^[A-Za-z0-9._-]{1,128}$/;
const DELEGATION_REQUIRED = "FLOW-DELEGATION-REQUIRED";
// The grant page of the delegation at the holder (ADR 0139).
const GRANT_PAGE = "/delegation";

function str(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 && value.length <= 500 ? value : null;
}

/** The answer of `GET /api/v1/forms`; malformed entries are left out. */
export function readForms(body: Record<string, unknown>): FormEntry[] {
  const forms = Array.isArray(body.forms) ? body.forms : [];
  return forms.flatMap((raw) => {
    if (typeof raw !== "object" || raw === null) {
      return [];
    }
    const f = raw as Record<string, unknown>;
    const workflow = str(f.workflow);
    if (workflow === null || !NAME.test(workflow)) {
      return [];
    }
    return [{ start: f.start === "manual" ? "manual" : "form", workflow, title: str(f.title) ?? workflow, description: str(f.description), fields: readFields(f.fields) }];
  });
}

/** The forms, null while they load, or the answer that refused them. */
function useForms(fetcher: Fetch | undefined, lang: Language): FormEntry[] | Answer | null {
  const [forms, setForms] = useState<FormEntry[] | Answer | null>(null);
  useEffect(() => {
    void getJson("/api/v1/forms", fetcher, lang).then((a) => setForms(a.status === 200 ? readForms(a.body) : a));
  }, [fetcher, lang]);
  return forms;
}

/** The session ended, or the person signed in again in another tab: signing
 * in is enough. flow-api answers the second with the synchronizer token. */
function signedOut(answer: Answer): boolean {
  return answer.status === 401 || (answer.status === 403 && answer.body.detail === "csrf or origin");
}

/** What flow-api or the way there refused, with the next step (issue 268). `typed`:
 * the person sent entries, which stay on the page. */
function refusalParts(lang: Language, answer: Answer, typed: boolean): ErrorParts {
  const consequence = typed ? text(lang, "forms.kept") : "";
  const reference = str(answer.body.code) ?? "";
  if (signedOut(answer)) {
    return { what: text(lang, "forms.signedOut"), consequence, todo: text(lang, typed ? "forms.signInAndSend" : "forms.signIn"), reference: "" };
  }
  const down = answer.status === 0 || answer.status >= 500;
  const what = down ? "unreachable.text" : answer.status === 429 ? "forms.tooMany" : "forms.refused";
  return {
    what: str(answer.body.title) ?? text(lang, what),
    consequence,
    todo: str(answer.body.next) ?? text(lang, typed ? "forms.sendLater" : "forms.openLater"),
    reference,
  };
}

function Refused({ lang, answer, typed, onSignIn }: { readonly lang: Language; readonly answer: Answer; readonly typed: boolean; readonly onSignIn: () => void }) {
  if (!signedOut(answer) && (answer.status === 403 || answer.status === 404)) {
    return (
      <Alert tone="error">
        <Message>{text(lang, "notFound")}</Message>
      </Alert>
    );
  }
  return (
    <ErrorBlock lang={lang} parts={refusalParts(lang, answer, typed)}>
      {signedOut(answer) && (
        <button type="button" className={classes.btn} data-pk-variant="primary" onClick={onSignIn}>
          {text(lang, "trial.signIn")}
        </button>
      )}
    </ErrorBlock>
  );
}

export function FormsPage({ lang, fetcher }: { readonly lang: Language; readonly fetcher?: Fetch }) {
  const forms = useForms(fetcher, lang);
  if (forms === null) {
    return <Loading lang={lang} />;
  }
  if (!Array.isArray(forms)) {
    return <Refused lang={lang} answer={forms} typed={false} onSignIn={() => window.location.assign(signInAddress())} />;
  }
  return (
    <Section title={text(lang, "forms.title")} id="forms-heading">
      {forms.length === 0 ? (
        <Empty text={text(lang, "forms.empty")} symbol="pencil" />
      ) : (
        <List label={text(lang, "forms.title")}>
          {forms.map((f) => (
            <ListRow
              key={f.workflow}
              primary={f.title}
              href={`/forms/${encodeURIComponent(f.workflow)}`}
              symbol="pencil"
              meta={f.description ?? undefined}
            />
          ))}
        </List>
      )}
    </Section>
  );
}

export interface FormPageProps {
  readonly lang: Language;
  readonly name: string;
  readonly csrf: string;
  /** The account of the signed-in person: entries kept over a sign-in are theirs only. */
  readonly person?: string;
  readonly fetcher?: Fetch;
  readonly go?: (address: string) => void;
}

export function FormPage({ lang, name, csrf, person = "", fetcher, go = (a) => window.location.assign(a) }: FormPageProps) {
  const forms = useForms(fetcher, lang);
  // Back from the sign-in: the entries as they were, shown once.
  const [draft] = useState(() => readDraft(name, person));
  useEffect(() => dropDraft(name), [name]);
  const [values, setValues] = useState<Values>(draft?.values ?? {});
  const [errors, setErrors] = useState<readonly FieldError[]>([]);
  // "delegation": flow-api answered 409 FLOW-DELEGATION-REQUIRED, the person
  // has not granted the delegation of their runs yet (FLOW-108).
  const [state, setState] = useState<"ready" | "sending" | "sent" | "refused" | "delegation">("ready");
  const [refusal, setRefusal] = useState<Answer | null>(null);
  // The run the sent form started, when flow-api names it.
  const [started, setStarted] = useState<number | null>(null);
  // One key per filled-in form: a double click or a repeat after the session
  // ended starts exactly one run (FL-09).
  const [key] = useState(() => draft?.key ?? crypto.randomUUID());
  // After a refused send the focus goes to the summary of the invalid fields (PLT-61-A9).
  const summary = useRef<HTMLDivElement>(null);
  const [tries, setTries] = useState(0);
  useEffect(() => {
    if (tries > 0) {
      summary.current?.focus();
    }
  }, [tries]);

  if (forms === null) {
    return <Loading lang={lang} />;
  }
  if (!Array.isArray(forms)) {
    return <Refused lang={lang} answer={forms} typed={false} onSignIn={() => go(signInAddress())} />;
  }
  const form = forms.find((f) => f.workflow === name);
  if (form === undefined) {
    return (
      <Alert tone="error">
        <Message>{text(lang, "notFound")}</Message>
      </Alert>
    );
  }
  if (state === "sent") {
    return (
      <Alert tone="success">
        <Message>
          {text(lang, "forms.sent")}{" "}
          {started === null ? (
            <a href="/runs">{text(lang, "forms.runs")}</a>
          ) : (
            <a href={`/runs/${started}`}>{text(lang, "forms.run")}</a>
          )}
        </Message>
      </Alert>
    );
  }

  const send = async () => {
    const found = checkFields(form.fields, values);
    setErrors(found);
    if (found.length > 0) {
      setTries((n) => n + 1);
    }
    if (found.length > 0 || state === "sending") {
      return;
    }
    setState("sending");
    // A start by hand starts over POST /runs (ADR 0202); a form trigger takes a submission.
    const answer =
      form.start === "manual"
        ? await postJson("/api/v1/runs", { workflow: form.workflow, input: valuesToSend(form.fields, values) }, csrf, key, fetcher, lang)
        : await postJson(`/api/v1/forms/${encodeURIComponent(form.workflow)}/submissions`, { input: valuesToSend(form.fields, values) }, csrf, key, fetcher, lang);
    if (answer.status === 201) {
      const runId = answer.body.run_id;
      setStarted(typeof runId === "number" && Number.isSafeInteger(runId) && runId > 0 ? runId : null);
      setState("sent");
    } else if (answer.status === 422) {
      setErrors(readErrors(answer.body.errors));
      setState("ready");
      setTries((n) => n + 1);
    } else if (answer.status === 409 && answer.body.code === DELEGATION_REQUIRED) {
      setState("delegation");
    } else {
      setRefusal(answer);
      setState("refused");
    }
  };
  const signInAgain = () => {
    keepDraft(name, person, form.fields, values, key);
    go(signInAddress());
  };

  return (
    <FormView
      lang={lang}
      title={form.title}
      description={form.description}
      fields={form.fields}
      values={values}
      errors={errors}
      sending={state === "sending"}
      summaryRef={summary}
      onChange={(field, value) => setValues((v) => ({ ...v, [field]: value }))}
      onSubmit={() => void send()}
    >
      {draft !== null && state === "ready" && (
        <Alert tone="info">
          <Message>
            {text(lang, "forms.restored")} {draft.secretsGone && text(lang, "forms.secretsGone")}
          </Message>
        </Alert>
      )}
      {state === "refused" && refusal !== null && <Refused lang={lang} answer={refusal} typed onSignIn={signInAgain} />}
      {state === "delegation" && (
        <Alert tone="error">
          <Message>
            {text(lang, "forms.delegation")} <a href={GRANT_PAGE}>{text(lang, "forms.delegationLink")}</a>
          </Message>
        </Alert>
      )}
    </FormView>
  );
}

export interface FormViewProps {
  readonly lang: Language;
  readonly title: string;
  readonly description: string | null;
  readonly fields: readonly Field[];
  readonly values: Values;
  readonly errors: readonly FieldError[];
  readonly sending: boolean;
  readonly onChange: (name: string, value: string | boolean) => void;
  readonly onSubmit: () => void;
  readonly summaryRef?: Ref<HTMLDivElement> | undefined;
  /** Prefix of the fields' ids where the form is shown next to other forms (the editor's preview). */
  readonly idPrefix?: string;
  readonly children?: ReactNode;
}

/**
 * One built-in form as the person filling it in sees it: the form page and the
 * editor's preview (FLO-10-A1) draw it with this one component. A form with a
 * field the console cannot render says so instead.
 */
export function FormView({
  lang,
  title,
  description,
  fields,
  values,
  errors,
  sending,
  onChange,
  onSubmit,
  summaryRef,
  idPrefix = "",
  children,
}: FormViewProps) {
  if (fields.some((f) => f.kind === "other")) {
    return (
      <Alert tone="error">
        <Message>{text(lang, "forms.unsupported")}</Message>
      </Alert>
    );
  }
  const invalid = errors.flatMap((e) => {
    const field = fields.find((f) => f.name === e.field);
    return field === undefined ? [] : [{ id: `${idPrefix}field-${field.name}`, label: field.label }];
  });
  return (
    <Section title={title} id={`${idPrefix}form-heading`}>
      {description !== null && <Lead>{description}</Lead>}
      {errors.length > 0 && (
        <ErrorSummary intro={text(lang, "form.incomplete")} errors={invalid} {...(summaryRef === undefined ? {} : { summaryRef })} />
      )}
      {children}
      <form
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          onSubmit();
        }}
      >
        <FormFields lang={lang} fields={fields} values={values} errors={errors} onChange={onChange} idPrefix={idPrefix} />
        <div className={classes.formActions}>
          <button type="submit" className={classes.btn} data-pk-variant="primary" disabled={sending}>
            {text(lang, "forms.send")}
          </button>
        </div>
      </form>
    </Section>
  );
}
