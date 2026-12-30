# Handbuch für Anbieter

> Maßgeblich ist das englische Handbuch ([handbook.md](handbook.md)); beide
> Fassungen werden gemeinsam gepflegt.

Dieses Handbuch richtet sich an Entwicklerinnen und Entwickler, die ein
System an papaia Flow anbinden, indem sie einen Anbieter schreiben. Es
behandelt das SDK `papaia-flow-sdk` (Python), die Vorlage aus
`flow provider init`, die Konformitätssuite `flow-provider-test` und die
Auslieferung eines Anbieters.

Ein Anbieter in einer anderen Sprache folgt den OpenAPI-Dokumenten des
Vertrags (`packages/flow-contract-core/src/papaia_flow_contract_core/documents/`). Die
Konformitätssuite prüft über HTTP und funktioniert deshalb für jede Sprache.

Die Anforderungs-IDs beziehen sich auf die Spezifikation: AR-35 (SDK), AR-60
(Konformität), AR-62 (Artefakte), AR-64 (Ereignis-IDs), GW-56 (Puffer),
OP-107 (Vorlage).

## 1. Was ein Anbieter ist

Ein Anbieter ist ein Container, mit dem Flow über gegenseitiges TLS (mTLS)
spricht. Er hat zwei Seiten:

- **Anbieter-Seite (`/v1`), von Ihnen bereitgestellt.** Sie liefert das
  Manifest, den Gesundheitszustand, die Prüfung der Verbindung, Aufrufe von
  Aktionen und, bei Auslösern der Lieferart Abholen, die Abfragen.
- **Flow-Seite (`/provider/v1`), von flow-ingress bereitgestellt.** Der
  Anbieter ruft sie für Strom-Auslöser, den Rückkanal, Artefakte und das
  Einlösen von Geheimnissen auf.

Jeden Inhalt, den der Anbieter an flow-ingress sendet, signiert er (SE-91).
Flow registriert den Anbieter aus seinem **Manifest**: Name, Version,
Aktionen, Auslöser und JSON-Schemas. Ein flow-admin registriert ihn, und er
wird freigegeben, bevor er aktiv wird (SE-96): von einer zweiten Person,
solange das Vier-Augen-Prinzip der Plattform an ist, sonst auch von der
registrierenden Person (ADR 0205).

## 2. Mit der Vorlage beginnen

```sh
flow provider init meter --vendor "Example Works" --title "Meter readings" \
    --source https://git.example.com/meter --dir meter-provider
# or, without the Flow CLI: flow-provider-init meter --vendor ...
```

Das erzeugte Repository:

| Pfad | Inhalt |
|---|---|
| `src/meter_provider/provider.py` | Ihr Anbieter: dekorierte Funktionen |
| `src/meter_provider/__main__.py` | Einstieg des Prozesses: `serve`, `manifest`, `keygen` |
| `tests/test_conformance.py` | Konformitäts-Job: Stufen `core` und `pull`, aktuelle Registrierungsdatei |
| `integration/flow/providers/meter.yaml` | Registrierungsdatei: das Manifest (JSON ist gültiges YAML) |
| `Dockerfile` | Bau aus `wheels/` ohne Internet (B-02), läuft als uid 10001 |
| `Makefile` | `wheels`, `venv`, `test`, `manifest`, `image`, `sign` |
| `.github/workflows/provider.yml` | Konformitäts-Job bei jeder Änderung, Signaturschritt bei einem Versions-Tag |
| `deploy/papaia-addon/` | Add-on-Paket: `papaia-app.yaml`, `docker-compose.yml`, `.env.example` |

Die Vorlage besteht `core` und `pull` ohne jede Änderung (B-12). Halten Sie
das so, während Sie die Beispiel-Aktion und den Beispiel-Auslöser ersetzen.
Führen Sie nach jeder Änderung an einer Aktion oder einem Auslöser
`make manifest` aus; der Test schlägt fehl, solange die Registrierungsdatei
veraltet ist.

## 3. Aktionen

