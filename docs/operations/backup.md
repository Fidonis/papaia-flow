# Backup of an installation

Notes for the operator of an installation. The restore paths and their
evidence are in ADR 0022 and ADR 0047; this page lists what a backup must and
must not contain.

## Database

- **Physical backup** (base backup with WAL, volume snapshot of a stopped
  server): UNLOGGED tables are not in WAL, so the custody table of subject
  tokens (`flow_broker.subject_tokens`, ADR 0055) is empty after every
  restore. Nothing else to do.
- **Logical dump**: always with `--no-unlogged-table-data`:

  ```sh
  pg_dump --format=custom --no-unlogged-table-data --file=flow.dump flow
  ```

  Without the option, `pg_dump` writes the sealed subject tokens into the dump
  (SE-39 b requires that they are excluded from backups). They are useless
  without the master key of the secret store, but they must not be there.
  The same option leaves out the sessions of the console
  (`flow_api.console_state`, ADR 0178): a restore never brings back a session
  that ended, and persons sign in again after it.

## Keys outside the database

- The master keys of the secret store (ADR 0051) belong to the restore point
  (OP-19); keep them apart from the database dump.
- The keys of the certificate authorities (OP-114) and the deletion keys
  (OP-110) do **not** belong to the restore point.
- The signing key of the context assertion and the client key of `flow` at
  the IdP (ADR 0056) are created again when missing; a restore without them
  only means a new public key for the providers and the IdP client.

## After a restore

`flow-control` holds the installation after it detects a restore (ADR 0047).
Release the hold with `flow-restore release` once the block protocol has been
applied again.

With a collector of traces, or if the backup knows a mode or a debug of traces, the
traces are off after a restore, and every debug of a workflow has ended (ADR 0241):
the database does not know what was switched off
since the backup. Switch off again the workflows that were switched off since
then, and only after that set *Einstellungen › Telemetrie* to "Qualität".

## In the stack (add-on)

The core takes the backup and runs the restore; the manifest names what each
volume holds (ADR 0160). After `papaia-ctl restore`, Flow applies its erasure
journal again and ends the delegations of the restore point before it starts;
the hold above does not occur, because the block protocol is restored with
the database.

### Für den Betrieb (deutsch)

- **Sicherung:** `papaia-ctl backup` sichert Datenbank, Schlüsselring,
  Zertifizierungsstelle, Dateiablage und Föderations-Ausgang von Flow. Der
  Vollmachtsschlüssel (`flow-delegation-key`) und die lokale Kopie des
  Löschjournals (`papaia-erasure`) werden nie gesichert. Die Liste steht im
  Manifest unter `volumes:`.
- **Löschjournal:** Jede Löschung in Flow und jeder Entzug einer Vollmacht
  steht als Zeile ohne Inhalt in `erasure-journal/papaia-flow.jsonl` am
  Sicherungsziel des Kerns. Der Kern legt die Datei an und bindet sie nur in
  `flow-lifecycle` (und `flow-api`) ein; `flow-lifecycle` läuft unter dem
  Konto, dem die Konfiguration des Kerns gehört, und schreibt die Zeilen für
  flow-control (ADR 0182).
- **Wiederherstellung:** `papaia-ctl restore` genügt. Vor dem ersten Start
  spielt Flow das Löschjournal ein (`erasure-replay`), löscht die Laufdaten,
  deren Aufbewahrungsfrist seit der Sicherung abgelaufen ist, samt Ereignissen
  und Dateien, und macht die Vollmachten aus der Sicherung ungültig
  (`post-restore`). Die Telemetrie ist danach ausgeschaltet und jedes Debug
  beendet, weil die Datenbank nicht weiß, was seit der Sicherung ausgeschaltet
  wurde. Zuerst die Abläufe wieder ausschalten, die seitdem ausgeschaltet
  wurden, dann unter „Einstellungen“ die Telemetrie auf „Qualität“ stellen. Wurde
  die Telemetrie nie genutzt, bleibt alles, wie es war. Schlägt ein Schritt fehl, bleibt Flow aus; der nächste
  Start wiederholt ihn.
- **Ohne Löschjournal am Sicherungsziel** (Profil `lifecycle` des Kerns aus,
  Vorgabe) spielt Flow die lokale Kopie ein (Volume `papaia-erasure`). Ein
  einfaches `restore` lässt das Volume stehen: gelöschte Läufe und
  Benachrichtigungen bleiben gelöscht. `rollback` und
  `restore --restart-clean` löschen es. Fehlt die Kopie oder reicht sie nicht
  bis zum Sicherungspunkt, startet Flow trotzdem und `papaia-ctl` warnt:
  Löschungen in Flow seit der Sicherung sind dann zu wiederholen.
  Bei einer beschädigten Kopie bleibt Flow aus, bis sie ersetzt oder mit
  `papaia-ctl addon run papaia-flow journal-set-aside` beiseitegelegt ist
  (README des Add-ons, „Restore“).
- **Nach der Wiederherstellung:** Läufe, die im Namen einer Person laufen,
  stehen auf „angehalten“ mit `identity_revoked`. Erteilt die Person die
  Vollmacht neu, laufen sie weiter und lassen sich entscheiden. Läufe von
  Dienstkonten laufen ohne Unterbrechung weiter. Eine Handlung des Betreibers
  in Flow ist nicht nötig.
