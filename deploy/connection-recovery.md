# Verbindungsüberwachung und Notfall-Stromreset

## Auf dem Pi

MQTT verwendet 20 Sekunden Keepalive und einen retained Last Will `offline`.
Alle 20 Sekunden sendet die Anwendung eine zufällige Probe, die über den Broker
vom ioBroker-Skript als `health/reply` auf der separaten Steuerverbindung
zurückkommen muss. Das Skript antwortet ausschließlich auf frische 32-stellige
Nonce-Probes, mit `ack=false`. Das funktioniert auch bei abgeschalteter
Weiterleitung von `ack=true` im MQTT-Adapter; seine globalen Optionen bleiben
unverändert. Ein bloßes Broker-Echo war mit dieser Konfiguration nur beim
Verbinden verfügbar und löste fälschlich eine Neustartschleife aus.
Erst diese Rückmeldung
erzeugt `availability=online` und `health/heartbeat` (JSON, nicht retained).
Die Diagnose zeigt Sendeverbindung, Steuerabonnement und Roundtrip getrennt.
`GET /api/health` liefert ohne Login ausschließlich Produkt, `ok` und MQTT-Zustand.

Befehle laufen in einem eigenen Worker mit höchstens 32 wartenden Einträgen.
Nach 30 Sekunden wartende Befehle werden verworfen, damit kein verspäteter
Türöffnerbefehl ausgeführt wird. Die bestehenden Prüfungen auf retained,
Request-ID, Ruf-ID und berechtigte Benutzer bleiben aktiv.

systemd erhält seinen Watchdog alle 20 Sekunden aus der HTTP-Hauptschleife.
Hängt diese Schleife, fehlt die Rückmeldung und systemd startet den Dienst neu.
Fehlt der MQTT-Roundtrip über drei Minuten und der Broker ist per TCP erreichbar,
oder hängt ein Befehlsworker über drei Minuten, werden keine Watchdog-Signale
mehr geschickt. Nach bis zu weiteren 60 Sekunden startet systemd den Dienst.
Bei nicht erreichbarem Broker bleibt die lokale Klingel weiter verfügbar.
Das prüft Erreichbarkeit und MQTT-Transport, nicht WLAN-Treiber, Kamera oder
die vollständige Verarbeitung eines eingehenden Anrufs in Jarvis.

Installation mit dem normalen `deploy.ps1`; die aktualisierte systemd-Unit und
`connection_health.py` gehören gemeinsam ins Release. Es erfolgt hier kein
automatischer kompletter Pi-Neustart. Direkte manuelle Python-Starts besitzen
keinen systemd-Watchdog.

## Externer Watchdog in ioBroker

Eingerichtet am 8. Oktober 2026 als
`script.js.Sonstiges.NexusEntry_Stromreset_Watchdog` in `javascript.0`.
Der Eigentümer hat die softwareseitige Stromrückkehr ausdrücklich freigegeben.
Die konkrete Relais-Rückmeldung ist
`sonoff.0.Schaltschrank_Relais_Neu.alive`; der öffentliche Caddy-CA-Text ist
im Skript eingebettet. Der Aktivierungsschalter liegt unter
`0_userdata.0.NexusEntryRecovery.enabled`.

`iobroker-nexusentry-watchdog.js` als **ein einziges reguläres JavaScript-Skript**
einfügen. Neue Installationen verwenden `enabled=true`; vorhandene Werte werden
beim Skriptstart erhalten. Zustände liegen unter
`0_userdata.0.NexusEntryRecovery`. Der MQTT-Root ist gegebenenfalls anzupassen.

1. Die öffentliche Caddy-CA des Pi ist in `caPem` eingebettet. Bei einer neu
   erzeugten CA diesen Text ersetzen, alternativ `caFile` auf eine lokale
   Zertifikatsdatei setzen. Zertifikatsfehler oder falsche HTTP-Antworten gelten
   als unklar und lösen keinen Reset aus. Die private CA-Datei bleibt auf dem Pi.
