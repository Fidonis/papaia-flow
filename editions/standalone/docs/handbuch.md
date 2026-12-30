# papaia Flow standalone – Betriebshandbuch

> **Experimentell.** Die Standalone-Edition ist in diesem Release
> experimentell: Sie liegt zur Erprobung bei und ist von der Release-Abnahme
> nicht erfasst. Der unterstützte Weg ist Flow als Add-on der
> papaia-Plattform.

Dieses Handbuch beschreibt Installation, Anmeldung, TLS-Rand, Rauchtest,
Sicherung, Wiederherstellung, Upgrade und Deinstallation der
Standalone-Lieferung von papaia Flow. Die Lieferung läuft ohne die
papaia-Plattform: Sie bringt ihre eigene Datenbank und ihren eigenen
TLS-Rand mit. Für die Anmeldung gibt es zwei Wege: den mitgelieferten
Anmeldedienst (Weg a) oder einen vorhandenen OIDC-Anbieter des Betreibers
(Weg b).

## Voraussetzungen

| Punkt | Wert |
|---|---|
| Betriebssystem | Linux, x86-64 |
| Software | Docker Engine und Docker Compose v2, sonst nichts |
| Maschinengröße (mit mitgeliefertem Anmeldedienst) | 4 vCPU, 8 GB Arbeitsspeicher |
| Maschinengröße (mit externem OIDC-Anbieter) | 2 vCPU, 4 GB Arbeitsspeicher |
| Netz | DNS-Name oder feste Adresse; Ports 443 und 80 frei; Ausgang zur Image-Registry, bei Weg b zusätzlich zur Adresse des Anbieters |

Die Größen sind die, auf denen die Abnahme gefahren wird.

## Aufbau des Verzeichnisses

| Pfad | Inhalt |
|---|---|
| `flowctl` | das Befehlswerkzeug der Lieferung |
| `docker-compose.yml` | die Dienste der Lieferung |
| `.env.example` | Vorlage der Einstellungen |
| `config/install.env` | Einstellungen dieser Installation (von `flowctl install` angelegt) |
| `config/compose.override.yml` | eigene Anpassungen, zum Beispiel Subnetze (optional, vom Betreiber angelegt) |
| `config/tls/` | Zertifikat und Schlüssel des Betreibers für den TLS-Rand (optional, siehe „TLS-Rand“) |
| `config/trust/issuer-ca.pem` | Zertifizierungsstelle eines externen Anbieters (nur Weg b mit `--issuer-ca`) |
| `secrets/secrets.env` | Geheimnisse dieser Installation, nur für den Besitzer lesbar (0600) |
| `secrets/model-gateway/` | Schlüssel und CA-Datei des Modell-Gateways (0600; leer, solange keines eingetragen ist) |
| `logs/` | Protokolle der Befehle; `logs/operations.jsonl` führt jede Sicherung, Wiederherstellung und jedes Upgrade mit Zeit und Ergebnis |
| `backups/` | Sicherungsarchive mit Prüfsummendatei, nur für den Besitzer lesbar (0700) |
| `config/delivery/` | Kopie der Lieferung, die gerade läuft (Rückweg beim Upgrade) |
| `upgrade-notes.txt` | inkompatible Änderungen je Version |
| `acceptance/` | Abnahme SA-01 bis SA-13 (`sa_run.py`, `sa-lima.sh`; siehe „Abnahme“) |

## Installation

```bash
./flowctl install --host flow.example.com
```

Angaben:

| Angabe | Bedeutung | Vorgabe |
|---|---|---|
| `--host NAME` | öffentlicher DNS-Name oder Adresse der Maschine | Pflicht beim ersten Lauf |
| `--port N` | Port des TLS-Rands | 443 |
| `--http-port N` | Port, der `http://` auf `https://` weiterleitet; `0` veröffentlicht keinen | 80 bei Port 443, sonst keiner |
| `--idp=bundled` oder `--idp=external` | Weg der Anmeldung (siehe „Anmeldung“) | `bundled` |
| `--admin NAME` | erste Verwaltungsperson | `flow-admin` (Weg a); Pflicht bei Weg b |
| `--project NAME` | Name der Installation bei Docker | `papaia-flow` |

Der Befehl prüft zuerst und ändert bis dahin nichts:

- Docker Engine und Docker Compose v2 sind vorhanden und antworten.
- Es gibt keine Reste einer früheren Installation (Container, Netze, Volumes
  des Projekts ohne zugehörige Geheimnisse). Reste werden aufgelistet;
  entfernen mit `./flowctl uninstall --purge`.
- Die Ports des TLS-Rands sind frei.
- Bei Weg b: Der Anbieter ist unter der angegebenen Aussteller-Adresse
  erreichbar und nennt genau diese Adresse (siehe „Anmeldung“).

Schlägt eine Prüfung fehl, endet der Befehl mit Rückgabewert 3 und einer
Meldung im Klartext; kein Dienst wurde gestartet und nichts wurde angelegt.

Danach legt er die Einstellungen und die Geheimnisse an, startet Datenbank
und Schlüsselerzeugung, bei Weg a den Anmeldedienst samt Einrichtung, und
startet die übrigen Dienste. Am Ende nennt er die Adresse der Installation.

Geheimnisse werden zufällig erzeugt, nur in `secrets/secrets.env`
gespeichert und nie ausgegeben, auch nicht im Protokoll. Es gibt kein
Standardkennwort.

Der Befehl darf beliebig oft wiederholt werden: Er ändert weder Geheimnisse
noch Einstellungen. Andere Werte für `--host`, `--port`, `--http-port` oder
`--project` als die gespeicherten lehnt er ab; Weg der Anmeldung, Aussteller
und Verwaltungsperson einer bestehenden Installation ändert er nicht.

### Einstellungen vor dem ersten Lauf ändern

Wer Werte der Vorlage ändern will (zum Beispiel die Zeitzone), kopiert
`.env.example` vor dem ersten Lauf nach `config/install.env`, passt die
Zeilen an und ruft danach `./flowctl install` ohne `--host` auf; die Zeilen
`FLOW_PUBLIC_HOST`, `FLOW_HTTPS_PORT`, `FLOW_PUBLIC_URL`, `FLOW_OIDC_ISSUER`
und `FLOW_INSTALLATION_ID` müssen dann ausgefüllt sein.

## Anmeldung

### Weg a: mitgelieferter Anmeldedienst

```bash
./flowctl install --host flow.example.com --admin erika.muster
```

