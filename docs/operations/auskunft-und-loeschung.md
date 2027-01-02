# Auskunft und Löschung

Für die Person, die in Ihrer Firma den Datenschutz betreut. Hier steht, wie Sie aus papaia Flow
herausgeben oder löschen, was es über eine Person hat. English: [Access and erasure](access-and-erasure.md).

Diese Seite ist auch gemeint, wenn die Anleitung der papaia-Plattform zu `papaia-ctl person export` und
`person erase` auf „die eigenen Mittel“ des Add-ons verweist: papaia Flow beantwortet diese Befehle noch
nicht selbst. Deshalb endet ein Antrag dort „teilweise“, auch wenn Sie hier alles gelöscht haben.

## Was Sie brauchen

- **Sie sind in papaia Flow als Datenschutzbeauftragte benannt.** Nur diese Person darf die Befehle benutzen,
  auch keine Administration. Benennen kann Sie jemand mit der Rolle „Verwalten“ für den obersten Ordner:
  `flow access designate dpo KENNUNG /`
- Eine Rolle von papaia Flow, zum Beispiel `flow-member`, damit Sie sich anmelden können.
- **Die Kennung der betroffenen Person** aus dem Anmeldedienst, nicht ihren Benutzernamen. Auf der Plattform zeigt
  sie `papaia-ctl person find --name=<Benutzername>` in der Spalte `sub`, auch bei einem gelöschten Konto.
- Ein Aktenzeichen für den Vorgang, zum Beispiel `DSAR-2027-004`. Schreiben Sie keinen Namen hinein.