2. Bei POWER3 bedeutet **true = Pi-Strom aus**, **false = Pi-Strom an**.
   Der Eigentümer hat den automatischen Reset mit einem softwareseitigen
   Fünf-Sekunden-Impuls freigegeben; `requireHardwareAutoOff=false`.
   Ein geräteseitiger Rückfall bleibt optional. Bei Tasmota betrifft das den Timer für
   Kanal 3: Bei passender Tasmota-Konfiguration ist `PulseTime3 50` der
   Fünf-Sekunden-Timer (siehe [Tasmota-Dokumentation](https://tasmota.github.io/docs/Commands/#pulsetime)).
   Wird der Gerätetimer geprüft, kann `hardwareAutoOffVerified=true` gesetzt
   werden. Mit `requireHardwareAutoOff=true` lässt er sich wieder voraussetzen.
   Das Skript sendet zusätzlich nach fünf Sekunden false mit `ack=false`.
   Ein konfigurierter Gerätetimer stellt den Strom auch bei ioBroker-/Netzausfall
   wieder her. Ohne ihn übernimmt ioBroker das Zurückschalten.
3. `relayOnline` auf den konkreten booleschen Online-State dieses Sonoff setzen
   (true mit ack=true). Fehlt dieser State, bleibt der Stromreset gesperrt.
4. Nach Deployment und einigen Minuten beobachten, ob Heartbeats ankommen und
   der Status `Erreichbar` ist. Erst anschließend `enabled` auf true setzen.

Alle Bedingungen müssen gleichzeitig erfüllt sein:

- Zehn Minuten Startwartezeit seit ioBroker-Skriptstart sind vergangen.
- Mindestens ein frischer Heartbeat wurde seit Skriptstart empfangen.
- Seit mindestens drei Minuten kein Heartbeat, HTTPS mindestens fünf Minuten
  durchgängig nicht erreichbar, mindestens drei fehlgeschlagene HTTP-Prüfungen.
- MQTT- und Sonoff-Adapter laufen, das konkrete Relais ist online und POWER3
  steht bestätigt auf false. Unbestätigte Werte autorisieren keinen Reset.
- Aktivierung liegt vor; ein geprüfter Gerätetimer ist nur bei
  `requireHardwareAutoOff=true` erforderlich.
- Letzter Versuch mindestens 30 Minuten zurück, höchstens zwei Versuche in
  rollierenden 24 Stunden. Zähler werden vor der Stromabschaltung gespeichert.

HTTPS wird alle 30 Sekunden mit vier Sekunden Timeout geprüft. Eine erreichbare
Weboberfläche oder ein frischer Heartbeat setzt die Ausfalldauer zurück.
Ein ioBroker-Skriptneustart erhält die Versuchsbegrenzung und startet die
Startwartezeit erneut. Bei beschädigter Historie wird kein Reset ausgeführt.
Nur eine Skriptinstanz darf dieses Relais steuern. Stromabschaltung kann offene
SD-Karten-Schreibvorgänge unterbrechen und ist deshalb die letzte Eskalation.

Ein Hänger ausschließlich in Caddy führt bei weiterlaufendem MQTT nicht zur
Stromabschaltung; dieser Fall erfordert eine separate Proxy-Diagnose.

## Jarvis-Push an den Empfänger

Der Watchdog schreibt adressierte JSON-Meldungen mit `to: "<pushRecipient>"` und
`ack=false` nach `jarvis-push.0.addNotification`:

- Sobald der Stromreset angefordert wird: **NexusEntry: Neustart forciert**.
- Sind nach zehn Minuten nicht sowohl HTTPS als auch ein frischer MQTT-Heartbeat
  zurück: **NexusEntry: Neustart ohne Erfolg**. Ein erreichbares HTTPS allein
  zählt nicht als vollständige Wiederherstellung. Die Prüfung ist im State
  `pendingReset` gespeichert und übersteht Skriptneustarts.
- Misslingt der softwareseitige Schreibbefehl zur Stromrückkehr: eine sofortige
  Fehlermeldung mit der Aufforderung, die Stromversorgung zu prüfen.

Meldungen bleiben bei einem nicht laufenden Jarvis-Adapter in `pushQueue` und
werden nach dessen Rückkehr übergeben. `pushStatus` bestätigt die Übergabe an
Jarvis; das ist keine Lesebestätigung des Smartphones. Stabile Tags und das
gespeicherte Ende der Wiederanlaufprüfung verhindern wiederholte Fehlermeldungen
bei jeder Überwachungsrunde.

Eine Testnachricht wird durch `testNotification=true` mit `ack=false` ausgelöst.
Der Schalter setzt sich selbst zurück. Das testet ausschließlich den Pushweg
und führt keinen Stromreset aus. Die Testnachricht lautet **NexusEntry: Push-Test**.

## Prüfung

`python -m unittest discover -s tests -v`

`node tests/test_iobroker_watchdog.cjs`

Die Tests schalten kein echtes Relais. Der externe Watchdog wird nicht durch
ein Pi-Deployment in ioBroker installiert oder aktiviert.

API-Grundlagen: [Paho MQTT](https://eclipse.dev/paho/files/paho.mqtt.python/html/client.html)
und [ioBroker JavaScript](https://github.com/ioBroker/ioBroker.javascript/blob/master/docs/en/javascript.md).