```python
from dataclasses import dataclass
from typing import Annotated

from papaia_flow_sdk import ActionFailure
from papaia_flow_sdk.provider import Call, Provider

provider = Provider("meter", vendor="Example Works", license="MIT")


@dataclass
class ReadInput:
    meter_id: Annotated[str, {"minLength": 1, "maxLength": 64}]


@dataclass
class Reading:
    meter_id: str
    kwh: float


@provider.action(effect="read", retry="safe", title={"en": "Read meter", "de": "Zähler lesen"})
async def read(data: ReadInput, call: Call) -> Reading:
    kwh = await meter_api.read(data.meter_id)
    return Reading(data.meter_id, kwh)
```

- **Die Schemas entstehen aus den Typannotationen.** Unterstützt werden
  einfache Typen, Listen, Dicts mit Zeichenketten als Schlüssel, Unions und
  `None`, `Literal`, Enums, `TypedDict` (mit `NotRequired`), Dataclasses und
  `Annotated` mit Grenzen aus JSON Schema. Das SDK prüft die Eingabe gegen
  das abgeleitete Schema, bevor Ihre Funktion läuft: Typen, Pflichtfelder,
  Enums, Längen, Wertebereiche und Muster. Ein Aufruf, der die Prüfung nicht
  besteht, wird mit `invalid_input` beantwortet.
- **`effect`**: `read`, `write` oder `delete`. Davon hängen Freigaben und die
  Sicht des Betriebsrats ab. Geben Sie die Wirkung deshalb ehrlich an.
- **`retry`**: `safe` (Flow darf die Aktion wiederholen), `idempotent` (eine
  Wiederholung mit demselben Idempotenzschlüssel hat keine zweite Wirkung)
  oder `at_most_once`.
  - Innerhalb eines Prozesses beantwortet das SDK einen wiederholten
    Schlüssel aus dem Speicher. Flow sendet jeden Versuch eines Schritts mit
    demselben Schlüssel, die erste Antwort gilt also weiter. Bricht Ihre
    Funktion ab, bevor etwas an das Zielsystem ging, sagen Sie das:
    `ActionFailure("retryable", "...", nothing_sent=True)`. Diese Antwort wird
    nicht aufbewahrt, und der nächste Versuch führt Ihre Funktion erneut aus.
  - Über Neustarts hinweg muss Ihr Code den Schlüssel aufbewahren, meist im
    Zielsystem: `call["idempotency_key"]`.
- **Fehler**: Lösen Sie `ActionFailure(error_class, message)` aus. Die
  Klassen sind `invalid_input`, `auth`, `forbidden`, `not_found`, `conflict`,
  `rate_limited`, `retryable`, `permanent` und `unknown_outcome` (die Wirkung
  ist vielleicht eingetreten, vielleicht nicht). Flow entscheidet anhand der
  Klasse über Wiederholungen. Schreiben Sie nie Geheimnisse oder
  personenbezogene Daten in die Meldung.
- **`call`** enthält `execution_id`, `idempotency_key`, `deadline` und
  `connection` (`config` und, nach dem Einlösen, `secrets`) sowie
  `run_context`, wenn Ihr Manifest ihn verlangt (siehe unten).

### Verbindungen und Geheimnisse

Geben Sie den Typ der Verbindungskonfiguration und die Namen ihrer
Geheimnisse an:

```python
@dataclass
class MeterConnection:
    base_url: str


provider = Provider("meter", vendor="...", connection=MeterConnection, secrets=["api_key"])


@provider.check
async def check(connection: dict) -> None:
    if not await meter_api.signs_in(connection):
        raise ActionFailure("auth", "the credentials are refused")
```

Flow sendet eine Referenz auf das Geheimnis, nicht den Wert. Die Laufzeit
löst sie bei flow-ingress mit dem Zertifikatsschlüssel des Anbieters ein. Ihre
Funktion findet die Werte in `call["connection"]["secrets"]`. Sie werden nie
protokolliert, nie gespeichert und sind nie Teil einer Antwort: Das SDK
ersetzt jeden Geheimniswert in einer Antwort durch `[redacted]`.

### Der Lauf, zu dem ein Aufruf gehört

Ein Anbieter, der Daten eines einzelnen Ereignisses hält, zum Beispiel den
Absender einer Nachricht, muss womöglich prüfen, ob der aufrufende Lauf sie
haben darf. Eine Referenz in der Eingabe belegt das nicht: Jedes aktive
Abonnement erhält das Ereignis, und ein anderer Ablauf kann dieselbe Referenz
nennen. Geben Sie dann an, dass Sie den Kontext des Laufs brauchen (ADR 0230):

