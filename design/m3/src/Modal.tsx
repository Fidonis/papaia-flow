// Minimal accessible dialog: labelled, Escape closes, focus moves in on open
// and back to the opener on close, Tab stays inside.

import { useEffect, useRef, type ReactNode } from "react";
import { Icon } from "./Icon";

export function Modal({
  title,
  onClose,
  children,
  wide,
  footer,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  wide?: boolean;
  footer?: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    const el = ref.current;
    const first = el?.querySelector<HTMLElement>("[autofocus], input, select, textarea, button:not(.modal-close)");
    (first ?? el)?.focus();
    return () => opener?.focus?.();
  }, []);
  return (
    <div className="backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div
        ref={ref}
        className={`modal${wide ? " wide" : ""}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby="modal-title"
        tabIndex={-1}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            e.stopPropagation();
            onClose();
          }
          if (e.key === "Tab" && ref.current) {
            const f = [...ref.current.querySelectorAll<HTMLElement>("button, input, select, textarea, a[href]")].filter(
              (x) => !x.hasAttribute("disabled"),
            );
            const a = f[0];
            const z = f[f.length - 1];
            if (e.shiftKey && document.activeElement === a) {
              e.preventDefault();
              z?.focus();
            } else if (!e.shiftKey && document.activeElement === z) {
              e.preventDefault();
              a?.focus();
            }
          }
        }}
      >
        <header className="modal-head">
          <h2 id="modal-title">{title}</h2>
          <button type="button" className="btn btn--ghost btn--icon btn--sm modal-close" aria-label="Schließen" onClick={onClose}>
            <Icon name="x" size={18} />
          </button>
        </header>
        <div className="modal-body">{children}</div>
        {footer && <footer className="modal-foot">{footer}</footer>}
      </div>
    </div>
  );
}
