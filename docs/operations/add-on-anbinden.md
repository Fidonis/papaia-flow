# Ein Add-on an papaia Flow anbinden

Für Administratoren. English: [connect-an-add-on.md](connect-an-add-on.md).

Ein Add-on kann papaia Flow zweierlei bringen:

| Was | Wozu | Wo Sie es sehen |
| --- | --- | --- |
| **Anbieter** | Schritte, die Abläufe benutzen, zum Beispiel „Zähler ablesen“ | `flow provider list` |
| **Anbindung** | Ereignisse, die Abläufe starten, und Aktionen aus dem Verzeichnis der Plattform | `flow link list` |

Beides wirkt erst, wenn Sie es freigeben. Bei eingeschaltetem Vier-Augen-Prinzip müssen das zwei
Personen tun. In der Konsole gibt es dafür noch keine Seite; Sie brauchen den Befehl `flow`.

## Was Sie brauchen

- Zugang zum Server, auf dem papaia läuft, mit dem Recht, `docker` zu benutzen. Jede Person hat einen
  eigenen Zugang. Unter einem gemeinsamen Zugang, auch `root`, teilen Sie sich eine Anmeldung an Flow.
- Den Kern ab 1.16.2. Ältere Versionen lassen die Anmeldung nicht zu.
- Konten mit den passenden Rollen. Eine Person darf beide Rollen haben:

  | Aufgabe | Rolle |
  | --- | --- |
  | Anbieter eintragen, Anbindung anhalten | `flow-admin` |
  | Anbieter oder Anbindung freigeben oder ablehnen | `flow-reviewer` |

- Einen Browser. Er darf auf einem anderen Gerät laufen als dem Server.

## 1. Den Befehl bereitlegen

Der Befehl steckt schon im Container `flow-api`; Sie installieren nichts. Fügen Sie auf dem Server
diese Zeilen ein. Sie gelten, bis Sie das Fenster schließen:

```sh
flow() { docker exec -i $(test -t 0 && echo -t) -e LANG=de \
  -e "FLOW_CONFIG_DIR=/tmp/flow-cli/$(id -un)" \
  papaia-flow-flow-api-1 flow --output text "$@"; }
```

`papaia-flow-flow-api-1` ist der übliche Name. Heißt Ihr Projekt anders, zeigt `docker ps` den
richtigen: Er endet auf `flow-api-1`.

## 2. Anmelden

```sh
flow login
```

1. Der Befehl zeigt eine Adresse und einen Code.
2. Öffnen Sie die Adresse in einem Browser, geben Sie den Code ein und melden Sie sich mit **Ihrem**
   Konto an. Fragt die Seite, ob `flow-cli` Zugriff bekommen soll, bestätigen Sie das.
3. Nach einigen Sekunden meldet der Befehl „Angemeldet als …“. War unter Ihrem Server-Zugang noch jemand
   anderes angemeldet, sagt er das und ersetzt dessen Anmeldung.

Vor jedem Eintragen, Freigeben, Ablehnen und Anhalten steht noch einmal „Angemeldet als …“. Steht dort
ein anderer Name als Ihrer, hat der Befehl schon in dessen Namen gehandelt: Melden Sie sich ab, melden
Sie sich selbst an und sagen Sie der Person Bescheid.

Bestätigen Sie nie einen Code, den Ihnen jemand geschickt hat: Wer ihn angefordert hat, handelt danach
in Ihrem Namen.

## 3. Einen Anbieter eintragen

Vorher muss die Aktion `enrol-provider` gelaufen sein
([README des Add-ons](../../deploy/papaia-addon/README.md)). Sie gibt die Adresse und den
Signaturschlüssel aus. Die Beschreibung des Anbieters ist eine Datei im Paket des Add-ons; wo sie liegt,
sagt dessen Handbuch.

```sh
flow provider register - \
  --endpoint https://provider-meter:8443 \
  --signing-key "<Signaturschlüssel>" < /pfad/zur/beschreibung.json
```

Der Strich nach `register` heißt: Die Datei kommt über `<` vom Server. Der Befehl zeigt danach, was
Abläufe mit dem Anbieter tun können, und den Stand „wartet auf Freigabe“.