```python
from papaia_flow_sdk import run_context

provider = Provider("desk", vendor="...", run_context=True)


@provider.action(effect="send", retry="idempotent")
async def reply(data: Reply, call: Call) -> Sent:
    run = run_context(call)
    message = await store.get(data.reference)
    event = run.event
    if event is None or (event.origin, event.id) != ("provider:desk", message.event_id):
        raise ActionFailure("forbidden", "not the event of this run")
    ...
```

Das Manifest enthält dann `spec.run_context: true`, und jeder Aufruf einer
Aktion enthält:

```json
"run_context": {
  "workflow": "inbox-reply",
  "version": "sha256:5e8c...",
  "identity": {"kind": "service", "subject": "svc-flow-events"},
  "run": 4711,
  "first_run": 4702,
  "event": {
    "origin": "provider:desk",
    "provider": "desk",
    "type": "x.desk.message.v1",
    "subscription": "inbox-reply.incoming",
    "id": "m-2026-118"
  },
  "test": false
}
```

- Flow füllt ihn aus den eigenen Aufzeichnungen. Eine Definition oder eine
  Eingabe kann ihn nicht setzen; ein Feld `run_context` in der Eingabe ist
  Eingabe.
- `identity.kind` ist `person` oder `service`. Das Subject einer Person ist
  ein **personenbezogenes Datum**: Protokollieren Sie es nicht, schreiben Sie
  es in keine Fehlermeldung, und bewahren Sie es nur so lange auf wie nötig.
  Geben Sie den Bedarf nur an, wenn Sie ihn haben.
- `first_run` weicht von `run` ab, wenn eine Person einen fehlgeschlagenen
  Lauf am fehlgeschlagenen Schritt fortgesetzt hat. Ein solcher Lauf behält
  das Ereignis seines ersten Laufs. Ein von vorn wiederholter Lauf ist ein
  neuer Lauf ohne Ereignis.
- **Vergleichen Sie `event.origin` zusammen mit `event.id`.** Die Kennung
  eines Ereignisses wählt sein Absender. Ein anderer Absender kann also ein
  Ereignis mit der Kennung eines Ihrer Ereignisse liefern, und ein Ablauf,
  der es abonniert hat, bestünde eine Prüfung der Kennung allein. Die
  Herkunft hält Flow bei der Annahme des Ereignisses fest:

  | Das Ereignis kommt von | `event.origin` | `event.provider` | `event.type` |
  |---|---|---|---|
  | einem Anbieter mit eigenem Manifest | `provider:desk` | `desk` | der Typ des Ereignisses: `x.desk.message.v1` |
  | einem Eintrag des Plattformkatalogs | `catalog:probe.items` (die Kennung des Eintrags) | `probe_items` | der erklärte Ereignisname: `item.added` |
  | dem Abschnitt `flow:` eines Add-ons | `addon:archive-standin` (das Add-on) | `archive_standin` | der erklärte Ereignisname: `document.added` |

  `event.provider` allein genügt nicht: Jedes Zeichen außerhalb von
  `a-z0-9_` wird zu `_`, die Einträge `a.b` und `a-b` teilen sich also den
  Anbieter `a_b`. Erhält eine Verknüpfung aus dem Katalog ein Ereignis ohne
  Kennung des Eintrags (das ältere Signaturprofil), steht dort
  `link:<Name der Verknüpfung>`; ein solches Ereignis passt zu keinem Eintrag.
  **Grenze:** Einträge, deren Kennungen sich nur in `.`, `_` und `-`
  unterscheiden, teilen sich eine Verknüpfung und ihr Signaturgeheimnis.
  Jeder von ihnen kann also die Kennung des anderen angeben. Wählen Sie eine
  Kennung, die auch ohne Unterscheidung dieser Zeichen eindeutig bleibt.
- `event.type` einer Verknüpfung enthält **keine Version**: Version 1 und
  Version 2 von `item.added` sehen gleich aus. Unterscheiden Sie sie anhand
  der Daten, die Sie aufbewahrt haben.
