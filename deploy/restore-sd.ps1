[CmdletBinding()]
param()
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

function Step([string]$Text) { Write-Host ""; Write-Host "==> $Text" -ForegroundColor Cyan }
function Fail([string]$Message) { throw $Message }
function B64([string]$Value) { [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Value)) }
function Plain([Security.SecureString]$Value) {
    $p=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($Value)
    try { [Runtime.InteropServices.Marshal]::PtrToStringBSTR($p) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($p) }
}
function WifiPassword([string]$Ssid) {
    $profile=(& netsh.exe wlan show profile name="$Ssid" key=clear 2>$null)-join "`n"
    $line=$profile-split"`n"|Where-Object{$_-match'^\s*(Key Content|Schl.sselinhalt)\s*:'}|Select-Object -First 1
    if($line-and$line-match':\s*(.+?)\s*$'){return $Matches[1]}
    Plain (Read-Host "WLAN-Passwort fuer '$Ssid'" -AsSecureString)
}
function Imager {
    $paths=@("$env:ProgramFiles\Raspberry Pi Imager\rpi-imager.exe","${env:ProgramFiles(x86)}\Raspberry Pi Imager\rpi-imager.exe","$env:LOCALAPPDATA\Programs\Raspberry Pi Imager\rpi-imager.exe")
    $exe=$paths|Where-Object{$_-and(Test-Path $_)}|Select-Object -First 1
    if($exe){return $exe}
    Step "Raspberry Pi Imager 2.0.8 wird installiert"
    $setup=Join-Path $script:cache "imager-v2.0.8.exe"
    $hash="3a2eddf6598a6f1570ce683a76b2bfbe0e4b9ebfb24cde91ac0005140675cbf7"
    if(-not(Test-Path $setup)-or(Get-FileHash $setup -Algorithm SHA256).Hash.ToLowerInvariant()-ne$hash){
        Invoke-WebRequest "https://github.com/raspberrypi/rpi-imager/releases/download/v2.0.8/imager-v2.0.8.exe" -OutFile $setup
    }
    if((Get-FileHash $setup -Algorithm SHA256).Hash.ToLowerInvariant()-ne$hash){Fail "Imager-Pruefsumme falsch."}
    $p=Start-Process $setup -ArgumentList "/VERYSILENT","/NORESTART","/SUPPRESSMSGBOXES" -Wait -PassThru
    if($p.ExitCode){Fail "Imager-Installation fehlgeschlagen (Code $($p.ExitCode))."}
    $exe=$paths|Where-Object{$_-and(Test-Path $_)}|Select-Object -First 1
    if(-not$exe){Fail "rpi-imager.exe wurde nicht gefunden."}
    $exe
}
function TargetDisk {
    $disks=@(Get-Disk|Where-Object{-not$_.IsBoot-and-not$_.IsSystem-and$_.OperationalStatus-eq"Online"-and$_.Size-ge14GB-and$_.Size-le256GB-and$_.BusType-in@("USB","SD","MMC")})
    if(-not$disks){Fail "Keine geeignete SD-Karte (14-256 GB, USB/SD/MMC) gefunden."}
    Write-Host "Gefundene Wechseldatentraeger:" -ForegroundColor Yellow
    foreach($d in $disks){
        $letters=@(Get-Partition -DiskNumber $d.Number -ErrorAction SilentlyContinue|Get-Volume -ErrorAction SilentlyContinue|Where-Object DriveLetter|ForEach-Object DriveLetter)
        $lt=if($letters){($letters-join":, ")+":"}else{"ohne Laufwerksbuchstaben"}
        Write-Host ("  Datentraeger {0}: {1:N1} GB, {2}, {3}, {4}"-f$d.Number,($d.Size/1GB),$d.FriendlyName,$d.BusType,$lt)
    }
    $default=$null;$g=Get-Partition -DriveLetter G -ErrorAction SilentlyContinue
    if($g){$default=$disks|Where-Object Number-eq$g.DiskNumber|Select-Object -First 1}
    if(-not$default-and$disks.Count-eq1){$default=$disks[0]}
    $prompt=if($default){"Nummer der SD-Karte [Standard $($default.Number)]"}else{"Nummer der SD-Karte"}
    $n=Read-Host $prompt;if([string]::IsNullOrWhiteSpace($n)-and$default){$n=[string]$default.Number}
    if($n-notmatch'^\d+$'){Fail "Ungueltige Datentraegernummer."}
    $target=$disks|Where-Object Number-eq([int]$n)|Select-Object -First 1
    if(-not$target){Fail "Datentraeger nicht freigegeben."}
    Write-Host "ACHTUNG: Datentraeger $($target.Number) ($($target.FriendlyName), $([math]::Round($target.Size/1GB,1)) GB) wird vollstaendig geloescht." -ForegroundColor Red
    if((Read-Host "Exakt LOESCHEN eingeben")-cne"LOESCHEN"){Fail "Abgebrochen; nichts geloescht."}
    $target
}

