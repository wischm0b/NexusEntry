# Anrufende und schnelle Vorschau

Angenommene Rufe besitzen eine serverseitige Höchstdauer von fünf Minuten.
Erneutes Klingeln lässt Ruf-ID, Gesprächsinhaber, Medienverbindung und Ablaufzeit
unverändert und löst ausschließlich das Klingelsignal erneut aus.
Der `Klingel-Cooldown` in den Einstellungen begrenzt den Abstand der Signale
(Standard fünf Sekunden, einstellbar 0 bis 300 Sekunden; 0 deaktiviert ihn).
Änderungen greifen ohne Neustart. Wiederholungen erzeugen `ring/event`, ohne
erneute `call/event`-Meldung oder neuen Rufaufbau. Das ioBroker-Watchdog-Skript stellt bei erneutem Klingeln
eine kurze Jarvis-Pushmeldung an die ursprünglichen Rufempfänger zu, ohne
neuen Anruf. Doppelte und veraltete Klingelereignisse werden verworfen.
Ein Timer und die HTTP-Hauptschleife prüfen die monotone Ablaufzeit; alte Timer dürfen weder
einen neuen Ruf noch den verlängerten angenommenen Ruf beenden. Der lokale
Anrufzustand wird auch bei Fehlern beim Versenden der Ende-Meldung freigegeben.

Bei aktiviertem Kamerastandby läuft zusätzlich ein einzelner dauerhafter
FFmpeg-Decoder am gemeinsamen lokalen RTSP-Stream. Er decodiert nur Keyframes
und aktualisiert zweimal pro Sekunde ein JPEG im RAM. Keine zusätzliche
Kamerainstanz, kein dauerhaftes Bildarchiv und keine dauerhafte Gesichtsanalyse.
Eine höchstens 1,5 Sekunden alte Aufnahme wird beim Klingeln direkt der neuen
Ruf-ID zugeordnet, bevor die erste Rufmeldung veröffentlicht wird. Die
Erkennungswarteschlange darf diesen Schritt nicht blockieren. Nach einem
Kaltstart oder Medienfehler bleibt die bisherige Snapshot-Abfrage als Rückfall.

`previewUrl` bleibt Bestandteil der Rufmeldung. Die bestehende Android-App
ruft dieses JPEG ab und zeigt es bis zum verfügbaren Livebild an. Der Abruf
behält Web-Anmeldung und aktive Ruf-ID-Prüfung bei. Netzwerk, Pushzustellung
und WebRTC-Aufbau sind zusätzliche Laufzeiten; ein schneller RAM-Zugriff ist
keine Garantie für eine gleich schnelle Anzeige auf dem Telefon.

Messung am 10. Oktober 2026: bisherige einzelne JPEG-Abfrage 9,07 s bzw.
2,69 s; neuer dauerhaft laufender Cache maximal 0,108 ms Lesezeit bei rund
43 KB pro Bild. Die erste Aufnahme beim Start des Cache benötigte 6,12 s.
Dieser einmalige Vorlauf findet bei aktivem Standby vor dem Klingeln statt.
Im isolierten Test mit echter Kamera lieferte der gesamte Weg vom Klingeln
bis zur vollständigen JPEG-Antwort über lokales HTTP das Bild nach 32,36 ms.