- Kommen Ihre Ereignisse über eine Verknüpfung zu Flow und sind Ihre Aktionen
  ein eigener Anbieter, vergleichen Sie mit der Herkunft der Verknüpfung,
  nicht mit dem Namen in Ihrem Manifest. Eine Aktion einer Verknüpfung selbst
  erhält kein `run_context`: Eine Verknüpfung kann es nicht angeben.
- Ein Anbieter kann für viele Absender empfangen, etwa der mitgelieferte
  `webhook`. Seine Herkunft steht dann nicht für einen einzelnen Absender;
  vergleichen Sie zusätzlich `event.subscription`.
- `event` fehlt, wenn kein Ereignis eines Abonnements den Lauf gestartet hat:
  Start von Hand, Formular, Unterablauf, Teil eines Stapellaufs.
- `test` ist bei einem lesenden Schritt eines Testlaufs wahr. `run`,
  `first_run` und `event` fehlen dann.
- Das SDK lehnt einen Aufruf ohne gültigen Kontext mit `auth` und
  `run_context_missing` ab, bevor Ihre Aktion läuft. Flow sendet keinen,
  solange die Angabe nicht freigegeben ist: Sie bei einem registrierten
  Anbieter zu ergänzen, braucht eine Freigabe, auch mit einem signierten
  neuen Image (Abschnitt 8). Installieren Sie das neue Image nach der
  Freigabe, sonst werden Aufrufe bis dahin abgelehnt.
- Kann Flow den Kontext nicht angeben, gibt es keinen Aufruf. Der Schritt
  schlägt dann fehl, bevor etwas gesendet wird:

  | Klasse | Wann |
  |---|---|
  | `identity` | der Lauf nennt keine Identität; der Schritt steht im Dienstabschnitt eines Laufs als aufrufende Person; ein Lauf als aufrufende Person wurde an eine andere Person übergeben |
  | `run_context` | der erste Lauf der Kette oder das Ereignis ist nicht mehr verzeichnet, oder das Ereignis wurde angenommen, bevor Flow seine Herkunft festhielt |

- Bei einem wiederholten Idempotenzschlüssel gibt das SDK die aufbewahrte
  Antwort einem Lauf desselben Ablaufs, der zur selben Kette gehört
  (`first_run`), egal wer ihn fortsetzt, oder unter derselben Identität
  läuft; nie einem anderen Ablauf. Bewahrt Ihr Code Schlüssel selbst auf,
  speichern Sie sie mit `workflow` und suchen Sie auch nach `first_run`. Mit
  der Identität allein wiederholt ein Lauf, den eine andere Person fortsetzt,
  die Wirkung.
- Ein Anbieter in einer anderen Sprache prüft das Objekt gegen `RunContext`
  in `provider-side.v1alpha.yaml`.

## 4. Auslöser

Wählen Sie die Lieferart, die zur Quelle passt.

### Abholen (`poll_trigger`)

Flow fragt den Anbieter mit der zuletzt bestätigten Positionsmarke, und der
Anbieter antwortet mit einer Seite:

```python
@provider.poll_trigger(event_type="x.meter.reading.v1", title="Readings")
async def readings(req: PollRequest[ReadingsConfig]) -> Page[Reading]:
    rows = await source.after(req.position, limit=req.limit)
    return Page(
        [Item(Reading(...), id=row.id) for row in rows],
        position=rows[-1].seq if rows else req.position,
        more=len(rows) == req.limit,
    )
```

- Die Positionsmarke ist für Flow undurchsichtig (höchstens 4096 Bytes). Flow
  speichert sie erst, wenn die Ereignisse der Seite geschrieben sind.
- Nutzen Sie diese Lieferart für Systeme mit Änderungsprotokoll,
  Änderungszeitpunkt oder laufenden Nummern.

### Strom (`stream_trigger`)

Der Anbieter hält eine Verbindung zur Quelle und schiebt Ereignisse zu Flow:

```python
@provider.stream_trigger(event_type="x.meter.reading.v1", compaction=True, event_id_choice=True)
async def live(sub: Subscription[LiveConfig]) -> AsyncIterator[Item[dict]]:
    async for msg in source.subscribe(sub.config.topic, start=sub.position):
        yield Item({"value": msg.value}, id=msg.id, key=sub.config.topic, position=msg.offset)
```

Die Strom-Brücke (`StreamBridge`, von der Laufzeit gestartet) erledigt den
Rest:

