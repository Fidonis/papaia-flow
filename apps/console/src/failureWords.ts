// Why a step failed, in plain words by the class of its error: shared by the
// test run (`TestRun.tsx`) and the run view. The class is a code of flow-api
// (`expression`, `invalid_input`, …), never a message of the target, so the
// words carry no value of the run. A class without words here names nothing
// more than "the step failed".

import type { TextKey } from "./i18n";

/** The classes of a model step (ADR 0222): they name the reason more exactly than its code. */
export const CLASS_FAILURES: Readonly<Record<string, TextKey>> = {
  model_route_unknown: "trial.modelUnknown",
  model_route_forbidden: "trial.modelRoute",
  model_class: "trial.modelRoute",
  model_routes_unknown: "trial.modelNoRoutes",
  model_tools: "trial.modelTools",
  gateway_refused: "trial.modelRefused",
};

/** The words of every class the run view explains. */
export const RUN_CLASS_WORDS: Readonly<Record<string, TextKey>> = {
  ...CLASS_FAILURES,
  expression: "trial.expression",
  invalid_input: "failure.invalidInput",
  auth: "failure.auth",
  forbidden: "failure.forbidden",
  not_found: "failure.notFound",
  timeout: "failure.timeout",
  rate_limited: "failure.rateLimited",
  provider_unavailable: "failure.providerUnavailable",
  llm_budget: "failure.llmBudget",
};

/**
 * Classes whose cause lies in the step's own settings or in the data it got:
 * the next step is the editor and a test with the data of the run, not the
 * operators.
 */
export const FIXED_IN_EDITOR: ReadonlySet<string> = new Set([
  "expression",
  "invalid_input",
  "model_route_unknown",
  "model_route_forbidden",
  "model_class",
  "model_routes_unknown",
  "model_tools",
]);