Der Installer richtet den Anmeldedienst ein und legt genau eine
Verwaltungsperson für Flow an: die mit `--admin` genannte (ohne Angabe
`flow-admin`). Ihr erstes Kennwort ist ein Zufallswert; es steht als
`FLOW_ADMIN_INITIAL_PASSWORD` in `secrets/secrets.env`, wird nie ausgegeben
und muss bei der ersten Anmeldung geändert werden. Diese Person erhält die
Rolle `flow-admin` und ist Eigentümerin des Wurzelordners `/`. Weitere
Personen legt der Betreiber mit `./flowctl persons` an (Abschnitt
[Personen und Rollen](#personen-und-rollen)). Es gibt kein
Standardkennwort: Anmeldungen mit `admin/admin` und ähnlichen Paaren werden
abgelehnt; der Rauchtest prüft das.

Die Verwaltung des Anmeldedienstes selbst ist von außen nicht erreichbar.
Ihr Konto `flow-install` hat ein zufälliges Kennwort
(`FLOW_IDP_ADMIN_PASSWORD`) und wird nur vom Installer benutzt.

Die Konsole ist nach der Installation unter `FLOW_PUBLIC_URL` erreichbar,
ohne weiteren Schritt: Der Installer legt den Client `flow-console` mit
PKCE (`S256`) und Schlüsselanmeldung (`private_key_jwt`, kein Client-Geheimnis)
an und trägt die Adressen der Installation ein (Rücksprung
`<FLOW_PUBLIC_URL>/auth/callback`, Abmeldung `<FLOW_PUBLIC_URL>/` und
`<FLOW_PUBLIC_URL>/auth/backchannel-logout`). Den Schlüssel erzeugt
`flow-pki-init` einmal; nur `flow-api` liest ihn.

### Verzeichnis des mitgelieferten Anmeldedienstes

Flow kennt die Personen der Installation aus seinem Verzeichnis. Die
Steuerung (`flow-control`) gleicht es beim Start und dann alle
`FLOW_DIRECTORY_SYNC_S` Sekunden (300) mit dem Anmeldedienst ab: Sie holt
mit ihrem eigenen Client `flow-directory` (Schlüsselanmeldung, kein
Geheimnis) ein Token und liest die Personen über die Verwaltungsschnittstelle
des Anmeldedienstes im inneren Netz
(`FLOW_IDP_ADMIN_BASE=https://flow-idp:8443/idp/admin/realms/flow`). Nur aktive
Personen des Verzeichnisses können Vertretung eines schreibenden Ablaufs
sein; Gruppen und Rollen aus dem Verzeichnis gelten ebenfalls erst nach dem
Abgleich.

Der Client `flow-directory` darf nur Personen lesen
(`realm-management/view-users`, ohne vollen Geltungsbereich, ohne weitere
Rolle). Damit die Verwaltungsschnittstelle sein Token annimmt, erhält er
zusätzlich den Geltungsbereich `kc-admin-api` des Anmeldedienstes: Er setzt
nur die Zielgruppe `<FLOW_PUBLIC_URL>/idp/admin/realms/flow` in das Token und
gibt kein Recht. Ohne ihn lehnt Keycloak 26.8 jeden Abruf mit 401 ab, das
Verzeichnis bleibt leer und jede Freigabe eines schreibenden Ablaufs scheitert
mit `FLOW-DEPUTY-REQUIRED`. Installation und `flowctl upgrade` richten ihn
ein; eine ältere Installation erhält ihn mit dem nächsten Upgrade.

Die Adresseinstellungen des Anmeldedienstes bleiben, wie sie sind:
`KC_HOSTNAME` ist die öffentliche Adresse (`<FLOW_PUBLIC_URL>/idp`), damit
jedes Token diese Adresse als Aussteller trägt und flow-api und die Konsole
nur diesen einen Aussteller annehmen; `KC_HOSTNAME_BACKCHANNEL_DYNAMIC`
erlaubt den Diensten, denselben Realm im inneren Netz unter `flow-idp`
anzusprechen. Die Verwaltung des Anmeldedienstes bleibt von außen
geschlossen: Der TLS-Rand antwortet auf `/idp/admin/` und den Realm `master`
mit 404, kein weiterer Port wird veröffentlicht.

Prüfen, ob das Verzeichnis gefüllt ist:

```bash
./flowctl smoke      # Prüfpunkt „Verzeichnis gefüllt“
docker compose -p <Projekt> exec -T flow-control flow-doctor --directory
docker compose -p <Projekt> exec -T flow-control flow-control reconcile-directory
```

`flow-doctor --directory` zählt die aktiven Personen (ohne Prüfpersonen) und
meldet `OK    directory: Verzeichnis gefüllt (n aktive Personen)` oder einen
Fehler mit Rückgabewert 1. `reconcile-directory` gleicht sofort ab und nennt
bei einem Fehlschlag den HTTP-Status und die Adresse der
Verwaltungsschnittstelle, zum Beispiel `directory not reconciled: HTTP 401 from
https://flow-idp:8443/idp/admin/realms/flow`; dieselbe Zeile steht im Protokoll
der Steuerung („directory reconciliation failed: …“). Ein Token erscheint
dort nie. Bei 401 zuerst `./flowctl upgrade` bzw. die Einrichtung des
Anmeldedienstes erneut laufen lassen; `flow-doctor --realm` nennt einen
Client `flow-directory` ohne `kc-admin-api`.

### Weg b: externer OIDC-Anbieter

```bash
./flowctl install --host flow.example.com --idp=external \
    --issuer https://login.example.com/realms/werk --admin <Kennung der Person>
```

| Angabe | Bedeutung | Vorgabe |
|---|---|---|
| `--issuer URL` | Aussteller-Adresse des Anbieters (`https://`) | Pflicht |
| `--admin KENNUNG` | Kennung der ersten Verwaltungsperson, wie sie im Token steht; ohne `--person-claim` die Benutzer-ID von Keycloak (UUID in Kleinbuchstaben), eine andere Form lehnt Flow beim Start ab | Pflicht |
| `--audience NAME` | Empfänger (`aud`), unter dem der Anbieter Token für die Flow-API ausstellt | `flow` |
| `--client-id NAME` | Client, mit dem Flow Token für Schritte holt | `flow-engine` |
| `--roles-claim`, `--groups-claim`, `--person-claim` | Claim-Namen für Rollen, Gruppen und die Kennung der Person (Name oder Pfad mit Punkten) | Claims des mitgelieferten Anmeldedienstes |
| `--issuer-ca DATEI` | Zertifizierungsstelle des Anbieters (PEM, für alle lesbar), wenn sein Zertifikat nicht aus einer öffentlichen stammt | Zertifikatsspeicher des Images |

Der Installer verwaltet diesen Anbieter nicht: Clients, Rollen `flow-*` und
Personen legt der Betreiber dort an. Den öffentlichen Schlüssel, mit dem sich
Flow am Anbieter ausweist, liefert nach der Installation:

```bash
docker exec papaia-flow-flow-control-1 cat /run/flow/idp-client-jwks.json
```

Für die Konsole legt der Betreiber dort den Client `flow-console` an:
Autorisierungscode mit PKCE `S256`, Anmeldung mit signiertem Schlüssel
(`private_key_jwt`, ES256, kein Client-Geheimnis), Rücksprung genau
`<FLOW_PUBLIC_URL>/auth/callback`, Web-Origin `<FLOW_PUBLIC_URL>`,
Abmeldung `<FLOW_PUBLIC_URL>/` und Back-Channel-Abmeldung
`<FLOW_PUBLIC_URL>/auth/backchannel-logout`. Den öffentlichen Schlüssel
dieses Clients liefert:

```bash
docker exec papaia-flow-flow-control-1 cat /run/flow/flow-console-jwks.json
```

Autorisierungs- und Abmeldeendpunkt liest `flow-api` aus dem
Discovery-Dokument.

Für die Vollmacht `flow.run` (Seite „Vollmacht für Ihre Abläufe“) und den
Probelauf braucht der Client `flow-engine` zusätzlich den Autorisierungscode
mit PKCE `S256`, die Rücksprünge genau
`<FLOW_PUBLIC_URL>/auth/delegation/callback` und
`<FLOW_PUBLIC_URL>/auth/test-run/callback` und den optionalen Scope
`offline_access`. Der Probelauf meldet die Person dort ohne Anmeldeseite an
(`prompt=none`); ohne den zweiten Rücksprung startet kein Probelauf. Liegt der Autorisierungsendpunkt des
Anbieters nicht unter `<Aussteller>/protocol/openid-connect/auth`, nennt
ihn die Zeile `FLOW_CONSOLE_AUTHORIZE_URL` in `config/install.env`. Beim
mitgelieferten Anmeldedienst (Weg a) richtet `flowctl install` all das ein.

**Schritte beim Anbieter, vollständig.** Bei Weg b macht der Betreiber beim
Anbieter genau diese Schritte (Begriffe von Keycloak in Klammern):

1. **Clients mit den öffentlichen Schlüsseln der Installation.** `flow-console`
   und `flow-engine` wie oben beschrieben, dazu die Audience `flow` (Option
   `--audience`). Bei einem Keycloak-Realm richtet das Werkzeug des Images
   all das ein, ohne Client-Geheimnis; es braucht ein Zugriffstoken eines
   Realm-Administrators in einer Datei (`token`), die Vorlage
   `idp/idp-setup.toml` mit dem Namen des Realms und, wenn das Zertifikat des
   Anbieters nicht aus einer öffentlichen Stelle stammt, dessen CA
   (`ca.pem`), alle drei im Verzeichnis `ARBEIT`:

   ```bash
   docker run --rm --network host \
       --mount type=volume,src=papaia-flow_flow-pki,dst=/run/flow,readonly,volume-subpath=control \
       -v ARBEIT:/run/setup:ro -e SSL_CERT_FILE=/run/setup/ca.pem \
       --entrypoint flow-idp <PAPAIA_FLOW_IMAGE> setup --config /run/setup/idp-setup.toml \
       --keys-dir /run/flow --idp https://login.example.com \
       --admin-token-file /run/setup/token --console-url <FLOW_PUBLIC_URL>
   ```

   Es legt die Clients ohne vollen Scope an (`fullScopeAllowed: false`) und
   gibt `flow-console` die Client-Scopes `person-id` (Claim `person_id` mit
   der Kennung der Person) und `flow-groups` (Schritt 3).
2. **Rollen in den Token.** Weil die Clients keinen vollen Scope haben, ordnet
   der Betreiber die Realm-Rollen `flow-*`, die Personen in Flow haben, den
   Clients `flow-console` und `flow-engine` zu (Client, „Dedicated scope“,
   „Scope“, Rollen zuweisen) und `offline_access` dem Client `flow-engine`.
   Ohne diese Zuordnung trägt kein Token eine Rolle, und Flow lehnt jede
   Person mit „keine Flow-Rolle“ ab.
3. **Gruppen-Claim.** Die Gruppen einer Person stehen im Zugriffstoken im
   Claim `kc_groups` (oder dem mit `--groups-claim` genannten), **mit vollem
   Pfad** (`/flow-check`, nicht `flow-check`): ein Gruppen-Mapper („Group
   Membership“, „Full group path“ an, „Add to access token“ an). Das
   Werkzeug aus Schritt 1 legt ihn im Client-Scope `flow-groups` an. Eine
   Freigabe für eine Gruppe erreicht eine Person nur, wenn ihr signiertes
   Token die Gruppe nennt; ohne Gruppen-Claim bliebe ihre Aufgabenliste leer.
4. **Prüfgruppe und Prüfkonten.** Die Gruppe `flow-check` mit genau den
   drei Prüfkonten als Mitgliedern, ohne Rolle, jedes mit vollständigem
   Profil (E-Mail, Vor- und Nachname; Abschnitt Prüfkonten).
5. **Prüfkonten eintragen:** `./flowctl check-accounts --file DATEI`. Der
   Befehl meldet jedes Konto einmal an und bricht mit einer Meldung im
   Klartext ab, wenn das Token die Gruppe `/flow-check` nicht nennt
   (Schritte 3 und 4).

Mit dem Schlüssel der Vollmachten, den die Einzelauslieferung immer
mitbringt, darf ein Ablauf, der als die aufrufende Person läuft
(`run_as: caller`, etwa nach einem Webhook mit Personen-Token), auf eine
Freigabe, eine Frist oder ein Signal warten. Jeder Schritt danach löst die
Vollmacht `flow.run` dieser Person neu ein; fehlt sie, ist sie abgelaufen
oder widerrufen, läuft kein weiterer Schritt, und nie springt ein Dienstkonto
ein. Ohne den Schlüssel gilt weiter: Ein solcher Ablauf wartet nicht und
bleibt in Summe bei höchstens zehn Minuten.

Vor jeder Änderung liest der Installer das Discovery-Dokument des Anbieters
(`<Aussteller>/.well-known/openid-configuration`). Er bricht mit einer Meldung
im Klartext ab, wenn

- der Anbieter nicht erreichbar ist oder sein Zertifikat nicht anerkannt wird,
- das Dokument fehlt oder einen anderen Aussteller nennt (falsche
  Aussteller-Adresse),
- Token-Endpunkt oder Schlüssel nicht unter der Adresse des Ausstellers oder
  nicht unter `https://` liegen.

Die Dienste erreichen nur diese eine Adresse des Anbieters, und nur über den
Ausgang `flow-egress`. Rollen und Gruppen kommen mit dem Token: Eine
geänderte Rolle wirkt nach der nächsten Anmeldung der Person.

**Token-Tausch.** Schritte, die als Person gegen ein OIDC-Ziel laufen,
brauchen einen Anbieter mit Token-Tausch nach RFC 8693. Der Installer liest
aus dem Discovery-Dokument, ob der Anbieter ihn anbietet, und hält das als
`FLOW_OIDC_TOKEN_EXCHANGE` (`on` oder `off`) in `config/install.env` fest.
Ohne Token-Tausch lehnt die Prüfung eines Ablaufs einen solchen Schritt im
Klartext ab und nennt die Alternative: eine Verbindung oder ein Dienstkonto.
Kein Lauf wird stattdessen unter einer anderen Identität ausgeführt. Welche
Ziele OIDC-Ziele sind, steht in `FLOW_OIDC_RESOURCES`. Bietet der Anbieter
den Token-Tausch später an, wird die Zeile auf `on` gestellt und
`./flowctl install` wiederholt.

## Personen und Rollen

Flow kennt vier Rollen. Sie heißen in jeder Installation gleich
(Namensregister der Plattform) und werden beim Anmeldedienst vergeben; was
eine Person in einem Ordner darf, legt zusätzlich ihre Ordnerbindung fest.

| Rolle | Was die Person darf |
|---|---|
| `flow-member` | sich an der Konsole anmelden (Startseite, „Mein Bereich“); Rechte an Abläufen gibt diese Rolle allein nicht |
| `flow-author` | Abläufe sehen, entwerfen, ändern, testen, starten und zur Prüfung einreichen, in Ordnern mit Bindung `editor` |
| `flow-reviewer` | eingereichte Abläufe sehen und prüfen, in Ordnern mit Bindung `reviewer` |
| `flow-admin` | die Verwaltungsseiten der Konsole: Ordner, Bindungen, Verbindungen, Not-Aus; in Ordnern, deren Eigentümerin oder Eigentümer die Person ist, alles Weitere |

Eine Person ohne eine dieser Rollen sieht nach der Anmeldung die Seite
„Kein Zugang“ mit der Ansprechstelle; die API antwortet ihr mit 403.

### Weg a: Personen anlegen, ändern und entfernen

Die Verwaltung des mitgelieferten Anmeldedienstes bleibt von außen
geschlossen. Personen verwaltet der Betreiber auf dem Host mit
`./flowctl persons`; die Zugangsdaten des Anmeldedienstes bleiben dabei im
Aktionscontainer `flow-idp-setup`. Die Ordnerbindung schreibt `flow-api` mit
denselben Regeln wie die Konsole. Jede Änderung steht in der Prüfkette als
ein Eintrag `person.added`, `person.changed` oder `person.removed`
(Handelnder `host:flowctl`, Person, Rolle und Bindungen vorher und nachher,
nie ein Kennwort), dazu ein Eintrag `binding.created` oder `binding.revoked`
je geänderter Bindung; alle Einträge eines Aufrufs tragen dieselbe
Korrelationskennung.

```bash
# anlegen: Rolle und, wenn gewünscht, eine Bindung an einen Ordner
./flowctl persons add --user anna.berger --role flow-author --folder /finanzen --binding editor
# ändern: Rolle, Bindung oder beides
./flowctl persons set --user anna.berger --role flow-reviewer --folder /finanzen --binding reviewer
# entfernen: deaktiviert, ohne Rolle und Bindung, Sitzungen beendet
./flowctl persons remove --user anna.berger
# anzeigen: Personen, Rollen, Zustand und Bindungen, nie ein Kennwort
./flowctl persons list
```

- `add` legt die Person mit einem zufälligen ersten Kennwort an. Es wird
  genau einmal ausgegeben, steht in keinem Protokoll und muss bei der ersten
  Anmeldung geändert werden. Geben Sie es der Person auf einem sicheren Weg
  weiter. Bei der ersten Anmeldung fragt der Anmeldedienst außerdem E-Mail,
  Vor- und Nachnamen ab, wie bei der ersten Verwaltungsperson. Eine entfernte
  Person wird mit `add` wieder aktiviert und erhält ein neues erstes
  Kennwort.
- `--role` nimmt genau eine der vier Rollen; `--binding` ist `editor` oder
  `reviewer`. Bindungen als Eigentümer, Freigaben und Gruppen vergibt die
  Konsole.
- Der Ordner muss bestehen, und die Bindung muss die Eigentümerregeln
  erfüllen: Jeder gebundene Ordner braucht eine Eigentümerin oder einen
  Eigentümer, ein Ordner mit mehreren Personen zwei verschiedene. Sonst
  bricht der Befehl mit Rückgabewert 3 ab, bevor er etwas ändert. Ordner und
  Eigentümer legt die Verwaltungsperson in der Konsole an.
- `set` mit `--folder` ersetzt die bisherigen Bindungen `editor` und
  `reviewer` der Person; Bindungen als Eigentümer bleiben. Eine Bindung wirkt
  ab der nächsten Anfrage.
- Eine Sitzung trägt die Rolle ihrer Anmeldung. `set` mit `--role` beendet
  deshalb die Sitzungen der Person an der Konsole (bei einer anderen Rolle
  auch am Anmeldedienst); sie meldet sich neu an und hat dann die neue Rolle.
- Die erste Verwaltungsperson der Installation lässt sich nicht entfernen und
  behält `flow-admin`; `set` mit einer anderen Rolle lehnt der Befehl ab.
  Lehnt der Anmeldedienst eine Änderung nach seinen Regeln ab (Person gibt es
  schon oder nicht, erste Verwaltungsperson), nennt der Befehl den Grund und
  endet mit Rückgabewert 3.
- Schlägt nach der Änderung am Anmeldedienst das Schreiben von Bindung und
  Prüfeintrag fehl (etwa weil `flow-api` nicht läuft), endet der Befehl mit
  Rückgabewert 1 und nennt die Rolle davor. `flowctl` merkt sie sich in
  `config/persons-pending/<Benutzername>` (kein Geheimnis). Wiederholen Sie
  den Befehl, sobald `flow-api` wieder läuft: Die Wiederholung schreibt den
  Prüfeintrag mit der Rolle davor, beendet die Sitzungen der Person an der
  Konsole und löscht die Datei. Bindungen, die der erste Versuch schon
  geschrieben hat, findet die Wiederholung vor und schreibt sie nicht noch
  einmal.
- Schlägt bei `add` das Schreiben der Bindung fehl, deaktiviert `flowctl` die
  Person am Anmeldedienst wieder. Sie steht dann als „entfernt“ in der Liste;
  einen Prüfeintrag gibt es dafür nicht, weil in Flow keine Rolle und keine
  Bindung entstanden ist. `add` mit demselben Namen legt sie später neu an.
- Hält eine Person mehr als eine Rolle von Flow (etwa von Hand vergeben, als
  die Verwaltung noch offen war), zeigt `persons list` die Rollen mit Komma
  getrennt. `set --user NAME --role ROLLE` gibt ihr wieder genau eine.
  `flowctl upgrade` ersetzt bei der ersten Verwaltungsperson jede andere
  Rolle von Flow durch `flow-admin`.
- Benutzernamen: Kleinbuchstaben, Ziffern, Punkt, `_` und `-`, höchstens 63
  Zeichen; `flow-check-*` (Prüfpersonen des Rauchtests) und
  `service-account-*` sind vergeben. Ein falscher Aufruf endet mit
  Rückgabewert 2, bevor ein Dienst gefragt wird.

`flowctl install` und `flowctl upgrade` legen die vier Rollen an und geben
der ersten Verwaltungsperson `flow-admin`; eine Installation, die ohne Rollen
entstanden ist, erhält sie mit dem nächsten Upgrade ohne Schritt von Hand.
Der Rauchtest prüft das im Prüfpunkt „Rollen von Flow im Anmeldedienst
vorhanden“ und nennt eine fehlende Rolle beim Namen.

### Wer eine Freigabe entscheidet

Ein Freigabeschritt nennt als Entscheidende Personen (`persons`), Gruppen
(`groups`) oder Rollen (`roles`); in der Konsole heißen die drei Arten
„Person“, „Gruppe“ und „Rolle“. Eine Rolle ist eine der vier Rollen von Flow
(`flow-member`, `flow-author`, `flow-reviewer`, `flow-admin`), eine Gruppe
eine Gruppe des Verzeichnisses (voller Pfad wie `/vertrieb/innendienst` oder
nur der letzte Teil `innendienst`). Eine Rolle trifft nie eine Gruppe
gleichen Namens und umgekehrt.

- **Weg a:** Die Rollen einer Person kommen aus dem Verzeichnis, das der
  Abgleich aus dem mitgelieferten Anmeldedienst füllt. `flowctl persons add`,
  `set` und `remove` gleichen das Verzeichnis sofort ab: Eine neue Rolle
  erreicht die Person mit der nächsten Freigabe, eine entzogene Rolle nimmt
  ihr die offenen Freigaben der Rolle sofort. Lässt sich das Verzeichnis
  nicht sofort abgleichen, sagt der Befehl das; die Änderung gilt dann
  spätestens nach dem nächsten Abgleich des Verzeichnisses (höchstens 15
  Minuten). Der Befehl endet trotzdem mit Rückgabewert 0, die Person ist
  geändert.
- **Weg b:** Ohne Verzeichnis entscheidet das signierte Token: die Rollen im
  Claim der Rollen, die Gruppen im Gruppen-Claim. Eine Änderung beim Anbieter
  gilt mit dem nächsten Token der Person.
- **SCIM:** Das Verzeichnis führt Personen und Gruppen, aber keine Rollen; die
  Rollen nennt das Token. Ein Schritt für eine Rolle ist freigebbar (der
  Editor nennt das als Hinweis), und die Aufgabe steht in der Aufgabenliste
  jeder Person, deren Token die Rolle trägt. Benachrichtigungen erreichen die
  Personen einer Rolle aber nicht namentlich; wo das nötig ist, nennen Sie
  eine Gruppe oder Personen.

Nur die Rollen von Flow bestimmen Entscheidende; andere Rollen des Realms
(etwa die Standardrollen, die jede Person hat) gelten als unbekannt.

**Nach dem Update:** Bisher standen unter `roles` Gruppen. Freigegebene
Abläufe werden nicht umgeschrieben. Ändern Sie in jedem aktiven Ablauf, der
unter `roles` eine Gruppe nannte, den Eintrag auf `groups` und geben Sie ihn
erneut frei.

Wer einen Lauf gestartet hat, entscheidet dessen Freigabe nie, auch nicht mit
`flow-admin`. Beim Einreichen, Freigeben und Aktivieren prüft Flow die
Entscheidenden: Eine unbekannte Rolle sperrt das Einreichen; mit Verzeichnis
auch eine unbekannte Gruppe oder Person und ein Schritt, den keine aktive
Person entscheiden kann. Ohne Verzeichnis nennt der Editor eine unbekannte
Gruppe nur als Hinweis. Verliert eine wartende Freigabe später alle ihre
Personen (entfernt, gesperrt, Rolle entzogen), nennt die Laufansicht das im
Klartext, und wer den Ablauf freigegeben hat und seine Vertretung werden
einmal benachrichtigt.

### Audit-Log

Unter „Verwaltung“ → „Audit-Log“ (`/admin/audit`) liest, wer die Fähigkeit
`audit` hat (`flow-admin`), was Personen und Dienste in Flow getan haben, das
Neueste zuerst. Jede andere Person erhält 403. Das Audit-Log lässt sich nur
lesen; niemand kann einen Eintrag ändern oder löschen.

Eine Zeile nennt die Zeit, die Aktion, die Person oder den Dienst (Name aus
dem Verzeichnis und die Kennung), den Lauf, den Gegenstand, das Ergebnis
und den Grund. Gezeigt werden:

- **Lauf gestartet:** wer den Lauf gestartet hat; ein Lauf, den niemand
  gestartet hat (Zeitplan, Ereignis), nennt sein Dienstkonto. Der Grund ist
  der Weg des Starts (Formular, Von Hand, Webhook, Zeitplan, Ereignis, Modul,
  Assistant, Wiederholung), der Gegenstand die Version des Ablaufs.
- **Freigabe entschieden:** wer über die Freigabe eines Laufs entschieden
  hat, mit der Freigabeaufgabe. Eine abgelehnte Entscheidung (etwa die
  Person, die den Lauf gestartet hat) steht mit „Abgelehnt“ und ihrem Code
  darin. Der Kommentar einer Entscheidung erscheint nie.
- Not-Aus setzen und aufheben, Lauf abbrechen, fortsetzen, Daten eines Laufs
  löschen und die Einschränkung der Verarbeitung, jeweils mit dem Grund, den
  die Person angegeben hat.

Die Filter „Aktion“, „Person oder Dienst“ (Kennung oder Anzeigename,
genau) und „Lauf“ gelten für alle Zeilen. Der Name einer Person wird beim
Lesen aus dem Verzeichnis genommen: Ist die Person entfernt, steht nur ihre
Kennung da. Die Zeilen eines gelöschten Laufs bleiben; eine Entscheidung
über seine Freigabe steht danach ohne Lauf im Audit-Log.

**Nach dem Update:** Läufe, die vor dem Update gestartet wurden, haben keine
Zeile „Lauf gestartet“; Flow schreibt eine solche Zeile nur beim Start und
ergänzt sie nie nachträglich.

Im Stapel der Plattform führt der Manager das Audit-Log; die Seite sagt das
und zeigt keine Zeile.

### Weg b: Rollen beim externen Anbieter

Beim externen Anbieter verwaltet dessen Betreiber Personen und Rollen;
`flowctl persons` lehnt dort ab (Rückgabewert 3) und Flow schreibt nichts in
den fremden Realm. Ordnen Sie dort die Rollen `flow-member`, `flow-author`,
`flow-reviewer` und `flow-admin` den Personen oder Gruppen zu und sorgen Sie
dafür, dass das Token sie im Claim der Rollen trägt (`--roles-claim`). Der
Rauchtest nennt die zuzuordnenden Rollen.

## TLS-Rand

Nur der TLS-Rand (`flow-edge`) veröffentlicht Ports: 443 für `https://` und
80 für die Weiterleitung. Datenbank, API, Steuerung und die Verwaltung des
Anmeldedienstes sind von außen nicht direkt erreichbar. Ein Aufruf über
`http://` wird auf die `https://`-Adresse der Installation weitergeleitet;
über Port 80 wird nichts ausgeliefert. Der Rand spricht TLS 1.2 und 1.3.

Der Rand leitet die Konsole (ihre Seiten unter `/`, die Anmeldung unter
`/auth/`, die Dateien unter `/assets/`), die API (`/api/`), die MCP-Flächen
(`/mcp/`) und `/.well-known/security.txt` an `flow-api` weiter. Die Anmeldung
unter `/auth/` ist je Absenderadresse auf 10 Anfragen je Sekunde begrenzt
(Spitze 20); darüber antwortet der Rand mit `429`. Prüf- und Messadressen
(`/healthz`, `/readyz`, `/metrics`) und andere Adressen unter
`/.well-known/` beantwortet er mit `404`.

Unter `/idp/` gibt der Rand nur frei, was die Anmeldung braucht: beim
mitgelieferten Anmeldedienst (Weg a) den Bereich `flow` (`/idp/realms/flow/`)
und die Dateien der Anmeldeseiten (`/idp/resources/`). Jede andere Adresse
unter `/idp/`, darunter die Verwaltung (`/idp/admin/`) und der Bereich
`master`, beantwortet er mit `404`. Mit einem externen Anbieter (Weg b) gibt
er unter `/idp/` nichts frei.

### Zertifikat aus der eigenen Zertifizierungsstelle

Ohne weiteres Zutun benutzt der TLS-Rand ein Zertifikat aus der eigenen
Zertifizierungsstelle der Installation. Das Wurzelzertifikat lässt sich so
lesen:

```bash
docker exec papaia-flow-flow-edge-1 cat /run/tls/root-ca.pem
```

### Zertifikat des Betreibers

1. Zertifikat mit Kette als `config/tls/tls.crt` und den Schlüssel als
   `config/tls/tls.key` ablegen (PEM, Schlüssel ohne Kennwort).
2. `./flowctl edge-reload` aufrufen.

Der Befehl prüft, ob sich das Paar laden lässt und zusammengehört, und lässt
den Rand das Zertifikat neu lesen. Dabei wird kein Dienst angehalten, keine
Daten werden berührt, und es ist keine Neuinstallation nötig; ein neues
Zertifikat wird auf demselben Weg eingespielt. Passt das Paar nicht, endet
der Befehl mit Rückgabewert 1 und das bisherige Zertifikat bleibt in Kraft.
Werden beide Dateien entfernt, stellt `./flowctl edge-reload` das Zertifikat
aus der eigenen Zertifizierungsstelle wieder her. Der Schlüssel des
Betreibers wird bei `./flowctl uninstall --purge` mit gelöscht.

## Rauchtest

```bash
./flowctl smoke
```

Der Rauchtest hinterlässt außerhalb des Prüfordners nichts außer seinem
Protokoll in `logs/smoke-<Zeit>.jsonl` (und `logs/smoke-<Zeit>.log`). Mit dem
mitgelieferten Anmeldedienst legt er für seinen Lauf drei Prüfpersonen an und
entfernt sie am Ende wieder, auch wenn er fehlschlägt oder abgebrochen wird;
mit einem externen Anbieter meldet er die drei Prüfkonten des Betreibers an
und legt nichts an (Abschnitt [Prüfkonten](#prüfkonten)).

Die fachlichen Prüfpunkte laufen im „Prüfordner“, den die Bibliothek
ausblendet. Dort bleiben der Beispielablauf (Webhook, ein lokaler Schritt,
eine Freigabe), seine Läufe und die abgelehnten Einreichungen als Nachweis.
Ein zweiter Rauchtest verwendet den aktiven Beispielablauf wieder (gleicher
Inhalt, keine neue Version). Personen, Abläufe und Verbindungen zählen
vorher und nachher gleich; der Prüfordner und die Prüfpersonen zählen nicht
mit. Der Beispielablauf ruft keine Adresse außerhalb der Installation auf.

| Prüfpunkt | Bedeutung |
|---|---|
| Dienste bereit | jeder Dienst der Lieferung läuft und meldet sich gesund |
| Bereitschafts-Endpunkte 200 | Steuerung, Eingang, API und Anmeldedienst antworten bereit; bei Weg b ist der Anbieter über den Ausgang erreichbar und nennt den Aussteller |
| TLS-Rand leitet nur die freigegebenen Wege weiter | API und (Weg a) Anmeldeseiten erreichbar, Verwaltung des Anmeldedienstes und Bereitschaftsprüfungen nicht |
| http wird auf https weitergeleitet | ein Aufruf über `http://` wird auf die Adresse der Installation weitergeleitet |
| API ohne Token 401 | ein Aufruf ohne Anmeldung wird abgelehnt |
| Standardkennwörter am Anmeldedienst abgelehnt | nur Weg a: Anmeldungen mit `admin/admin` und ähnlichen Paaren werden abgelehnt |
| Rollen von Flow im Anmeldedienst vorhanden | Weg a: die Rollen `flow-member`, `flow-author`, `flow-reviewer` und `flow-admin` bestehen, die Clients von Flow tragen sie, die erste Verwaltungsperson hat `flow-admin`; eine fehlende Rolle wird genannt. Weg b: nennt die beim Anbieter zuzuordnenden Rollen |
| Verzeichnis gefüllt | nur Weg a: das Verzeichnis von Flow enthält nach dem Abgleich mit dem Anmeldedienst mindestens eine aktive Person (Prüfpersonen zählen nicht); ist es leer, gleicht der Prüfpunkt einmal selbst ab und nennt sonst den Grund (HTTP-Status und Adresse der Verwaltungsschnittstelle) |
| Prüfpersonen angelegt / Prüfkonten eingetragen | Weg a: drei Prüfpersonen mit Zufallskennwörtern angelegt und der Steuerung sofort bekannt (Abgleich des Verzeichnisses); Weg b: die Prüfkonten in `config/check-accounts` sind gültig |
| Anmeldung einer Person über den Code-Weg | jede Prüfperson meldet sich an der Konsole an (Code-Weg mit PKCE `S256`, über den TLS-Rand), ohne weiteren Schritt nach dem Kennwort; verlangt der Anbieter einen, nennt der Prüfpunkt ihn (etwa `VERIFY_PROFILE`) |
| Beispielablauf Webhook → Schritt → Freigabe durch zweite Person → Abschluss | A reicht den Beispielablauf im Prüfordner ein, B prüft ihn, C gibt ihn als Datenverantwortlicher frei, A aktiviert ihn; A erteilt die Vollmacht für die eigenen Abläufe, ruft den Webhook mit der eigenen Anmeldung auf und versucht die Freigabe im eigenen Lauf zuerst; bei eingeschaltetem Vier-Augen-Prinzip entscheidet B sie, sonst entscheidet A sie selbst (Selbstfreigabe), der Lauf endet erfolgreich |
| Webhook ohne Token 401 | der Webhook des Beispielablaufs ohne Anmeldung wird abgelehnt |
| Zeitplan ohne Dienstkonto abgelehnt | ein Ablauf mit Zeitplan ohne Dienstkonto wird bei der Einreichung abgelehnt (`FLOW-SCHEDULE-NO-SA`) |
| Selbstfreigabe abgelehnt | A darf die eigene Einreichung nicht als Datenverantwortliche freigeben (`FLOW-ACCESS-OWN-WORK` bei eingeschaltetem Vier-Augen-Prinzip, sonst `FLOW-RELEASE-NOT-DESIGNATED`, weil A nicht Datenverantwortliche des Prüfordners ist) und die Freigabe im eigenen Lauf nur bei ausgeschaltetem Vier-Augen-Prinzip entscheiden: eingeschaltet `FLOW-APPROVAL-SELF`, ausgeschaltet angenommen und als `selbstfreigabe` markiert |
| Prüfkette verifiziert | `flow-doctor --chain` in der Steuerung meldet die Prüfkette und ihre Anker unversehrt |
| Geheimnisse wie im Vertrag | `flow-doctor --secrets` in der Steuerung findet kein gespeichertes Geheimnis, das der Vertrag seiner Verbindung nicht vorsieht; sonst nennt der Prüfpunkt Verbindung und Name (nie einen Wert) |
| Bestand unverändert | Personen, Abläufe und Verbindungen zählen vor dem ersten und nach dem letzten fachlichen Prüfpunkt gleich (die Zahlen stehen beim Prüfpunkt) |
| Prüfpersonen entfernt | nur Weg a: die Prüfpersonen und ihre Sitzungen sind gelöscht |

Die Anmeldeversuche des letzten Prüfpunkts legen nichts an; sie erscheinen im
Anmeldedienst als abgelehnte Anmeldungen.

Rückgabewert 0 heißt: alle Prüfpunkte bestanden. Bei einem Fehler ist der
Rückgabewert 1; der betroffene Prüfpunkt steht als „nicht bestanden“ in der
Ausgabe und im Protokoll, mit dem Grund (betroffene Dienste, Fehlercode oder
Zahlen, nie ein Kennwort). Prüfpunkte, die einen nicht bestandenen
voraussetzen, stehen als „nicht geprüft“ da und zählen ebenfalls als Fehler:
Ist etwa die Datenbank gestoppt, ist „Dienste bereit“ nicht bestanden, und
Prüfpersonen, Anmeldung, die fachlichen Prüfpunkte und die Prüfkette sind
nicht geprüft. Die Prüfpersonen werden in jedem Fall entfernt.

## Prüfkonten

Die Anmeldung über den Code-Weg und die Freigabe durch eine zweite Person
prüft der Rauchtest mit drei Personen, die nur für ihn bestehen: A reicht ein
und ruft den Webhook auf, B prüft und entscheidet die Freigabe im Lauf, C ist
der benannte Datenverantwortliche des Prüfordners. Der Beispielablauf hat
einen Webhook und damit die Risikostufe H; er braucht eine Prüfung und die
Freigabe des Datenverantwortlichen, die weder der Autor noch die prüfende
Person geben darf. C hat diese eine Benennung, nur im Prüfordner und für
nichts anderes; eine andere Benennung im Prüfordner gibt es nicht. Sie erhalten
nur das Prüfrecht: keine eigene Bindung, keine Freigabe, kein Nutzungsrecht;
Flow zählt sie nicht als Personen. Beim Anmeldedienst haben sie keine Rolle
`flow-*`. Flow gibt ihnen selbst die Rollen zum Bauen, Ausführen und Prüfen
(`flow-user`, `flow-author`, `flow-reviewer`), aber nur im Prüfordner; dort
dürfen sie eine freigegebene Version jeder Risikostufe aktivieren. Eine
Rolle, die der Anmeldedienst ihnen trotzdem gibt, etwa `flow-admin`, zählt in
Flow nicht.

Die Gruppe `flow-check` ist dem Rauchtest vorbehalten. Wer in ihr ist, hat in
Flow nur das Prüfrecht und erscheint nicht in der Personenliste. Nehmen Sie
keine echte Person in diese Gruppe auf. Der Rauchtest löscht nur
`flow-check-1`, `flow-check-2` und `flow-check-3`, keine anderen Mitglieder
der Gruppe.

**Weg a (mitgelieferter Anmeldedienst): nichts zu tun.** Der Rauchtest legt
zu Beginn `flow-check-1` (A), `flow-check-2` (B) und `flow-check-3` (C) in der
Gruppe `flow-check` an,
jede mit einem Kennwort aus 32 zufälligen Zeichen, das für jeden Lauf neu
gezogen wird, und mit einem vollständigen, erfundenen Profil: Vorname
„Check“, Nachname der Benutzername, E-Mail `<benutzername>@check.invalid`
(als bestätigt markiert). Das sind feste Testdaten, keine Daten einer echten
Person; die Endung `.invalid` ist reserviert, an sie geht nie eine Nachricht.
Der Anmeldedienst verlangt von jeder Person E-Mail, Vor- und Nachname; ohne
sie schickte er eine Prüfperson nach dem Kennwort auf seine Profilseite
(`VERIFY_PROFILE`), und die Anmeldung des Rauchtests schlüge fehl. Das
Profil des Realms bleibt dabei unverändert: Echte Personen, die Sie mit
`./flowctl persons add` anlegen, geben E-Mail, Vor- und Nachname weiterhin
bei der ersten Anmeldung an. Im Verzeichnis von Flow ändert das Profil
nichts: Prüfpersonen zählen über die Gruppe `flow-check`, nicht als
Personen, und Flow speichert von ihnen weder Adresse noch Namen. Die Kennwörter stehen nur für die Dauer des Laufs in einer Datei
unter `run/` (Verzeichnis 0700, Datei 0600); sie erscheinen nie in einer
Ausgabe, einem Protokoll oder einer Befehlszeile. Gleich danach gleicht die
Steuerung das Verzeichnis ab (`flow-control reconcile-directory`), damit Flow
die Prüfpersonen kennt, bevor sie handeln. Am Ende löscht der Rauchtest alle
drei Personen samt Sitzungen und die Datei. Hat ein abgebrochener
Lauf eine Prüfperson zurückgelassen, entfernt sie der nächste Rauchtest zu
Beginn; die Steuerung vergisst sie mit dem nächsten Abgleich des Verzeichnisses.

**Weg b (externer Anbieter): drei Prüfkonten einrichten und eintragen.**
Flow kann beim Anbieter keine Personen anlegen. Der Betreiber legt dort drei
Konten an, die sich nur mit Benutzername und Kennwort anmelden: ohne zweiten
Faktor, ohne verlangte Kennwortänderung, ohne zu bestätigende
Nutzungsbedingungen, ohne Rolle `flow-*`. Jedes Konto hat ein vollständiges
Profil, wie es der Anbieter verlangt (bei Keycloak: E-Mail, Vor- und
Nachname, E-Mail als bestätigt), etwa mit erfundenen Testdaten unter der
reservierten Endung `.invalid`; sonst schickt der Anbieter das Konto nach dem
Kennwort auf seine Profilseite, und der Rauchtest endet dort. Jedes Kennwort steht in einer eigenen
Datei des Betreibers (eine Zeile, Rechte 0600). Die Datei der Prüfkonten hat
genau drei Zeilen `benutzer:/pfad/zur/kennwortdatei` und die Rechte 0600, in
der Reihenfolge A, B, C; das dritte Konto ist der Datenverantwortliche des
Prüfordners:

```text
flow-pruefung-1:/root/flow-pruefkonten/pruefung-1.kennwort
flow-pruefung-2:/root/flow-pruefkonten/pruefung-2.kennwort
flow-pruefung-3:/root/flow-pruefkonten/pruefung-3.kennwort
```

```bash
./flowctl check-accounts --file /root/flow-pruefkonten/konten
./flowctl check-accounts            # zeigt die eingetragenen Konten
```

`check-accounts` prüft die Datei und alle drei Kennwortdateien vor jeder
Änderung (falsches Format, andere Rechte oder fremder Besitzer: Rückgabewert
2), legt sie als `config/check-accounts` ab, trägt die drei Benutzernamen als
`FLOW_CHECK_ACCOUNTS` ein und startet die Dienste neu. Die Konten bleiben
beim Anbieter bestehen; der Rauchtest legt nichts an. Verlangt die
Anmeldeseite mehr als Benutzername und Kennwort, endet der Prüfpunkt mit
„Anmeldung verlangt weitere Schritte“ ohne neuen Versuch. Schickt der
Anbieter das Konto nach dem Kennwort zu einem seiner verlangten Schritte,
nennt die Meldung dessen Namen aus einer festen Liste, etwa „Anmeldung
verlangt weitere Schritte (VERIFY_PROFILE)“ für ein unvollständiges Profil
oder `UPDATE_PASSWORD` für eine verlangte Kennwortänderung; nie den Inhalt der
Seite.

Die drei Konten sind beim Anbieter Mitglieder der Gruppe `flow-check`, und
ihr Zugriffstoken nennt die Gruppe mit vollem Pfad im Gruppen-Claim
(Weg b, Schritte 3 und 4): Die Freigabe im Beispielablauf geht an
`/flow-check`. Nennt das Token die Gruppe nicht, lehnt Flow die Aufgaben des
Kontos ab (`FLOW-CHECK-GROUP-MISSING`: Liste, Anzahl, Aufgabe,
Entscheidung), statt eine leere Aufgabenliste zu zeigen.

Nach dem Neustart meldet `check-accounts` jedes Konto einmal an der Konsole
an und stellt mit dieser Sitzung eine Anfrage an Flow. Scheitert das bei einem
Konto (Kennwort abgelehnt, weitere Schritte verlangt, Token ohne die Gruppe
`/flow-check`), nennt der Befehl Konto und Grund im Klartext, stellt die
vorher eingetragenen Konten (oder keine) wieder her und endet mit
Rückgabewert 3: „Die Prüfkonten wurden nicht eingetragen.“ Derselbe Grund
erscheint im Rauchtest beim Prüfpunkt „Anmeldung einer Person über den
Code-Weg“.

Ohne gültige Prüfkonten beginnen `upgrade` und `restore` bei Weg b nicht
(Rückgabewert 3, vor jeder Sicherung und jeder Änderung), denn beide enden mit
dem Rauchtest; so führt ein fehlendes Prüfkonto nie zu einem Rückweg.

## Sicherung

```bash
./flowctl backup --recipient age1...
./flowctl backup --unencrypted
```

Die Sicherung läuft im Betrieb; kein Dienst wird angehalten. Sie schreibt
**ein** Archiv und daneben seine Prüfsumme (SHA-256, Datei
`<Archiv>.sha256`) nach `backups/` oder in das Verzeichnis aus
`--output VERZEICHNIS`. Archiv und Prüfsummendatei gehören zusammen an einen
Ort außerhalb dieser Maschine.

`install`, `backup`, `restore`, `upgrade` und `uninstall` schließen sich
gegenseitig aus: Läuft einer dieser Befehle, endet ein zweiter Aufruf mit
Rückgabewert 3 und nennt den Prozess; `uninstall --purge` entfernt also
nichts unter einer laufenden Sicherung oder einem laufenden Upgrade. Die
Sperre liegt in `logs/.lock`; die Sperre eines Prozesses, den es nicht mehr
gibt, gilt nicht. Grenze: Die Sperre nennt nur die Prozessnummer. Vergibt
das Betriebssystem die Nummer eines abgebrochenen Aufrufs neu, hält die
Sperre, bis jener fremde Prozess endet; läuft dann sicher kein `flowctl`
mehr, das Verzeichnis `logs/.lock` von Hand entfernen.

Der unverschlüsselte Datenbankabzug liegt während der Sicherung in einem
Arbeitsverzeichnis unter `secrets/` (nur für den Besitzer lesbar), nie im
Verzeichnis aus `--output`: Dorthin kommen nur das fertige Archiv und seine
Prüfsumme. Das Arbeitsverzeichnis wird am Ende entfernt, auch wenn der
Befehl durch ein Signal endet; Reste eines hart abgebrochenen Laufs
entfernt die nächste Sicherung.

Im Archiv:

| Teil | Inhalt |
|---|---|
| Datenbankabzug | Abläufe, Läufe, Verbindungen, Prüfkette und der Bestand des mitgelieferten Anmeldedienstes (Personen, Rollen, Sitzungseinstellungen) |
| Schlüsselring und Zertifizierungsstelle | Volume der Schlüssel, einschließlich des Hauptschlüssels des Geheimnisspeichers |
| Dateiablage | Volume der Dateien, dazu Export, Sperrprotokoll, Ausgangsziele und Ausgangskorb |
| Konfiguration | `config/install.env`, `config/compose.override.yml` und `secrets/secrets.env`; der Schlüssel des Modell-Gateways mit dem Schlüsselring (Volume `flow-pki`); soweit vorhanden die CA-Datei des externen Anbieters (`config/trust/issuer-ca.pem`) und Zertifikat und Schlüssel des Betreibers für den TLS-Rand (`config/tls`) |

Nie im Archiv ist der Schlüssel der Vollmachten (Volume
`flow-delegation-key`): Die erteilten Vollmachten liegen nur versiegelt in
der Datenbank, ihr Schlüssel getrennt davon. Vollmachten aus einer Sicherung
gelten deshalb nach einer Wiederherstellung nicht mehr.

Zuerst wird die Datenbank abgezogen, danach werden die Dateien gelesen. Ein
Lauf, der während der Sicherung arbeitet, steht im Archiv mit dem Stand zum
Zeitpunkt des Abzugs.

### Verschlüsselung

Das Archiv enthält alle Schlüssel und Geheimnisse der Installation. Es wird
deshalb an öffentliche Empfängerschlüssel verschlüsselt (Format age,
https://age-encryption.org/v1): entweder je Aufruf mit `--recipient`
(mehrfach möglich) oder dauerhaft mit der Zeile `FLOW_BACKUP_RECIPIENTS` in
`config/install.env` (mehrere Schlüssel durch Leerzeichen getrennt). Ohne
Empfänger bricht der Befehl mit Rückgabewert 3 ab; ein unverschlüsseltes
Archiv schreibt er nur mit `--unencrypted`.

Das Schlüsselpaar wird nicht auf dieser Maschine erzeugt, sondern am
Arbeitsplatz der zuständigen Person mit dem Werkzeug `age-keygen`. Der
öffentliche Schlüssel (`age1...`) kommt in die Einstellungen; die
Identitätsdatei mit dem privaten Schlüssel (`AGE-SECRET-KEY-1...`) bleibt
außerhalb der Maschine und des Sicherungsziels. Empfohlen sind zwei
Empfänger (Betrieb und Notfall). Ein verschlüsseltes Archiv lässt sich auch
mit dem Werkzeug `age` öffnen. Ohne Identitätsdatei ist ein verschlüsseltes
Archiv verloren.

Prüfsumme und Verschlüsselung belegen keine Herkunft. Die Prüfsumme zeigt,
dass ein Archiv unversehrt ist; an einen öffentlichen Schlüssel kann jeder
verschlüsseln. Wer Archiv und Prüfsummendatei ersetzen kann, liefert ein
gültiges Archiv mit eigenen Schlüsseln, Einstellungen und Image-Angaben
(die Einstellungen aus dem Archiv bestimmen, welche Images gestartet
werden). Deshalb: Archive nur aus einer vertrauenswürdigen Ablage
zurückspielen und die Prüfsumme zusätzlich getrennt vom Archiv aufbewahren
(zum Beispiel im Betriebsprotokoll) und vor der Wiederherstellung
vergleichen.

## Wiederherstellung

```bash
./flowctl restore /pfad/flow-backup-0.1.0-20261122T101500Z.tar.gz.age --identity=/pfad/identitaet.txt
```

Wiederhergestellt wird auf einen leeren Stand: auf einer zweiten Maschine
mit entpackter Lieferung **derselben Version** oder nach
`./flowctl uninstall --purge`. Die Prüfsummendatei liegt neben dem Archiv.
Die Identitätsdatei wird nur gelesen und nirgends abgelegt.

Der Befehl liest zuerst das ganze Archiv und schreibt bis dahin nichts. Er
endet mit Rückgabewert 3, wenn

- die Prüfsumme fehlt oder nicht stimmt („Die Prüfsumme des Archivs fehlt
  oder stimmt nicht“),
- Schlüsselring, Zertifizierungsstelle oder Geheimnisse im Archiv fehlen
  („Schlüsselmaterial fehlt“),
- das Archiv verschlüsselt ist und `--identity` fehlt oder nicht passt,
- das Archiv von einer anderen Version stammt als die Lieferung,
- hier bereits eine Installation oder Reste davon bestehen oder ein Port
  des TLS-Rands belegt ist.

Danach spielt er Einstellungen, Geheimnisse, Schlüssel und Dateien zurück,
startet die Datenbank, spielt den Abzug ein, beendet die Vollmachten der
Sicherung (Dienst `flow-lifecycle`, Aktion `post-restore`: neuer Schlüssel
der Vollmachten, jede Vollmacht endet) und startet die Dienste.
Schlägt einer dieser Schritte fehl, entfernt der Befehl alles
Zurückgespielte wieder und endet mit Rückgabewert 1; es bleibt kein halb
wiederhergestellter Stand.

Die Installation behält Adresse und Projektnamen der gesicherten
Installation; der DNS-Name muss auf die neue Maschine zeigen. Eine vorhandene
`config/compose.override.yml` der neuen Maschine bleibt erhalten; fehlt sie,
kommt die Datei aus dem Archiv und wird nach einer fehlgeschlagenen
Wiederherstellung wieder entfernt. Dasselbe gilt für Zertifikat und
Schlüssel des Betreibers in `config/tls`. Der Anmeldeweg (a oder b) ist der
der gesicherten Installation; bei Weg b kommt die CA-Datei des Anbieters
aus dem Archiv, und der mitgelieferte Anmeldedienst wird nicht gestartet.
Danach: `./flowctl smoke`.

Läufe nach einer Wiederherstellung: Ein Lauf eines Dienstkontos, der zum
Zeitpunkt der Sicherung wartete, wartet weiter. Ein unfertiger Lauf, der als Person
handelt, steht auf „angehalten“ mit `identity_revoked`, bis die Person auf
der Seite „Vollmacht für Ihre Abläufe“ eine neue Vollmacht erteilt; danach
läuft er weiter, ohne Zutun des Betriebs. Mustertext an die Personen: „Nach
einer Wiederherstellung von papaia Flow gelten erteilte Vollmachten nicht
mehr. Bitte erteilen Sie Ihre Vollmacht für Abläufe neu; angehaltene Läufe
laufen danach weiter.“ Für einen Schritt, der zum Zeitpunkt der
Sicherung gerade lief, gilt die Regel der Ausführung für einen unbekannten
Ausgang: Ein schreibender Schritt wird nicht von selbst wiederholt, der
Lauf steht auf „Prüfung nötig“.

## Upgrade

```bash
./flowctl upgrade --version=0.3.1
```

Vorher wird die Lieferung der neuen Version über das Verzeichnis der
Installation entpackt; `config/`, `secrets/`, `logs/` und `backups/`
gehören nicht zur Lieferung und bleiben. `--version` muss die Version der entpackten
Lieferung nennen. `./flowctl install` ersetzt keine andere Version, sondern
verweist auf diesen Befehl.

Ablauf:

1. **Versionshinweise.** Jede inkompatible Änderung zwischen der
   installierten und der neuen Version wird ausgegeben, bevor irgendetwas
   geändert wird. Gibt es eine, endet der Befehl mit Rückgabewert 3 und
   läuft erst mit `--yes`.
2. **Migrationsstand und Sicherung.** Der Befehl hält den Migrationsstand
   der Datenbank fest (je Datenbank die Tabellen, in denen Flow und der
   Anmeldedienst ihre angewendeten Migrationen führen). Dann zieht er die
   Sicherung wie bei `./flowctl backup`, mit dem Stand der
   laufenden Version, verschlüsselt an die Empfänger aus
   `FLOW_BACKUP_RECIPIENTS`; ohne Empfänger unverschlüsselt in `backups/`.
   Das Archiv wird sofort einmal vollständig gelesen (Prüfsumme, jeder
   Eintrag), ein verschlüsseltes mit der Datei aus `--identity`. Lässt es
   sich nicht öffnen, etwa weil die Identitätsdatei nicht zu den Empfängern
   passt, endet der Befehl hier und hat nichts geändert.
   Der Befehl sagt vorher, was gilt: Eine unverschlüsselte Sicherung bleibt
   nach dem Upgrade auf der Maschine liegen (alle Schlüssel und Geheimnisse;
   nach dem Upgrade wegsichern oder löschen); bei einer verschlüsselten
   Sicherung ohne `--identity` gibt es im Fehlerfall keinen selbsttätigen
   „Rückweg 2“.
3. **Images** der neuen Version laden, jedes mit Version und Prüfsumme
   (Digest). Die Einstellungen übernehmen die neuen Image-Angaben und neue
   Einstellungen der Lieferung mit ihrer Vorgabe; eigene Werte bleiben.
   Danach nennt der Befehl die laufenden Abläufe, die auf der neuen Version
   anhalten, weil sich ein Baustein so geändert hat, dass ihre freigegebene
   Version ihn nicht mehr deckt, jeweils mit dem Baustein. Ein solcher
   Ablauf läuft wieder, sobald eine neue Version von ihm eingereicht und
   freigegeben ist. Das Upgrade läuft weiter; lässt sich die Liste nicht
   ermitteln, sagt der Befehl das, und flow-control nennt die Abläufe nach
   dem Start in seinem Protokoll. Verträgliche Änderungen (ein neues
   optionales Feld, ein neues Ergebnisfeld, ein geänderter Text) halten
   keinen Ablauf an.
4. **Neustart.** Migrationen der Datenbank laufen beim Start. Vorher legt
   der Befehl den festgehaltenen Migrationsstand, den Namen des Archivs und
   die bisherigen Einstellungen in `config/` ab
   (`install.env.before-upgrade*`); sie bleiben, bis das Upgrade vorwärts
   oder über einen Rückweg beendet ist.
5. **Rauchtest.**

Schlägt Schritt 2 oder 3 fehl, wurde nichts geändert; die bisherige Version
läuft unverändert.
Schlägt Schritt 4 oder 5 fehl, geht der Befehl den Rückweg selbst, endet mit
Rückgabewert 1 und sagt, welcher Fall eingetreten ist. Er legt die
Ausgangsversion zurück, startet nur ihre Datenbank und vergleicht den
Migrationsstand mit dem festgehaltenen. Die Ausgangsversion wird nie auf
einer Datenbank gestartet, die die neue Version bereits migriert hat:

| Meldung | Bedeutung |
|---|---|
| „Rückweg 1 von 2“ | Die neue Version hat keine Migration angewendet. Die Ausgangsversion läuft wieder auf ihrem Datenstand, ihr Rauchtest ist bestanden; eine Wiederherstellung war nicht nötig. |
| „Rückweg 2 von 2“ | Die neue Version hat die Datenbank bereits migriert, der Migrationsstand ließ sich nicht feststellen, oder die Ausgangsversion startete mit dem Datenstand nicht mehr. Sie wurde aus der Sicherung von Schritt 2 wiederhergestellt; was danach geschrieben wurde, fehlt. Die Meldung davor nennt den Grund. |
| „Rückweg von Hand“ | Beides gelang nicht, oder die Sicherung ließ sich nicht öffnen. Die Meldung nennt die Befehle: `./flowctl uninstall --purge`, danach `./flowctl restore <Archiv>`. |

Vor „Rückweg 2 von 2“ liest der Befehl die Sicherung noch einmal
vollständig. Die Volumes entfernt er erst, wenn das gelungen ist. Lässt
sich das Archiv nicht öffnen, bleiben Volumes, Einstellungen und
Geheimnisse, wie sie sind; auf einer migrierten Datenbank stoppt er die
Dienste und nennt den Rückweg von Hand.

Ist die Sicherung verschlüsselt, braucht „Rückweg 2 von 2“ die
Identitätsdatei: `./flowctl upgrade --version=0.3.1 --identity=/pfad/identitaet.txt`.
Ohne sie nennt der Befehl den Rückweg von Hand. Hat die neue Version die
Datenbank bereits migriert, stoppt er vorher die Dienste; die Volumes
bleiben, bis der Rückweg von Hand sie entfernt.

Wurde ein Upgrade abgebrochen (Signal, verlorene Sitzung), wird der Befehl
mit derselben Version wiederholt. Der wiederholte Lauf vergleicht die
Datenbank mit dem Migrationsstand, den der erste Lauf vor seinem Neustart
festgehalten hat, nicht mit dem, den er vorfindet:

- Stand unverändert: Er beginnt von vorn und zieht eine neue Sicherung.
- Stand verändert, nicht lesbar oder nicht festgehalten: Die Datenbank gilt
  als migriert. Er zieht **keine** neue Sicherung (sie trüge die alte
  Version im Namen und enthielte die migrierte Datenbank), nennt die
  Sicherung des ersten Laufs und versucht das Upgrade erneut. Schlägt es
  wieder fehl, gibt es keinen „Rückweg 1“; wiederhergestellt wird aus der
  Sicherung des ersten Laufs, oder die Dienste werden gestoppt und der
  Rückweg von Hand genannt. Scheitert ein solcher Lauf schon vor dem
  Neustart (etwa an den Images), bleibt das Upgrade offen.

Nach einem beendeten Upgrade ändert ein zweiter Aufruf mit derselben Version
nichts.

## Angebundene Dienste

Ohne die Plattform fehlt Flow ein Teil der Dienste. Was fehlt, wird benannt
und weder verborgen noch erst im Lauf zum Fehler. Die Abfrage
`GET /api/v1/services` (jede angemeldete Person) liefert je Dienst den
Zustand und die feste Zeile auf Deutsch und Englisch:

| Dienst | Zeile | Folge |
|---|---|---|
| Katalog | „Katalog der Plattform: Nicht angebunden. Es stehen nur eingebaute Bausteine zur Verfügung.“ | nur mitgelieferte Bausteine |
| Modell-Gateway | „Modell-Gateway: Nicht eingerichtet“ | der Baustein „Sprachmodell“ ist gesperrt |
| Assistant | „Assistant: Nicht vorhanden“ | Benachrichtigungen über Aufgabenliste und Mail |
| Studio | „Studio: Nicht vorhanden“ | – |
| Verbindungsregister | „Verbindungsregister: Nicht vorhanden“ | Geheimnisse im eingebauten Speicher |
| KI-Landkarte | „KI-Landkarte: Nicht vorhanden“ | – |
| Data | „Data: Nicht vorhanden“ | – |
| Manager | „Manager: Nicht vorhanden; Ereignisse gehen an den Export“ | Ereignisse über den Export |

Solange kein Modell-Gateway eingetragen ist, lehnt die Prüfung einen Ablauf
mit dem Baustein „Sprachmodell“ ab: „Sprachmodell ist in dieser Installation
nicht eingerichtet.“ (`FLOW-REL-MODEL-NOT-CONFIGURED`). Der Ablauf wird nicht
eingereicht; es scheitert kein Lauf erst später. In der Liste der Bausteine
(`GET /api/v1/catalogue`) steht der Baustein mit demselben Grund als
gesperrt.

### Geheimnisse einer Verbindung

Der Vertrag eines Anbieters nennt die Geheimnisse, die seine Verbindungen
brauchen. Flow speichert und übergibt nur diese. Ein Geheimnis eines anderen
Namens wird beim Setzen abgelehnt: „Der Vertrag der Verbindung sieht kein
Geheimnis dieses Namens vor.“ (`FLOW-CONNECTION-SECRET-NOT-DECLARED`). Der
Vertrag `files@1` sieht keines vor; ein Dateischritt läuft ohne Geheimnis.

Ein Geheimnis, das vor dieser Regel gespeichert wurde, übergibt Flow nie.
Der Rauchtest nennt es im Prüfpunkt „Geheimnisse wie im Vertrag“, ebenso
`flow-doctor --secrets` in der Steuerung, und eine Einreichung, die die
Verbindung nutzt, wird mit demselben Code abgelehnt. Löschen Sie es:

```bash
POST /api/v1/connections/<Verbindung>/secrets/<Name>/delete
```

Lehnt ein Anbieter einen Aufruf ab, zeigt die Seite des Laufs unter
„Technische Angaben“ neben der Fehlerklasse den Grund (etwa
`secret_unredeemable`), und der Anbieter schreibt eine Warnzeile
`call refused: action=… class=… reason=…` in sein Protokoll.

### Ordner überwachen

Der Auslöser „Neue oder geänderte Datei“ (`files/new_file@1`) sieht die
Dateien eines Ordners im freigegebenen Verzeichnis des Dienstes
`provider-files`. `directory` nennt den Ordner, `pattern` ein Muster für den
Dateinamen (etwa `*.pdf`; Groß- und Kleinschreibung zählt nicht, `*.pdf`
findet auch `RECHNUNG.PDF`), `settle_s` die Sekunden, die eine Datei
unverändert bleiben muss, bevor sie gemeldet wird. Mit `subfolders: true`
zählen auch Dateien in Unterordnern (bis zehn Ebenen tief), `exclude` nennt
Muster für Dateinamen, die nicht zählen (etwa `*.tmp`); ein Eintrag mit `/`
am Ende lässt einen Unterordner samt Inhalt aus (`archiv/` in jeder Tiefe,
`2025/archiv/` als Pfad unter dem Ordner). Mit Unterordnern
liest der Auslöser höchstens 50 000 Einträge; ein größerer Baum gilt als
Fehler, dann einen engeren Ordner wählen. Unterordner, die der Dienst nicht
lesen darf, überspringt er mit einer Warnung im Protokoll. Versteckte Dateien
und Ordner (`.name`) und die Sperrdateien von Office-Programmen (`~$name`,
`.~lock.name#`) meldet der Auslöser nie. Den Inhalt einer gemeldeten Datei
holt der Baustein „Datei aus Ordner lesen“ (`files/read_file@1`) mit
`path: ${trigger.data.path}`.

„Datei schreiben“ (`files/write_file@1`) braucht einen Inhalt: `text` oder
`content_base64`. Fehlen beide, schlägt der Schritt fehl (`invalid_input`,
Grund `content_missing`), statt eine leere Datei anzulegen; eine leere Datei
schreibt `text: ""`.

### Dokumente lesen

Die Bausteine des Dienstes `provider-docs` lesen Dokumente bis 25 MiB, so
groß wie eine Datei, die ein anderer Schritt übergeben kann (Datei aus einem
Ordner, Mail-Anhang, Antwort einer HTTP-Schnittstelle). Ein größeres
Dokument lehnt der Schritt mit seiner Größe und der Grenze ab.

„PDF-Text lesen“ (`docs/pdf_text@1`) schlägt fehl (`invalid_input`, Grund
`no_text_layer`), wenn keine gelesene Seite Text enthält. Das ist meist ein
eingescanntes PDF ohne Textebene; es braucht eine Texterkennung (OCR), etwa
über das Dokumentenarchiv. Wer leere Seiten bewusst weiterreichen will,
setzt `allow_empty: true`.

„CSV lesen“ (`docs/csv_read@1`) erkennt das Trennzeichen selbst, wenn keines
angegeben ist: `;` (Excel-Exporte mit deutschen Einstellungen), `,`,
Tabulator oder `|`. Ein angegebenes `delimiter` gilt immer. Die Erkennung
probiert `;` zuerst: Eine mit Komma getrennte Datei, deren Zellen in jeder
Zeile gleich viele `;` enthalten, wird deshalb falsch an `;` geteilt. Für
eine bekannte Quelle (Bankexport, ERP-Ausgabe) das Trennzeichen daher immer
angeben.

### E-Mail-Postfach anbinden

Der Auslöser „Mail eingegangen“ und die Bausteine „Mail senden“,
„Mail verschieben“ und „Anhang holen“ laufen über den Dienst
`provider-mail`. Er erreicht Mail- und IMAP-Server nur über `flow-egress`,
und `flow-egress` öffnet nur die Server, die in einer genehmigten
Verbindung stehen. Eine Verbindung für ein Postfach:

| Angabe | Wert |
|---|---|
| Anbieter | `mail` |
| Ziele (`hosts`) | SMTP- und IMAP-Server **mit Port**, etwa `mail.example.org:587` und `mail.example.org:993`; ohne Port gilt 443 |
| `host`, `port`, `security` | SMTP-Server; `starttls` (Standard) oder `tls` |
| `from` | Absenderadresse; ein Ablauf kann keine andere wählen |
| `imap_host`, `imap_port`, `imap_security` | IMAP-Server; `tls` (Standard) oder `starttls` |
| `username` | Anmeldename am Postfach |
| Geheimnis `password` | Kennwort des Postfachs, nur über „Geheimnis setzen“ |

Das Zertifikat des Servers muss von einer öffentlich anerkannten Stelle
stammen; Verbindungen ohne TLS lehnt der Dienst ab.

Der Auslöser fragt das Postfach regelmäßig ab. Mit `start: new` (Standard)
zählen nur Mails, die nach der ersten erfolgreichen Abfrage eingehen; mit
`unseen` oder `all` auch ungelesene oder alle vorhandenen. Unmittelbar nach
der Genehmigung kann die erste Abfrage noch abgelehnt werden, bis
`flow-egress` die neue Verbindung kennt; sie wird wiederholt.

Filter des Auslösers sortieren Mails schon im Dienst aus: Eine Mail, die
nicht passt, wird kein Ereignis und kein Lauf, und nichts von ihr erreicht
Flow. `from` nennt Absender (eine Adresse oder `@domain`),
`subject_contains` Texte, von denen der Betreff einen enthält
(Groß- und Kleinschreibung zählt nicht), `with_attachment: true` nimmt nur
Mails mit Anhang, `skip_automatic: true` lässt Abwesenheitsnotizen und
Zustellberichte weg. `from` prüft die Absenderzeile, die der Absender selbst
schreibt; sie sortiert, beweist aber nicht, wer die Mail geschickt hat. Für
Entscheidungen mit Wirkung (Zahlung, Freigabe) gehört eine Prüfung oder
Freigabe in den Ablauf.

### HTTP-Schnittstelle anbinden

Die Bausteine `http/get` (Abruf), `http/request` (`POST`, `PUT`, `PATCH`
oder `DELETE`) und `http/event` (ein signiertes Ereignis) laufen über den Dienst `provider-http`. Er erreicht die
Schnittstelle nur über `flow-egress`, und `flow-egress` öffnet nur die
Ziele, die in einer genehmigten Verbindung stehen. Eine Verbindung:

| Angabe | Wert |
|---|---|
| Anbieter | `http` |
| Ziele (`hosts`) | Host der Schnittstelle, etwa `api.example.org` (Port 443) |
| `base_url` | Basisadresse, nur `https`, etwa `https://api.example.org/v1`; ein Schritt nennt nur den Pfad darunter |
| `auth` | `none` (Standard), `bearer` (Geheimnis `token`), `basic` (Geheimnisse `username`, `password`) oder `header` (Geheimnis `api_key` im Kopf `header_name`) |
| Geheimnis `signing_secret` | nur für „Ereignis senden“: gemeinsamer Schlüssel des Empfängers |

Das Zertifikat der Schnittstelle muss von einer öffentlich anerkannten
Stelle stammen. Weiterleitungen folgt der Dienst nicht; eine Antwort über
der Größengrenze (1 MiB) gilt als Fehler. Ein sendender Schritt schickt seinen
Idempotenzschlüssel als Kopf `Idempotency-Key` mit.

Eine Datei als Antwort, etwa ein PDF oder ein Bild, holt ein Schritt mit
`as_artifact: true`: Die Antwort wird nicht als Text gelesen, sondern als
Artefakt des Laufs abgelegt (bis 25 MiB), und `docs/pdf_text@1` und die
anderen Leser nehmen sie mit `artifact: ${steps.<id>.output.artifact}`.

### SOAP-Dienst anbinden

Der Baustein `soap/call` („SOAP-Operation aufrufen“) läuft über den Dienst
`provider-soap`, auf demselben Weg wie eine HTTP-Schnittstelle: nur über
`flow-egress` und nur zu Zielen einer genehmigten Verbindung. Der Schritt
nennt Operation, Namensraum und die Parameter als Objekt; den Umschlag baut
der Dienst selbst, rohes XML aus einem Schritt gibt es nicht.

| Angabe | Wert |
|---|---|
| Anbieter | `soap` |
| Ziele (`hosts`) | Host des Dienstes, etwa `erp.example.org` (Port 443) |
| `endpoint` | Adresse des Dienstes, nur `https` |
| `version` | `1.1` (Standard) oder `1.2` |
| `auth` | wie bei HTTP: `none`, `bearer`, `basic` oder `header` |
| `read_operations` | Operationen, die nur lesen, etwa `checkVat`; nur sie ruft `soap/lookup` auf |

Für eine reine Abfrage gibt es den Baustein `soap/lookup` („Mit
SOAP-Operation nachschlagen“). Er gilt als lesend: Der Ablauf braucht keine
Freigabe durch den Datenschutz, und ein Aufruf darf wiederholt werden. Er
ruft nur Operationen auf, die die Verbindung unter `read_operations` führt;
SOAP selbst kann nicht erzwingen, dass eine Operation nur liest. Diese Liste
bestätigt deshalb die zweite Person, die die Verbindung genehmigt. Eine
solche Verbindung hat die Wirkung `read`; Operation und Namensraum stehen im
Ablauf als fester Text.

Ein SOAP-Fehler (Fault) wird zur Fehlerklasse des Laufs: `Client` bzw.
`Sender` ist `invalid_input`, alles andere `permanent`. Ein Aufruf mit `soap/call` wird
höchstens einmal gesendet, weil SOAP keinen Idempotenzschlüssel kennt.

### PostgreSQL-Datenbank anbinden

Die Bausteine `sql/query` (lesen) und `sql/execute` (`INSERT`, `UPDATE`,
`DELETE`) laufen über den Dienst `provider-sql`. Er erreicht den
Datenbankserver nur über `flow-egress` und nur, wenn er in einer genehmigten
Verbindung steht. Die Anweisung steht fest im Ablauf; Werte kommen nur als
benannte Parameter (`:name`) hinzu, nie in den Text der Anweisung.

| Angabe | Wert |
|---|---|
| Anbieter | `sql` |
| Ziele (`hosts`) | Server **mit Port**, etwa `db.example.org:5432` |
| `host`, `port` | Name des Servers (gegen ihn wird das Zertifikat geprüft), Port (Standard 5432) |
| `database`, `user` | Datenbank und Anmeldename |
| `tables` | Tabellen, die eine Anweisung berühren darf, etwa `public.bestellungen`; alles andere wird vor der Ausführung abgelehnt |
| `tls` | `verify-full` (Standard, prüft Zertifikat und Namen), `require` (verschlüsselt ohne Prüfung) oder `disable` (nur Entwicklung); im Profil `kritis` nur `verify-full` |
| `tls_ca` | PEM einer eigenen Zertifizierungsstelle, falls der Server kein öffentlich anerkanntes Zertifikat hat |
| Geheimnis `password` | Kennwort des Anmeldenamens, nur über „Geheimnis setzen“ |

Geben Sie dem Anmeldenamen in der Datenbank nur Rechte auf die Tabellen der
Verbindung: Die Prüfung von Flow ist die zweite Linie, nicht der Ersatz.

### Webhooks empfangen

Andere Systeme (ein Shop, ein Formular, ein Repository) starten einen Ablauf
mit einem signierten Webhook. Der Dienst `provider-webhook` nimmt sie an,
erreichbar nur über den TLS-Rand und nur unter einem eigenen Namen, nicht
unter dem Namen der Konsole:

```bash
./flowctl hooks --host hooks.flow.example.org   # Namen setzen
./flowctl hooks --off                           # Empfang abschalten
```

Der Befehl stellt das Zertifikat des Randes mit beiden Namen neu aus, legt
unter `config/edge/hooks.conf` den Server für diesen Namen an und startet
Rand und Dienste neu. Unter dem Namen gibt es nur `/hooks/<Adresse>`; alles
andere beantwortet der Rand mit `404`, unter dem Namen der Konsole ebenso
`/hooks/`. Je Absenderadresse sind 20 Anfragen pro Sekunde erlaubt, ein
Webhook ist höchstens 1 MiB groß.

Was der Betrieb selbst erledigt:

- **DNS:** ein Eintrag für den Namen auf diese Maschine; `flowctl` legt
  keinen an.
- **Zertifikat:** Absender wie Shops oder GitHub prüfen gegen öffentlich
  anerkannte Zertifizierungsstellen. Dann braucht es ein Zertifikat des
  Betreibers mit **beiden** Namen (Abschnitt [Zertifikat des
  Betreibers](#zertifikat-des-betreibers)). Absender, die der eigenen
  Zertifizierungsstelle vertrauen, kommen ohne aus.

Im Ablauf steht der Auslöser `webhook/receive` mit der Adresse (`path`) und
dem Prüfprofil. Ohne gültige Signatur wird nichts angenommen:

| Profil | Prüfung |
|---|---|
| `standard` | Standard Webhooks; mit den öffentlichen Schlüsseln des Absenders (`public_keys`, ed25519) |
| `hmac` | HMAC über den Body mit gemeinsamem Geheimnis, wie Shops und Repositories es senden: Kopfzeile (`header`), `algorithm` (`sha256`, `sha512`), `encoding` (`hex`, `base64`), optional `prefix` (etwa `sha256=`) und `id_header` |
| `oidc` | Token eines Ausstellers mit Zielgruppe und Subjekt je Webhook, etwa von papaia Studio |

Ein gemeinsames Geheimnis (`hmac`, `standard` mit Geheimnis) steht nie im
Ablauf. Der Auslöser nennt eine genehmigte Verbindung des Providers
`webhook` (`connection:`), und das Geheimnis wird an ihr hinterlegt
(`POST /connections/<name>/secrets`, mindestens 32 Bytes). Der Empfänger
holt es über seine Lease und spätestens nach 60 s neu. Eine solche
Verbindung nennt keinen Host (ADR 0201): Der Absender gehört nicht hinein,
sonst bekäme der Empfänger einen Weg nach außen, den er nicht braucht. Nur
für einen `oidc`-Webhook mit `jwks_url` trägt man den Host des
Schlüsselsatzes ein, weil der Empfänger ihn über flow-egress abholt.

`mtls` nimmt die Standalone-Lieferung nicht an, weil TLS an der Edge endet
(ADR 0200).

Was im Lauf ankommt: `trigger.data.body` (JSON als Objekt, Text als Text),
`trigger.data.content_type` und die unter `headers` genannten Kopfzeilen.
Ein Formular (`application/x-www-form-urlencoded`) bringt seine Felder
zusätzlich in `trigger.data.form`. Parameter der Adresse (`?bestellung=4711`)
kommen nur an, wenn der Auslöser sie unter `query` beim Namen nennt, dann in
`trigger.data.query`. Die Signatur deckt nur den Body, nicht die Adresse;
manche Absender legen dort auch ein Token ab, das sonst im Lauf stünde. Ein
Name, der mehrmals vorkommt, ergibt eine Liste.

### Modell-Gateway eintragen

Ein Modell-Gateway ist eine Adresse mit der Schnittstelle „Chat
Completions“ und einem Schlüssel. Der Betrieb trägt es ein:

```bash
./flowctl model-gateway --url https://modelle.example.org/v1 \
    --key-file /pfad/gateway.key --models chat-klein:local:confidential
./flowctl model-gateway --url https://modelle.example.org/v1 \
    --key-file /pfad/gateway.key --models chat-klein:local:confidential,gross:eu:internal \
    --ca /pfad/gateway-ca.pem
./flowctl model-gateway            # zeigt, was eingetragen ist
./flowctl model-gateway --remove   # entfernt Gateway und Schlüssel
```

| Angabe | Bedeutung |
|---|---|
| `--url` | Basisadresse mit Version, wie sie das Gateway nennt; `https`, ohne Benutzer, Abfrage und Fragment |
| `--key-file` | Datei mit genau einem Schlüssel in einer Zeile; sie wird nach `secrets/model-gateway/key` (0600) kopiert, nie ausgegeben und nie protokolliert |
| `--models` | die Modelle des Gateways als `Alias:Ort:Höchste-Klasse`, durch Komma getrennt; Ort `local`, `eu` oder `third_country`, Klasse eine Datenklasse von `public` bis `professional_secret` |
| `--ca` | Zertifizierungsstelle des Gateways (PEM), wenn es kein öffentlich anerkanntes Zertifikat hat |
| `--profile local-test` | Testprofil, siehe unten |

Der Befehl prüft jede Angabe, bevor er etwas ändert, und startet danach die
Dienste neu, die das Gateway lesen. `flow-pki-init` gibt den Schlüssel aus
`secrets/model-gateway`, das es nur lesend einbindet, an `flow-worker`
weiter; kein anderer Dienst sieht ihn. Nach jeder Änderung läuft
`flow-pki-init` erneut, und `flow-worker` und `flow-api` werden neu
erstellt. So gilt auch ein neuer Schlüssel oder eine neue CA-Datei bei
gleicher Adresse sofort, etwa nach einem gesperrten Schlüssel. `--remove`
steht allein. Ein Gateway außerhalb der Lieferung
erreichen `flow-worker` und `flow-api` nur über den Kanal „model“ von
`flow-egress` (Netz `flow-model`, 10.231.23.0/24), der genau diese eine
Adresse öffnet. Schleifen- und Link-Local-Adressen sowie die Netze der
Lieferung öffnet `flow-egress` nicht. Im Netz `flow-model` sind nur diese
drei Dienste; dass `flow-worker` dort `flow-api` erreicht, ist in ADR 0177
begründet.

Danach zeigt die Seite „Angebundene Dienste“ „Modell-Gateway: Angebunden“,
wenn die Adresse antwortet, sonst „Modell-Gateway: Gestört. Die Adresse
antwortet nicht.“ Ein Ablauf mit dem Baustein „Sprachmodell“ besteht die
Prüfung mit einem der eingetragenen Modelle; ob eine Datenklasse ein Modell
erreicht, entscheidet die Voreinstellung `local`: nur Modelle mit dem Ort
`local`. Jede Änderung steht in `logs/operations.jsonl`.

**Testprofil.** Mit `--profile local-test` nimmt der Befehl auch eine
`http`-Adresse an, für ein Testgateway innerhalb der Lieferung. Es öffnet
keinen Weg nach außen; das Testgateway wird in
`config/compose.override.yml` an das Netz `flow-model` angeschlossen:

```yaml
services:
  test-model:
    image: <Testmodell mit Chat-Completions-Schnittstelle>
    networks: [flow-model]
```

```bash
./flowctl model-gateway --profile local-test --url http://test-model:8080/v1 \
    --key-file /pfad/test.key --models test-modell:local:confidential
```

Das Testprofil ist nur für die Abnahme gedacht; das Sicherheitsprofil
`kritis` lehnt `http` ab.

Ohne Studio ist im Editor das Feld „Studio-App“ der Freigabe gesperrt:
„Gesperrt: Studio ist in dieser Installation nicht eingerichtet.“
(`FLOW-STUDIO-APP-LOCKED`). Ein Ablauf, dessen Freigabe dennoch eine
Studio-App nennt (`studio_app`), wird von der Prüfung abgelehnt
(`FLOW-REL-STUDIO-NOT-CONFIGURED`); entschieden wird die Freigabe dann in
Flow.

Benachrichtigungen und Aufgaben verweisen nur auf Seiten von Flow, nie auf
ein anderes Modul.

## Geheimnisse der Lieferung

Kein Geheimnis steht als Umgebungswert in einem Container; `docker inspect`
zeigt nur Pfade. `secrets/secrets.env` liest allein der einmalige Dienst
`flow-pki-init` (nur lesend, ohne Netz). Er legt jedes Geheimnis als Datei
(0400) im Verzeichnis des Dienstes ab, der es braucht; jeder Dienst bindet
nur sein eigenes Verzeichnis ein, nur lesend. Die Adresse der Datenbank
(`FLOW_DSN`) trägt kein Passwort, das Passwort steht in der Datei aus
`FLOW_DSN_PASSWORD_FILE`.

## Schlüsselring rotieren

Der Schlüsselring verschlüsselt die Zugangsdaten der Verbindungen.
`FLOW_SECRET_ACTIVE_KID` in `config/install.env` nennt den Schlüssel, mit
dem neue Zugangsdaten verschlüsselt werden (Vorgabe `k1`).

1. Neuen Namen eintragen (Kleinbuchstaben, Ziffern und `-`, zum Beispiel
   `k2`).
2. Alle Zugangsdaten auf den neuen Schlüssel umschlüsseln:

   ```bash
   ./flowctl keyring rewrap --actor <name> --reason "<Grund>"
   ```

   Der Befehl startet die Lieferung zuerst mit den aktuellen Einstellungen:
   `flow-pki-init` legt den neuen Schlüssel einmal an, ab dann werden neue
   Zugangsdaten mit ihm verschlüsselt, alte bleiben lesbar. Danach
   verschlüsselt er jeden Eintrag mit dem neuen Schlüssel, während Läufe
   weiterlaufen. Die Ausgabe nennt den aktiven Schlüssel, die Zahl der
   umgeschlüsselten Einträge und die Schlüssel, die nicht mehr gebraucht
   werden (`retirable`). Jede Umschlüsselung steht mit Person und Grund in
   der Governance-Kette (`secrets.rewrapped`). `./flowctl keyring status`
   zeigt denselben Bericht, ohne etwas zu ändern.
3. Ein Schlüssel unter `retirable` entschlüsselt nichts mehr. In den
   Sicherungen bleibt er, solange ein Sicherungsstand ihn braucht.

Weder der Befehl noch die Kette zeigen einen Schlüssel oder ein Geheimnis.

## Deinstallation

```bash
./flowctl uninstall
./flowctl uninstall --purge
```

Ohne `--purge` werden Container und Netze entfernt; Daten (Volumes) und
Geheimnisse bleiben, eine spätere Installation setzt darauf auf. Mit
`--purge` werden auch alle Volumes, die Geheimnisse und die Einstellungen
gelöscht, auch Zertifikat und Schlüssel des Betreibers in `config/tls`. Das
lässt sich nicht rückgängig machen. Eigene Anpassungen in
`config/compose.override.yml`, die Protokolle und die Archive in `backups/`
bleiben erhalten.

## Prüfung einer Version

Ein Ablauf läuft erst, wenn eine Version geprüft und aktiviert ist. Den
Entwurf reicht die Person ein, die ihn bearbeitet:

1. Im Editor steht neben „Testen“ die Aktion „Zur Prüfung einreichen“. In
   der Liste „Abläufe“ steht dieselbe Aktion im Menü „Weitere Aktionen“
   einer Zeile.
2. Ungespeicherte Änderungen werden vor dem Dialog gespeichert. Der Dialog
   zeigt, was sich ändert (in Worten und als Textvergleich zur aktiven
   Version), die **Risikostufe** (G, T, H oder K) mit ihren Gründen und die
   **Prüfstellen** in der Reihenfolge, in der sie entscheiden: Prüfung,
   Datenverantwortung, Datenschutz, Mitbestimmung, Dienstkonto.
3. Schreibt, sendet oder löscht der Ablauf, nennt die einreichende Person
   eine **Vertretung** (Kennung einer aktiven Person, nicht die eigene). Eine
   schon gespeicherte Vertretung steht im Feld.
4. „Einreichen“ legt die Version zur Prüfung ab. Die Statuszeile im Editor
   lautet dann „Wartet auf Prüfung durch … seit …“. Die prüfende Person
   findet die Version unter „Meine Aufgaben“; die eigene Version prüft
   niemand selbst, solange das Vier-Augen-Prinzip gilt. Die
   Einzelinstallation hat keinen Plattformkatalog: Das Vier-Augen-Prinzip
   gilt dort nur im Profil `kritis`. Sonst gibt eine Person jede Freigabe
   von Flow auch allein, und die Governance-Kette vermerkt sie als
   `selbstfreigabe` (ADR 0205).
5. Nach einer Ablehnung steht über dem Editor „Abgelehnt von … am …“, die
   Aktion heißt „Neu einreichen“.

Ist die Aktion gesperrt, steht der Grund in Worten darunter: kein Recht zum
Bearbeiten, fehlende Vertretung, Datenklasse über der Rolle, Dienstkonto
nicht wählbar, eine Version wartet bereits, der Entwurf hat noch Probleme,
die Änderung braucht keine zweite Person (Stufe G oder nur Bezeichnungen;
sie wird ohne Prüfung übernommen) oder es gibt keinen neuen Entwurf. Lehnt
flow-api die Einreichung ab, steht der Grund im Dialog; die Eingaben bleiben
erhalten.

## Abnahme (SA-01 bis SA-13)

Die Abnahme einer Lieferung läuft als Skript ohne Handgriff:
`acceptance/sa_run.py` (Python 3, nur Standardbibliothek) treibt `flowctl`
und schreibt ein maschinenlesbares Protokoll (JSON) mit Commit,
Version, Image-Digests und je Schritt Ergebnis, Beginn, Dauer und
Einzelprüfungen. Der Lauf gilt nur als bestanden, wenn **alle** Schritte
bestehen; ein Schritt, dessen Voraussetzung nicht bestanden hat, steht auf
„nicht geprüft“. Rückgabewert 0 nur dann, sonst 1; 2 bei falschem Aufruf.

Ein Aufruf je Maschine, jede frisch aufgesetzt:

```bash
python3 acceptance/sa_run.py first --out sa1.json --commit COMMIT --host NAME \
    --address ADRESSE --actor PROGRAMM --base AUSGANGSLIEFERUNG \
    --recipient age1... --handoff ÜBERGABE [--allow-port 22]
python3 acceptance/sa_run.py restore --out sa2.json --commit COMMIT --host NAME \
    --address ADRESSE --actor PROGRAMM --archive ARCHIV --identity DATEI
python3 acceptance/sa_run.py external --out sa3.json --commit COMMIT --host NAME \
    --address ADRESSE --actor PROGRAMM --issuer URL --admin ID --check-accounts DATEI
python3 acceptance/sa_run.py merge sa1.json sa2.json sa3.json --out protocol.json
```

| Schritt | Maschine | Was das Skript prüft |
|---|---|---|
| SA-01 | alle | keine Container, Netze, Volumes mit `papaia` in Name oder Label; keine Variable `PAPAIA_*`; kein eingehängtes Verzeichnis eines anderen Rechners; keine Installation im Verzeichnis |
| SA-02 | erste | `flowctl install` (Weg a) Rückgabewert 0; Adresse ausgegeben; kein Wert aus `secrets/` in Ausgabe und Protokollen; Dateien in `secrets/` nur für den Besitzer lesbar; alle Dienste „healthy“ |
| SA-03 | erste | genau `flow-edge` veröffentlicht Ports; kein laufender Container der Plattform, auch nicht in einem anderen Compose-Projekt; Port-Scan der Maschine (`--address`, `--scan-ports`): offen nur die Ports des Rands und die mit `--allow-port` genannten; http leitet auf https weiter; Zertifikat aus der Flow-CA, TLS 1.2 oder 1.3, TLS 1.1 abgelehnt (die Probe bietet TLS 1.0 und 1.1 mit allen Verfahren an; nur eine Ablehnung durch den Rand zählt, ein lokaler Fehler der Probe lässt die Prüfung scheitern) |
| SA-04 | erste | `flowctl install` erneut: Rückgabewert 0, Prüfsummen der Geheimnisdateien unverändert |
| SA-05 | erste | `flowctl smoke` Rückgabewert 0; die Prüfpunkte nach FLO-20-A1 bestanden |
| SA-06 | erste | Oberflächentest RA1 durch das Prüfgeschirr (`ui`) |
| SA-07 | erste | Zeitplan ohne Dienstkonto, Selbstfreigabe, Webhook ohne Token, API ohne Token, Standardkennwörter abgelehnt (Rauchtest) und API ohne Token über den Rand 401 |
| SA-08 | erste | „Angebundene Dienste“ und Katalog durch das Prüfgeschirr (`services`) |
| SA-09 | erste | Bestand (angehaltener Lauf, Zeitplan, Verbindung) durch das Prüfgeschirr (`stock-create`); `flowctl backup` Rückgabewert 0, Archiv mit stimmender Prüfsumme, Kopie nach `--handoff` |
| SA-10 | erste | Abnahmestand entfernt, Ausgangsversion (`--base`) installiert, Bestand angelegt, Lieferung des Abnahmestands darüber entpackt, `flowctl upgrade --version=X --yes` Rückgabewert 0; jede inkompatible Änderung vor „1/4“ genannt; Bestand vorhanden (`stock-check`); Rauchtest bestanden. Ohne `--base` nicht bestanden: der erste getaggte Stand ist Vorbedingung |
| SA-11 | zweite | `flowctl restore` des Archivs aus SA-09 Rückgabewert 0; Dienste „healthy“; Rauchtest mit Prüfkette bestanden; angehaltener Lauf entscheidbar, Zeitplan feuert, Verbindung entschlüsselbar (`stock-finish`) |
| SA-12 | dritte | `flowctl install --idp=external` gegen den fremden Anbieter, `flowctl check-accounts`, Rauchtest; Rolle folgt nach Gruppenänderung und erneuter Anmeldung (`role-follows`) |
| SA-13 | alle | `flowctl uninstall --purge` Rückgabewert 0; keine Container, Netze, Volumes der Lieferung, keine Geheimnisse mehr |

`merge` nimmt genau ein Protokoll je Maschine (`first`, `restore`,
`external`), sonst endet es mit Rückgabewert 2. Es besteht nur, wenn jeder
Schritt überall bestanden hat und SA-01 und SA-13 auf allen drei Maschinen
gelaufen sind.

Was die Lieferung nicht selbst kann, stellt das Prüfgeschirr als Programm
`--actor`: Es wird mit einer Handlung (`ui`, `services`, `stock-create`,
`stock-check`, `stock-finish`, `role-follows`) aufgerufen, erhält die
Adresse in `FLOW_SA_URL` und die Zertifizierungsstelle des Rands in
`FLOW_SA_CA` und meldet mit Rückgabewert 0 „bestanden“. Ohne `--actor`
bestehen diese Teile nicht. Den zweiten Anmeldedienst für SA-12 (mit einem
Wegwerf-Realm, ohne echte Zugangsdaten) stellt ebenfalls das Prüfgeschirr.

Der Bestand von SA-09 bis SA-11 benutzt in der Standalone-Lieferung den
Schritt `files/write_file@1` mit der Verbindung `files`: Er braucht kein
Ziel außerhalb der Lieferung. Ein schreibender Ablauf braucht eine aktive Vertretung im
Verzeichnis (Abschnitt [Verzeichnis des mitgelieferten
Anmeldedienstes](#verzeichnis-des-mitgelieferten-anmeldedienstes)).

Für „Verbindung entschlüsselbar“ (SA-11) bringt die Lieferung keine
Verbindung mit Geheimnis mit: Die Verbindung `files` der Umgebung trägt
keines, und eine mitgelieferte Verbindung mit Geheimnis würde die Lieferung
um ein Ziel erweitern, das kein Betreiber braucht. Die Verbindung mit
Geheimnis ist deshalb Prüfgut des Prüfgeschirrs (`stock-create`,
`stock-finish`): Es legt sie in SA-09 über die API an, mit einem Geheimnis
aus Zufallswerten je Lauf und ohne Ziel außerhalb der Installation, und
weist in SA-11 nach der Wiederherstellung auf der zweiten Maschine nach,
dass das Geheimnis entschlüsselt wird. Die Lieferung bleibt dafür
unverändert.

Das Protokoll enthält feste Texte, Namen, Zahlen und Digests, nie ein
Geheimnis: Eine Zeile des Prüfgeschirrs wird nur übernommen, wenn sie
keinen Wert aus `secrets/` enthält.

`acceptance/sa-lima.sh` fährt den ganzen Lauf auf einem Testrechner in drei
frischen Lima-VMs (Debian 12): `papaia-sa1` (4 vCPU, 8 GB) für SA-01 bis
SA-10 und SA-13, `papaia-sa2` für die Wiederherstellung, nachdem
`papaia-sa1` gelöscht ist, `papaia-sa3` (2 vCPU, 4 GB) für Weg b. Die VMs
hängen nichts vom Testrechner ein; nach der Installation von Docker ist ihr
Ausgang auf DNS, https und private Adressen begrenzt. Am Ende werden alle
VMs gelöscht; im Ausgabeverzeichnis liegen die drei Protokolle und
`protocol.json`, das zusammengeführte Protokoll als Nachweis des Release.

## Rückgabewerte

| Wert | Bedeutung |
|---|---|
| 0 | erledigt |
| 1 | fehlgeschlagen (Protokoll in `logs/`) |
| 2 | falscher Aufruf |
| 3 | Abbruch vor jeder Änderung (Voraussetzung nicht erfüllt) |

Meldungen erscheinen auf Deutsch; mit `FLOWCTL_LANG=en` auf Englisch.

## Dienste der Lieferung

| Dienst | Aufgabe | Veröffentlichter Port |
|---|---|---|
| `flow-edge` | TLS-Rand | 443, 80 (nur Weiterleitung) |
| `flow-idp` | Anmeldedienst (nur Weg a) | – |
| `flow-db` | PostgreSQL für Flow und den Anmeldedienst | – |
| `flow-control`, `flow-api`, `flow-ingress` | Steuerung, API, Ereigniseingang | – |
| `flow-worker`, `flow-poller` | Ausführung der Schritte | – |
| `provider-files`, `provider-schedule`, `provider-mail`, `provider-docs`, `provider-http`, `provider-soap`, `provider-sql` | Dateien, Zeitpläne, E-Mail (Eingang per IMAP, Versand per SMTP), Dokumente (CSV, XML, Excel, PDF-Text; ohne Weg nach außen), HTTP-Schnittstellen und SOAP-Dienste (nur https über `flow-egress`), PostgreSQL (über `flow-egress`) | – |
| `provider-webhook` | Empfang signierter Webhooks, nur über den TLS-Rand unter dem Namen aus `flowctl hooks` | – |
| `flow-egress` | Ausgang mit Erlaubnisliste; bei Weg b der Weg zum Anbieter | – |
| `flow-lifecycle` | nur bei `flowctl restore`: beendet die Vollmachten der Sicherung | – |