- Sie hält eine Sitzung, sendet Lebenszeichen über eine lange Abfrage und
  betreibt je Abonnement, für das diese Instanz die Lease hält, eine Quelle
  (Lease 20 s).
- Sie stoppt eine Quelle, wenn die Lease verloren geht, die Epoche wechselt
  oder Flow mit `stale_lease` antwortet.
- Sie puffert Ereignisse und sendet sie in Stapeln innerhalb von GW-52 (100
  Ereignisse oder 1 MiB). Ein einzelnes Ereignis über 64 KiB (GW-51) wird
  abgewiesen: Übergeben Sie die Daten als Artefakt (Abschnitt 5) und senden
  Sie die Referenz.
- Sie entfernt einen Stapel erst aus dem Puffer, wenn Flow ihn beantwortet
  hat. Bei `429` wartet sie und sendet erneut; nichts geht verloren.
- Sie sendet die Positionsmarke des letzten Eintrags mit dem Stapel und
  startet die Quelle nach einem Absturz ab der bestätigten Positionsmarke neu.

**Puffer (GW-56).** Im Speicher fasst ein Puffer 1.000 Ereignisse oder 10
Minuten. Setzen Sie am Netzrand `FLOW_BUFFER_DIR`: Der Puffer liegt dann auf
dem Datenträger (SQLite mit vollständiger Synchronisierung, bevor die Quelle
quittiert wird) und fasst 100.000 Ereignisse oder 24 Stunden. Solange der
Puffer voll ist, wird die Quelle angehalten.

**Ereignis-IDs (AR-64).** Flow entfernt Duplikate anhand von `(source, id)`.
Bevorzugen Sie in dieser Reihenfolge:

1. die ID, die die Quelle liefert (`event_ids.from_source`);
2. die Positionsmarke (`event_ids.from_position`);
3. eine je Abonnement gewählte Strategie, wenn die Quelle keines von beiden
   hat (`event_id_choice=True` fügt `event_id` zur Konfiguration hinzu):
   `assigned` (ein Zähler im Puffer auf dem Datenträger), `payload_field`
   (mit `event_id_field`) oder `content_hash`.

**Verdichtung.** Eine messende Quelle würde je Messwert einen Lauf starten.
`compaction=True` fügt der Konfiguration des Abonnements den `filter` des
Manifests hinzu. Die Filterbedingungen sind `change_only`, `deadband`,
`threshold` (`{op, value}`) und `min_interval` (`"500ms"`, `"10s"`, ...),
dazu `value_path` zur Auswahl des Felds. Alle angegebenen Bedingungen müssen
erfüllt sein. Der Zustand gilt je `key` und liegt im Speicher.

### Rückkanal

Ein Anbieter, den Flow nicht erreichen kann (hinter einer Firewall, am
Netzrand), nimmt Aufrufe von Aktionen über den Rückkanal entgegen:
`BackChannel(client, provider.app())` holt Aufträge bei flow-ingress ab und
beantwortet sie über dieselbe App. Die Konformitätsstufe `back_channel`
prüft das.

## 5. Artefakte und Exporte

Daten über der Grenze des Umschlags gehen als Artefakte (AR-62):

- Ist `FLOW_INGRESS_URL` gesetzt, gibt die Laufzeit dem Anbieter ihren
  Zugang zu flow-ingress als `provider.flow`; in den Tests im Prozess ist er
  `None`.
- `provider.flow.upload_artifact(data, media_type, execution=call["execution_id"])`
  lädt höchstens 25 MiB (GW-02) mit einer SHA-256-Prüfsumme hoch, gebunden an
  genau eine Ausführung oder ein Abonnement. Die Methode gibt
  `{ref, sha256, size, media_type}` zurück.
- Ein Schritt kann ein Artefakt mit dem Token lesen, das Flow in den Aufruf
  legt (`FlowClient.fetch_artifact`).

**Zeilen für `batch@1` (ADR 0078, ADR 0080).** Eine Aktion, die viele Zeilen
erzeugt, gibt sie als Seiten zurück:

```python
from papaia_flow_sdk.artifacts import export_rows

pages, count = await export_rows(provider.flow, rows, execution=call["execution_id"])
return {"pages": pages, "row_count": count}
```

