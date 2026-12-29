[CmdletBinding()]
param(
    [string]$NanoUser = "delestage",
    [string]$NanoHost = "192.168.50.1",
    [ValidateRange(1024, 65535)]
    [int]$DashboardPort = 8080,
    [string]$BackupRoot = (Join-Path $env:USERPROFILE "Desktop\NanoPi_Backup"),
    [string]$Repository = "Oscar7601/delestage",
    [string]$SourceRef = "vibe/v4-demandes-voiture-fea392",
    [ValidateSet("Start", "Stop")]
    [string]$Action = "Start"
)

$ErrorActionPreference = "Stop"
if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
}

if ($NanoUser -notmatch '^[A-Za-z0-9_.-]+$') {
    throw "Nom d'utilisateur SSH invalide."
}
if ($NanoHost -notmatch '^[A-Za-z0-9_.-]+$') {
    throw "Nom ou adresse IP du NanoPi invalide."
}
if ($Repository -notmatch '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$') {
    throw "Dépôt GitHub invalide."
}
if ($SourceRef -notmatch '^[A-Za-z0-9_./-]+$') {
    throw "Référence GitHub invalide."
}
if (-not (Get-Command ssh -ErrorAction SilentlyContinue)) {
    throw "OpenSSH est requis sur le PC Windows."
}

function Convert-ToRemoteCommand {
    param(
        [string]$Script,
        [string[]]$Arguments
    )
    $script = $Script.Replace("`r", "")
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($script)
    $encoded = [Convert]::ToBase64String($bytes)
    $argumentList = $Arguments -join ' '
    return "printf '%s' '$encoded' | base64 -d | bash -s -- $argumentList"
}

function Invoke-RemoteScript {
    param(
        [string]$Script,
        [string[]]$Arguments
    )
    $command = Convert-ToRemoteCommand -Script $Script -Arguments $Arguments
    $output = & ssh "${NanoUser}@${NanoHost}" $command
    if ($LASTEXITCODE -ne 0) {
        throw "Échec de la commande distante (code $LASTEXITCODE) : $output"
    }
    return $output
}

$logFile = "/tmp/delestage_dashboard_test_${DashboardPort}.log"

if ($Action -eq "Stop") {
    $stopScript = @'
set -u
port="$1"
pid_file="/tmp/delestage_dashboard_test_${port}.pid"
if [ ! -f "$pid_file" ]; then
    echo "Aucun dashboard de test à arrêter sur ce port."
else
    pid="$(cat "$pid_file")"
    case "$pid" in
        ''|*[!0-9]*)
            echo "Fichier PID invalide ; aucun processus arrêté." >&2
            exit 2
            ;;
    esac
    if kill -0 "$pid" 2>/dev/null; then
        cmdline="$(tr '\000' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"
        case "$cmdline" in
            *dashboard_web.py*)
                kill "$pid" || exit 4
                ;;
            *)
                echo "Le PID ne correspond pas au dashboard de test ; aucun processus arrêté." >&2
                exit 3
                ;;
        esac
    fi
    rm -f "$pid_file"
    echo "Dashboard de test arrêté. delestage.service n'a pas été touché."
fi
:
'@
    Invoke-RemoteScript -Script $stopScript -Arguments @($DashboardPort)
    return
}

$preflightScript = @'
set -u
port="$1"
pid_file="/tmp/delestage_dashboard_test_${port}.pid"
if systemctl is-active --quiet delestage.service; then
    echo "delestage.service est actif ; ce test refuse de continuer." >&2
    exit 2
fi
if ps -ef | grep '[d]elestage_bonvillars.py' >/dev/null 2>&1; then
    echo "Un contrôleur delestage_bonvillars.py tourne ; ce test refuse de continuer." >&2
    exit 3
fi
if [ -f "$pid_file" ]; then
    old_pid="$(cat "$pid_file" 2>/dev/null || true)"
    if [ -n "$old_pid" ] && kill -0 "$old_pid" 2>/dev/null; then
        echo "Un dashboard de test tourne déjà sur le port $port." >&2
        exit 4
    fi
    rm -f "$pid_file"
