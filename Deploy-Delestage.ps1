[CmdletBinding()]
param(
    [string]$NanoUser = "delestage",
    [string]$NanoHost = "192.168.50.1",
    [string]$BackupRoot = (Join-Path $env:USERPROFILE "Desktop\NanoPi_Backup"),
    [string]$Repository = "Oscar7601/delestage",
    [string]$SourceRef = "vibe/v4-demandes-voiture-fea392",
    [string[]]$RestartServices = @(),
    [switch]$BackupOnly,
    [switch]$SkipTagsConfiguration
)

$ErrorActionPreference = "Stop"
$files = @(
    "delestage_bonvillars.py",
    "dashboard_web.py",
    "simu_bonvillars.py",
    "delestage_core.py",
    "tag_store.py",
    "pam_auth.py",
    "simulation_pack.py",
    "simulation_client.py",
    "goe_core.png",
    "goe_controller.webp",
    "nanopi_r2s.png",
    "solaredge_se10k.webp",
    "switch_delta.png",
    "switch_tenda.png",
    "tesla_model3.png",
    "tucson.webp"
)

function Invoke-Checked {
    param(
        [string]$FilePath,
        [string[]]$Arguments
    )
    Write-Host "> $FilePath $($Arguments -join ' ')"
    & $FilePath @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Échec de $FilePath (code $LASTEXITCODE)"
    }
}

foreach ($service in $RestartServices) {
    if ($service -notmatch '^[A-Za-z0-9_.@-]+$') {
        throw "Nom de service système invalide : $service"
    }
}

foreach ($command in @("ssh", "scp", "tar")) {
    if (-not (Get-Command $command -ErrorAction SilentlyContinue)) {
        throw "Commande Windows requise introuvable : $command"
    }
}

$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$backupDir = Join-Path $BackupRoot "sauvegarde_$stamp"
$backupFiles = Join-Path $backupDir "fichiers"
$localBackup = Join-Path $backupDir "nano_backup.tar.gz"
$remoteBackup = "/tmp/delestage_backup_$stamp.tar.gz"
$stage = Join-Path $env:TEMP "delestage_deploy_$stamp"
$stageTarget = Join-Path $stage "opt\delestage"
$deployArchive = Join-Path $stage "delestage_deploy.tar.gz"
$remoteDeploy = "/tmp/delestage_deploy_$stamp.tar.gz"

New-Item -ItemType Directory -Path $backupFiles -Force | Out-Null
New-Item -ItemType Directory -Path $stageTarget -Force | Out-Null

Write-Host "1/6 Sauvegarde distante de /opt/delestage et /dev/shm..."
$remoteBackupCommand = "cd / && tar -czf $remoteBackup --exclude='dev/shm/trace*' --exclude='dev/shm/delestage_detected_*' --exclude='dev/shm/etat_temps_reel.json' --exclude='dev/shm/delestage_simulation_session.json' opt/delestage dev/shm etc/systemd/system/dashboard.service etc/systemd/system/dashboard.service.d etc/systemd/system/delestage.service" + ' $(if [ -d etc/systemd/system/delestage.service.d ]; then echo etc/systemd/system/delestage.service.d; fi)'
Invoke-Checked -FilePath "ssh" -Arguments @("${NanoUser}@${NanoHost}", $remoteBackupCommand)
Invoke-Checked -FilePath "scp" -Arguments @("${NanoUser}@${NanoHost}:$remoteBackup", $localBackup)
& ssh "${NanoUser}@${NanoHost}" "rm -f $remoteBackup"

Write-Host "2/6 Vérification et extraction de la sauvegarde Windows..."
Invoke-Checked -FilePath "tar" -Arguments @("-tzf", $localBackup)
Invoke-Checked -FilePath "tar" -Arguments @("-xzf", $localBackup, "-C", $backupFiles)
$manifestRows = Get-ChildItem -Path $backupFiles -Recurse -File | ForEach-Object {
    [pscustomobject]@{
        Fichier = $_.FullName
        Taille = $_.Length
        DerniereModification = $_.LastWriteTime
    }
}
$manifestRows | Export-Csv -Path (Join-Path $backupDir "manifest.csv") -NoTypeInformation -Encoding UTF8
Write-Host "Sauvegarde : $backupDir"
if ($BackupOnly) {
    Write-Host "Mode BackupOnly : aucun fichier du NanoPi n'a été modifié."
    exit 0
}

Write-Host "3/6 Préparation des fichiers révisés..."
$sourceDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$localSources = @($files | ForEach-Object { Join-Path $sourceDir $_ })
$useLocal = $true
foreach ($source in $localSources) {
    if (-not (Test-Path -Path $source -PathType Leaf)) {
        $useLocal = $false
        break
    }
}
foreach ($file in $files) {
    $destination = Join-Path $stageTarget $file
    if ($useLocal) {
        Copy-Item -Path (Join-Path $sourceDir $file) -Destination $destination -Force
    } else {
        $url = "https://raw.githubusercontent.com/$Repository/refs/heads/$SourceRef/$file"
        Write-Host "Téléchargement : $url"
        Invoke-WebRequest -Uri $url -UseBasicParsing -OutFile $destination
    }
}

Write-Host "4/6 Création de l'archive de déploiement..."
Invoke-Checked -FilePath "tar" -Arguments @("-czf", $deployArchive, "-C", $stage, "opt/delestage")
Invoke-Checked -FilePath "scp" -Arguments @($deployArchive, "${NanoUser}@${NanoHost}:$remoteDeploy")

Write-Host "5/6 Extraction et vérification syntaxique sur le NanoPi..."
Invoke-Checked -FilePath "ssh" -Arguments @("${NanoUser}@${NanoHost}", "cd /opt/delestage && tar -xzf $remoteDeploy --strip-components=2 && rm -f $remoteDeploy")
$remoteCheck = 'cd /opt/delestage && python3 -m py_compile delestage_bonvillars.py dashboard_web.py simu_bonvillars.py delestage_core.py tag_store.py pam_auth.py simulation_pack.py simulation_client.py; rc=$?; rm -rf __pycache__; exit $rc'
Invoke-Checked -FilePath "ssh" -Arguments @("${NanoUser}@${NanoHost}", $remoteCheck)

if (-not $SkipTagsConfiguration) {
    $tagsConf = "[Service]`nReadWritePaths=/opt/delestage`n"
    $tagsConfB64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($tagsConf))
    $remoteConfigure = "echo $tagsConfB64 | base64 -d > /tmp/delestage-zz-tags.conf && sudo install -D -m 644 /tmp/delestage-zz-tags.conf /etc/systemd/system/dashboard.service.d/zz-tags.conf && sudo install -D -m 644 /tmp/delestage-zz-tags.conf /etc/systemd/system/delestage.service.d/zz-tags.conf && sudo systemctl daemon-reload && rm -f /tmp/delestage-zz-tags.conf"
    Write-Host "6/6 Autorisation d'écriture des tags NFC sur les deux services..."
    Invoke-Checked -FilePath "ssh" -Arguments @("-t", "${NanoUser}@${NanoHost}", $remoteConfigure)
}
Write-Host "Déploiement terminé. Aucun service n'a été redémarré."
if ($RestartServices.Count -gt 0) {
    $serviceList = $RestartServices -join " "
    Invoke-Checked -FilePath "ssh" -Arguments @("-t", "${NanoUser}@${NanoHost}", "sudo systemctl restart $serviceList")
    Write-Host "Services redémarrés : $serviceList"
}
Write-Host "Vérification conseillée : ssh ${NanoUser}@${NanoHost} 'cd /opt/delestage && ls -l'"
