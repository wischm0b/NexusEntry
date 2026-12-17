# NexusEntry

Eine MQTT-fähige Video-Türklingel für Raspberry Pi und R503-Fingerprintsensor.

## Architekturentscheidung: Python bleibt

Ein vollständiger Port nach C++ ist für dieses Projekt derzeit nicht sinnvoll. Der größte
Energieverbrauch entsteht durch Raspberry Pi, Kamera und Audioverstärker, nicht durch den
Python-Interpreter. Picamera2, GPIO, MQTT und die Adafruit-R503-Bibliothek sind in Python
gut gepflegt. Ein C++-Port würde die Hardwareintegration deutlich aufwendiger machen,
ohne den dominanten Verbrauch wesentlich zu senken.

Version 0.5 arbeitet deshalb ereignisgetrieben:

- Die Kamera und der JPEG-Encoder laufen nur bei einem aktiven Stream und werden danach
  mit einstellbarem Nachlauf abgeschaltet.
- MQTT nutzt eine dauerhafte Verbindung mit automatischem Reconnect.
- GPIO-Callbacks starten kurze Worker und blockieren nicht während Klingelton oder Scan.
- Audio wartet mit einem kurzen Sleep statt einer CPU-Vollschleife.
- Pygame/ALSA wird nach jeder Wiedergabe freigegeben.
- Ein optionaler GPIO schaltet den Audioverstärker nur während der Wiedergabe ein.

## Fingerprint-Enrollment

Manueller R503-Softreset und passive Sensorüberwachung mit Jarvis-Push:
siehe [R503-Diagnose und Softreset](deploy/fingerprint-recovery.md).

Sensorzugriffe sind serialisiert, damit Scan und Enrollment nicht gleichzeitig über UART
laufen. Das Enrollment besitzt Zeitlimits, prüft zwei Aufnahmen und liest den gespeicherten
Slot anschließend direkt aus dem R503 zurück. Erst nach dieser Bestätigung wird
`fingerList.json` atomar aktualisiert.

Die Fingerliste verwendet echte Sensor-Slots. Freie Lücken wie 1, 7 und 42 sind erlaubt;
Namen werden nicht mehr über eine falsche Listenposition zugeordnet.

## Lautsprecher und Lautstärke

Der funktionierende Wiedergabepfad dieses Pi ist ALSA `default`; das Mikrofon bleibt
separat auf dem VoiceHAT-Gerät. Der Hardwaretest verwendet denselben begrenzten
`speaker-test`-Aufruf wie die manuelle Diagnose und schaltet GPIO 1 nur während der
Wiedergabe aktiv. Die Lautstärke wird über den ALSA-Regler `PCM` gesetzt und ist über
Website sowie MQTT als `speakerVolumePercent` von 0 bis 100 konfigurierbar.

## Lautsprecher-Mute

Wenn der Verstärker einen Enable-, Shutdown- oder Mute-Eingang besitzt, wird dessen
BCM-GPIO unter **Einstellungen → Kamera & Audio** eingetragen. NexusEntry verwendet
standardmäßig den fest verdrahteten BCM GPIO 1. Die Einstellung bleibt für abweichende
Platinen unter **Erweiterte Audiokonfiguration** erreichbar.

Ohne Hardware-Mute-Pin wird das Audiogerät nach dem Ton softwareseitig geschlossen. Für
echte Ruhestromersparnis muss der Verstärker einen Hardware-Shutdown unterstützen und
entsprechend verdrahtet sein.

## IR-Beleuchtung

Der aktive HIGH-Enable-Eingang des MT3608 wird über den physischen Pin 37
(BCM GPIO 26) gesteuert. Pin und Automatik werden unter
**Einstellungen → Kamera & Audio** konfiguriert.
Ist die Automatik aktiv, folgt der Ausgang dem vorhandenen Low-Light-Modus. Vor jeder
Lux-Messung wird die IR-Beleuchtung kurz ausgeschaltet, damit sie die Erkennung nicht
selbst beeinflusst. Ohne Pin, bei deaktivierter Automatik oder bei einem Pin-Konflikt
bleibt der Ausgang LOW.

