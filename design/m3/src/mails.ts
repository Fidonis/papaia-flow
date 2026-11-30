// The "last 20 mails" of the sales mailbox and a few files of the shared
// folder, invented, to try rules on ("Mit den letzten 20 Mails prüfen").

import type { Item } from "./rules";

export interface SampleMail extends Item {
  id: string;
  absender: string;
  an: string[];
  betreff: string;
  text: string;
  anhang: boolean;
  anhangtyp: string[];
  groesse: number;
  wichtigkeit: string;
  kategorie: string;
  art: string;
  sprache: string;
  empfangen: string;
  /** Out-of-office notes, read receipts. */
  auto?: boolean;
  newsletter?: boolean;
  team?: boolean;
  headers: string[];
  spf: string;
  dkim: string;
  dmarc: string;
  sicherheit: string;
  vertraulichkeit: string;
  spam: number;
  anhang_anzahl: number;
  anhang_name: string[];
  passwort: boolean;
  unterhaltung: string;
  messageId: string;
}

const m = (x: Partial<SampleMail> & Pick<SampleMail, "id" | "absender" | "betreff" | "text">): SampleMail => ({
  an: ["vertrieb@beispiel.de"],
  anhang: false,
  anhangtyp: [],
  groesse: 0.1,
  wichtigkeit: "normal",
  kategorie: "",
  art: "Neue Mail",
  sprache: "Deutsch",
  empfangen: "09:12",
  headers: [],
  spf: "bestanden",
  dkim: "bestanden",
  dmarc: "bestanden",
  sicherheit: "ohne",
  vertraulichkeit: "Intern",
  spam: 1,
  anhang_anzahl: x.anhangtyp?.length ?? 0,
  anhang_name: [],
  passwort: false,
  unterhaltung: x.art === "Antwort" ? "Antwort in Unterhaltung" : "Erste Mail",
  messageId: `<${x.id}@mail.beispiel>`,
  ...x,
});

export const SAMPLE_MAILS: SampleMail[] = [
  m({ id: "m1", absender: "m.mueller@kunde.example", betreff: "Anfrage Angebot Wartungsvertrag", text: "Guten Tag, wir bitten um ein Angebot für die Wartung von drei Anlagen.", kategorie: "Kunde", empfangen: "09:12" }),
  m({ id: "m2", absender: "news@werbeagentur.example", betreff: "Unser Newsletter im November", text: "Jetzt 20 % sparen! Abmelden: Link unten.", newsletter: true, empfangen: "06:02" }),
  m({ id: "m3", absender: "s.berger@kunde.example", betreff: "AW: Angebot 2026-118", text: "Danke, wir nehmen das Angebot an. Bitte Auftragsbestätigung senden.", art: "Antwort", kategorie: "Kunde", empfangen: "10:41" }),
  m({ id: "m4", absender: "j.klein@beispiel.de", betreff: "Kurze Frage zum Termin", text: "Kannst du morgen den Kunden Huber anrufen?", team: true, kategorie: "Intern", empfangen: "11:05" }),
  m({ id: "m5", absender: "einkauf@lieferant.example", betreff: "Rechnung 4711", text: "Anbei unsere Rechnung für Oktober.", anhang: true, anhangtyp: ["PDF"], anhang_name: ["rechnung-4711.pdf"], groesse: 0.4, kategorie: "Rechnung", empfangen: "08:30", sicherheit: "S/MIME signiert", headers: ["x-erechnung: zugferd"] }),
  m({ id: "m6", absender: "p.rossi@cliente.example", betreff: "Richiesta offerta manutenzione", text: "Buongiorno, vorremmo un'offerta per la manutenzione.", sprache: "Italienisch", kategorie: "Kunde", empfangen: "14:20" }),
  m({ id: "m7", absender: "t.wagner@kunde.example", betreff: "Abwesenheitsnotiz: Anfrage Angebot", text: "Ich bin bis 24.11. nicht im Büro.", auto: true, empfangen: "09:13" }),
  m({ id: "m8", absender: "a.schmidt@firma-x.example", betreff: "Angebot für 12 Anlagen gewünscht", text: "Bitte ein Angebot für Wartung und Prüfung, Standort Passau.", wichtigkeit: "hoch", kategorie: "Kunde", empfangen: "07:55" }),
  m({ id: "m9", absender: "bewerbung@post.example", betreff: "Bewerbung als Servicetechniker", text: "Sehr geehrte Damen und Herren, anbei meine Unterlagen.", anhang: true, anhangtyp: ["PDF", "Bild"], groesse: 3.2, kategorie: "Bewerbung", empfangen: "21:40" }),
  m({ id: "m10", absender: "m.mueller@kunde.example", betreff: "WG: Wartungsvertrag Unterlagen", text: "Zur Info weitergeleitet.", art: "Weiterleitung", anhang: true, anhangtyp: ["Word"], groesse: 0.8, kategorie: "Kunde", empfangen: "12:10" }),
  m({ id: "m12", absender: "k.huber@kunde.example", betreff: "Reklamation Wartung 03/26", text: "Die Anlage 2 zeigt wieder einen Fehler. Bitte rufen Sie zurück.", wichtigkeit: "hoch", kategorie: "Kunde", empfangen: "16:45" }),
  m({ id: "m13", absender: "postmaster@kunde.example", betreff: "Lesebestätigung: Angebot 2026-118", text: "Ihre Nachricht wurde gelesen.", auto: true, empfangen: "10:02" }),
  m({ id: "m14", absender: "l.martin@client.example", betreff: "Quote request maintenance", text: "Hello, could you send us a quote for two units?", sprache: "Englisch", kategorie: "Kunde", empfangen: "13:15" }),
  m({ id: "m15", absender: "u.beispiel@beispiel.de", betreff: "Notiz Kundenbesuch", text: "Bericht vom Besuch bei Firma X anbei.", team: true, anhang: true, anhangtyp: ["Word"], groesse: 0.3, kategorie: "Intern", empfangen: "17:30" }),
  m({ id: "m17", absender: "r.fischer@kunde.example", betreff: "Angebot Wartungsvertrag – Rückfrage", text: "Ist die Prüfung nach DGUV im Angebot enthalten?", art: "Antwort", kategorie: "Kunde", empfangen: "15:00" }),
  m({ id: "m18", absender: "scan@beispiel.de", betreff: "Scan vom Kopierer", text: "", team: true, anhang: true, anhangtyp: ["PDF"], groesse: 12.5, empfangen: "10:30" }),
  m({ id: "m19", absender: "d.weber@neukunde.example", betreff: "Wartung für Kälteanlage?", text: "Bieten Sie auch Wartung für Kälteanlagen an? Bitte um Angebot.", kategorie: "Kunde", empfangen: "19:50" }),
  m({ id: "m21", absender: "konto@bank-sicherheit.example", betreff: "Dringend: Konto bestätigen", text: "Ihr Konto wird gesperrt. Öffnen Sie den Anhang und geben Sie Ihr Passwort ein.", anhang: true, anhangtyp: ["ZIP"], anhang_name: ["bestaetigung.zip"], passwort: true, groesse: 0.2, spf: "nicht bestanden", dkim: "fehlt", dmarc: "nicht bestanden", spam: 8, empfangen: "03:12" }),
  m({ id: "m22", absender: "ticket@helpdesk.beispiel.de", betreff: "[T-2219] Störung Anlage 5", text: "Automatisch aus dem Ticketsystem.", team: true, headers: ["x-ticket: T-2219", "x-mailer: helpdesk"], vertraulichkeit: "Vertraulich", empfangen: "11:58" }),
  m({ id: "m20", absender: "kalender@kunde.example", betreff: "Einladung: Abstimmung Wartung", text: "Termin am 20.11. um 10 Uhr.", anhang: true, anhangtyp: ["Kalender"], groesse: 0.02, kategorie: "Kunde", empfangen: "09:58" }),
];

