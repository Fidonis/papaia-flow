import { useEffect, useRef, type ReactNode } from "react";
import { classes, type Language } from "@papaia/kit";
import { text } from "./i18n";
import { Dialog } from "./kit";
import actions from "./writingActions.json";

// Confirmation before a writing action (PLT-59, PLT-76 pattern 4). Every
// writing action of the console is classed in writingActions.json:
// "final" asks with the word "endgültig" and the object's name, "others"
// names the workflows or persons it affects. The default focus is on
// "Abbrechen"; Escape and a click beside the dialog cancel, and nothing is
// changed until the person confirms. The dialog is the kit's (Dialog).

export type ActionClass = "reversible" | "final" | "others";
export type WritingAction = keyof typeof actions;

export function classOf(action: WritingAction): ActionClass {
  return actions[action] as ActionClass;
}

export interface ConfirmProps {
  readonly lang: Language;
  readonly action: WritingAction;
  readonly title: string;
  readonly confirm: string;
  readonly busy?: boolean;
  readonly onConfirm: () => void;
  readonly onCancel: () => void;
  readonly children: ReactNode;
}

export function Confirm({ lang, action, title, confirm, busy = false, onConfirm, onCancel, children }: ConfirmProps) {
  const cancel = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    cancel.current?.focus();
  }, []);
  const id = `confirm-${action.replace(/[^a-z]/g, "-")}`;
  return (
    <Dialog labelledBy={`${id}-title`} onCancel={onCancel} testId="confirm-backdrop" attributes={{ "data-action-class": classOf(action) }}>
      <h2 id={`${id}-title`}>{title}</h2>
      {children}
      <div className={classes.dialogActions}>
        <button ref={cancel} type="button" className={classes.btn} data-pk-variant="secondary" onClick={onCancel}>
          {text(lang, "confirm.cancel")}
        </button>
        <button type="button" className={classes.btn} data-pk-variant="primary" disabled={busy} onClick={onConfirm}>
          {confirm}
        </button>
      </div>
    </Dialog>
  );
}
