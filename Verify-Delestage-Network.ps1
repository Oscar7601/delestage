param(
    [string]$NanoHost = "delestage@192.168.50.1"
)

$ErrorActionPreference = "Stop"

$remotePython = @'
import socket

targets = [
    ("SolarEdge LAN - Modbus TCP", "192.168.1.50", 1502),
    ("Go-e Controller - Modbus TCP", "192.168.50.10", 502),
    ("Borne A - Modbus TCP", "192.168.50.21", 502),
    ("Borne A - HTTP", "192.168.50.21", 80),
    ("Borne B - Modbus TCP", "192.168.50.22", 502),
    ("Borne B - HTTP", "192.168.50.22", 80),
]

for label, host, port in targets:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(3.0)
    try:
        sock.connect((host, port))
        print("%s: TCP OK (%s:%d)" % (label, host, port))
    except Exception as exc:
        print("%s: TCP ECHEC (%s:%d) - %s: %s" % (label, host, port, type(exc).__name__, exc))
    finally:
        sock.close()
'@

$encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($remotePython))
$remoteCommand = "echo '=== IDENTITE ==='; hostname; id; echo '=== INTERFACES ==='; ip link show; echo '=== ADRESSES IPv4 ==='; ip -4 addr show; echo '=== ROUTES ==='; ip -4 route show; echo '=== ROUTE VERS SOLAREDGE ==='; ip -4 route get 192.168.1.50; echo '=== ROUTE VERS LE SWITCH ==='; ip -4 route get 192.168.50.10; echo '=== TESTS TCP EN LECTURE SEULE ==='; echo $encoded | base64 -d | python3 -"

Write-Host "Diagnostic en lecture seule sur $NanoHost"
Write-Host "Aucun registre ne sera lu ou ecrit ; seuls des ports TCP seront ouverts puis fermes."
ssh $NanoHost $remoteCommand
if ($LASTEXITCODE -ne 0) {
    throw "SSH a retourne le code $LASTEXITCODE"
}
