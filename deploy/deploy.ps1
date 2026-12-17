param(
    [string]$PiHost = "",
    [string]$IdentityFile = "",
    [string]$LanAddress = "",
    [string]$KnownHostsFile = "",
    [string]$AppRoot = "/opt/fingerprint-doorbell",
    [string]$AppUser = "",
    [string]$ServiceName = "fingerprint-doorbell",
    [switch]$Install
)
$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
# Persoenliche Werte stehen in site.local.json (nicht versioniert, Vorlage: site.example.json).
$siteFile = Join-Path $projectRoot "site.local.json"
if (Test-Path -LiteralPath $siteFile) {
    $site = Get-Content -LiteralPath $siteFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not $PiHost -and $site.PiHost) { $PiHost = $site.PiHost }
    if (-not $IdentityFile -and $site.IdentityFile) { $IdentityFile = [Environment]::ExpandEnvironmentVariables($site.IdentityFile) }
    if (-not $LanAddress -and $site.LanAddress) { $LanAddress = $site.LanAddress }
}
if (-not $PiHost) { throw "Kein Ziel: -PiHost benutzer@adresse angeben oder site.local.json anlegen (Vorlage: site.example.json)." }
if ($LanAddress -and $LanAddress -notmatch '^[A-Za-z0-9.:-]+$') { throw "Ungueltige LAN-Adresse: $LanAddress" }
$release = Get-Date -Format "yyyyMMdd-HHmmss"
$remoteRelease = "$AppRoot/releases/$release"
$archive = Join-Path $env:TEMP "fingerprint-doorbell-$release.tar.gz"
$sshOptions = @("-o", "BatchMode=yes", "-o", "ConnectTimeout=10")
if ($IdentityFile) {
    $sshOptions += @("-i", $IdentityFile)
}
if (-not $AppUser) {
    if ($PiHost.Contains("@")) {
        $AppUser = ($PiHost -split "@", 2)[0]
    } else {
        $AppUser = ((ssh @sshOptions $PiHost id -un) | Select-Object -Last 1).Trim()
        if ($LASTEXITCODE -ne 0) { throw "Der Benutzer des Raspberry Pi konnte nicht ermittelt werden." }
    }
}
if ($AppUser -notmatch '^[a-z_][a-z0-9_-]*[$]?$') { throw "Ungueltiger Linux-Benutzername: $AppUser" }