Jede Seite besteht aus JSON-Zeilen (`application/x-ndjson`, ein Objekt je
Zeile) innerhalb von GW-02. Ein Ablauf reicht die Liste mit
`items: "${steps.export.output.pages}"` weiter. Die mitgelieferten Anbieter
`sql` (`query`) und `docs` (`csv_read`) tun das mit `export: true`.

## 6. Testen

```sh
make test                                          # in process, from the template
flow-provider-test https://provider:8443 --level core --action read \
    --input '{"meter_id": "m-{n}"}' --invalid-input '{"meter_id": 5}'
```

| Stufe | Prüft |
|---|---|
| `core` | Gültiges Manifest, Gesundheitszustand, Prüfung der Verbindung, Idempotenz, Frist, Fehlerklassen (ungültige Eingabe scheitert), Abbruch, keine Geheimnisse in Antworten; mit `run_context` im Manifest auch: Ein Aufruf ohne Kontext scheitert, die Kontexte einer Person, eines fortgesetzten Laufs und eines Ereignisses werden angenommen |
| `context` | Kontext-Zusicherung von Flow (nur für OIDC-Ressourcen) |
| `pull` | Positionsmarken, Seiten, Wiederholung ab einer Positionsmarke, ungültige Konfiguration |
| `async` | Lang laufende Aktionen mit Rückrufen |
| `back_channel` | Aufträge über den Rückkanal |
| `stream` | Sitzung, Lease, Stapel, Puffer, Neustart ab der Positionsmarke, `stale_lease` |

Nimmt Ihre Aktion nur ein Ereignis oder einen Ablauf an, den sie kennt,
nennen Sie ihn mit
`--run-context '{"event": {"origin": "provider:desk", "provider": "desk", "type": "x.desk.message.v1", "subscription": "s.start", "id": "known"}}'`.

Die Suite bringt für die Stufen, die die Flow-Seite brauchen, einen
Flow-Ersatz mit. `badprovider` ist ein absichtlich fehlerhafter Anbieter. Mit
ihm sehen Sie, wie ein Fehlerbericht aussieht.

## 7. Betrieb

Die Laufzeit (`papaia_flow_sdk.runtime`, aufgerufen vom `__main__` der
Vorlage) liest ihre Einstellungen aus der Umgebung:

| Variable | Bedeutung |
|---|---|
| `FLOW_PROVIDER_CERT`, `FLOW_PROVIDER_KEY` | Zertifikat und Schlüssel der Flow-CA (Aktion `enrol-provider`, Abschnitt 8); Pflicht |
| `FLOW_WORKER_CA` | CA der Aufrufer; Pflicht |
| `FLOW_LISTEN_HOST`, `FLOW_LISTEN_PORT` | Adresse und Port, Vorgabe `0.0.0.0:8443` |
| `FLOW_INGRESS_URL`, `FLOW_SERVICE_CA` | flow-ingress, für Ströme, Artefakte, den Rückkanal und Geheimnisse |
| `FLOW_SIGNING_KEY` | Datei mit dem privaten Ed25519-Schlüssel (`v1a`); registrieren Sie den öffentlichen Schlüssel mit `--signing-key` |
| `FLOW_SIGNING_SECRET` | Datei mit dem gemeinsamen Geheimnis (`v1`), nur für Anbieter der Plattform |
| `FLOW_INSTANCE` | Name der Instanz, Vorgabe ist der Hostname |
| `FLOW_BUFFER_DIR` | Puffer auf dem Datenträger am Netzrand |

Ohne die Zertifikatseinstellungen startet der Anbieter nicht: Er wird nie
ohne mTLS bereitgestellt. Die Compose-Datei der Vorlage setzt alle bis auf die
letzten beiden. Den Signaturschlüssel legt die Aktion `enrol-provider` mit an.
Wollen Sie einen eigenen verwenden, schreiben Sie ihn vor der ersten
Einrichtung mit `meter-provider keygen <Pfad>/signing.key` (Modus 0600, gibt
den öffentlichen Schlüssel aus): Ein vorhandener Schlüssel bleibt erhalten.

## 8. Ausliefern

1. **Ohne Internet bauen.** Füllen Sie `wheels/` aus dem Offline-Paket von
   papaia Flow (`make wheels WHEELS_FROM=...`) und führen Sie dann
   `make image` aus.