## Feste Anschlussbelegung

- Eingang 1: physischer Pin 11, BCM GPIO 17
- Eingang 2: physischer Pin 13, BCM GPIO 27
- IR-Enable: physischer Pin 37, BCM GPIO 26

Die beiden Eingänge sind aktiv LOW und besitzen jeweils einen internen Pull-up.
Die BCM-Werte bleiben in der erweiterten Konfiguration sichtbar.

## Einstellungen per MQTT

Alle Konfigurationswerte können über den eingestellten MQTT-Root gesteuert werden:

- `<root>/settings/get`: fordert den aktuellen Zustand erneut an.
- `<root>/settings/state`: enthält alle Werte als retained JSON-Objekt.
- `<root>/settings/state/<name>`: enthält jeden Wert zusätzlich als einzelnen retained State.
- `<root>/settings/set`: übernimmt ein JSON-Objekt mit einem oder mehreren Werten.
- `<root>/settings/result`: bestätigt `updated`, `unchanged` oder meldet `error`.

Ein einfacher Schreibbefehl sieht so aus:

```json
{"callTimeoutSeconds":60,"cameraNightLuxThreshold":35}
```

Für ioBroker wird ein eindeutiger `requestId` empfohlen. Damit wird auch ein wiederholter
Befehl mit denselben Werten sicher als neuer Command erkannt und im Resultat zugeordnet:

```json
{
  "requestId": "settings-20260716-001",
  "values": {
    "jarvisUsers": "alice",
    "cameraAutoNight": true
  }
}
```

Der Pi abonniert die Command-Topics einmal beim MQTT-Verbindungsaufbau. Nach einer
Verbindungsunterbrechung sorgt der automatische Reconnect für ein erneutes Abonnement.
ioBroker-Befehle müssen als Zustandsänderung mit `ack=false` geschrieben werden; Jarvis
verwendet diesen Weg bereits. Verarbeitete JSON-Commands werden geleert und identische
Payloads entprellt. Die einzelnen `settings/state/<name>`-Topics sind lesbar, Einstellungen
werden gesammelt über `settings/set` geschrieben.

Rufempfänger werden beim Speichern sofort für den nächsten Ruf übernommen, ohne
Dienstneustart. Laufende Rufe behalten ihre ursprüngliche Empfängerliste. Der erste
Empfänger, der annimmt, beendet den Freiton; die anderen Geräte erhalten das Update.
Jarvis ergänzt Anrufbefehle um `requestId` und `issuedAt` (Unix-Millisekunden). Damit
werden auch vom ioBroker-Broker als retained markierte Livebefehle verarbeitet, aber
alte oder doppelte Befehle verworfen. Ein Befehl benötigt die aktuelle Ruf-ID und
einen berechtigten Empfängernamen. Gespeicherte direkte Relais-/Türöffnerbefehle werden
weiterhin nicht automatisch nach einer Neuverbindung ausgeführt.

Nach einer tatsächlichen Änderung wird der NexusEntry-Dienst automatisch neu gestartet,
damit auch MQTT-, GPIO-, Kamera- und Audioeinstellungen gelten. MQTT-Passwort und
Sensor-Pairingcode werden niemals zurückveröffentlicht; dafür gibt es nur die
Booleschen States `mqttPasswordConfigured` und `sensorPairingCodeConfigured`.

Die verfügbaren Namen sind `mqttServer`, `mqttUsername`, `mqttPassword`,
`mqttRootTopic`, `ntpServer`, `sensorPin`, `sensorPairingCode`, `sensorPairingValid`,
`speakerEnablePin`, `speakerEnableActiveHigh`, `jarvisUsers`, `callTimeoutSeconds`,
`cameraIdleSeconds`, `cameraAutoNight`, `cameraNightLuxThreshold`, `irLedEnablePin`,
`irLedAuto`, `publicBaseUrl`, `mediaBaseUrl`, `mediaStreamName`, `auxInput1Pin`,
`auxInput2Pin` und `speakerVolumePercent`.