if ($KnownHostsFile) {
    $sshOptions += @(
        "-o", "UserKnownHostsFile=$KnownHostsFile", "-o", "StrictHostKeyChecking=yes"
    )
}
try {
    Push-Location $projectRoot
    tar -czf $archive --exclude=.git --exclude=.vscode --exclude=3D_Model --exclude=__pycache__ --exclude=.venv --exclude=config.json --exclude=mqttConfig.json --exclude=fingerList.json --exclude=auth.json --exclude=jarvis_identity.json --exclude=.release-blocklist.local --exclude=site.local.json --exclude=outputs --exclude=.agents --exclude=.codex-attachments --exclude=.codex-remote-attachments --exclude=UEBERGABE*.md .
    if ($LASTEXITCODE -ne 0) { throw "Das Deployment-Archiv konnte nicht erstellt werden." }
    ssh @sshOptions -t $PiHost "sudo mkdir -p '$remoteRelease' '$AppRoot/shared' && sudo chown -R `$(id -un):`$(id -gn) '$AppRoot'"
    if ($LASTEXITCODE -ne 0) { throw "Das Release-Verzeichnis konnte nicht angelegt werden." }
    scp @sshOptions $archive "${PiHost}:/tmp/fingerprint-doorbell-release.tar.gz"
    if ($LASTEXITCODE -ne 0) { throw "Der Upload ist fehlgeschlagen." }
    ssh @sshOptions $PiHost "tar -xzf /tmp/fingerprint-doorbell-release.tar.gz -C '$remoteRelease' && rm /tmp/fingerprint-doorbell-release.tar.gz && find '$remoteRelease' -type f \( -name '*.sh' -o -name '*.service' -o -name '*.yaml' \) -exec sed -i 's/\x0D`$//' {} + && for f in config.json mqttConfig.json fingerList.json auth.json jarvis_identity.json; do ln -sfn '$AppRoot/shared/'`$f '$remoteRelease/'`$f; done"
    if ($LASTEXITCODE -ne 0) { throw "Das Release konnte nicht entpackt werden." }
    ssh @sshOptions $PiHost "sed -e 's|@@APP_ROOT@@|$AppRoot|g' '$remoteRelease/deploy/go2rtc.yaml' > '$AppRoot/shared/go2rtc.yaml'"
    if ($LASTEXITCODE -ne 0) { throw "Die Medienkonfiguration konnte nicht aktualisiert werden." }
    if ($Install) {
        ssh @sshOptions -t $PiHost "sudo bash '$remoteRelease/deploy/install.sh' '$AppRoot' '$ServiceName'"
        if ($LASTEXITCODE -ne 0) { throw "Die Erstinstallation ist fehlgeschlagen." }
    }
    ssh @sshOptions -t $PiHost sudo ln -sfn $remoteRelease "$AppRoot/current"
    if ($LASTEXITCODE -ne 0) { throw "Der current-Symlink konnte nicht gesetzt werden." }
    ssh @sshOptions -t $PiHost "sed -e 's|@@APP_ROOT@@|$AppRoot|g' -e 's|@@APP_USER@@|$AppUser|g' '$remoteRelease/deploy/fingerprint-doorbell.service' > '/tmp/$ServiceName.service' && sed -e 's|@@APP_ROOT@@|$AppRoot|g' -e 's|@@APP_USER@@|$AppUser|g' -e 's|@@SERVICE_NAME@@|$ServiceName|g' '$remoteRelease/deploy/fingerprint-doorbell-media.service' > '/tmp/$ServiceName-media.service' && sudo install -m 0644 '/tmp/$ServiceName.service' '/etc/systemd/system/$ServiceName.service' && sudo install -m 0644 '/tmp/$ServiceName-media.service' '/etc/systemd/system/$ServiceName-media.service' && rm -f '/tmp/$ServiceName.service' '/tmp/$ServiceName-media.service'"
    if ($LASTEXITCODE -ne 0) { throw "Die systemd-Units konnten nicht aktualisiert werden." }
    ssh @sshOptions -t $PiHost "sudo install -d '/etc/systemd/system/$ServiceName.service.d' '/etc/systemd/system/$ServiceName-media.service.d' && sudo install -m 0644 '$remoteRelease/deploy/fingerprint-doorbell-hardening.conf' '/etc/systemd/system/$ServiceName.service.d/override.conf' && sudo install -m 0644 '$remoteRelease/deploy/fingerprint-doorbell-media-hardening.conf' '/etc/systemd/system/$ServiceName-media.service.d/override.conf' && sed -e 's|@@APP_USER@@|$AppUser|g' -e 's|@@SERVICE_NAME@@|$ServiceName|g' '$remoteRelease/deploy/polkit/50-nexusentry.rules' > /tmp/50-nexusentry.rules && sudo install -m 0644 /tmp/50-nexusentry.rules /etc/polkit-1/rules.d/50-nexusentry.rules && rm -f /tmp/50-nexusentry.rules && sudo systemctl daemon-reload"
    if ($LASTEXITCODE -ne 0) { throw "Die Diensthaertung konnte nicht installiert werden." }
    ssh @sshOptions -t $PiHost sudo systemctl restart "$ServiceName" "$ServiceName-media"
    if ($LASTEXITCODE -ne 0) { throw "Der Dienst konnte nicht gestartet werden." }
    ssh @sshOptions -t $PiHost "bash '$remoteRelease/deploy/render-caddyfile.sh' '$remoteRelease/deploy/Caddyfile' '$LanAddress' > /tmp/Caddyfile.nexusentry && sudo caddy validate --adapter caddyfile --config /tmp/Caddyfile.nexusentry && sudo install -m 0644 /tmp/Caddyfile.nexusentry /etc/caddy/Caddyfile && rm -f /tmp/Caddyfile.nexusentry && sudo systemctl reload caddy"
    if ($LASTEXITCODE -ne 0) { throw "Caddy-Konfiguration konnte nicht validiert oder geladen werden." }

    ssh @sshOptions -t $PiHost sudo systemctl --no-pager --full status "$ServiceName" "$ServiceName-media"
    if ($LASTEXITCODE -ne 0) { throw "Der Dienst meldet einen Fehlerstatus." }
    Write-Host "Deployment erfolgreich: $release"
    Write-Host "Rollback: ssh -t $PiHost sudo '$AppRoot/current/deploy/rollback.sh' '$AppRoot' '$ServiceName'"
}
finally {
    Pop-Location -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $archive -Force -ErrorAction SilentlyContinue
}