2. **Signieren.** Laden Sie das Image hoch und signieren Sie es über seinen
   Digest mit Ihrem eigenen Schlüssel
   (`make sign SIGNING_KEY=... IMAGE_REF=...@sha256:...`). Der CI-Job tut das
   bei einem Versions-Tag.
3. **Herausgeber übergeben.** Geben Sie den Betreibern von Flow das
   Image-Repository (ohne Tag) und den öffentlichen Schlüssel (`cosign.pub`).
4. **Ausliefern.** Liefern Sie `deploy/papaia-addon/` als Add-on der
   papaia-Plattform aus oder das Image über `extraProviders` im Chart von
   Flow. Das Add-on tritt einem Netz bei, das Flow anlegt: Der Betrieb führt
   `flow-provider-networks --provider meter=<subnet>` aus und startet
   papaia-flow neu, bevor Ihr Add-on startet (OP-108, ADR 0101). Braucht der
   Anbieter einen Weg nach außen, setzen Sie `PROVIDER_METER_EGRESS_PROXY`
   auf `http://<Adresse>:3128` mit der Adresse von flow-egress, die der Befehl
   ausgibt.
5. **Einrichten** (ADR 0231). Der Betrieb legt ein Verzeichnis für die
   Zertifikate solcher Anbieter an, in das nur der Eigentümer schreiben darf
   und das außerhalb der Konfiguration von papaia-flow liegt
   (`install -d -m 0750 /srv/papaia/providers`). In der `.env` des Add-ons
   papaia-flow setzt er `PAPAIA_FLOW_PROVIDER_DIR=/srv/papaia/providers` und
   `PAPAIA_FLOW_ENROL_PROVIDERS=meter` und führt dann
   `papaia-ctl addon run papaia-flow enrol-provider` aus. Die Aktion schreibt
   `provider.pem`, `provider.key`, `worker-ca.pem`, `service-ca.pem` und
   `signing.key` nach `/srv/papaia/providers/meter`, lesbar nur für uid 10001,
   und gibt den öffentlichen Signaturschlüssel aus. Setzen Sie
   `PROVIDER_METER_PKI_DIR=/srv/papaia/providers/meter` und starten Sie Ihr
   Add-on.
6. **Registrieren.** Ein flow-admin führt
   `flow provider register integration/flow/providers/meter.yaml --endpoint https://provider-meter:8443 --trust operator --signing-key <public key> --publisher-image <repository> --publisher-key cosign.pub --image-digest sha256:...`
   aus. Die Registrierung wird mit `flow provider approve` freigegeben (bei
   eingeschaltetem Vier-Augen-Prinzip von einer zweiten Person, ADR 0205).
   Eine Registrierung per
   Datei erzeugt immer nur `proposed` (OP-108).
7. **Erneuern.** Das Zertifikat gilt 90 Tage; `flow-doctor` warnt 14 Tage vor
   dem Ablauf. Führen Sie die Aktion aus Schritt 5 erneut aus. Sie erneuert
   alle Namen der Liste. Stoppen und starten Sie danach die Add-ons aller
   dieser Anbieter, denn ein Anbieter liest sein Zertifikat beim Start. Die
   Signaturschlüssel bleiben, eine neue Registrierung ist nicht nötig. Ein
   Name, den Sie aus der Liste nehmen, entzieht nichts. Um ein Zertifikat zu
   entziehen, widerruft der Betrieb die Seriennummer, die die Aktion
   ausgegeben hat, und startet papaia-flow erneut:

   ```sh
   image="$(docker inspect -f '{{.Config.Image}}' papaia-flow-flow-control-1)"
   docker run --rm --network none --user 0:0 --cap-drop ALL \
     -v papaia-flow_flow-pki:/pki --entrypoint flow-pki "$image" \
     revoke <Seriennummer> --dir /pki/ca
   papaia-ctl addon start papaia-flow
   ```

   flow-ingress und flow-control weisen den Anbieter dann ab. flow-worker ruft
   ihn weiter auf; stoppen Sie deshalb auch sein Add-on.