## Hardwaretests

### Türanforderung und Relais

Ein gültiger Fingerabdruck sowie „Tür öffnen“ im Callscreen oder auf der Website
veröffentlichen `<root>/door/openRequested` kurz als `true`, danach als `false`.
`<root>/door/openEvent` enthält zusätzlich Request-ID, Quelle und Zeitpunkt.
Die Ereignisse werden nicht als gespeicherter Öffnungsbefehl versendet.
In ioBroker ist der boolesche Datenpunkt bei Root `NexusEntry`:
`mqtt.0.NexusEntry.door.openRequested`. Auf dessen Wechsel zu `true` kann die
eigene Türöffnerlogik reagieren. `doorOpener` bleibt ein älterer Befehlseingang;
er ist kein Rückmeldesignal für eine erfolgte Türöffnung.

Unter **Verbindungen → Relais & Türöffnung** wird GPIO 25 unabhängig davon gewählt:

| Relaisaufgabe | Auslöser |
| --- | --- |
| Aus / Öffnung über ioBroker (Standard) | Kein automatischer Relaisimpuls |
| Hausklingel | Bestätigter Druck auf den Klingeltaster |
| Lokaler Türöffner | Öffnungsanforderung, auch durch erkannten Finger |
| MQTT | `pulse` auf `<root>/relay/command` |

Die Impulsdauer ist zwischen 0,1 und 10 Sekunden einstellbar. Der Hardwaretest
schaltet das Relais unabhängig von der gewählten Aufgabe. Ein Hausklingeldraht
wird über die Relaiskontakte angeschlossen; er gehört nicht direkt an einen GPIO.

### Rufvorschau

Die Android-App ab 0.4.27 zeigt das zum aktuellen Ruf aufgenommene Besucherbild,
bis Livevideo verfügbar ist. Die Ruf-ID verhindert eine Vorschau vom vorherigen
Besucher. Die Anzeige nutzt `/api/call-preview?callId=...`; solange die Aufnahme
noch läuft, liefert die API 204. Nach Rufende ist die Vorschau nicht mehr verfügbar.
Bei deaktivierter Gesichtserkennung wird die Vorschau nur kurz im Speicher
gehalten. Der vorherige laufende MJPEG-Vorschaustream vor Annahme entfällt.

Unter **Einstellungen → Hardwaretests** lassen sich Kamera, Mikrofon, Lautsprecher,
Klingeltaster, R503, IR-Enable, Türöffner-Relais und zwei optionale Zusatzeingänge einzeln prüfen.
Der Mikrofontest zeichnet drei Sekunden mit 48 kHz auf, wertet den Pegel aus, normalisiert
die Wiedergabelautstärke und spielt die Aufnahme über denselben `speaker-test`-Pfad und
rechten Kanal wie der funktionierende Lautsprechertest ab. Der Verstärker erhält vor der
Wiedergabe 300 ms Einschwingzeit. Der IR-Enable-Test schaltet den konfigurierten Ausgang
drei Sekunden HIGH und stellt anschließend den vorherigen Automatikzustand wieder her.
Der Tastertest unterdrückt während der Messung einen Jarvis-Ruf. Die Zusatzeingänge sind
aktiv LOW, verwenden je einen internen Pull-up und werden für den Test kurz mit GND
verbunden. Der Relaistest schaltet das Relais für die konfigurierte Impulsdauer und
verlangt deshalb eine Bestätigung im Browser. Dabei wird kein MQTT-Türöffnungssignal
erzeugt; die Wirkung hängt von der angeschlossenen Hardware ab.

Der Kameratest fordert ein kurzlebiges JPEG direkt vom lokalen go2rtc-Stream an und zeigt
es nur im Browser an; das Testbild wird weder in der Besucherdatenbank noch im Dateisystem
gespeichert.

