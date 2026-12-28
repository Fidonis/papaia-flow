// One field for who decides or is told, by name (round 2, no. 4): the
// editor, the guided start and the gallery share it. The person types a
// name, the browser offers the matches of the directory (a native datalist,
// no own listbox), and the field stores the person's id or the group's name.
// A value the directory does not know (an id from before, an expression)
// stays as it is and is shown as stored.
import type { Language } from "@papaia/kit";
import { useEffect, useRef, useState, type InputHTMLAttributes, type ReactElement } from "react";
import { directoryWith, type Directory, type Found, type PrincipalKind } from "./directoryApi";
import { text } from "./i18n";

const PAUSE_MS = 250;

export interface PrincipalInputProps {
  readonly id: string;
  readonly lang: Language;
  readonly kind: PrincipalKind;
  /** The stored value: a person id or a group name, or "". */
  readonly value: string;
  readonly onChange: (value: string) => void;
  /** Further attributes of the input (aria-describedby, aria-invalid, required, …). */
  readonly inputProps?: Omit<InputHTMLAttributes<HTMLInputElement>, "id" | "value" | "onChange" | "list" | "type">;
  readonly directory?: Directory | undefined;
}

export function PrincipalInput(props: PrincipalInputProps): ReactElement {
  const { id, lang, kind, value, onChange } = props;
  const directory = useRef(props.directory ?? directoryWith()).current;
  // What the field shows: the name of a known person, else the stored value.
  const [shown, setShown] = useState(value);
  const [offered, setOffered] = useState<readonly Found[]>([]);
  const [named, setNamed] = useState<Found | null>(null);
  // Read by the effects without asking again when they change.
  const offeredNow = useRef(offered);
  offeredNow.current = offered;
  const namedNow = useRef(named);
  namedNow.current = named;

  // A stored person id is shown by its name once the directory names it.
  useEffect(() => {
    let live = true;
    const known = namedNow.current;
    setShown((now) => (known !== null && known.id === value ? now : value));
    if (kind === "persons" && value !== "" && !value.includes("${")) {
      void directory.names([value]).then((rows) => {
        const hit = rows.find((r) => r.id === value);
        if (live && hit !== undefined) {
          setNamed(hit);
          setShown(hit.display);
        }
      });
    }
    return () => {
      live = false;
    };
  }, [value, kind, directory]);

  // The matches of what is typed, after a short pause.
  useEffect(() => {
    let live = true;
    const typed = shown.trim();
    if (typed.length < 2 || typed.includes("${") || offeredNow.current.some((o) => o.display === typed)) {
      return undefined;
    }
    const timer = setTimeout(() => {
      void directory.search(kind, typed).then((rows) => {
        if (live) {
          setOffered(rows);
        }
      });
    }, PAUSE_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [shown, kind, directory]);

  const listId = `${id}-directory`;
  const hit = offered.find((o) => o.display === shown.trim()) ?? (named !== null && named.display === shown ? named : undefined);
  const describedBy = [props.inputProps?.["aria-describedby"], `${id}-who`].filter(Boolean).join(" ");
  return (
    <>
      <input
        {...props.inputProps}
        id={id}
        type="text"
        list={listId}
        autoComplete="off"
        maxLength={200}
        aria-describedby={describedBy}
        value={shown}
        onChange={(e) => {
          const typed = e.target.value;
          setShown(typed);
          const chosen = offered.find((o) => o.display === typed.trim());
          if (chosen !== undefined) {
            setNamed(chosen);
          }
          onChange(chosen !== undefined ? chosen.id : typed.trim());
        }}
      />
      <datalist id={listId}>
        {offered.map((o) => (
          <option key={o.id} value={o.display} />
        ))}
      </datalist>
      <p id={`${id}-who`} className="flow-principal-who">
        {hit !== undefined
          ? text(lang, kind === "persons" ? "principal.chosenPerson" : "principal.chosenGroup", { name: hit.display })
          : text(lang, kind === "persons" ? "principal.typePerson" : "principal.typeGroup")}
      </p>
    </>
  );
}