export interface SampleFile extends Item {
  id: string;
  name: string;
  typ: string;
  groesse: number;
  ordner: string;
  von: string;
  abgelegt: string;
}

export const SAMPLE_FILES: SampleFile[] = [
  { id: "f1", name: "rechnung-4711.pdf", typ: "PDF", groesse: 0.4, ordner: "eingang", von: "scan@beispiel.de", abgelegt: "08:31" },
  { id: "f2", name: "lieferschein-889.pdf", typ: "PDF", groesse: 0.2, ordner: "eingang", von: "scan@beispiel.de", abgelegt: "09:02" },
  { id: "f3", name: "preisliste-2027.xlsx", typ: "Excel", groesse: 0.9, ordner: "eingang", von: "u.beispiel@beispiel.de", abgelegt: "11:44" },
  { id: "f4", name: "foto-anlage-2.jpg", typ: "Bild", groesse: 4.1, ordner: "eingang/service", von: "app@beispiel.de", abgelegt: "15:20" },
  { id: "f5", name: "rechnung-4712.xml", typ: "XML", groesse: 0.05, ordner: "eingang/erechnung", von: "edi@lieferant.example", abgelegt: "02:10" },
  { id: "f6", name: "vertrag-entwurf.docx", typ: "Word", groesse: 0.6, ordner: "eingang", von: "r.pruefer@beispiel.de", abgelegt: "13:05" },
];

/** A pasted or uploaded .eml as a sample mail (headers and plain text only). */
export const parseEml = (raw: string, id: string): SampleMail => {
  const [head = "", ...rest] = raw.replace(/\r\n/g, "\n").split(/\n\n/);
  const header = (name: string) => {
    const re = new RegExp(`^${name}:\\s*(.*(?:\\n[ \\t].*)*)`, "im");
    return (re.exec(head)?.[1] ?? "").replace(/\n[ \t]+/g, " ").trim();
  };
  const addr = (s: string) => (/<([^>]+)>/.exec(s)?.[1] ?? s).trim().toLowerCase();
  const subject = header("Subject");
  const results = header("Authentication-Results").toLowerCase();
  const auth = (k: string) => {
    const v = new RegExp(`${k}=(\\w+)`).exec(results)?.[1];
    return !v ? "fehlt" : v === "pass" ? "bestanden" : "nicht bestanden";
  };
  const prio = header("Importance") || header("X-Priority");
  return m({
    id,
    absender: addr(header("From")),
    an: [...header("To").split(","), ...header("Cc").split(",")].map(addr).filter(Boolean),
    betreff: subject || "(ohne Betreff)",
    text: rest.join("\n\n").slice(0, 2000),
    wichtigkeit: /high|1/i.test(prio) ? "hoch" : "normal",
    art: /^(re|aw):/i.test(subject) ? "Antwort" : /^(fw|fwd|wg):/i.test(subject) ? "Weiterleitung" : "Neue Mail",
    auto: /auto-replied|auto-generated/i.test(header("Auto-Submitted")),
    newsletter: !!header("List-Unsubscribe"),
    empfangen: (/(\d{2}:\d{2})/.exec(header("Date"))?.[1] ?? "09:00"),
    headers: head.split("\n").filter((l) => /^[\w-]+:/.test(l)).map((l) => l.toLowerCase().replace(/\s+/g, " ").trim()),
    spf: auth("spf"),
    dkim: auth("dkim"),
    dmarc: auth("dmarc"),
    messageId: header("Message-ID") || `<${id}@eingefuegt>`,
  });
};