Ein kontrollierter Testanruf lässt sich mit einer eindeutigen, nicht leeren Test-ID auf
`<root>/call/test` auslösen.
## Priorität beim Klingeln

Bei einem Klingelereignis startet NexusEntry den lokalen Klingelton über ein
vorbereitetes 48-kHz-WAV parallel zu Kamera-/Audio-Prewarming und MQTT/Jarvis-
Signalisierung. Die Besucheraufnahme wird vor der Gesichtserkennung als Vorschau
bereitgestellt. Keine dieser Aufgaben muss erst den Klingelton abwarten.

## Jarvis-Gegensprechanlage

Die Verbindung ist in Signalisierung und Medien getrennt:

1. Der Pi veröffentlicht den Ruf auf `<root>/call/event`.
2. Der ioBroker-MQTT-Adapter bildet das standardmäßig als
   `mqtt.0.fingerprintDoorbell.call.event` ab.
3. `jarvis-push` adressiert die unter **Jarvis-Nutzer** eingetragenen Android-Geräte
   per FCM und schreibt Annehmen/Ablehnen/Auflegen/Türöffnen nach
   `mqtt.0.fingerprintDoorbell.call.command` zurück.
4. Nach dem Annehmen verbindet sich die Android-App direkt mit go2rtc auf dem Pi.
   Video und Audio laufen nicht durch ioBroker oder den Jarvis-Adapter.

Ein Rufevent enthält den direkten Medien-Endpunkt:

```json
{
  "callId": "f52d...",
  "state": "ringing",
  "targetUsers": ["alice", "lisa"],
  "createdAt": 1784188800,
  "expiresAt": 1784188845,
  "mediaUrl": "https://doorpi.example.net/webrtc.html?src=doorbell&media=video,audio,microphone",
  "mediaTransport": "webrtc-direct"
}
```

Call-Befehle enthalten immer die Call-ID, damit verspätete Aktionen keinen späteren Ruf
beeinflussen:

```json
{"action": "answer", "user": "alice", "callId": "f52d..."}
{"action": "reject", "user": "lisa", "callId": "f52d..."}
{"action": "end", "user": "alice", "callId": "f52d..."}
{"action": "openDoor", "user": "alice", "callId": "f52d..."}
```

Der Adapter erkennt den Standard-State automatisch. Bei anderem MQTT-Root oder anderer
State-Struktur werden im JSON-State `jarvis-push.0.settings` die Schlüssel
`doorbellCallEventStateId` und `doorbellCommandStateId` gesetzt.

### WebRTC und HTTPS

go2rtc läuft lokal auf TCP 1984 sowie WebRTC TCP/UDP 8555 und startet Kamera, Mikrofon und
Backchannel erst bei einem Client. Die ausgelieferte Konfiguration liegt nach der
Installation unter `/opt/fingerprint-doorbell/shared/go2rtc.yaml` und bleibt bei
Deployments erhalten. Das ALSA-Aufnahmegerät kann dort statt `default` angepasst werden.
Der verlustfreie PCM-Mikrofonstream liegt getrennt als interne Quelle vor und wird für
den öffentlichen Anrufstream explizit und mit niedriger Latenz nach Opus gewandelt.
Damit kann ein Client nicht versehentlich lineares PCM statt Opus auswählen.

Für die Mikrofonfreigabe verlangt Android WebView eine vertrauenswürdige HTTPS-Origin.
Darum muss **Direkter WebRTC-Endpunkt am Pi** auf eine HTTPS-Adresse zeigen, die direkt
zum Pi führt, beispielsweise über einen lokalen Reverse-Proxy und ein auf dem Smartphone
vertrauenswürdiges Zertifikat. Ein selbstsigniertes, nicht installiertes Zertifikat wird
von der App bewusst nicht umgangen. Die WebRTC-Portfreigabe 8555 muss zwischen Smartphone
und Pi erreichbar sein; für Zugriff außerhalb des Heimnetzes ist VPN die bevorzugte
Variante.

