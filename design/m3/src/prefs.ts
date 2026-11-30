// Preferences of the designs, kept in this browser only: colour theme, the
// view of the canvas per person (orientation, density, collapsed blocks,
// overview map, width of the side panel), onboarding state, the remembered
// test sample per flow and the display names of the risk levels. None of it
// changes what a flow does.

import { createContext, useCallback, useContext, useEffect, useState } from "react";
import type { RoleId } from "./types";

const KEY = "flow-design.v2";

const read = <T,>(k: string, fallback: T): T => {
  try {
    const raw = window.localStorage.getItem(`${KEY}.${k}`);
    return raw ? (JSON.parse(raw) as T) : fallback;
  } catch {
    return fallback;
  }
};

const write = (k: string, v: unknown) => {
  try {
    if (v === undefined) window.localStorage.removeItem(`${KEY}.${k}`);
    else window.localStorage.setItem(`${KEY}.${k}`, JSON.stringify(v));
  } catch {
    // Storage blocked: the setting lasts for this tab only.
  }
};

/** A preference that survives a reload; `key` may contain the person. */
export function usePref<T>(key: string, fallback: T): [T, (v: T | ((old: T) => T)) => void] {
  const [value, setValue] = useState<T>(() => read(key, fallback));
  useEffect(() => setValue(read(key, fallback)), [key]); // eslint-disable-line react-hooks/exhaustive-deps
  const set = useCallback(
    (v: T | ((old: T) => T)) =>
      setValue((old) => {
        const next = typeof v === "function" ? (v as (o: T) => T)(old) : v;
        write(key, next);
        return next;
      }),
    [key],
  );
  return [value, set];
}

// --- Theme ---------------------------------------------------------------------

export type Theme = "system" | "light" | "dark";

export const applyTheme = (t: Theme) => {
  if (t === "system") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", t);
};

export const initialTheme = (): Theme => read<Theme>("theme", "system");

export const resolvedTheme = (t: Theme): "light" | "dark" =>
  t === "system" ? (window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light") : t;

// --- View of the canvas ----------------------------------------------------------

export interface ViewPrefs {
  orientation: "senkrecht" | "waagrecht";
  density: "bequem" | "kompakt";
  minimap: "auto" | "an" | "aus";
  panelWidth: number;
  panelHidden: boolean;
}

export const DEFAULT_VIEW: ViewPrefs = {
  orientation: "senkrecht",
  density: "bequem",
  minimap: "auto",
  panelWidth: 400,
  panelHidden: false,
};

// --- Risk level names (installation-wide, set by the administration) -------------

export type Level = "G" | "T" | "H" | "K";
export type Tone = "gruen" | "blau" | "gelb" | "rot" | "grau";

export interface LevelStyle {
  label: string;
  tone: Tone;
}

export const DEFAULT_LEVELS: Record<Level, LevelStyle> = {
  G: { label: "gering", tone: "gruen" },
  T: { label: "mittel", tone: "blau" },
  H: { label: "hoch", tone: "gelb" },
  K: { label: "kritisch", tone: "rot" },
};

export const TONES: { id: Tone; label: string }[] = [
  { id: "gruen", label: "Grün" },
  { id: "blau", label: "Blau" },
  { id: "gelb", label: "Gelb" },
  { id: "rot", label: "Rot" },
  { id: "grau", label: "Grau" },
];

export const LevelContext = createContext<Record<Level, LevelStyle>>(DEFAULT_LEVELS);
export const useLevels = () => useContext(LevelContext);

// --- Person -------------------------------------------------------------------------

export const RoleContext = createContext<RoleId>("sachbearbeitung");
export const useRoleId = () => useContext(RoleContext);
