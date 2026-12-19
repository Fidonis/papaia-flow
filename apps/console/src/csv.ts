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

const BOM = "\uFEFF";

/** The SHA-256 of the file `downloadCsv` writes, as hex: an auditor can show
 * that the file is unchanged since its export (#66 study). */
export async function csvChecksum(csv: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(BOM + csv));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** Offers the CSV for download under `name`; the byte order mark lets spreadsheets read UTF-8. */
export function downloadCsv(name: string, csv: string): void {
  const url = URL.createObjectURL(new Blob([BOM, csv], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}
