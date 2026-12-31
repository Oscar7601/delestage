param(
    [string]$NanoHost = "delestage@192.168.50.1"
)

$ErrorActionPreference = "Stop"

$remotePython = @'
from pymodbus.client import ModbusTcpClient

devices = [
    ("Controller", "192.168.50.10", [
        ("input", 1000, 6),
        ("input", 1010, 12),
    ]),
    ("Borne A", "192.168.50.21", [
        ("input", 100, 1),
        ("input", 108, 6),
        ("input", 114, 6),
        ("holding", 299, 1),
        ("holding", 332, 1),
        ("holding", 337, 1),
    ]),
    ("Borne B", "192.168.50.22", [
        ("input", 100, 1),
        ("input", 108, 6),
        ("input", 114, 6),
        ("holding", 299, 1),
        ("holding", 332, 1),
        ("holding", 337, 1),
    ]),
]

for name, host, reads in devices:
    client = ModbusTcpClient(host, port=502, timeout=3)
    try:
        if not client.connect():
            print("%s: connexion Modbus impossible" % name)
            continue
        for kind, address, count in reads:
            try:
                if kind == "input":
                    response = client.read_input_registers(address, count=count, slave=1)
                else:
                    response = client.read_holding_registers(address, count=count, slave=1)
                if response.isError():
                    print("%s %s @%d: ERREUR %s" % (name, kind, address, response))
                else:
                    print("%s %s @%d: %s" % (name, kind, address, response.registers))
            except Exception as exc:
                print("%s %s @%d: ECHEC %s: %s" % (name, kind, address, type(exc).__name__, exc))
    except Exception as exc:
        print("%s: ECHEC CONNEXION %s: %s" % (name, type(exc).__name__, exc))
    finally:
        try:
            client.close()
        except Exception:
            pass
'@

$encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($remotePython))
$remoteCommand = "echo $encoded | base64 -d | python3 -"

Write-Host "Diagnostic Modbus en lecture seule sur $NanoHost"
Write-Host "Aucun registre ne sera ecrit et le controleur de delestage ne sera pas lance."
Write-Host "Les mesures du Controller ne sont pas exploitables sans pinces amperemetriques."
Write-Host "SolarEdge non teste : son port LAN n'est pas connecte."
ssh $NanoHost $remoteCommand
if ($LASTEXITCODE -ne 0) {
    throw "SSH a retourne le code $LASTEXITCODE"
}