## 4. Einen Anbieter freigeben

Zeigen Sie zuerst, was Sie freigeben:

```sh
flow provider show meter
flow provider approve meter --reason "geprüft"
```

**Lesen und freigeben Sie direkt nacheinander; niemand darf dazwischen neu eintragen.** Die Freigabe gilt
für den Eintrag, der in diesem Augenblick da steht.

„liest nur“, „ändert Daten“ und „schickt etwas hinaus“ stehen bei jedem Schritt. „Wirkung unbekannt“ heißt:
Fragen Sie beim Hersteller des Add-ons nach, bevor Sie freigeben. Ablehnen geht mit
`flow provider reject`.

## 5. Eine Anbindung freigeben

Eine Anbindung tragen Sie nicht ein; Flow findet sie nach der Installation des Add-ons selbst.

```sh
flow link list
flow link show meter-readings
```

`show` nennt, was die Anbindung bietet, und den fertigen Befehl zum Freigeben, mit einer langen Zahl
hinter `--digest`. Sie steht für genau den Stand, den Sie gelesen haben. Kopieren Sie den Befehl.

Anhalten kann eine Person allein, sofort:

```sh
flow link suspend meter-readings --reason "Grund"
```

## Die zweite Person

Bei eingeschaltetem Vier-Augen-Prinzip gilt:

- **Anbieter:** Wer ihn eingetragen hat, darf ihn nicht freigeben.
- **Anbindung:** Zwei Personen geben mit demselben Befehl frei. Nach der ersten steht dort „eine Person hat
  freigegeben, eine zweite fehlt“.

So wechseln Sie die Person:

1. Die erste Person meldet sich ab: `flow logout`.
2. **Die zweite Person meldet sich mit ihrem eigenen Zugang am Server an und gibt alle Befehle selbst ein**,
   auch die aus den Abschnitten 1 und 2.
3. Sie liest mit `show` und gibt frei. Danach `flow logout`.

Hat die zweite Person keinen Zugang zum Server, kann sie `flow login` im Fenster der ersten Person über einen
geteilten Bildschirm bestätigen. Dann handelt technisch das Fenster der ersten Person. Das schützt vor Irrtum,
nicht vor Absicht. Bleiben Sie dabei, bis `flow logout` gelaufen ist.

Flow schreibt zu jeder Freigabe auf, wer sie wann und mit welcher Begründung erteilt hat.

## Abmelden

```sh
flow logout
```

`flow logout` macht die Anmeldung beim Anmeldedienst ungültig und löscht sie hier. Antwortet der
Anmeldedienst nicht, wird sie trotzdem hier gelöscht, und der Befehl sagt, dass sie dort erst mit ihrer
Sitzung endet. Ihre anderen Anmeldungen bei papaia im selben Browser bleiben bestehen.

Die Anmeldung liegt nur im Arbeitsspeicher des Containers, unter `/tmp/flow-cli`. Sie verschwindet auch mit
jedem Neustart des Containers. **Solange Sie angemeldet sind, kann jeder, der auf dem Server `docker` benutzen
darf, in Ihrem Namen handeln.** Melden Sie sich deshalb immer ab.

## Wenn etwas nicht geht

| Meldung | Was zu tun ist |
| --- | --- |
| „Dem Client flow-cli fehlt der Scope aud-flow“ oder `invalid_scope` | Kern auf 1.16.2 oder neuer aktualisieren und starten |
| „Der Code ist abgelaufen“ | `flow login` noch einmal aufrufen |
| „Sie sind nicht angemeldet“ | erst `flow login` |
| `FLOW-ACCESS-NO-ROLE` | Ihrem Konto fehlt die Rolle, siehe „Was Sie brauchen“. Nach dem Vergeben neu anmelden |
| `FLOW-PROVIDER-SAME-PERSON` | Eine andere Person muss freigeben |
| `FLOW-LINK-DECLARATION-CHANGED` | Das Add-on hat sich geändert. Noch einmal `flow link show` lesen und mit der neuen Zahl freigeben |
| `No such container` | Name mit `docker ps` nachsehen, siehe Schritt 1 |
