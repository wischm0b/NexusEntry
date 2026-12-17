# R503: manueller Softreset und passive Störungsmeldungen

Ab Version 0.16.3: Einstellungen → Expertenmodus → Hardwaretests →
Fingerabdrucksensor → **R503-Softreset**. Der vorhandene, authentifizierte
Hardwaretest-Endpunkt mit CSRF-Prüfung verarbeitet `device=fingerprint-reset`.
Reset und Scans/Enrollment sind gegenseitig gesperrt. Der Reset sendet
`soft_reset()`, prüft danach Passwort-Handshake, Systemparameter und Template-Liste
und setzt bei Erfolg die Bereitschaftsanzeige. Es werden keine Templates gelöscht.
Ein fehlgeschlagener Reset bleibt als Fehler sichtbar und kann erneut versucht werden.
Die Prüfung bestätigt die Kommunikation; die Fingererkennung danach selbst testen.

Die Überwachung läuft alle fünf Sekunden in einem eigenen Thread. Während Scans,
Enrollment und Hardwaretests führt sie keine Sensorabfragen aus. Im Ruhezustand
liest sie Systemparameter und bei aktivem Ring ein Bild, ohne Suche/Türaktion.
Sie verändert weder LEDs noch Verbindungen und sendet keinerlei Resetbefehl.

Gemeldet werden:

- Drei aufeinanderfolgende fehlgeschlagene Sensorprüfungen.
- Ring mindestens 30 Sekunden aktiv, dabei kontinuierlich `NOFINGER`.
- Mindestens drei Scanfehler in 60 Sekunden. Unbekannte Abdrücke zählen nicht.
- Sensoroperation länger als 180 Sekunden beschäftigt (Enrollment kann regulär
  bis etwa 141 Sekunden dauern).

Der Status steht in `/api/diagnostics` unter `fingerprint.health` und als
retained MQTT JSON unter `<mqttRootTopic>/health/fingerprint`. Ein Fehler hat
eine stabile ID bis zum Ende der beobachteten Störung. Das ist eine
Verdachtsdiagnose: Feuchtigkeit, Verkabelung und einen Hardwaredefekt kann die
Software damit nicht zuverlässig unterscheiden. Ein ausbleibendes Touch-Signal
ohne weitere Fehler ist nicht sicher erkennbar. Scanfehler gelten nach einem
erfolgreichen Treffer als behoben.

`iobroker-fingerprint-alerts.js` als eigenes JavaScript-Skript installieren.
Standard: `mqtt.0.NexusEntry.health.fingerprint` → `jarvis-push.0` → konfigurierter Empfänger.
Eigene Zustände unter `0_userdata.0.NexusEntryFingerprint`. Warteschlange,
verarbeitete Fehler-IDs und 30 Minuten Nachrichtensperre pro Fehlerart werden
persistent gespeichert. Bei ausgefallenem Push-Adapter wird die Übergabe später
nachgeholt. Eine Übergabe an den Adapter bestätigt nicht die Anzeige am Telefon.
Das Skript greift nicht in den bestehenden Stromreset-Watchdog ein.

Es gibt **keine automatische Gegenmaßnahme für Sensorstörungen**.
Der vorhandene Verbindungswatchdog bleibt unabhängig davon bestehen.