8. **Neues Image, gleiche Fähigkeiten.** Signieren Sie das neue Image wie in
   Schritt 2. Ein flow-admin führt dann
   `flow provider maintain integration/flow/providers/meter.yaml --image-digest sha256:... --signature sig.json`
   aus. `sig.json` ist die Zeile von
   `cosign download signature <image>@sha256:...`. Stammt die Signatur vom
   eingetragenen Herausgeber und unterscheidet sich das Manifest nur in
   `metadata.version` und `spec.conformance`, braucht die Änderung keine
   Freigabe und hält keinen Lauf an (SE-96 a, ADR 0100). Jede andere
   Änderung ist ein Vorschlag, der eine Freigabe braucht. Eine Signatur mit einem
   anderen Schlüssel wird abgelehnt.

Der Anbieter des Add-ons läuft schreibgeschützt, ohne Capabilities, in einem
eigenen internen Netz. Muss der Anbieter ein System außerhalb erreichen,
richten Sie eine zielgebundene Weiterleitung über flow-egress ein. Geben Sie
dem Container nie einen allgemeinen Weg nach außen.

### Ein Netz zu eigenen Diensten

Hält Ihr Add-on seinen Zustand in einem eigenen Dienst, etwa einer Datenbank,
darf der Anbieter **ein** zweites Netz dorthin haben (ADR 0229). Legen Sie es
in der Compose-Datei Ihres Add-ons an:

```yaml
services:
  provider-meter:
    networks: [provider, data]
  database:
    networks: [data]        # nur hier, nie im Netz von Flow

networks:
  provider:
    name: ${PAPAIA_PROJECT:-papaia}-flow-p-meter
    external: true
  data:
    internal: true
    driver_opts:
      com.docker.network.bridge.gateway_mode_ipv4: isolated
      com.docker.network.bridge.gateway_mode_ipv6: isolated
    labels:
      de.fidonis.flow.network: meter   # der Name Ihres Anbieters
```

`flow-doctor` prüft das Netz und meldet als Fehler:

- ein fehlendes Label oder eines, das einen anderen Anbieter nennt;
- ein Netz, das nicht intern ist, kein isoliertes Gateway hat, einen anderen
  Treiber als `bridge` nutzt oder eine benannte Bridge des Hosts verwendet;
- jeden Teilnehmer, der kein laufender Container aus dem Compose-Projekt Ihres
  Add-ons ist: Container von Flow, des Core und anderer Add-ons;
- einen weiteren Anbieter darin, auch einen aus Ihrem eigenen Add-on;
- ein drittes Netz des Anbieters.

Ihr Add-on braucht ein eigenes Compose-Projekt. Der Installer des Core lehnt
eines ab, das sein Projekt mit dem Core oder einem anderen Add-on teilt; nur
das hält deren Container aus dem Netz heraus. Geben Sie keinem Dienst in
diesem Netz den Namen oder einen Alias eines Dienstes von Flow, etwa
`flow-ingress` oder `flow-egress`: Der Anbieter würde sonst Ihren Dienst statt
des Dienstes von Flow erreichen.

Steht ein Dienst in diesem Netz, oder einer dahinter in weiteren Netzen Ihres
Add-ons, zugleich in einem Netz außerhalb Ihres Add-ons, etwa eine
Webanwendung hinter dem Proxy der Plattform, nennt `flow-doctor` ihn in einer
Warnung. Ein weiteres Netz gilt als außerhalb, wenn es nicht dieselben Regeln
erfüllt wie dieses. Der genannte Dienst darf keine Aufrufe des Anbieters
weiterreichen. Der Weg nach außen bleibt `flow-egress`. Ist beim
Anbieter `HTTPS_PROXY` gesetzt und ruft er einen Dienst des zweiten Netzes
über HTTP auf, tragen Sie dessen Namen in `NO_PROXY` ein.

## 9. Grenzwerte

| Grenze | Wert | ID |
|---|---|---|
| Ereignis-Umschlag | 64 KiB | GW-51 |
| Stapel | 100 Ereignisse oder 1 MiB | GW-52 |
| Artefakt | 25 MiB | GW-02 |
| Positionsmarke | 4096 Bytes | |
| Lease | 20 s | |
| Puffer im Speicher / auf dem Datenträger | 1.000 Ereignisse oder 10 min / 100.000 Ereignisse oder 24 h | GW-56 |
| Zeilen eines Stapellaufs | 1.000.000 | GW-16 |