Der Lautsprecher-Backchannel wird durch `media_backchannel.py` wiedergegeben. Er schaltet
den konfigurierten Verstärker-GPIO über eine nur lokal erreichbare Schnittstelle der
Hauptanwendung ein und danach sofort wieder aus.
Der WebRTC-Rueckkanal handelt G.711 PCMU mit 8 kHz aus (Telefon-Sprachqualitaet).
Der Player dekodiert die Daten ohne zusaetzlichen FFmpeg-Prozess und gibt sie mit
48 kHz auf dem konfigurierten Lautsprecherkanal aus. Raw PCM mit 48 kHz darf nicht
direkt als WebRTC-Eingang konfiguriert werden: Der go2rtc-exec-Backchannel reicht
Nutzdaten unveraendert weiter, ohne Codec-Umwandlung.

Die Mikrofonverstaerkung und der optionale Hochpass werden sowohl auf den
WebRTC-Anruf als auch auf die Hardwaretest-Aufnahme angewendet. Die Grenzfrequenz
ist in der Konfiguration von 20 bis 500 Hz einstellbar; der bisherige Standard
bleibt bei aktiviertem Filter 100 Hz.
Fuer akustisch stark gedaempfte Einbauten reicht die digitale Verstaerkung bis
4000 Prozent. Der Hochpass wird beim ersten Eingangswert initialisiert, damit
der Gleichspannungsanteil keinen falschen Vollpegel-Startimpuls erzeugt. Hohe
Werte sollten mit aktivem 100-Hz-Hochpass schrittweise eingestellt werden;
hoerbare Verzerrung erfordert eine niedrigere Einstellung.

### Lokales HTTPS über WireGuard

Die lokale Installation verwendet Caddy mit einer privaten CA. Port 443 leitet auf die
NexusEntry-Weboberfläche an 127.0.0.1:8000 weiter, Port 8443 auf go2rtc an
127.0.0.1:1984. Es sind weder eine öffentliche Domain noch Router-Portfreigaben nötig.
Die aktive Vorlage liegt unter deploy/Caddyfile; installiert ist sie auf dem Pi als
/etc/caddy/Caddyfile.

Die Android-App vertraut zusätzlich dem öffentlichen Caddy-Root-Zertifikat
/var/lib/caddy/.local/share/caddy/pki/authorities/local/root.crt. Der private CA-Schlüssel
bleibt auf dem Pi. Nach einer Neuerzeugung der Caddy-CA muss die App mit dem neuen
öffentlichen Root-Zertifikat erneut gebaut werden.

## Weboberfläche

Die Konfiguration zeigt immer nur den links ausgewählten Bereich. Fest verdrahtete
Platinenwerte liegen in geschlossenen Bereichen für die erweiterte Konfiguration.
Ein Klick auf den Live-Status öffnet Dienstzustände, GPIO-Pegel, Audiozustand und die
letzten Systemmeldungen. Unter **System** können entweder nur die NexusEntry-Dienste
oder der vollständige Raspberry Pi neu gestartet werden.

Die Oberfläche ist dependency-frei und orientiert sich an der Sensorbox: responsive
Panels, klare Navigation und derselbe helle/dunkle Farbsatz. Das gewählte Theme wird lokal
im Browser gespeichert. Das Livebild startet bewusst erst per Schaltfläche.

## Lokale Besuchererkennung

Beim echten Klingeltastendruck nimmt NexusEntry ein Einzelbild aus dem bereits gestarteten
Kamerastream auf. Testanrufe und fehlgeschlagene Fingerabdr?cke erzeugen keine
Besucheraufnahme. YuNet erkennt das Gesicht, SFace erstellt einen lokalen Gesichtsvektor;
die Modelle werden f?r jeden Vorgang in einem niedrig priorisierten Unterprozess geladen
und anschlie?end vollst?ndig aus dem Arbeitsspeicher entfernt. Es gibt deshalb weder eine
permanente KI-Kameraverarbeitung noch einen dauerhaften OpenCV-Speicherverbrauch.

