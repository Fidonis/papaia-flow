# M3 designs

Clickable designs of the M3 user interface on invented mock data. No backend,
nothing is saved, sent or written. Stack as in ADR 0003 (React, React Flow);
not product code. Plan and open questions: [`docs/m3/plan.md`](../../docs/m3/plan.md).

```sh
make design-m3          # http://127.0.0.1:56420 (DESIGN_PORT=… for another port)
make design-m3-check    # type check, licence and contrast check, browser smoke test
```

npm dependencies are those of spike (d) minus `dagre` and `vitest`; the
licence check is `npm run licenses` (allowlist `license-allowlist.toml`).
Look and feel come from the papaia console: its styles, fonts and icons are
copied to `src/papaia/`; the papaia brand layer (mark, "by Fidonis", Manrope
and IBM Plex Sans, navy and gold) sits on top (sources and licences in
`THIRD_PARTY_LICENSES.md`). Preferences of the design (theme, person, view,
risk level names, branding, favourites, welcome) are kept in the browser's
local storage only.

## Rundgang Runde 5 (Deutsch)

1. **Hell und dunkel wie papaia Manager.** Unten links „Dunkler Modus“ bzw.
   „Heller Modus“, wie in Manager; beim ersten Besuch gilt die Einstellung
   des Systems. Dunkel nutzt die Graphitflächen und das Button-Blau von
   Manager (#101214, #17191c, #2b6fa8); Links und Markierungen in #4ba5dd.
2. **Version.** Unten links immer „Version … · Stand …“ (Version aus
   `pyproject.toml`, Stand = Commit, aus dem die Entwürfe gebaut sind).
3. **Kontext bei Aufgaben.** „Aufgaben“: rechts neben der Entscheidung Woher
   (Mail, Formular, Einreichung), Ablauf und Lauf, was bisher geschah (wer,
   wann, mit welchem Ergebnis), verwendete Quellen, frühere Vorgänge und was
   Zustimmen oder Ablehnen bewirkt. Schalter „Kontext immer anzeigen“; sonst
   je Aufgabe „Kontext anzeigen“.
4. **Formulare.** Kacheln oder Liste; „Wer darf ausfüllen“ steht an jedem
   Formular, „Teilen“ legt es fest. „Wo liegen die Formulare, wer darf sie
   nutzen?“ erklärt: Das Formular liegt in Flow, Studio zeigt nur die
   Kachel; Anmeldung über papaia (Keycloak); Flow prüft das Recht beim
   Öffnen und beim Abschicken; ohne Anmeldung nur mit Risikostufe H
   (SE-42).
5. **Personen und Gruppen.** Als Adam unter „Einstellungen“: Sie kommen aus
   Keycloak (direkt oder per SCIM, ADR 0061), Flow legt keine Konten an.
6. **Vorlagen.** Kacheln oder Liste.
7. **Wechsel nach Studio.** Produktmenü oben links › „papaia Studio“: eigene
   Navigation (Katalog, Meine Apps, Aufgaben), die gemeinsame Aufgabenliste
   mit Einträgen aus Studio und Flow; „In Flow öffnen“ führt zurück in Flow.

## Rundgang Runde 4 (Deutsch)

Runde 4 setzt die Befunde der drei Prüfungen von Runde 3 um
([`docs/m3/usability-review-r3.md`](../../docs/m3/usability-review-r3.md)).
Was neu ist:

1. **Verschieben braucht Prüfung.** In „Posteingang Vertrieb“ (R1) einen
   Schritt über „⋯ › Verschieben …“ an eine andere Stelle setzen.
   „Einreichen“ listet „Schritt verschoben: … von … nach …“ und verlangt eine
   Prüfung. Freies Verschieben der Kästchen gibt es nicht mehr (nach Runde 4
   auf Wunsch zurückgebaut); die Anordnung berechnet Flow.
2. **Testen beachtet den Filter.** Pfeil neben „Testen“: Die letzten 20 Mails
   sind Testbeispiele. Mit „Werbemail“ testen: „Würde nicht starten“, kein
   bestandener Test. Nach einer Filteränderung zeigt die Zeile oben den
   nächsten Schritt; neben dem Knopf steht „x von 20 würden starten“.
3. **Postfach.** „Welche Mails?“ ist offen; alles Weitere steht unter
   „Unternehmenseinstellungen“ (Verbindung, Sicherheit und Anhänge, Doppelte
   und Menge, Abholen, Bei Fehler, Daten und Aufbewahrung, Mit der Mail).
4. **Prüfen.** Als „Dora Daten“ die Aufgabe „Onboarding … prüfen“: wer
   zustimmen muss, warum diese Stufe, Daten, Änderungen; „Ansehen“ öffnet die
   Prüfansicht nur zum Lesen; „Zustimmen“ fragt nach und zeigt danach die
   nächste Aufgabe.
5. **Entwurf aus Beschreibung.** Neuer Ablauf, Beschreibung eintippen: Flow
   meldet „x von y Teilen erkannt“ und lässt für den Rest Platzhalter stehen.
6. **Einstellungen (Adam).** Erscheinungsbild zentral in Manager mit
   Abweichung für Flow; Risikostufen; „Betriebsvereinbarung und
   Datenschutz“. Teilen: Suche, Warnung bei großen Gruppen, „Wer hat Zugriff
   und warum?“.

## Rundgang für den Auftraggeber und die Fachprüfung, Runde 3 (Deutsch)

Dauer etwa 30 Minuten. Personen oben rechts: Ulla (Sachbearbeitung), Rita
(fachliche Prüfung), Adam (Administration). Jeder Punkt nennt die Adresse,
damit Prüfende direkt einsteigen können.

1. **Marke** (jede Seite). Links oben das papaia-Zeichen, „papaia Flow“ und
   darunter „by Fidonis“. Darunter der Umschalter zu Studio, Flow und
   Manager. Die Navigation ist wie in Studio nach Aufgaben gruppiert:
   Arbeiten, Bauen, Prüfen, Verwaltung.
2. **Alle Abläufe** (`#/ablaeufe`). Ordnerbaum links, Suche, Filter
   (Status, Verantwortlich, Auslöser, Risikostufe, „Mit mir geteilt“,
   „Archivierte zeigen“), Liste oder Karten, Stern für Favoriten, „Zuletzt
   geöffnet“. „⋯“ je Ablauf: Öffnen, Duplizieren, Verschieben (mit Hinweis,
   welche Rechte dann gelten), Teilen, Archivieren.
3. **Teilen.** „⋯ › Teilen“ oder „Ordner teilen“: Person oder Gruppe, „Darf
   ansehen / starten / bearbeiten / prüfen“ mit Erklärung, „Bis“-Datum,
   geerbte Rechte aus dem Ordner, Notiz für das Protokoll. Als Ulla „Darf
   prüfen“ wählen: Das geht nicht, weil Ulla dieses Recht selbst nicht hat;
   „Bei der Administration anfragen“. Als Adam geht es.
4. **Formular gestalten** (`#/editor/urlaub-flow`, Auslöser anklicken,
   „Formular gestalten“). Felder, Abschnitte, Hilfetexte, Pflicht, Grenzen,
   Datei-Upload, „Nur zeigen, wenn …“, Vorschau. Unter „Nach dem
   Abschicken“ die Bestätigungsseite.
5. **Veröffentlicht** (gleicher Ablauf, oben „Veröffentlicht“). Link und
   QR-Code (nur im Firmennetz), Kachel in papaia Studio, Code zum Einbetten,
   wer es ausfüllen darf („Ändern“ öffnet das Teilen nur für das Formular).
6. **Formulare** (`#/formulare`) und das ausgefüllte Formular, wie es
   Mitarbeitende sehen (`#/formular/urlaubsantrag`): ohne Pflichtfelder
   abschicken zeigt die Hinweise am Feld.
7. **In Studio** (`#/studio`). So erscheinen freigegebene Formulare im
   Studio-Katalog und unter „Meine Apps“. Konzept:
   `docs/m3/studio-integration.md`.
8. **Anordnung** (`#/editor/r1`). Flow ordnet die Kästchen selbst an;
   unter „⋯“ oben: Richtung, Dichte, Übersichtskarte. Blöcke lassen sich
   einklappen. Einen Schritt an eine andere Stelle im Ablauf setzen:
   „⋯ › Verschieben“ am Schritt (braucht eine Prüfung).
9. **Notizen.** „⋯ › Notiz anheften“ am Schritt (Farbe, **fett**,
   *kursiv*, Listen mit „- “). Die Notiz steht neben ihrem Schritt und
   wandert mit ihm. Beim Einreichen steht „Notizen geändert“; das braucht
   keine neue Freigabe.
10. **Postfach für Unternehmen** (Auslöser „Mail kommt an“). Abschnitte:
    Postfach und Ordner (gemeinsam, im Auftrag, Unterordner), Welche Mails?
    (Regeln auch auf Kopfzeilen, SPF/DKIM/DMARC, Spam-Wert), Sicherheit und
    Anhänge (verschlüsselt, signiert, Typen, Größe, Passwort), Unterhaltungen
    und Doppelte, Abholen (sofort oder regelmäßig, ab Datum nachholen),
    Bei Störungen, Daten und Aufbewahrung (Schwärzen im Protokoll), Mit der
    Mail (markieren, verschieben, Kategorie, archivieren). „Mit den letzten
    20 Mails prüfen“ zeigt auch eine Phishing-Mail und ein Ticket mit
    eigenen Kopfzeilen.
11. **Jeder andere Schritt** hat unter „Weitere Einstellungen“: Bei Fehler
    (Versuche, wachsender Abstand), Zeitlimit, Nur ausführen, wenn …,
    Gleichzeitig und doppelt, Ergebnis, Protokoll und Daten, Frist und
    Eskalation; Schritte für Personen: Erinnerung und Vertretung.
12. **Erscheinungsbild** (als Adam, `#/einstellungen`). Name, Zusatz, Logo,
    Hauptfarbe mit Vorschau; eine Farbe mit zu wenig Kontrast wird mit
    Begründung abgelehnt.

### Hinweise für unabhängige Prüfungen

- Alles ist Beispieldaten; nichts wird gespeichert oder gesendet. Ein
  Neuladen setzt alles außer Farbschema, Person, Marke und Favoriten zurück.
- Screenshots aller Seiten in hell und dunkel erzeugt
  `SHOTS=<ordner> npx playwright test`.
- Personas: Ulla (Fachanwenderin, kein YAML), Rita (prüft Freigaben),
  Adam (Administration), Mitarbeitende, die nur ein Formular ausfüllen.

## Rundgang Runde 2 (Deutsch, weiter gültig)

Dauer etwa 25 Minuten. Oben rechts wechseln Sie über den Namen die Person:
Ulla (Sachbearbeitung), Rita (fachliche Prüfung), Adam (Administration).
Daneben: Farbschema (System, hell, dunkel) und „Hilfe“.

1. **Übersicht.** Willkommen mit „Geführt starten“, Vorlagen, „Nicht mehr
   zeigen“. Über „Hilfe › Einführung wieder anzeigen“ kommt sie zurück.
2. **Neuer Ablauf.** Statt leerer Fläche: „Wann soll es losgehen?“ mit den
   Auslösern, Vorlagen und „Beschreiben Sie, was passieren soll“. Ein Satz
   wie „Wenn eine Mail kommt: einordnen, Antwort entwerfen, freigeben lassen
   und senden“ ergibt einen Entwurf; jeder Schritt ist mit „bitte prüfen“
   markiert.
3. **Posteingang Vertrieb (R1)** öffnen.
   - Links die Leiste: „Einfügen“ (oder Taste „/“) sucht Bausteine, die
     Gruppen öffnen eine Liste. Klicken fügt nach dem gewählten Schritt ein,
     Ziehen auf ein **+** an die Stelle. Ein neuer Schritt ist nicht rot,
     sondern zeigt „Einrichten · 0 von 2“.
   - Auslöser „Mail kommt an“ anklicken, „Welche Mails?“ aufklappen:
     Schalter für automatische Antworten, Newsletter, eigenes Team; Regeln
     wie „Betreff enthält Angebot“, Gruppen, „Außer wenn …“. „Mit den letzten
     20 Mails prüfen“ zeigt je Mail ✓/✗, die entscheidende Regel und die
     Fundstelle; eine eigene Mail (.eml) lässt sich einfügen.
   - Weitere Einstellungen je Schritt sind zugeklappt und zeigen eine
     Zusammenfassung: „Bei Fehler“, „Zeitlimit“, „Wann starten?“, „Menge und
     Doppelte“. Weicht etwas vom Standard ab, zeigt der Schritt ein kleines
     Regler-Symbol.
   - Im Textfeld mit **@** oder „{ }“ einen Wert aus einem früheren Schritt
     einfügen; darunter die Vorschau mit Beispieldaten.
   - Auf den Wegen steht die Bedingung („Kategorie = „Spam““). Ein Klick
     öffnet den Satzbaukasten; Wege lassen sich durch Ziehen umsortieren.
   - „⋯“ am Schritt: Duplizieren, Verschieben, Deaktivieren, Löschen (mit
     „Rückgängig“), in „Bei Fehler absichern“ einpacken. Der Pfeil unter
     einem Wenn-dann-Block klappt ihn ein.
   - Oben „⋯“: von oben nach unten oder von links nach rechts, bequem oder
     kompakt, Übersichtskarte, Textansicht. Strg+K öffnet alle Befehle.
   - „Testen“: Die Schritte laufen auf der Fläche ab, jeder bekommt ein
     Ergebnis; ein Klick darauf zeigt Ein- und Ausgang. Danach wird
     „Einreichen“ zur Hauptaktion. Der Pfeil neben „Testen“ wählt die
     Beispieldaten.
   - Ohne Auswahl zeigt die Seitenleiste den ganzen Ablauf: was noch fehlt,
     Datenklasse, Benachrichtigungen, Laufzeit, feste Werte.
4. **Antrag auf Anschaffung (R4)**: „Einreichen“ zeigt die Risikostufe mit
   Begründung und wer zustimmen muss.
5. **Risikostufen.** Als Adam links „Risikostufen“: Namen und Farben der vier
   Stufen ändern; der Einreichen-Dialog zeigt sie so.
6. **Läufe und Aufgaben** wie in Runde 1: Inhalte je Person voll,
   geschwärzt oder zurückgehalten; Freigaben, Vertretung, erneute Anmeldung.

### Wozu wir Rückmeldung brauchen

- Fühlt sich der Editor jetzt leichter an? Was ist noch sperrig?
- Fehlen Einstellungen, vor allem bei Postfach-Regeln und „Bei Fehler“?
- Passt das Aussehen zum Rest von papaia?
- Reicht die Anordnung (verschieben über „⋯“, umsortieren, einklappen,
  Richtung) und die Notizen am Schritt?

## Nach Runde 5: Handy-Aufgabe und Rechtsgrundlage (Deutsch)

- **Aufgaben auf dem Handy** (`#/mobil`, auch über „Ansicht auf dem Handy“
  unter Aufgaben). Die Liste zeigt nur, was wartet, und hat keinen Knopf zum
  Entscheiden. In der Aufgabe stehen Herkunft, Verlauf, Folgen und der
  Entwurf. „Entscheiden …“ verlangt zuerst eine frische Anmeldung (älter als
  5 Minuten: neu bestätigen), dann die bekannte Rückfrage. Versionen werden
  nur am Arbeitsplatz geprüft (ADR 0071).
- **Freigabeprüfung** zeigt „Zweck und Rechtsgrundlage“ als feste Sätze aus
  den Angaben des Ablaufs: Zweck, Datenklasse, Rechtsgrundlage nach Art. 6
  DSGVO, Aufbewahrung, Einstufung nach KI-Verordnung. Fehlende Angaben sind
  markiert.

- **Wissen nachschlagen v2** (ADR 0072):
  - Thema aus der Wissenslandkarte; die Liste wird mit der eigenen Anmeldung
    geladen, wenn man sie öffnet.
  - Feste Quellen: eine neue Quelle braucht eine neue Freigabe.
  - Der Baustein zeigt, mit wessen Rechten er sucht. In Abläufen, die nicht
    durch eine Person starten (Mail, Zeitplan), warnt er: Die Karte antwortet
    bisher nur mit den Rechten einer Person, der Ablauf lässt sich so nicht
    freigeben.
  - Drei feste Ausgänge: „Gefunden“, „Nichts gefunden“ und „Nicht in der
    Karte“. Was dort passiert, legt die Autorin fest; der Ablauf rät nicht.