fi
:
'@

$preflightCommand = Convert-ToRemoteCommand -Script $preflightScript -Arguments @($DashboardPort)
$preflightOutput = & ssh "${NanoUser}@${NanoHost}" $preflightCommand
$preflightCode = $LASTEXITCODE
if ($preflightCode -ne 0) {
    throw "Précontrôle refusé (code $preflightCode) : $preflightOutput"
}

$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$deploymentScript = Join-Path $env:TEMP "Deploy-Delestage-$stamp.ps1"
$deploymentUrl = "https://raw.githubusercontent.com/$Repository/refs/heads/$SourceRef/Deploy-Delestage.ps1"
Write-Host "Téléchargement du script de sauvegarde et déploiement..."
Invoke-WebRequest -Uri $deploymentUrl -UseBasicParsing -OutFile $deploymentScript
Unblock-File -Path $deploymentScript
& $deploymentScript `
    -NanoUser $NanoUser `
    -NanoHost $NanoHost `
    -BackupRoot $BackupRoot `
    -Repository $Repository `
    -SourceRef $SourceRef `
    -RestartServices @() `
    -SkipTagsConfiguration
if ($LASTEXITCODE -ne 0) {
    throw "Le déploiement a échoué ; delestage.service n'a pas été redémarré."
}

$startScript = @'
set -u
port="$1"
host="$2"
pid_file="/tmp/delestage_dashboard_test_${port}.pid"
log_file="/tmp/delestage_dashboard_test_${port}.log"
tags_file="/tmp/delestage_dashboard_test_tags_${port}.json"
session_file="/tmp/delestage_dashboard_test_session_${port}.json"
cd /opt/delestage || exit 1
rm -f "$pid_file" "$session_file"
nohup env \
    DELESTAGE_DASHBOARD_HOST="$host" \
    DELESTAGE_DASHBOARD_PORT="$port" \
    DELESTAGE_NANOPI_HOST="$host" \
    DELESTAGE_NANOPI_PORT="$port" \
    DELESTAGE_STATE="/dev/shm/etat_temps_reel.json" \
    DELESTAGE_TRACE_DIR="/dev/shm" \
    DELESTAGE_TAGS="$tags_file" \
    DELESTAGE_SIMULATION_STATE="$session_file" \
    python3 -B dashboard_web.py >"$log_file" 2>&1 < /dev/null &
pid=$!
echo "$pid" >"$pid_file"
sleep 1
if ! kill -0 "$pid" 2>/dev/null; then
    cat "$log_file" >&2
    rm -f "$pid_file"
    exit 5
fi
echo "Dashboard de test démarré (PID $pid)."
'@

Invoke-RemoteScript -Script $startScript -Arguments @($DashboardPort, $NanoHost)
$baseUrl = "http://${NanoHost}:${DashboardPort}"
$ready = $false
for ($attempt = 1; $attempt -le 15; $attempt++) {
    try {
        $response = Invoke-WebRequest -Uri "$baseUrl/" -UseBasicParsing -TimeoutSec 2
        if ($response.StatusCode -eq 200) {
            $ready = $true
            break
        }
    } catch {
        Start-Sleep -Seconds 1
    }
}
if (-not $ready) {
    throw "Le dashboard ne répond pas sur $baseUrl. Consultez $logFile sur le NanoPi."
}
$imageResponse = Invoke-WebRequest -Uri "$baseUrl/api/goe-core.png" -UseBasicParsing -TimeoutSec 5
if ($imageResponse.StatusCode -ne 200) {
    throw "La photo Go-e Core ne répond pas sur $baseUrl."
}

Write-Host "Dashboard de test : $baseUrl/"
Write-Host "La photo Go-e Core répond correctement."
Write-Host "delestage.service n'a pas été démarré ni redémarré."
Write-Host "Pour arrêter uniquement ce dashboard : relance ce script avec -Action Stop."
