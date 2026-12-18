// A table as a CSV file to keep or to open in a spreadsheet (#66): the
// separator of the language (";" in German, where "," is the decimal comma),
// every cell quoted, and a cell that a spreadsheet would read as a formula
// ("=", "+", "-", "@" at its start) set off with an apostrophe.
import type { Language } from "@papaia/kit";

const FORMULA = /^[=+\-@\t\r]/;

function cell(value: string): string {
  const safe = FORMULA.test(value) ? `'${value}` : value;
  return `"${safe.replace(/"/g, '""')}"`;
}

export function toCsv(lang: Language, rows: readonly (readonly string[])[]): string {
  const separator = lang === "de" ? ";" : ",";
  return rows.map((row) => row.map(cell).join(separator)).join("\r\n") + "\r\n";
}

/** Offers the CSV for download under `name`; the byte order mark lets spreadsheets read UTF-8. */
export function downloadCsv(name: string, csv: string): void {
  const url = URL.createObjectURL(new Blob(["﻿", csv], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}
