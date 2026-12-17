# Öffentliche Veröffentlichung

Die laufende Entwicklungsinstallation darf persönliche Namen, interne Adressen und
lokale Zugangsdaten enthalten. Diese Werte bleiben in config.json,
mqttConfig.json, fingerList.json, auth.json und .release-blocklist.local; alle
fünf Dateien sind von Git beziehungsweise vom Deployment-Archiv ausgeschlossen.

Vor einem öffentlichen GitHub-Push:

1. Persönliche Namen, Hostnamen und projektspezifische Begriffe zeilenweise in
   .release-blocklist.local eintragen.
2. python deploy/public-release-check.py ausführen.
3. Gemeldete private IP-Adressen durch neutrale Beispiele aus TEST-NET
   (192.0.2.0/24, 198.51.100.0/24 oder 203.0.113.0/24) ersetzen.
4. Benutzernamen, lokale Pfade und Wiederherstellungs-Vorgaben in generische
   Parameter beziehungsweise Beispiele umwandeln.
5. Mit git status --short und git diff --cached kontrollieren, dass keine
   Konfigurations-, Auth-, Schlüssel- oder Bilddateien aufgenommen wurden.
6. Erst danach den Veröffentlichungsscheck erneut ausführen und pushen.

Der Check ist eine zusätzliche Schranke und ersetzt keine manuelle Prüfung des
vollständigen Git-Verlaufs. Bereits früher eingecheckte Geheimnisse müssen
widerrufen und gegebenenfalls aus der Historie entfernt werden.