Legen Sie den Befehl `flow` bereit und melden Sie sich an:
[Ein Add-on anbinden, Abschnitte 1 und 2](add-on-anbinden.md#1-den-befehl-bereitlegen).

Jeder der beiden Befehle legt zuerst eine Anfrage an. So ist festgehalten, wer wann wonach gesehen hat.

## Auskunft geben

Dieser Befehl steht für sich, ohne den bereitgelegten `flow`. So landen nur die Daten in der Datei:

```sh
(umask 077; docker exec -e LANG=de -e "FLOW_CONFIG_DIR=/tmp/flow-cli/$(id -un)" \
  papaia-flow-flow-api-1 flow person export KENNUNG \
  --reference DSAR-2027-004 --out - > auskunft.json)
```

Auf dem Bildschirm steht, was gefunden wurde. **Die Datei enthält alle Inhalte im Klartext**, auch die Inhalte der
Läufe. Darin können andere Menschen vorkommen: Sehen Sie sie durch, bevor Sie sie herausgeben. Löschen Sie die
Datei danach.

**Läufe, die nicht von Hand gestartet wurden.** Manche Abläufe laufen unter dem Konto einer Person, aber ein Ereignis oder
ein Zeitplan startet sie, zum Beispiel eine Nachricht an ein gemeinsames Postfach. Was darin steht, kann von anderen
Menschen kommen. In der Datei stehen diese Läufe für sich, unter `event_runs`, und der Befehl nennt ihre Nummern. Prüfen Sie
jeden und nehmen Sie heraus, was nicht zu der Person gehört. Dazu zählen auch solche Läufe, die die Person wiederholt hat,
Läufe eines Fehler-Workflows und Läufe, bei denen sich nicht mehr sagen lässt, wie sie begonnen haben.

Hat die Person einen Lauf wiederholt, den jemand anderes von Hand gestartet hat, zählt er als ihr eigener. Auch darin können
Daten anderer stehen.

Kommt die Person auch ohne Konto vor, zum Beispiel als Kundin mit ihrer Mailadresse, suchen Sie danach mit:
`--identifier anna@example.org`. Sie können mehrere Werte angeben. Gefunden wird nur der genaue Wert als ganzes
Feld, nicht ein Name mitten in einem Satz.

## Löschen

1. **Sperren Sie zuerst das Konto im Anmeldedienst.** Löschen Sie es noch nicht, wenn Sie danach
   `papaia-ctl person erase` benutzen. Ist das Konto noch aktiv, holt der nächste Abgleich den Namen zurück, bis es
   gesperrt ist.
2. Rufen Sie auf:

   ```sh
   flow person erase KENNUNG --reference DSAR-2027-004
   ```

3. Der Befehl zeigt die Person, was papaia Flow über sie hat und jeden Lauf und jeden gemerkten Wert, den er löschen
   wird, und welche Läufe unter ihrem Konto er nicht mitnimmt. Bis hier ist nichts gelöscht. Steht dort „Unter dieser Kennung hat papaia Flow nichts“, haben Sie vielleicht den
   Benutzernamen statt der Kennung eingegeben.
4. Stimmt die Person, geben Sie ihren Benutzernamen oder ihre Kennung ein. Jede andere Eingabe bricht ab.
5. Lesen Sie am Ende, was noch zu tun ist und was bleibt.

| Steht unter „Das ist noch zu tun“ | Was Sie tun |
| --- | --- |
| Läufe sind nicht beendet | Lassen Sie sie abbrechen (`flow run cancel NUMMER --reason "Löschung"`, mit dem Recht dazu) oder warten Sie ihr Ende ab. Dann den Befehl noch einmal aufrufen |
| Läufe unter ihrem Konto, die ein Ereignis oder ein Zeitplan gestartet hat | Ansehen und entscheiden: Darin können Nachrichten und Daten anderer Menschen stehen. Einzelne löschen Sie mit `--run NUMMER`, alle mit `--event-runs`. Tun Sie nichts, geht der Inhalt von selbst; der Befehl nennt die Frist |
| Läufe anderer, in denen die Person vorkommt | Ansehen und entscheiden. Einzelne löschen Sie mit `--run NUMMER`. Das geht nur für Läufe, die die Suche gefunden hat |
| Gemerkte Werte von Abläufen, in denen die Person vorkommt | Ansehen und entscheiden. Einzelne löschen Sie mit `--state ABLAUF SCHLÜSSEL` |
| Das Konto ist noch aktiv | Im Anmeldedienst sperren |
| In einem Ordner ist keine andere Person namentlich mit der Rolle „Verwalten“ eingetragen | Jemandem die Rolle geben, wenn sich sonst niemand kümmert. Die Löschung wartet darauf nicht: Das Recht der Person geht vor |

Sie können den Befehl beliebig oft wiederholen. Steht nichts mehr unter „Das ist noch zu tun“, ist papaia Flow fertig.

## Was gelöscht wird

- der Inhalt aller beendeten Läufe, die die Person von Hand gestartet hat, mit ihren Teil- und Unterläufen und Dateien der Läufe
- ihre Benachrichtigungen, Einstellungen und die Mailadresse
- ihre ungespeicherten Entwürfe
- ihre Anfragen nach Abläufen
- ihr Name und ihre Begründung an Anfragen nach Debug der Telemetrie
- die Traces dieser Läufe im Telemetrie-Add-on. Flow meldet die Löschung im Hintergrund und versucht es erneut,
  solange das Add-on nicht erreichbar ist; *Einstellungen > Telemetrie* zeigt, wie viele noch offen sind. Dafür ist das
  Geheimnis `PAPAIA_FLOW_DELETIONS_SECRET` nötig
- was Abläufe sich unter ihrer Kennung oder einem Wert aus `--identifier` von Lauf zu Lauf merken
- Benutzername und Anzeigename im Verzeichnis. Die Kennung bleibt dort, damit eine alte Anmeldung gesperrt bleibt.
  Dasselbe geschieht von selbst, wenn ein Konto im Anmeldedienst gelöscht ist, mit dem zweiten Abgleich danach.
  Verschwinden mehr Konten auf einmal, als übrig bleiben, behält papaia Flow deren Namen noch sieben Tage und warnt im
  Protokoll: Vielleicht hat der Anmeldedienst nur nicht alle genannt
- in Nachweisen über Freigaben die Kennung: Dort steht danach ein Pseudonym, außer eine Aufbewahrungspflicht läuft noch

## Was bleibt

| Was | Wie lange |
| --- | --- |
| Die Kennung in der Prüfkette und bei dem, was die Person gebaut, eingereicht oder freigegeben hat | ohne Frist, als Nachweis |
| Ihre Rechte und Vertretungen mit der Kennung | bis sie jemand entzieht, danach als Nachweis |
| Zeilen im Zugriffsprotokoll, nur mit Pseudonym | 90 Tage |
| Dass es einen Lauf gab, ohne Inhalt und ohne Person | 90 Tage, wenn nicht anders eingestellt |
| Diese Anfrage mit Kennung und Aktenzeichen | 3 Jahre |
| Gründe, die jemand beim Abbrechen oder Freigeben eingetippt hat | mit dem Protokoll. Ein Name darin wird nicht gefunden |

## Was der Befehl nicht erreicht

- **Dateien in verbundenen Ordnern** und Daten in anderen Systemen, an die ein Ablauf etwas geschickt hat, auch
  verschickte Mails. Löschen Sie dort selbst.
- **Sicherungen.** Was vor der Löschung gesichert wurde, steht darin, bis die Sicherung nach Ihrer Frist gelöscht ist.
  Spielt jemand sie auf der Plattform zurück, löscht papaia Flow dasselbe noch einmal. Das gilt nur, wenn die Plattform
  ein Löschjournal führt (Profil `lifecycle`). Ohne das: nach dem Zurückspielen den Befehl noch einmal aufrufen.
- **Der Text der Abläufe selbst.** Hat jemand einen Namen in einen Ablauf geschrieben, steht er dort weiter.
- **Andere Teile der Plattform**, zum Beispiel den Chat. Dafür ist `papaia-ctl person erase` da.

## Für Skripte

Ohne Terminal antworten beide Befehle mit JSON. `person erase` braucht dann `--confirm KENNUNG`.

| Ende | Bedeutung |
| --- | --- |
| 0 | fertig. Was nach Regel bleibt, steht trotzdem in der Antwort |
| 1 | abgelehnt, oder papaia Flow hat nichts zu dieser Kennung |
| 2 | falsch aufgerufen oder nicht bestätigt. Nichts gelöscht |
| 3 | papaia Flow ist nicht erreichbar. Brach es mitten in einer Löschung ab: noch einmal aufrufen |
| 4 | erledigt, aber es ist noch etwas zu tun (`"todo": true` in der Antwort) |