Unter **Besucher** k?nnen unbekannte Aufnahmen einer vorhandenen oder einer neuen Person
zugeordnet werden. Jede best?tigte Aufnahme wird als weiteres Vergleichsbild verwendet.
Bilder ohne Gesicht bleiben sichtbar, k?nnen aber nicht angelernt werden. Die Zuordnung ist
nur ein Hinweis: Die Gesichtserkennung besitzt keinen Zugriff auf Relais oder T?r?ffner.

Die Daten liegen ausschlie?lich lokal in `/opt/fingerprint-doorbell/shared/visitors.sqlite3`
und `/opt/fingerprint-doorbell/shared/visitor-images/`. Unbekannte und bekannte Aufnahmen
werden nach getrennt einstellbaren Fristen automatisch gel?scht (Standard: 14 bzw. 30
Tage). Beim L?schen einer Person werden deren Gesichtsvektoren entfernt. Die zugeh?rigen
Aufnahmen k?nnen getrennt gel?scht werden.

?ber MQTT stehen `faceRecognitionEnabled`, `faceRecognitionThreshold`,
`visitorUnknownRetentionDays` und `visitorKnownRetentionDays` wie alle anderen
Einstellungen zur Verf?gung. Ergebnisse werden zus?tzlich auf `<root>/visitor/event`
ver?ffentlicht. Die Modellquellen, Lizenzen und Pr?fsummen sind in `models/README.md`
dokumentiert.

## Nutzung ohne Jarvis-App

Das Livebild und Gegensprechen funktionieren auch in einem modernen Browser direkt
über den von go2rtc bereitgestellten WebRTC-Client:

`https://192.0.2.10:8443/webrtc.html?src=doorbell&media=video,audio,microphone`

Das lokale Caddy-Zertifikat muss auf dem Client vertraut sein. Die Medienverbindung
läuft dabei direkt zwischen Client und Raspberry Pi. Ein beliebiger WebRTC-Client ist
jedoch nicht automatisch kompatibel, weil WebRTC keinen universellen Ruf- und
Signalisierungsstandard vorgibt. Für eingehende Anrufe mit Klingeloberfläche wird
weiterhin eine Signalisierung benötigt, derzeit über Jarvis/ioBroker. Als eigenständige
Alternativen eignen sich eine NexusEntry-PWA mit Web Push oder eine SIP-Brücke für
Standard-Softphones.
## Deployment auf den Raspberry Pi
## SD-Karte mit einer Datei wiederherstellen

Unter Windows im Projektordner nur diese Datei starten:

```text
NexusEntry-SD-Wiederherstellung.cmd
```

Das Fenster fordert Administratorrechte an, waehlt standardmaessig die SD-Karte mit
Laufwerk `G:` und verlangt vor dem Loeschen die exakte Bestaetigung `LOESCHEN`. Danach
werden automatisch:

- Raspberry Pi OS Bookworm Lite 64-bit heruntergeladen und per SHA-256 geprueft,
- die Karte mit Raspberry Pi Imager geschrieben und verifiziert,
- der aktuelle Projektstand in die Erstinstallation eingebettet,
- WLAN-Name, Linux-Benutzer, LAN-Adresse und SSH-Schluessel aus `site.local.json` uebernommen,
- Kamera, R503-UART, VoiceHAT-Mikrofon und PWM-Lautsprecher konfiguriert,
- NexusEntry, go2rtc und Caddy installiert sowie energiesparende Dienste deaktiviert.

Das Betriebssystemabbild und Raspberry Pi Imager werden unter
`%LOCALAPPDATA%\NexusEntry-Recovery\cache` zwischengespeichert. Der erste Start des Pi
dauert je nach Internetverbindung etwa 15 bis 30 Minuten und endet mit einem Neustart.
Anschliessend ist NexusEntry unter `https://192.0.2.10` erreichbar.