try {
    $admin=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if(-not$admin.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){Fail "Administratorrechte fehlen."}
    $root=(Resolve-Path(Join-Path $PSScriptRoot "..")).Path
    # Persoenliche Werte aus site.local.json (nicht versioniert, Vorlage: site.example.json)
    $siteFile=Join-Path $root "site.local.json"
    $site=if(Test-Path -LiteralPath $siteFile){Get-Content -LiteralPath $siteFile -Raw -Encoding UTF8|ConvertFrom-Json}else{[pscustomobject]@{}}
    $appUser=if($site.AppUser){$site.AppUser}else{"nexus"}
    if($appUser -notmatch '^[a-z_][a-z0-9_-]*$'){Fail "Ungueltiger Linux-Benutzername: $appUser"}
    $lan=if($site.LanAddress){$site.LanAddress}else{""}
    if($lan -and $lan -notmatch '^[A-Za-z0-9.:-]+$'){Fail "Ungueltige LAN-Adresse: $lan"}
    $script:cache=Join-Path $env:LOCALAPPDATA "NexusEntry-Recovery\cache"
    $work=Join-Path $env:TEMP ("nexusentry-recovery-"+[Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $script:cache,$work|Out-Null
    Write-Host "NexusEntry SD-Wiederherstellung" -ForegroundColor Green
    Write-Host "Pi Zero 2 W / Bookworm Lite 64-bit / energiesparende Headless-Konfiguration"
    $disk=TargetDisk
    $defaultSsid=if($site.WifiSsid){$site.WifiSsid}else{""}
    $input=Read-Host "WLAN-Name [$defaultSsid]";$ssid=if([string]::IsNullOrWhiteSpace($input)){$defaultSsid}else{$input.Trim()}
    if([string]::IsNullOrWhiteSpace($ssid)){Fail "Kein WLAN-Name angegeben."}
    $wifi=WifiPassword $ssid;if([string]::IsNullOrEmpty($wifi)){Fail "Kein WLAN-Passwort gefunden."}

    Step "SSH-Schluessel wird vorbereitet"
    $key=if($site.IdentityFile){[Environment]::ExpandEnvironmentVariables($site.IdentityFile)}else{Join-Path $env:USERPROFILE ".ssh\nexusentry_ed25519"}
    if(-not(Test-Path $key)){New-Item -ItemType Directory -Force (Split-Path $key)|Out-Null;& ssh-keygen.exe -q -t ed25519 -N "" -C nexusentry-recovery -f $key;if($LASTEXITCODE){Fail "SSH-Schluessel fehlgeschlagen."}}
    $pub=(& ssh-keygen.exe -y -f $key|Select-Object -First 1).Trim()
    if(-not$pub.StartsWith("ssh-ed25519 ")){Fail "SSH-Schluessel ungueltig."}

    Step "Aktueller NexusEntry-Stand wird gepackt"
    $archive=Join-Path $work "nexusentry.tar.gz"
    Push-Location $root
    try{& tar.exe -czf $archive --exclude=.git --exclude=.vscode --exclude=.agents --exclude=3D_Model --exclude=__pycache__ --exclude=.venv --exclude=config.json --exclude=mqttConfig.json --exclude=fingerList.json --exclude=auth.json --exclude=jarvis_identity.json --exclude=.release-blocklist.local --exclude=site.local.json --exclude=outputs --exclude=.codex-attachments --exclude=.codex-remote-attachments --exclude=UEBERGABE*.md .;if($LASTEXITCODE){Fail "Archivierung fehlgeschlagen."}}finally{Pop-Location}
    $payload=[Convert]::ToBase64String([IO.File]::ReadAllBytes($archive))
    $payload=[regex]::Replace($payload,'.{1,76}',{param($m)$m.Value+"`n"}).TrimEnd()

    Step "Automatische Erstinstallation wird erzeugt"
    $first=Join-Path $work "firstrun.sh"
    $template=@'
#!/usr/bin/env bash
set -euo pipefail
exec > >(tee -a /var/log/nexusentry-firstboot.log) 2>&1
APP_USER=__USER__
SSID="$(printf %s __SSID__|base64 -d)"
WIFI_PASSWORD="$(printf %s __WIFI__|base64 -d)"
PUBLIC_KEY="$(printf %s __KEY__|base64 -d)"
hostnamectl set-hostname nexusentry
sed -i -E 's/^(127\.0\.1\.1[[:space:]]+).*/\1nexusentry/' /etc/hosts
id "$APP_USER">/dev/null 2>&1||useradd -m -s /bin/bash "$APP_USER"
passwd -l "$APP_USER"||true
install -d -m 0700 -o "$APP_USER" -g "$APP_USER" "/home/$APP_USER/.ssh"
printf '%s\n' "$PUBLIC_KEY">"/home/$APP_USER/.ssh/authorized_keys"
chown -R "$APP_USER:$APP_USER" "/home/$APP_USER/.ssh"
chmod 0600 "/home/$APP_USER/.ssh/authorized_keys"
printf '%s ALL=(ALL) NOPASSWD: ALL\n' "$APP_USER">"/etc/sudoers.d/90-$APP_USER"
chmod 0440 "/etc/sudoers.d/90-$APP_USER"
install -d /etc/ssh/sshd_config.d
printf 'PasswordAuthentication no\nPermitRootLogin no\nPubkeyAuthentication yes\n'>/etc/ssh/sshd_config.d/90-nexusentry.conf
systemctl enable ssh
nmcli connection delete "$SSID" 2>/dev/null||true
nmcli connection add type wifi ifname wlan0 con-name "$SSID" ssid "$SSID"
nmcli connection modify "$SSID" wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$WIFI_PASSWORD" connection.autoconnect yes ipv4.method auto ipv6.method disabled
raspi-config nonint do_wifi_country DE 2>/dev/null||true
nmcli connection up "$SSID"||true
install -d /usr/local/share/nexusentry-recovery
base64 -d >/usr/local/share/nexusentry-recovery/app.tar.gz <<'PAYLOAD'
__PAYLOAD__
PAYLOAD
chmod 0600 /usr/local/share/nexusentry-recovery/app.tar.gz
cat >/usr/local/sbin/nexusentry-bootstrap <<'BOOTSTRAP'
#!/usr/bin/env bash
set -euo pipefail
exec > >(tee -a /var/log/nexusentry-bootstrap.log) 2>&1
ROOT=/opt/fingerprint-doorbell
USER=__USER__
RELEASE="$ROOT/releases/recovery-$(date +%Y%m%d-%H%M%S)"
nm-online -s -q --timeout=180||true
for n in $(seq 1 30);do getent hosts deb.debian.org>/dev/null&&break;sleep 10;done
getent hosts deb.debian.org>/dev/null
install -d -o "$USER" -g "$USER" "$ROOT/shared" "$RELEASE"
tar -xzf /usr/local/share/nexusentry-recovery/app.tar.gz -C "$RELEASE"
find "$RELEASE" -type f \( -name '*.sh' -o -name '*.service' -o -name '*.yaml' \) -exec sed -i 's/\r$//' {} +
cat >"$ROOT/shared/config.json" <<'JSON'
{"Speaker Enable Pin":1,"Speaker Enable Active High":true,"Audio Capture Device":"plughw:CARD=sndrpigooglevoi,DEV=0","Audio Playback Device":"default","Speaker Volume Percent":100,"Bell Pin":23,"Bell Active Low":false,"Aux Input 1 Pin":17,"Aux Input 2 Pin":27}
JSON
printf '{}\n'>"$ROOT/shared/mqttConfig.json";printf '{}\n'>"$ROOT/shared/fingerList.json"
chown -R "$USER:$USER" "$ROOT"
bash "$RELEASE/deploy/configure-system.sh" "$USER"
SUDO_USER="$USER" bash "$RELEASE/deploy/install.sh" "$ROOT" fingerprint-doorbell "__LAN__"
for f in config.json mqttConfig.json fingerList.json;do ln -sfn "$ROOT/shared/$f" "$RELEASE/$f";done
ln -sfn "$RELEASE" "$ROOT/current";chown -h "$USER:$USER" "$ROOT/current"
systemctl daemon-reload
systemctl enable --now caddy fingerprint-doorbell fingerprint-doorbell-media
systemctl disable nexusentry-bootstrap.service
rm -f /etc/systemd/system/nexusentry-bootstrap.service /usr/local/share/nexusentry-recovery/app.tar.gz
systemctl daemon-reload;sync;reboot
BOOTSTRAP
chmod 0700 /usr/local/sbin/nexusentry-bootstrap
cat >/etc/systemd/system/nexusentry-bootstrap.service <<'EOF'
[Unit]
Description=NexusEntry einmalige Wiederherstellung
After=NetworkManager.service
Wants=NetworkManager.service
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/nexusentry-bootstrap
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable nexusentry-bootstrap.service
unset WIFI_PASSWORD
case "$0" in /boot/*|/boot/firmware/*) rm -f -- "$0";; esac
systemctl start nexusentry-bootstrap.service
exit 0
'@
    $text=$template.Replace("__SSID__",(B64 $ssid)).Replace("__WIFI__",(B64 $wifi)).Replace("__KEY__",(B64 $pub)).Replace("__USER__",$appUser).Replace("__LAN__",$lan).Replace("__PAYLOAD__",$payload)
    [IO.File]::WriteAllText($first,($text-replace"`r`n","`n"),[Text.UTF8Encoding]::new($false))
    $wifi=$null;$text=$null;$payload=$null

    Step "Raspberry Pi OS wird geladen und geprueft"
    $image=Join-Path $script:cache "2025-05-13-raspios-bookworm-arm64-lite.img.xz"
    $url="https://downloads.raspberrypi.com/raspios_lite_arm64/images/raspios_lite_arm64-2025-05-13/2025-05-13-raspios-bookworm-arm64-lite.img.xz"
    $hash="62d025b9bc7ca0e1facfec74ae56ac13978b6745c58177f081d39fbb8041ed45"
    if(-not(Test-Path $image)-or(Get-FileHash $image -Algorithm SHA256).Hash.ToLowerInvariant()-ne$hash){Invoke-WebRequest $url -OutFile $image}
    if((Get-FileHash $image -Algorithm SHA256).Hash.ToLowerInvariant()-ne$hash){Fail "OS-Pruefsumme falsch."}
    $imager=Imager
    Step "Datentraeger $($disk.Number) wird beschrieben und verifiziert"
    & $imager --cli --first-run-script $first $image "\\.\PhysicalDrive$($disk.Number)"
    if($LASTEXITCODE){Fail "Raspberry Pi Imager meldet Fehlercode $LASTEXITCODE."}
    Write-Host "";Write-Host "FERTIG: SD-Karte sicher entfernen und in den Pi Zero 2 W einsetzen." -ForegroundColor Green
    Write-Host "Der erste Start dauert etwa 15-30 Minuten und endet mit einem Neustart."
    $webUrl=if($lan){"https://$lan"}else{"https://nexusentry.local"}
    Write-Host "Danach: $webUrl | SSH: $appUser@nexusentry.local"
}catch{Write-Host "";Write-Host "FEHLER: $($_.Exception.Message)" -ForegroundColor Red;$failed=$true}
finally{if($work-and(Test-Path $work)){Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue};Write-Host "";Read-Host "Enter druecken zum Schliessen"}
if($failed){exit 1}
