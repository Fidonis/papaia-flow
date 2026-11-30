// Entries as GET /api/v1/catalogue answers them (block_catalogue.entries).
export const ENTRIES: unknown[] = [
  { type: "form@1", kind: "trigger", origin: "builtin", group: "trigger", title: { de: "Formular", en: "Form" } },
  { type: "approval@1", kind: "action", origin: "builtin", group: "action", title: { de: "Freigabe", en: "Approval" } },
  { type: "parallel@1", kind: "action", origin: "builtin", group: "control", title: { de: "Gleichzeitig", en: "In parallel" } },
  { type: "set@1", kind: "action", origin: "builtin", group: "action", title: { de: "Werte setzen", en: "Set values" } },
  {
    type: "llm@1",
    kind: "action",
    origin: "builtin",
    group: "action",
    title: { de: "Sprachmodell", en: "Language model" },
    locked: { code: "FLOW-MODEL-NOT-CONFIGURED", reason: { de: "Sprachmodell ist nicht eingerichtet.", en: "No language model is set up." } },
  },
  {
    type: "mail/send@1",
    kind: "action",
    origin: "link",
    provider: "mail",
    addon: "mail",
    title: { de: "E-Mail senden", en: "Send an e-mail" },
    description: { de: "Schickt eine Nachricht an eine Adresse.", en: "Sends a message to an address." },
    effect: "send",
    input_schema: {
      type: "object",
      required: ["to", "subject"],
      properties: {
        to: {
          type: "string",
          "x-title": { de: "Empfänger", en: "Recipient" },
          "x-description": { de: "Adresse, an die die Nachricht geht.", en: "Address the message goes to." },
        },
        subject: {
          type: "string",
          "x-title": { de: "Betreff", en: "Subject" },
          "x-description": { de: "Kurzer Betreff der Nachricht.", en: "Short subject of the message." },
        },
        priority: {
          enum: ["low", "normal", "high"],
          "x-title": { de: "Wichtigkeit", en: "Priority" },
          "x-enum-titles": { de: ["niedrig", "normal", "hoch"], en: ["low", "normal", "high"] },
        },
        copies: { type: "integer", minimum: 0, maximum: 5, "x-title": { de: "Kopien", en: "Copies" } },
        urgent: { type: "boolean", "x-title": { de: "Dringend", en: "Urgent" } },
        headers: { type: "object", "x-title": { de: "Kopfzeilen", en: "Headers" } },
      },
    },
  },
  {
    type: "crm/contact-added@1",
    kind: "trigger",
    origin: "link",
    provider: "crm",
    addon: "crm",
    title: { de: "Kontakt angelegt", en: "Contact added" },
    config_schema: { type: "object", properties: {} },
  },
];

/** An entry an add-on brought later: it appears without any change in the console. */
export const NEW_ENTRY = {
  type: "tickets/close@1",
  kind: "action",
  origin: "link",
  provider: "tickets",
  addon: "tickets",
  title: { de: "Ticket schließen", en: "Close a ticket" },
  description: { de: "Schließt ein Ticket im Ticketsystem.", en: "Closes a ticket in the ticket system." },
  input_schema: { type: "object", properties: {} },
};

/** A valid provider block whose contract carries only the required English title (link.v1 `$defs/title`). */
export const ENGLISH_ONLY = {
  type: "wiki/page-create@1",
  kind: "action",
  origin: "provider",
  provider: "wiki",
  title: { en: "Create a wiki page" },
  description: { en: "Adds a page to the wiki." },
  input_schema: { type: "object", properties: {} },
};
