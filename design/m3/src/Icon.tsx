// Line icons in the style of the papaia console (Lucide subset, see
// papaia/icons.ts). Decorative: every use sits next to a visible text or has
// an accessible name on its button, so the icons are hidden from screen readers.

import { createElement } from "react";
import { ICONS, type IconName } from "./papaia/icons";

export function Icon({ name, size = 18, className }: { name: IconName; size?: number; className?: string }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      className={className ? `icon ${className}` : "icon"}
    >
      {ICONS[name].map(([tag, attrs], i) => createElement(tag, { key: i, ...attrs }))}
    </svg>
  );
}
