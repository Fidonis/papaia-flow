import { lazy, Suspense, type ReactElement } from "react";
import type { SubmitDialogProps } from "./SubmitDialog";

// The dialog "Zur Prüfung einreichen" as the library and the editor open it:
// its code and its stylesheet load when it opens, so no page carries a
// stylesheet beside the kit's before (FLO-02-A1).
const Loaded = lazy(() => import("./SubmitDialog").then((m) => ({ default: m.SubmitDialog })));

export function SubmitDialog(props: SubmitDialogProps): ReactElement {
  return (
    <Suspense fallback={null}>
      <Loaded {...props} />
    </Suspense>
  );
}