Wichtig: Die CMD-Datei bleibt zusammen mit dem Projektordner; sie packt beim Start den
jeweils aktuellen Quellstand. Fingerabdruck-Templates liegen im R503. Namen, MQTT-Zugang
und spaeter geaenderte Anwendungsdaten muessen separat gesichert werden.


Voraussetzungen auf Windows sind OpenSSH (`ssh`, `scp`) und `tar`. Für wiederholte
Deployments empfiehlt sich ein SSH-Schlüssel.

Persönliche Werte (Pi-Adresse, Benutzer, SSH-Schlüssel, WLAN-Name) stehen nicht im
Repository. `site.example.json` nach `site.local.json` kopieren und anpassen; die Datei ist
von Git und vom Deployment-Archiv ausgeschlossen. `deploy.ps1` und die SD-Wiederherstellung
lesen sie automatisch, Parameter wie `-PiHost` haben Vorrang. `LanAddress` wird zusätzlich
zu `nexusentry.local` in die Caddy-Konfiguration eingetragen.

Erstinstallation:

```powershell
.\deploy\deploy.ps1 -PiHost pi@192.0.2.10 -Install
```

Spätere Deployments:

```powershell
.\deploy\deploy.ps1 -PiHost pi@192.0.2.10
```

Die Anwendung liegt unter `/opt/fingerprint-doorbell`. Jedes Deployment erzeugt ein
separates Release und schaltet den Symlink `current` erst nach erfolgreichem Upload um.
`config.json`, `mqttConfig.json` und `fingerList.json` bleiben unter
`/opt/fingerprint-doorbell/shared` erhalten.

```bash
sudo systemctl status fingerprint-doorbell
sudo journalctl -u fingerprint-doorbell -f
sudo systemctl restart fingerprint-doorbell
sudo /opt/fingerprint-doorbell/current/deploy/rollback.sh
```

## Lokale Prüfungen

Die [Verbindungsüberwachung und ioBroker-Notfalllogik](deploy/connection-recovery.md)
beschreibt den MQTT-Roundtrip, systemd-Watchdog und den abgesicherten Stromreset
über `sonoff.0.Schaltschrank_Relais_Neu.POWER3`.

Die Hardwarelogik lässt sich mit Fakes testen:

```bash
python -m unittest discover -s tests -v
python -m py_compile main.py FingerprintManager.py SettingsManager.py
```

## Webanmeldung und Diagnosekonsole

Die Webanmeldung ist während der Entwicklung standardmäßig deaktiviert. Sie schützt
nach der Aktivierung die vollständige Weboberfläche und den über Caddy vermittelten
Medienzugang. Die Diagnosekonsole bietet ausschließlich fest freigegebene,
nicht verändernde Statusbefehle; sie ist keine freie Shell und besitzt keinen
`sudo`-Zugriff.

Status anzeigen:

```bash
/opt/fingerprint-doorbell/venv/bin/python \
  /opt/fingerprint-doorbell/current/deploy/manage-auth.py status
```

Nach Abschluss der Entwicklung Login und Diagnosekonsole aktivieren:

```bash
/opt/fingerprint-doorbell/venv/bin/python \
  /opt/fingerprint-doorbell/current/deploy/manage-auth.py configure \
  --username admin --console
sudo systemctl restart fingerprint-doorbell caddy
```

Das Passwort wird verdeckt abgefragt und nur als Scrypt-Hash in
`/opt/fingerprint-doorbell/shared/auth.json` gespeichert. Zum vorübergehenden
Deaktivieren dient `manage-auth.py disable` mit anschließendem Dienstneustart.

Vor einem öffentlichen GitHub-Push ist die Checkliste in
[PUBLIC_RELEASE.md](PUBLIC_RELEASE.md) abzuarbeiten und
`python deploy/public-release-check.py` ohne Befund auszuführen.
