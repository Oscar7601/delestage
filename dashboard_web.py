#!/usr/bin/env python3
import glob
import gzip
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pam_auth
from simulation_pack import SessionBusy, SimulationPackManager, WINDOWS_PACK_FILENAME
from tag_store import TagStore

TRACE_DIR = os.environ.get("DELESTAGE_TRACE_DIR", "/dev/shm")
TRACE_COURANTE = os.path.join(TRACE_DIR, "trace_courante.csv")
HISTORY_ENABLED = os.environ.get("DELESTAGE_HISTORY_ENABLED") == "1"
HISTORY_DIR = os.environ.get("DELESTAGE_HISTORY_DIR", "/opt/delestage/history")
HISTORY_MAX_POINTS = 2000
STATE_FILE = os.environ.get("DELESTAGE_STATE", "/dev/shm/etat_temps_reel.json")
GOE_IMAGE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "goe_core.png")
IMAGE_FILES = {
    "switch_tenda": ("switch_tenda.png", "image/png"),
    "nanopi_r2s": ("nanopi_r2s.png", "image/png"),
    "solaredge_se10k": ("solaredge_se10k.webp", "image/webp"),
    "goe_controller": ("goe_controller.webp", "image/webp"),
    "switch_delta": ("switch_delta.png", "image/png"),
    "tesla_model3": ("tesla_model3.png", "image/png"),
    "tucson": ("tucson.webp", "image/webp"),
}
TAGS_FILE = os.environ.get("DELESTAGE_TAGS", "/opt/delestage/tags.json")
TAG_STORE = TagStore(TAGS_FILE)
HOST = os.environ.get("DELESTAGE_DASHBOARD_HOST", "192.168.50.1")
PORT = int(os.environ.get("DELESTAGE_DASHBOARD_PORT", "80"))
SIMULATION_MANAGER = SimulationPackManager(
    state_file=os.environ.get("DELESTAGE_SIMULATION_STATE", "/dev/shm/delestage_simulation_session.json"),
    pack_path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "simulation_client.py"),
    nano_host=os.environ.get("DELESTAGE_SIMULATION_HOST", os.environ.get("DELESTAGE_NANOPI_HOST", "192.168.50.1")),
    nano_port=os.environ.get("DELESTAGE_SIMULATION_PORT", os.environ.get("DELESTAGE_NANOPI_PORT", str(PORT))),
)

_CPU_SAMPLE_LOCK = threading.Lock()
_CPU_SAMPLE = None


def _read_cpu_times():
    with open("/proc/stat", "r", encoding="ascii") as handle:
        fields = handle.readline().split()
    if not fields or fields[0] != "cpu" or len(fields) < 5:
        raise ValueError("stat CPU invalide")
    values = [int(value) for value in fields[1:]]
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return sum(values), idle


def cpu_percent():
    global _CPU_SAMPLE
    try:
        total, idle = _read_cpu_times()
    except (OSError, ValueError):
        return None
    sample = (time.monotonic(), total, idle)
    with _CPU_SAMPLE_LOCK:
        previous = _CPU_SAMPLE
        _CPU_SAMPLE = sample
        if previous is None:
            return None
        elapsed = sample[0] - previous[0]
        total_delta = sample[1] - previous[1]
        idle_delta = sample[2] - previous[2]
        if elapsed <= 0 or total_delta <= 0:
            return None
        return round(max(0.0, min(100.0, 100.0 * (total_delta - idle_delta) / total_delta)), 1)


def _category(identifier, label, value):
    return {"id": identifier, "label": label, "value": max(0, int(value))}


def memory_resource(values=None):
    try:
        if values is None:
            values = {}
            with open("/proc/meminfo", "r", encoding="ascii") as handle:
                for line in handle:
                    key, raw_value = line.split(":", 1)
                    values[key] = float(raw_value.strip().split()[0])
        total = int(float(values.get("MemTotal", 0)) * 1024)
        if total <= 0:
            return None
        free = int(max(0, min(total, float(values.get("MemFree", 0)) * 1024)))
        cache = int(max(0, min(
            total - free,
            (float(values.get("Buffers", 0)) + float(values.get("Cached", 0)) + float(values.get("SReclaimable", 0))) * 1024,
        )))
        other = int(max(0, min(
            total - free - cache,
            (float(values.get("Slab", 0)) - float(values.get("SReclaimable", 0)) + float(values.get("Shmem", 0))) * 1024,
        )))
        used = max(0, total - free - cache - other)
        return {
            "total": total,
            "percent": round(100.0 * (total - free) / total, 1),
            "categories": [
                _category("used", "Utilisée", used),
                _category("cache", "Cache / tampons", cache),
                _category("other", "Autres", other),
                _category("free", "Libre", free),
            ],
        }
    except (OSError, TypeError, ValueError, KeyError, IndexError):
        return None


def storage_resource(usage=None):
    try:
        if usage is None:
            usage = os.statvfs("/")
        fragment = usage.f_frsize or usage.f_bsize
        total = int(usage.f_blocks * fragment)
        if total <= 0:
            return None
        free = int(max(0, min(total, usage.f_bavail * fragment)))
        reserved = int(max(0, min(total - free, (usage.f_bfree - usage.f_bavail) * fragment)))
        used = int(max(0, min(total - free - reserved, (usage.f_blocks - usage.f_bfree) * fragment)))
        other = max(0, total - used - reserved - free)
        return {
            "total": total,
            "percent": round(100.0 * (total - free) / total, 1),
            "categories": [
                _category("used", "Utilisé", used),
                _category("reserved", "Réservé système", reserved),
                _category("other", "Autres", other),
                _category("free", "Libre", free),
            ],
        }
    except (OSError, TypeError, ValueError, AttributeError):
        return None


HTML = r"""<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='12' fill='%230f172a'/%3E%3Cpath d='M36 4 12 36h16l-4 24 28-34H36z' fill='%23fbbf24'/%3E%3C/svg%3E">
<title>Délestage Bonvillars</title>
<style>
body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;margin:0;padding:16px}h1{font-size:20px}.mode-badge{font-size:20px;line-height:1.2;padding:2px 10px;vertical-align:middle}.top{display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap}.tabs{display:flex;gap:8px;margin:16px 0;flex-wrap:wrap}.tab,button,.btn{background:#1e293b;color:#e2e8f0;border:1px solid #475569;border-radius:6px;padding:7px 11px;cursor:pointer;text-decoration:none}.tab.active{border-color:#38bdf8;color:#38bdf8}.panel{display:none}.panel.active{display:block}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:12px;align-items:start}.card{background:#1e293b;border:1px solid #334155;border-radius:9px;padding:13px}.card h2,.card h3{font-size:14px;color:#94a3b8;margin:0 0 9px}.badge{display:inline-block;border:1px solid #475569;border-radius:12px;padding:3px 8px;font-size:12px}.ok{color:#4ade80;border-color:#166534}.warn{color:#fbbf24;border-color:#92400e}.err{color:#f87171;border-color:#991b1b}.logs{background:#020617;border:1px solid #334155;border-radius:8px;padding:12px;font:12px monospace;line-height:1.2;height:14.4em;min-height:14.4em;overflow-y:auto;overflow-x:hidden;white-space:pre-wrap;overflow-wrap:anywhere;resize:vertical}table{border-collapse:collapse;width:100%;font-size:13px}th,td{text-align:left;padding:7px;border-bottom:1px solid #334155;vertical-align:top}input,select{background:#0f172a;color:#e2e8f0;border:1px solid #475569;border-radius:5px;padding:7px;margin:3px 0;max-width:100%}label{display:block;font-size:12px;color:#94a3b8;margin-top:7px}.actions{display:flex;gap:7px;flex-wrap:wrap;margin-top:10px}.note{font-size:12px;color:#94a3b8;line-height:1.5}#ramp{white-space:pre-line}pre{white-space:pre-wrap}.danger{color:#f87171}details{margin-top:6px}summary{cursor:pointer;color:#94a3b8}.goe-photo-card{text-align:left;display:flex;gap:12px;align-items:flex-start;min-height:430px}.goe-info{flex:1 1 auto;min-width:0}.goe-photo{position:relative;flex:0 0 clamp(170px,16vw,240px);width:100%;max-width:240px;aspect-ratio:800/1280;margin:0 0 0 auto}.goe-photo img{display:block;width:100%;height:100%}.goe-led{position:absolute;width:7px;height:7px;border-radius:50%;transform:translate(-50%,-50%);background:#2b303a;box-shadow:0 0 3px #0008}.goe-power{position:absolute;right:26%;top:67.8537%;transform:translateY(-50%);color:#fff;font-family:monospace;font-size:clamp(12px,1.2vw,20px);font-weight:700;pointer-events:none;text-align:right;white-space:nowrap;text-shadow:0 1px 2px #000}.photo-details{text-align:left;font-size:13px;line-height:1.55;color:#e2e8f0;margin:0}.wallbox-table{width:100%;border-collapse:collapse;table-layout:fixed;margin:6px 0;font:11px monospace}.wallbox-table td{padding:3px 4px;text-align:center;border-bottom:1px solid #334155}.wallbox-table td:first-child{width:38%;text-align:left}.wallbox-table .wallbox-table-empty{background:transparent;border:0}.wallbox-table .wallbox-table-heading{color:#94a3b8;font-weight:700}.photo-details span[data-photo-status]{font-size:12px;font-weight:700}.photo-automode{display:inline-block;border:1px solid transparent;border-radius:10px;padding:0 4px;line-height:1.35}.photo-automode.active{border-color:#cbd5e1;color:#f8fafc}.photo-legend{font-size:11px;margin-top:8px}.gauge-card{min-width:0;padding:10px}.gauge-legend{margin-bottom:8px}.gauges{display:grid;gap:4px;width:100%}.gauge-row{display:flex;gap:6px;align-items:flex-start;width:100%}.gauge-label{flex:0 0 30px;font-size:12px;color:#94a3b8;padding-top:3px}.gauge-main{flex:1 1 auto;min-width:0}.gauge-track{position:relative;height:16px;background:#0f172a;border:1px solid #475569;border-radius:4px}.gauge-fill{position:absolute;left:0;top:0;bottom:0;width:0;background:#38bdf8;border-radius:3px 0 0 3px;transition:width .25s}.gauge-fill.warn{background:#fbbf24}.gauge-fill.err{background:#f87171}.gauge-target,.gauge-limit{position:absolute;top:-4px;bottom:-4px;width:2px;background:#fbbf24}.gauge-limit{background:#f87171}.gauge-ticks{position:relative;height:12px;margin-top:1px;font-size:9px;color:#94a3b8}.gauge-tick{position:absolute;transform:translateX(-50%);white-space:nowrap}.gauge-tick:first-child{transform:none}.gauge-tick:last-child{transform:translateX(-100%)}.gauge-value{flex:0 0 64px;text-align:left;font:12px monospace;color:#e2e8f0;white-space:nowrap;padding-top:2px}.logs-card{margin-top:12px}.overview-grid{grid-template-columns:repeat(4,minmax(0,1fr));align-items:stretch}.overview-grid .gauge-card{display:flex;flex-direction:column}.overview-grid .gauge-card .gauge-value{flex:0 0 auto;min-width:52px;text-align:right}.overview-grid .gauge-card .intro-note,.overview-grid .gauge-card .phase-note{margin-top:auto;padding-top:8px}.secondary-grid{grid-template-columns:minmax(0,2fr) minmax(280px,1fr);align-items:stretch;margin-top:16px}.wallbox-pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;align-items:stretch}.secondary-grid .logs-card{margin-top:0;min-height:430px;display:flex;flex-direction:column;align-self:stretch;overflow:auto}.secondary-grid .logs-card .actions{margin-bottom:8px}.secondary-grid .logs-card .logs{flex:1 1 auto;height:14.4em;min-height:14.4em;resize:vertical;overflow-y:auto;overflow-x:hidden}.tags-grid{grid-template-columns:minmax(280px,1fr) minmax(0,2fr);align-items:start}.tags-grid .card{min-width:0}.tags-grid table{table-layout:fixed}.tags-grid td{overflow-wrap:anywhere}.tag-delete{display:inline;margin-left:5px;padding:2px 5px;font-size:11px}button:disabled{cursor:not-allowed;opacity:.45;background:#0f172a;color:#64748b}.history-controls{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px;margin:8px 0}.history-controls label{margin-top:0}@media(max-width:1200px){.overview-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.secondary-grid{grid-template-columns:1fr}.secondary-grid .logs-card{min-height:300px}.goe-photo-card{min-height:360px}}@media(max-width:800px){.overview-grid,.wallbox-pair,.tags-grid{grid-template-columns:1fr}.goe-photo-card{min-height:0;flex-wrap:wrap}.goe-photo{flex-basis:170px;margin:0 auto}.tags-grid{grid-template-columns:1fr}}
.resource-row td{padding-top:0;border-bottom:0}.metric-table .resource-metric-row td{border-bottom:0}.resource-line{display:flex;justify-content:space-between;gap:10px;margin-top:8px;font-size:13px}.resource-gauge{margin-top:4px}.resource-bar{display:flex;height:10px;background:#0f172a;border:1px solid #475569;border-radius:4px;overflow:hidden}.resource-segment{display:block;flex:0 0 auto;height:100%;min-width:0}.resource-legend{display:flex;flex-wrap:wrap;gap:3px 8px;margin-top:3px;font-size:9px;color:#94a3b8}.resource-legend span{white-space:nowrap}.resource-swatch{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:4px;vertical-align:middle}#health .card{padding:10px}#health .card h3{margin-bottom:6px}.metric-table{width:100%;border-collapse:collapse;table-layout:fixed}.metric-table td{padding:2px 8px;border-bottom:1px solid #334155;vertical-align:middle}.metric-table .metric-label{width:20%;color:#94a3b8}.metric-table .metric-label.resource-metric-label{color:#cbd5e1}.metric-table .metric-value{width:12%;text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap;font-weight:600}.metric-table .metric-chart{width:68%;padding-left:12px}.sparkline{display:block;width:100%;height:48px;min-width:0}@media(max-width:600px){.metric-table .metric-label{width:28%}.metric-table .metric-value{width:22%}.metric-table .metric-chart{width:50%}}.network-legend{display:flex;justify-content:center;flex-wrap:wrap;gap:4px 12px;margin-top:6px;font-size:10px;color:#94a3b8}.network-legend span{white-space:nowrap}.network-legend i{display:inline-block;width:16px;height:2px;margin-right:4px;vertical-align:middle}#network_diagram{display:flex;justify-content:center}#network_diagram svg{max-height:calc(100vh - 440px)}@media(max-width:650px){#network_diagram svg{max-height:none}}.cooldown-gauge{height:8px;background:#0f172a;border:1px solid #475569;border-radius:4px;overflow:hidden;margin:5px 0 8px}.cooldown-fill{height:100%;width:0;background:#fbbf24;transition:width .25s}.network-card-head{display:flex;justify-content:flex-start;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:6px}.network-card-head h3{margin:0}.network-view-controls{display:flex;align-items:center;gap:8px;flex-wrap:nowrap;border:1px solid #64748b;border-radius:6px;padding:4px 6px}.network-view-side{font-size:12px;font-weight:600;color:#94a3b8;white-space:nowrap}.network-view-side.active{color:#f8fafc}.network-toggle{position:relative;box-sizing:border-box;flex:0 0 64px;width:64px;height:30px;padding:0;border:2px solid #f8fafc;border-radius:999px;background:linear-gradient(90deg,#22c55e 0 50%,#dc2626 50% 100%);box-shadow:0 0 0 2px #0f172a,0 2px 6px #0008;cursor:pointer}.network-toggle[aria-pressed="true"]{background:linear-gradient(90deg,#dc2626 0 50%,#22c55e 50% 100%)}.network-toggle-thumb{position:absolute;top:3px;left:3px;width:20px;height:20px;border-radius:50%;background:#f8fafc;box-shadow:0 1px 3px #0008;transition:left .18s ease}.network-toggle[aria-pressed="true"] .network-toggle-thumb{left:37px}
.metric-table{display:flex;flex-direction:column;width:100%}.metric-row{display:grid;grid-template-columns:130px 130px minmax(0,1fr);column-gap:8px;align-items:center;min-width:0;padding:2px 0;border-bottom:0}.metric-row .metric-label,.metric-row .metric-value{width:auto;white-space:nowrap}.metric-row .metric-label{color:#94a3b8}.metric-row .metric-label.resource-metric-label{color:#cbd5e1}.metric-row .metric-value{text-align:left;font-variant-numeric:tabular-nums;white-space:nowrap;font-weight:600}.metric-row .metric-chart{width:auto;min-width:0;padding-left:12px}.metric-row.metric-separator{border-top:1px solid #475569;margin-top:4px;padding-top:6px}.sparkline{display:block;width:100%;height:48px;min-width:0}.sparkline svg{display:block;width:100%;height:48px}@media(max-width:600px){.metric-row{grid-template-columns:110px 105px minmax(0,1fr);column-gap:6px}.metric-row .metric-chart{padding-left:6px}.metric-row .metric-label,.metric-row .metric-value{white-space:normal}}
.energy-diagram{width:100%;background:#0f172a;border:1px solid #334155;border-radius:8px;overflow-x:auto}.energy-diagram svg{display:block;width:100%;height:auto;max-height:70vh}.energy-flow-path{stroke-dasharray:10 10;animation:energyFlow 1.2s linear infinite}.energy-values{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin-top:10px}.energy-value-card{background:#0f172a;border:1px solid #334155;border-radius:8px;padding:8px;min-width:0}.energy-value-card h4{font-size:12px;color:#94a3b8;margin:0 0 5px}.energy-value-card strong{display:block;font:700 16px monospace;color:#f8fafc}.energy-value-card span{display:block;font-size:11px;color:#cbd5e1;margin-top:3px}.energy-value-card small{display:block;font-size:9px;color:#94a3b8;margin-top:4px;overflow-wrap:anywhere}@keyframes energyFlow{to{stroke-dashoffset:-40}}@media(max-width:800px){.energy-values{grid-template-columns:repeat(2,minmax(0,1fr))}.energy-diagram svg{min-width:720px}}@media(prefers-reduced-motion:reduce){.energy-flow-path{animation:none}.energy-diagram animateMotion{display:none}}
</style></head><body>
<div class="top"><h1>⚡ Délestage dynamique — Bonvillars <span id="mode" class="badge mode-badge err">INDISPONIBLE</span></h1></div>
<div class="tabs">
<button class="tab active" onclick="showTab('overview',this)">Vue d'ensemble</button>
<button class="tab" onclick="showTab('health',this)">Santé</button>
<button class="tab" onclick="showTab('energy',this)">Flux d'énergie</button>
<button class="tab" onclick="showTab('tags',this)">Tags NFC</button>
<button class="tab" onclick="showTab('simulation',this)">Mode simulation</button>
<!-- HISTORY_TAB -->
</div>
<section id="overview" class="panel active"><div class="grid overview-grid">
<div class="card gauge-card"><h3>Introduction générale</h3><p class="note gauge-legend">Consigne 48A - Fusibles 50A/ph</p><div id="intro_gauges" class="gauges"></div><p class="note intro-note">Négatif = injection réseau</p></div>
<div class="card gauge-card"><h3>Appartement A</h3><p class="note gauge-legend">Consigne 25A - Disjoncteur 32A</p><div id="appt_a_gauges" class="gauges"></div><p class="note phase-note">Borne A en monophasé ==&gt; <strong>L2</strong></p></div>
<div class="card gauge-card"><h3>Appartement B</h3><p class="note gauge-legend">Consigne 25A - Disjoncteur 32A</p><div id="appt_b_gauges" class="gauges"></div><p class="note phase-note">Borne B en monophasé ==&gt; <strong>L3</strong><br>Keba en monophasé ==&gt; <strong>L1</strong></p></div>
<div class="card" id="control_card"><h3>Contrôle</h3><p id="control_unavailable" class="note">Contrôleur inactif : aucune décision à afficher.</p><div id="control_details" style="display:none"><p id="reason" class="note"></p><p id="ramp" class="note"></p><p id="cycle" class="note"></p></div></div>
</div><div class="grid secondary-grid"><div id="wallbox_photos" class="wallbox-pair"></div>
<div class="card logs-card"><h3>Journaux et traces</h3><div class="actions"><button onclick="chargerLogs()">Actualiser les journaux</button><button onclick="copierLogs()">Copier les journaux</button><button onclick="chargerTrace()">Aperçu CSV — 60 dernières lignes</button><a class="btn" href="/api/trace.csv" download="trace_bonvillars.csv">Télécharger la trace complète CSV</a></div><div id="logs_output" class="logs">En attente...</div><pre id="trace" class="logs" style="display:none"></pre></div></div>
</section>
<section id="health" class="panel"><div class="card" style="margin-bottom:12px"><h3>Température, charge et stockage du NanoPi</h3><div class="metric-table" id="r2s_metrics"><div class="metric-row"><div class="note">Lecture...</div></div></div></div><div class="card" style="margin-bottom:12px"><div class="network-card-head"><h3>Représentation du réseau</h3><div class="network-view-controls" aria-label="Vue du schéma"><span id="network_real_label" class="network-view-side active">Etat réel</span><button id="network_view_toggle" class="network-toggle" type="button" onclick="toggleNetworkView()" aria-pressed="false" aria-label="affichage état réel"><span class="network-toggle-thumb" aria-hidden="true"></span></button><span id="network_simulated_label" class="network-view-side">Etat simulé</span></div></div><div id="network_diagram" style="width:100%;background:#0f172a;border:1px solid #334155;border-radius:8px;overflow:hidden"></div><div class="network-legend" aria-label="Légende des liaisons Ethernet"><span><i style="background:#4ade80"></i>Sain</span><span><i style="background:#fbbf24"></i>Dégradé</span><span><i style="background:#f87171"></i>Hors ligne</span></div></div><div class="grid" id="health_grid"></div></section>
<section id="energy" class="panel"><div class="card"><div class="network-card-head"><h3>Flux d'énergie</h3><div class="network-view-controls" aria-label="Mode des flux"><span id="energy_real_label" class="network-view-side active">Mode réel</span><button id="energy_view_toggle" class="network-toggle" type="button" onclick="toggleEnergyView()" aria-pressed="false" aria-label="affichage mode réel"><span class="network-toggle-thumb" aria-hidden="true"></span></button><span id="energy_simulated_label" class="network-view-side">Mode simulé</span></div><span id="energy_mode" class="badge">MESURES RÉELLES</span></div><p class="note">La hauteur des canaux est proportionnelle à la puissance absolue. Les flux vont de gauche à droite en consommation et de droite à gauche en production. Les calculs sont effectués dans le navigateur à partir des mesures transmises ; une valeur négative signale une production ou une injection.</p><div id="energy_diagram" class="energy-diagram"></div><div id="energy_values" class="energy-values"></div><p id="energy_status" class="note"></p><div class="network-legend" aria-label="Légende des flux"><span><i style="background:#38bdf8"></i>Réseau / introduction</span><span><i style="background:#4ade80"></i>Communs / PV / batterie</span><span><i style="background:#fb923c"></i>Appartement</span><span><i style="background:#fbbf24"></i>Borne Go-E</span></div></div></section>
<section id="tags" class="panel"><div class="grid tags-grid"><div class="card"><h3>Enregistrer un tag</h3><label>Serial NFC (hexadécimal)</label><input id="tag_serial" name="nfc_serial" type="text" placeholder="ex. 000000000000b1269277" autocomplete="off" data-1p-ignore="true" data-lpignore="true" data-bwignore="true" data-form-type="other" required oninput="updateTagSaveState()"><p id="tag_scan_note" class="note">Un scan récent préremplit le serial ; vous pouvez ensuite choisir son libellé.</p><label>Libellé facultatif</label><input id="tag_label" name="nfc_label" type="text" placeholder="Voiture / utilisateur" autocomplete="off" data-1p-ignore="true" data-lpignore="true" data-bwignore="true" data-form-type="other"><label>Mot de passe du compte delestage</label><input id="tag_password" type="password" autocomplete="current-password" required oninput="updateTagSaveState()"><div class="actions"><button id="tag_save" onclick="ajouterTag()" disabled>Enregistrer</button></div><p class="note">Le mot de passe est vérifié sur le NanoPi et n'est jamais enregistré. Tout tag enregistré peut activer l'autoconsommation sur la borne sur laquelle il est scanné.</p><h3>Tags enregistrés</h3><div id="tags_manage">Chargement...</div></div>
<div class="card"><h3>Historique des scans NFC</h3><div class="history-controls"><div><label for="tag_history_filter">Filtrer par tag ou libellé</label><input id="tag_history_filter" placeholder="Tag ou libellé" autocomplete="off" data-bwignore="true" data-form-type="other" oninput="renderTagsHistory()"></div><div><label for="tag_history_date">Filtrer par date</label><input id="tag_history_date" type="date" onchange="renderTagsHistory()"></div><div><label for="tag_history_sort">Trier par</label><select id="tag_history_sort" onchange="renderTagsHistory()"><option value="date_desc">Date — récent d'abord</option><option value="date_asc">Date — ancien d'abord</option><option value="serial_asc">Tag — A à Z</option><option value="label_asc">Libellé — A à Z</option></select></div></div><div id="tags_history">Chargement...</div></div></div></section>
<section id="simulation" class="panel"><div class="grid">
<div class="card" id="simulation_locked"><h3>Mode simulation technicien</h3><p class="note">Le technicien peut lancer le mode simulation en téléchargeant le pack après avoir saisi le mot de passe du compte <strong>delestage</strong>, puis en exécutant le fichier sur son PC.</p><label>Mot de passe du compte delestage</label><input id="simulation_password" type="password" autocomplete="current-password"><div class="actions"><button onclick="downloadSimulationPackAfterAuth()">Télécharger le pack</button></div><p class="note">Après téléchargement, double-cliquez sur <strong>Delestage-Simulation.bat</strong>. Le lanceur extrait le pack dans %TEMP% puis ouvre la GUI avec pyw ou pythonw, sans terminal. Le GUI demande automatiquement le démarrage à l'ouverture ; le dashboard passe à SIMULATION seulement après confirmation du NanoPi. Python 3 avec Tkinter doit être installé sur le PC.</p><p id="simulation_auth_error" class="note err"></p></div>
<div class="card" id="simulation_unlocked" style="display:none"><h3>Mode simulation</h3><p class="note">Le fichier unique Delestage-Simulation.bat contient la GUI, la photo Go-e Core et l'agent de session. Le PC contacte l’adresse configurée dans le pack. En accès Tailscale, définir <strong>DELESTAGE_SIMULATION_HOST</strong> sur <strong>dashboard.service</strong> avec l’adresse joignable depuis le PC, puis télécharger à nouveau le pack.</p><div class="actions"><button onclick="downloadSimulationPack()">Télécharger à nouveau</button><button onclick="refreshSimulationStatus()">Actualiser la session</button></div><pre id="simulation_status" class="note">Session non chargée.</pre></div>
</div></section>
<!-- HISTORY_PANEL -->
<script>
let simulationToken = null;
let latestData = null;
let networkView = 'real';
let networkControllerMode = null;
let energyView = 'real';
let energyControllerMode = null;
let logsFollow = true;
let tagsCache = [];
let nfcScanKeys = {};
const GOE_LED_COUNT = 24;
const GOE_IMAGE_WIDTH = 800;
const GOE_IMAGE_HEIGHT = 1280;
const GOE_RING_CENTER_X = 399.3186570662448;
const GOE_RING_CENTER_Y = 868.5275352648889;
const GOE_RING_RADIUS = 272.443792665552;
function goeLedStyle(index){const angle=(index*(360/GOE_LED_COUNT)-90)*Math.PI/180;const x=(GOE_RING_CENTER_X+GOE_RING_RADIUS*Math.cos(angle))/GOE_IMAGE_WIDTH*100;const y=(GOE_RING_CENTER_Y+GOE_RING_RADIUS*Math.sin(angle))/GOE_IMAGE_HEIGHT*100;return `left:${x.toFixed(4)}%;top:${y.toFixed(4)}%;`;}
function goePhotoCard(w){const name=esc(w.name);const leds=Array.from({length:GOE_LED_COUNT},(_,index)=>`<span class="goe-led" style="${goeLedStyle(index)}"></span>`).join('');return `<div class="card goe-photo-card" data-photo-card="${name}"><div class="goe-info"><h3>Borne ${name}</h3><div class="note photo-details"><span class="badge" data-photo-status>Statut : --</span><br><span data-photo-mode>Mode : --</span><br><span data-photo-automate>Mode automate : <span class="photo-automode" data-photo-automode="NORMAL">Normal</span> / <span class="photo-automode" data-photo-automode="AUTOCONSOMMATION">Autoconso.</span></span><br><span data-photo-health>Santé : --</span></div><table class="wallbox-table"><tbody><tr><td class="wallbox-table-empty"></td><td colspan="3" class="wallbox-table-heading">Courants</td></tr><tr><td class="wallbox-table-empty"></td><td>L1</td><td>L2</td><td>L3</td></tr><tr><td>Limite automate</td><td data-table-limit="0">--</td><td data-table-limit="1">--</td><td data-table-limit="2">--</td></tr><tr><td>Mesuré</td><td data-table-measured="0">--</td><td data-table-measured="1">--</td><td data-table-measured="2">--</td></tr><tr><td>Demande VE</td><td data-table-requested="0">--</td><td data-table-requested="1">--</td><td data-table-requested="2">--</td></tr></tbody></table><div class="note photo-details"><span data-photo-api>API : --</span><br><span data-photo-cooldown>Cooldown triphasé : --</span></div><div class="cooldown-gauge" data-photo-cooldown-gauge aria-label="Cooldown triphasé"><div class="cooldown-fill" data-photo-cooldown-fill></div></div></div><div class="goe-photo"><img src="/api/goe-core.png" alt="Go-e Core ${name}">${leds}<div class="goe-power" data-photo-power-value>0.0</div></div></div>`;}
function wallboxOff(w){if(!w.setpoint)return true;const actual=w.actual?(w.actual['337']!==undefined?w.actual['337']:w.actual[337]):undefined;return actual===undefined?Boolean(w.setpoint.off):Number(actual)===1;}
function wallboxConnected(w){return w.car_present===true||(Number(w.car_state)>=2&&Number(w.car_state)<=4);}
function wallboxStatus(w){
 if(!w)return {text:'Indisponible',cls:'err'};
 if(w.health&&w.health.state==='OFFLINE')return {text:'Hors-ligne',cls:'err'};
 if(!w.setpoint)return {text:'Indisponible',cls:'err'};
 if(!wallboxConnected(w))return {text:'En attente branchement VE',cls:'warn'};
 if(wallboxOff(w))return {text:'Off',cls:'warn'};
 const charging=w.current_valid&&Array.isArray(w.currents)&&w.currents.some(value=>Number(value)>0.2);
 if(charging)return w.mode==='AUTOCONSOMMATION'?{text:'En charge (Autoconsommation)',cls:'ok'}:{text:'En charge (Normal)',cls:'ok'};
 return {text:'En attente',cls:'warn'};
}
function goeBlend(level){const ratio=Math.max(0,Math.min(1,Number(level)||0));const base=[43,48,58];const blue=[51,181,255];return `rgb(${base.map((value,index)=>Math.round(value+(blue[index]-value)*ratio)).join(',')})`;}
function goeLedColors(w,now){
 const colors=Array(GOE_LED_COUNT).fill('#2b303a');
 const setpoint=w.setpoint;
 if(!setpoint||(w.health&&w.health.state==='OFFLINE'))return colors;
 const currents=Array.isArray(w.currents)?w.currents:[0,0,0];
 const maxCurrent=currents.length?Math.max(...currents):0;
 const connected=wallboxConnected(w);
 const off=wallboxOff(w);
 const charging=!off&&connected&&w.current_valid&&maxCurrent>0.2;
 if(off){
  const phase=(now%2400)/1000;
  const level=phase<1.2?phase/1.2:(2.4-phase)/1.2;
  for(let index=0;index<6;index++)colors[index]=goeBlend(level);
 }else if(!connected){
  for(let index=0;index<6;index++)colors[index]='#33b5ff';
 }else if(!charging){
  for(let index=0;index<6;index++)colors[index]='#33b5ff';
 }else{
  const speed=0.08+0.22*Math.max(0,Math.min(1,(maxCurrent-6)/10));
  const head=Math.floor((now/1000)*speed*GOE_LED_COUNT)%GOE_LED_COUNT;
  const actual=w.actual&&(w.actual['332']!==undefined?w.actual['332']:w.actual[332]);
  const phases=actual!==undefined?Number(actual):Number(setpoint.phases);
  const heads=phases===1?[head]:[head,(head+8)%GOE_LED_COUNT,(head+16)%GOE_LED_COUNT];
  for(const center of heads){
   colors[center]='#33b5ff';
   colors[(center-1+GOE_LED_COUNT)%GOE_LED_COUNT]='#0077e6';
   colors[(center-2+GOE_LED_COUNT)%GOE_LED_COUNT]='#0a4a8f';
  }
 }
 return colors;
}
function renderCooldown(card,w){
 const total=Number(w.phase_cooldown_total)||180;
 const raw=w.phase_cooldown_remaining;
 const numeric=raw===null||raw===undefined||raw===''?null:Number(raw);
 const remaining=numeric!==null&&Number.isFinite(numeric)?Math.max(0,Math.min(total,numeric)):null;
 const label=card.querySelector('[data-photo-cooldown]');
 const fill=card.querySelector('[data-photo-cooldown-fill]');
 const gauge=card.querySelector('[data-photo-cooldown-gauge]');
 if(!label||!fill)return;
 const active=remaining!==null&&remaining>0;
 if(gauge)gauge.style.display=active?'block':'none';
 label.style.display=active?'inline':'none';
 if(!active){label.textContent='';fill.style.width='0%';return;}
 const minutes=Math.max(1,Math.ceil(remaining/60));
 label.textContent=`Attente ${minutes} min avant remontée triphasé`;
 fill.style.width=`${remaining/total*100}%`;
}
function wallboxPhaseValues(w,requested){
 const setpoint=w.setpoint;
 if(!setpoint)return null;
 if(!requested&&setpoint.off)return [0,0,0];
 const raw=requested?w.requested_current:setpoint.amp;
 const amp=Number(raw);
 if(raw===null||raw===undefined||raw===''||!Number.isFinite(amp)||amp<0)return null;
 const phases=requested?(Number(w.requested_phase)||Number(setpoint.phases)):Number(setpoint.phases);
 if(phases===1){const values=[0,0,0];values[String(w.name).toUpperCase()==='A'?1:2]=amp;return values;}
 return [amp,amp,amp];
}
function wallboxRequestedValues(w){
 if(Array.isArray(w.requested_currents)&&w.requested_currents.length===3){const values=w.requested_currents.map(value=>Number(value));if(values.every(value=>Number.isFinite(value)&&value>=0))return values;}
 if(w.requested_current===null||w.requested_current===undefined||w.requested_current==='')return null;
 return wallboxPhaseValues(w,true);
}
function wallboxTableText(value){if(value===null||value===undefined||value==='')return '--';const number=Number(value);return Number.isFinite(number)?number.toFixed(1)+' A':'--';}
function renderWallboxTable(card,w){
 const limit=wallboxPhaseValues(w,false);
 const measured=w.current_valid&&Array.isArray(w.currents)?w.currents.map(value=>Number(value)):null;
 const requested=wallboxRequestedValues(w);
 for(const [key,values] of [['limit',limit],['measured',measured],['requested',requested]]){
  for(let index=0;index<3;index++){
   const cell=card.querySelector(`[data-table-${key}="${index}"]`);
   if(cell)cell.textContent=wallboxTableText(values?values[index]:null);
  }
 }
}
function renderWallboxPhotos(d){
 d=d||{};
 const container=document.getElementById('wallbox_photos');
 const walls=Array.isArray(d.wallboxes)&&d.wallboxes.length?d.wallboxes:[{name:'A'},{name:'B'}];
 if(!container.children.length)container.innerHTML=walls.map(goePhotoCard).join('');
 for(const w of walls){
  const card=Array.from(container.children).find(element=>element.dataset.photoCard===w.name);
  if(!card)continue;
  const setpoint=w.setpoint||{phases:3,amp:0,off:true};
  const currents=Array.isArray(w.currents)?w.currents:[0,0,0];
  const colors=goeLedColors(w,Date.now());
  card.querySelectorAll('.goe-led').forEach((led,index)=>{led.style.background=colors[index];});
  const status=wallboxStatus(w);
  renderCooldown(card,w);
  const statusElement=card.querySelector('[data-photo-status]');
  statusElement.textContent=`Statut : ${status.text}`;
  statusElement.className=`badge ${status.cls}`;
  let mode='--';
  if(w.setpoint){const actual=w.actual&&(w.actual['332']!==undefined?w.actual['332']:w.actual[332]);const phase=actual!==undefined?Number(actual):Number(w.setpoint.phases);mode=phase===1?'Monophasé':'Triphasé';}
  const power=wallboxPowerValue(w,d.mode==='SIMULATION'||d.mode==='MODE SIMULATION');
  const powerText=power===null?'--.-':power.toFixed(1);
  card.querySelector('[data-photo-power-value]').textContent=powerText;
  card.querySelector('[data-photo-mode]').textContent=`Mode : ${mode}`;
  const automateMode=String(w.mode||'').toUpperCase();
  card.querySelectorAll('[data-photo-automode]').forEach(element=>element.classList.toggle('active',element.dataset.photoAutomode===automateMode));
  card.querySelector('[data-photo-health]').textContent=`Santé : ${w.health&&w.health.state?healthLabel(w.health.state):'INDISPONIBLE'}`;
  renderWallboxTable(card,w);
  const api=w.api||{};
  const apiValue=value=>value===null||value===undefined||value===''?'—':`${Number(value).toFixed(1)} A`;
  const apiText=api.valid?`acu ${apiValue(api.allowed_current)} · amp ${apiValue(api.requested_current)}`:(w.simulated?'simulation · API réelle ignorée':'indisponible');
  card.querySelector('[data-photo-api]').textContent=`API : ${apiText}`;
 }
}
function gaugeValueColor(value,target){
 if(value===null||value===undefined||value==='')return '#e2e8f0';
 const numeric=Number(value);
 const targetNumber=Number(target);
 if(!Number.isFinite(numeric)||!Number.isFinite(targetNumber)||targetNumber<=0)return '#e2e8f0';
 const ratio=numeric/targetNumber;
 if(ratio>=1)return '#f87171';
 if(ratio>=0.8-1e-9)return '#fbbf24';
 return '#e2e8f0';
}
function gaugeRow(name,label,value,max,target,limit,step,min=0){
 const numeric=value===null||value===undefined||value===''?null:Number(value);
 const valid=numeric!==null&&Number.isFinite(numeric);
 const scaleMin=Number.isFinite(min)?min:0;
 const range=max-scaleMin;
 const zero=(0-scaleMin)/range*100;
 const clamped=valid?Math.max(scaleMin,Math.min(max,numeric)):0;
 const valuePosition=valid?(clamped-scaleMin)/range*100:zero;
 const fillLeft=valid&&numeric<0?valuePosition:zero;
 const fillWidth=valid?Math.abs(valuePosition-zero):0;
 const ticks=[];
 for(let current=scaleMin;current<max;current+=step)ticks.push(current);
 if(max%step===0)ticks.push(max);
 const tickHtml=ticks.map(tick=>`<span class="gauge-tick" style="left:${(tick-scaleMin)/range*100}%">${tick}</span>`).join('');
 const display=valid?`${numeric.toFixed(1)} A`:'-- A';
 const targetPosition=(target-scaleMin)/range*100;
 const limitPosition=(limit-scaleMin)/range*100;
 return `<div class="gauge-row" data-gauge="${name}"><span class="gauge-label">${label}</span><div class="gauge-main"><div class="gauge-track" title="Cible ${target} A · limite ${limit} A"><div class="gauge-fill" style="left:${fillLeft.toFixed(4)}%;width:${fillWidth.toFixed(4)}%"></div><span class="gauge-target" style="left:${targetPosition.toFixed(4)}%" title="Cible ${target} A"></span><span class="gauge-limit" style="left:${limitPosition.toFixed(4)}%" title="Limite ${limit} A"></span></div><div class="gauge-ticks">${tickHtml}</div></div><span class="gauge-value" style="color:${gaugeValueColor(value,target)}">${display}</span></div>`;
}
function introScaleMin(values){
 const currents=(values||[]).map(value=>value===null||value===undefined||value===''?null:Number(value)).filter(value=>value!==null&&Number.isFinite(value));
 if(!currents.length)return 0;
 return Math.min(0,Math.floor((Math.min(...currents)-2)/10)*10);
}
function renderGauges(d){
 d=d||{};
 const intro=[d.intro_l1,d.intro_l2,d.intro_l3];
 const introMin=introScaleMin(intro);
 const apptA=Array.isArray(d.appt_a)?d.appt_a:[null,null,null];
 const apptB=Array.isArray(d.appt_b)?d.appt_b:[null,null,null];
 document.getElementById('intro_gauges').innerHTML=intro.map((value,index)=>gaugeRow(`intro_l${index+1}`,`L${index+1}`,value,63,48,50,10,introMin)).join('');
 document.getElementById('appt_a_gauges').innerHTML=apptA.map((value,index)=>gaugeRow(`appt_a_l${index+1}`,`L${index+1}`,value,35,25,32,5)).join('');
 document.getElementById('appt_b_gauges').innerHTML=apptB.map((value,index)=>gaugeRow(`appt_b_l${index+1}`,`L${index+1}`,value,35,25,32,5)).join('');
}
let energySignature='';
function energyNumber(value){const number=Number(value);return Number.isFinite(number)?number:0;}
function energyVector(values){
 if(!Array.isArray(values)||values.length!==3)return null;
 const vector=values.map(value=>{
  if(value===null||value===undefined||value==='')return null;
  const number=Number(value);
  return Number.isFinite(number)?number:null;
 });
 return vector.every(value=>value!==null)?vector:null;
}
function energyRound(value){return Number(value.toFixed(3));}
function energyNode(currents,voltages){
 const phases=currents.map((current,index)=>current*voltages[index]/1000);
 return {power_kw:energyRound(phases.reduce((total,value)=>total+value,0)),phases:phases.map(energyRound)};
}
function energyDirection(value,negative,positive){
 if(value < -0.0005)return negative;
 if(value > 0.0005)return positive;
 return 'idle';
}
function energyUnavailable(simulated,reason){return {available:false,simulated:simulated,reason:reason};}
function calculateEnergyFlow(raw){
 if(!raw)return null;
 const simulated=raw.simulated===true;
 const intro=energyVector(raw.intro);
 const apptA=energyVector(raw.appt_a);
 const apptB=energyVector(raw.appt_b);
 const walls=Array.isArray(raw.wallboxes)?raw.wallboxes:[];
 const wallA=walls.find(wall=>wall&&wall.name==='A');
 const wallB=walls.find(wall=>wall&&wall.name==='B');
 if(!intro||!apptA||!apptB||!wallA||!wallB)return energyUnavailable(simulated,'Mesures indisponibles');
 const wallCurrents=[wallA,wallB].map(wall=>{
  const currents=energyVector(wall.currents);
  return currents?(wall.current_valid?currents:[0,0,0]):null;
 });
 const wallboxesKnown=wallCurrents.every(Boolean)&&[wallA,wallB].every(wall=>wall.current_valid||!wall.car_present);
 const measurementsOkay=Boolean(raw.intro_valid&&raw.ctrl_valid);
 const sourceOkay=simulated?measurementsOkay:Boolean(measurementsOkay&&raw.intro_ok&&raw.ctrl_ok);
 let voltages=[0,0,0];
 let voltageValid=false;
 let voltageSource=null;
 if(simulated){
  voltages=[230,230,230];
  voltageValid=true;
  voltageSource='simulation';
 }else{
  const voltageVectors=[wallA,wallB].map(wall=>energyVector(wall.voltages));
  voltageValid=Boolean(wallA.voltage_valid&&wallB.voltage_valid&&wallA.voltage_source==='controller'&&wallB.voltage_source==='controller'&&voltageVectors.every(vector=>vector&&vector.every(voltage=>Number.isFinite(voltage)&&voltage>=0)));
  if(voltageValid){voltages=voltageVectors[0];voltageSource='controller';}
 }
 if(!sourceOkay||!wallboxesKnown||!voltageValid){
  let reason='Courants des bornes indisponibles';
  if(!simulated&&(!raw.intro_ok||!raw.ctrl_ok))reason='Go-E Controller ou onduleur indisponible';
  else if(!measurementsOkay)reason='Mesures indisponibles';
  else if(!voltageValid)reason='Tensions indisponibles';
  return energyUnavailable(simulated,reason);
 }
 const voltageOkay=voltages.every((voltage,index)=>{
  if(!Number.isFinite(voltage)||voltage<0)return false;
  const hasCurrent=[intro,apptA,apptB,wallCurrents[0],wallCurrents[1]].some(values=>values[index]!==0);
  return !hasCurrent||voltage>0;
 });
 if(!voltageOkay)return energyUnavailable(simulated,'Tensions indisponibles');
 const communs=intro.map((value,index)=>value-apptA[index]-apptB[index]);
 const apartmentA=apptA.map((value,index)=>value-wallCurrents[0][index]);
 const apartmentB=apptB.map((value,index)=>value-wallCurrents[1][index]);
 const makeNode=(currents,negative,positive)=>{
  const node=energyNode(currents,voltages);
  node.direction=energyDirection(node.power_kw,negative,positive);
  return node;
 };
 return {
  available:true,
  simulated:simulated,
  unit:'kW',
  voltage_source:voltageSource,
  phase_voltages:voltages.map(value=>Number(value.toFixed(2))),
  introduction:makeNode(intro,'house_to_grid','grid_to_house'),
  communs:makeNode(communs,'producer','consumer'),
  appts:{
   A:{
    apartment:makeNode(apartmentA,'producer','consumer'),
    wallbox:makeNode(wallCurrents[0],'producer','consumer'),
    total:makeNode(apptA,'producer','consumer')
   },
   B:{
    apartment:makeNode(apartmentB,'producer','consumer'),
    wallbox:makeNode(wallCurrents[1],'producer','consumer'),
    total:makeNode(apptB,'producer','consumer')
   }
  }
 };
}
function energyText(value){const number=energyNumber(value);return `${number>0?'+':''}${number.toFixed(2).replace('.',',')} kW`;}
function energyDirectionText(direction){return ({grid_to_house:'Réseau → maison',house_to_grid:'Maison → réseau',producer:'Producteur',consumer:'Consommateur',idle:'Flux nul'})[direction]||'Inconnu';}
function energyDirectionFromValue(value){const number=energyNumber(value);return number < -0.0005?'producer':number > 0.0005?'consumer':'idle';}
function energyPhaseText(node){return (node.phases||[]).map((value,index)=>`L${index+1} ${energyNumber(value).toFixed(2).replace('.',',')} kW`).join(' · ');}
function energyNodeSvg(node){
 const centerX=node.x+node.w/2;
 const hasValue=node.value!==undefined&&node.value!==null;
 const titleY=node.y+node.h/2-(hasValue?12:0);
 const direction=node.direction||energyDirectionFromValue(node.value);
 return `<g><rect x="${node.x}" y="${node.y}" width="${node.w}" height="${node.h}" rx="10" fill="#1e293b" stroke="#475569" stroke-width="1"/><text x="${centerX}" y="${titleY}" text-anchor="middle" fill="#e2e8f0" font-family="system-ui,sans-serif" font-size="14" font-weight="600">${esc(node.label)}</text>${hasValue?`<text x="${centerX}" y="${node.y+node.h/2+7}" text-anchor="middle" fill="#f8fafc" font-family="monospace" font-size="12" font-weight="700">${esc(energyText(node.value))}</text><text x="${centerX}" y="${node.y+node.h/2+23}" text-anchor="middle" fill="#94a3b8" font-family="system-ui,sans-serif" font-size="10">${esc(energyDirectionText(direction))}</text>`:''}</g>`;
}
function energyEdge(from,to,kind,node,maxPower){
 const palette={grid:'#38bdf8',communs:'#4ade80',apartment:'#fb923c',wallbox:'#fbbf24'}[kind];
 const reverse=energyNumber(node.power_kw)<-0.0005;
 const start=reverse?to:from;
 const end=reverse?from:to;
 const path=`M${start[0]} ${start[1]} L${end[0]} ${end[1]}`;
 const power=Math.abs(energyNumber(node.power_kw));
 const direction=reverse?'right-to-left':'left-to-right';
 if(power<=0.0005)return `<path d="${path}" fill="none" stroke="#475569" stroke-width="2" opacity=".45" data-power-kw="0" data-direction="idle"/>`;
 const ratio=Math.min(1,power/Math.max(0.001,maxPower));
 const height=2+10*ratio;
 const particleRadius=2.5+1.5*ratio;
 return `<path class="energy-flow-path" d="${path}" fill="none" stroke="${palette}" stroke-width="${height.toFixed(2)}" data-power-kw="${energyNumber(node.power_kw)}" data-direction="${direction}" marker-end="url(#energy-arrow-${kind})"/><circle r="${particleRadius.toFixed(2)}" fill="${palette}"><animateMotion dur="2.4s" repeatCount="indefinite" path="${path}"/></circle>`;
}
function energyDiagram(flow){
 const nodes={
  grid:{x:20,y:275,w:150,h:70,label:'Réseau'},
  intro:{x:220,y:60,w:190,h:500,label:'Introduction générale',value:flow.introduction.power_kw,direction:flow.introduction.direction},
  communs:{x:500,y:60,w:220,h:70,label:'Communs + PV + batterie',value:flow.communs.power_kw,direction:flow.communs.direction},
  apptA:{x:500,y:190,w:220,h:150,label:'Appartement A',value:flow.appts.A.total.power_kw,direction:energyDirectionFromValue(flow.appts.A.total.power_kw)},
  apptB:{x:500,y:410,w:220,h:150,label:'Appartement B',value:flow.appts.B.total.power_kw,direction:energyDirectionFromValue(flow.appts.B.total.power_kw)},
  loadA:{x:850,y:190,w:220,h:60,label:'Charge appartement A',value:flow.appts.A.apartment.power_kw,direction:flow.appts.A.apartment.direction},
  wallA:{x:850,y:280,w:220,h:60,label:'Borne Go-E A',value:flow.appts.A.wallbox.power_kw,direction:flow.appts.A.wallbox.direction},
  loadB:{x:850,y:410,w:220,h:60,label:'Charge appartement B',value:flow.appts.B.apartment.power_kw,direction:flow.appts.B.apartment.direction},
  wallB:{x:850,y:500,w:220,h:60,label:'Borne Go-E B',value:flow.appts.B.wallbox.power_kw,direction:flow.appts.B.wallbox.direction}
 };
 const powerNodes=[flow.introduction,flow.communs,flow.appts.A.total,flow.appts.A.apartment,flow.appts.A.wallbox,flow.appts.B.total,flow.appts.B.apartment,flow.appts.B.wallbox];
 const maxPower=Math.max(0.001,...powerNodes.map(node=>Math.abs(energyNumber(node.power_kw))));
 const defs=`<defs>${Object.entries({grid:'#38bdf8',communs:'#4ade80',apartment:'#fb923c',wallbox:'#fbbf24'}).map(([kind,color])=>`<marker id="energy-arrow-${kind}" markerWidth="12" markerHeight="12" refX="10" refY="6" orient="auto" markerUnits="userSpaceOnUse"><path d="M0 0 L12 6 L0 12 z" fill="${color}"/></marker>`).join('')}</defs>`;
 const edges=[
  energyEdge([170,310],[220,310],'grid',flow.introduction,maxPower),
  energyEdge([410,95],[500,95],'communs',flow.communs,maxPower),
  energyEdge([410,265],[500,265],'apartment',flow.appts.A.total,maxPower),
  energyEdge([410,485],[500,485],'apartment',flow.appts.B.total,maxPower),
  energyEdge([720,220],[850,220],'apartment',flow.appts.A.apartment,maxPower),
  energyEdge([720,310],[850,310],'wallbox',flow.appts.A.wallbox,maxPower),
  energyEdge([720,440],[850,440],'apartment',flow.appts.B.apartment,maxPower),
  energyEdge([720,530],[850,530],'wallbox',flow.appts.B.wallbox,maxPower)
 ];
 return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1100 600" width="100%" role="img" aria-label="Diagramme animé des flux d’énergie">${defs}${edges.join('')}${Object.values(nodes).map(energyNodeSvg).join('')}</svg>`;
}
function energyValueCard(title,node,extra){
 const direction=node.direction||energyDirectionFromValue(node.power_kw);
 return `<div class="energy-value-card"><h4>${esc(title)}</h4><strong>${esc(energyText(node.power_kw))}</strong><span>${esc(energyDirectionText(direction))}</span><small>${esc(energyPhaseText(node))}</small>${extra?`<small>${esc(extra)}</small>`:''}</div>`;
}
function renderEnergyFlow(d){
 const container=document.getElementById('energy_diagram');
 if(!container)return;
 d=d||latestData||{};
 const simulated=energyView==='simulated';
 const energyData=d.energy_data||{};
 const raw=simulated?energyData.simulated:energyData.real;
 const flow=raw?calculateEnergyFlow(raw):energyUnavailable(simulated,simulated?'Etat simulé indisponible : lancez une session de simulation.':'Etat réel indisponible : mesures réelles en attente.');
 const signature=JSON.stringify({view:energyView,raw:raw||null});
 const realLabel=document.getElementById('energy_real_label');
 const simulatedLabel=document.getElementById('energy_simulated_label');
 const button=document.getElementById('energy_view_toggle');
 if(realLabel)realLabel.classList.toggle('active',!simulated);
 if(simulatedLabel)simulatedLabel.classList.toggle('active',simulated);
 if(button){
  button.setAttribute('aria-pressed',simulated?'true':'false');
  button.setAttribute('aria-label',simulated?'affichage mode simulé':'affichage mode réel');
 }
 const mode=document.getElementById('energy_mode');
 if(mode){mode.textContent=simulated?'SIMULATION':'MESURES RÉELLES';mode.className=`badge ${simulated?'warn':flow.available?'ok':'err'}`;}
 if(signature===energySignature)return;
 energySignature=signature;
 const values=document.getElementById('energy_values');
 const status=document.getElementById('energy_status');
 if(!flow||!flow.available){
  container.innerHTML='<p class="note" style="padding:24px">Flux indisponibles.</p>';
  if(values)values.innerHTML='';
  if(status)status.textContent=flow&&flow.reason?flow.reason:'Les flux ne sont pas estimés sans mesures fiables.';
  return;
 }
 container.innerHTML=energyDiagram(flow);
 if(values){
  const cardA=flow.appts.A;
  const cardB=flow.appts.B;
  values.innerHTML=[
   energyValueCard('Introduction générale',flow.introduction),
   energyValueCard('Communs + PV + batterie',flow.communs),
   energyValueCard('Appartement A',cardA.total,`Appartement ${energyText(cardA.apartment.power_kw)} · Borne ${energyText(cardA.wallbox.power_kw)}`),
   energyValueCard('Appartement B',cardB.total,`Appartement ${energyText(cardB.apartment.power_kw)} · Borne ${energyText(cardB.wallbox.power_kw)}`)
  ].join('');
 }
 if(status)status.textContent=`Sens indicatif calculé dans le navigateur depuis les mesures · tensions ${flow.voltage_source==='simulation'?'simulées (230 V)':'mesurées du Go-E Controller'}.`;
}
function syncEnergyView(mode){
 const normalized=mode==='MODE SIMULATION'?'SIMULATION':mode;
 if(!normalized||normalized===energyControllerMode)return;
 energyControllerMode=normalized;
 energyView=normalized==='SIMULATION'?'simulated':'real';
}
function toggleEnergyView(){
 energyView=energyView==='real'?'simulated':'real';
 renderEnergyFlow(latestData||{});
}
function showTab(id,button){document.querySelectorAll('.panel').forEach(e=>e.classList.remove('active'));document.querySelectorAll('.tab').forEach(e=>e.classList.remove('active'));document.getElementById(id).classList.add('active');if(button)button.classList.add('active');if(id==='health'){if(latestData)renderNetworkSelection();_redrawSysSparklines();}if(id==='energy')renderEnergyFlow();if(id==='tags')chargerTags();if(id==='simulation'&&simulationToken)refreshSimulationStatus();}
function esc(v){return String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function healthLabel(state){const labels={HEALTHY:'SAIN',DEGRADED:'DÉGRADÉ',OFFLINE:'HORS LIGNE',NOT_VERIFIED:'NON VÉRIFIÉ — SIMULATION'};return labels[state]||state||'INDISPONIBLE';}
function badge(text,state){let cls=state==='HEALTHY'||state===true?'ok':state==='DEGRADED'||state==='NOT_VERIFIED'?'warn':'err';return `<span class="badge ${cls}">${esc(text)}</span>`;}
function formatBytes(value){if(value===null||value===undefined||value==='')return '—';let number=Number(value);if(!Number.isFinite(number))return '—';const units=['o','Ko','Mo','Go','To'];let index=0;while(number>=1024&&index<units.length-1){number/=1024;index++;}return `${number.toFixed(index?1:0).replace('.',',')} ${units[index]}`;}
function formatPercent(value){if(value===null||value===undefined||value==='')return '—';const number=Number(value);return Number.isFinite(number)?`${number.toFixed(1).replace('.',',')} %`:'—';}
const RESOURCE_COLORS={used:'#f87171',cache:'#38bdf8',reserved:'#fbbf24',free:'#4ade80',other:'#94a3b8'};
function renderResourceGauge(id,resource,label){const box=document.getElementById(id);if(!box)return;if(!resource||!Array.isArray(resource.categories)||!Number(resource.total)){box.innerHTML=`<div class="note">${label} : indisponible</div>`;return;}const total=Number(resource.total);const categories=resource.categories.map(category=>({id:category.id,label:category.label,value:Math.max(0,Number(category.value)||0)}));const color=category=>RESOURCE_COLORS[category.id]||RESOURCE_COLORS.other;const bars=categories.map(category=>`<span class="resource-segment" style="width:${Math.min(100,category.value/total*100).toFixed(4)}%;background:${color(category)}" title="${esc(category.label)} : ${formatBytes(category.value)}"></span>`).join('');const legend=categories.map(category=>`<span><i class="resource-swatch" style="background:${color(category)}"></i>${esc(category.label)} : ${formatBytes(category.value)} (${(category.value/total*100).toFixed(1).replace('.',',')} %)</span>`).join('');box.innerHTML=`<div class="resource-bar">${bars}</div><div class="resource-legend">${legend}</div>`;}
function fmtDate(v){return v?new Date(v*1000).toLocaleString('fr-FR'):'Jamais';}
function dateKey(value){const date=new Date(value*1000);return `${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,'0')}-${String(date.getDate()).padStart(2,'0')}`;}
function renderLogs(d){const output=document.getElementById('logs_output');const atBottom=output.scrollHeight-output.scrollTop-output.clientHeight<24;output.textContent=(d.logs||[]).join('\n');if(logsFollow||atBottom)output.scrollTop=output.scrollHeight;}
function prefillNfcScan(d){const walls=Array.isArray(d.wallboxes)?d.wallboxes:[];let candidate=null;for(const w of walls){const serial=String(w.last_scan_serial||'').trim().toLowerCase();const at=Number(w.last_scan_at)||0;if(!serial||!at)continue;const key=serial+':'+at;if(nfcScanKeys[w.name]===key)continue;nfcScanKeys[w.name]=key;if(!candidate||at>candidate.at)candidate={name:w.name,serial,at};}if(!candidate)return;const input=document.getElementById('tag_serial');if(input){input.value=candidate.serial;updateTagSaveState();}const note=document.getElementById('tag_scan_note');if(note)note.textContent=`Scan borne ${candidate.name} à ${fmtDate(candidate.at)} : serial prérempli, choisissez maintenant son libellé.`;}
function availablePhasesText(values){const phases=Array.isArray(values)?values:[null,null,null];return [0,1,2].map(index=>{const raw=phases[index];if(raw===null||raw===undefined||raw==='')return '--';const value=Number(raw);return Number.isFinite(value)?Math.max(0,value).toFixed(1):'--';}).join(' / ');}
function rampText(d){const unavailable=d.envelope_unavailable===true;const title=`Tour de montée : ${d.ramp_turn||'aucun'}${unavailable?'':' · '+(d.constrained?'enveloppe générale contrainte':'enveloppe disponible')}`;const detail=unavailable?"Enveloppe générale indisponible en raison de l'indisponibilité de l'onduleur":`L1/L2/L3 : ${availablePhasesText(d.available_phases)} A`;return `${title}\n${detail}`;}
function networkCandidates(d){
 if(!d)return {real:null,simulated:null};
 const simulation=d.mode==='SIMULATION'||d.mode==='MODE SIMULATION';
 return {
  real:d.network_real||(!simulation&&d.intro_l1!==undefined?d:null),
  simulated:d.network_simulated||(simulation?d:null)
 };
}
function syncNetworkView(mode){
 const normalized=mode==='MODE SIMULATION'?'SIMULATION':mode;
 if(!normalized||normalized===networkControllerMode)return;
 networkControllerMode=normalized;
 networkView=normalized==='SIMULATION'?'simulated':'real';
}
function renderNetworkSelection(){
 const container=document.getElementById('network_diagram');
 const realLabel=document.getElementById('network_real_label');
 const simulatedLabel=document.getElementById('network_simulated_label');
 const button=document.getElementById('network_view_toggle');
 if(!container||!button)return;
 const simulated=networkView==='simulated';
 if(realLabel)realLabel.classList.toggle('active',!simulated);
 if(simulatedLabel)simulatedLabel.classList.toggle('active',simulated);
 button.setAttribute('aria-pressed',simulated?'true':'false');
 button.setAttribute('aria-label',simulated?'affichage état simulé':'affichage état réel');
 const candidates=networkCandidates(latestData);
 const selected=simulated?candidates.simulated:candidates.real;
 if(selected){renderNetworkDiagram(selected);return;}
 container.innerHTML=`<p class="note" style="padding:16px">${simulated?'Etat simulé indisponible : lancez une session de simulation.':'Etat réel indisponible : mesures réelles en attente.'}</p>`;
}
function toggleNetworkView(){
 networkView=networkView==='real'?'simulated':'real';
 renderNetworkSelection();
}
async function maj(){try{const r=await fetch('/api/data',{cache:'no-store'});const d=await r.json()||{};latestData=d;syncNetworkView(d.mode);syncEnergyView(d.mode);prefillNfcScan(d);renderGauges(d);renderWallboxPhotos(d);renderHealth(d);renderNetworkSelection();renderEnergyFlow(d);const mode=document.getElementById('mode');const unavailable=document.getElementById('control_unavailable');const details=document.getElementById('control_details');if(d.intro_l1===undefined){mode.style.display='inline-block';mode.textContent='INDISPONIBLE';mode.className='badge mode-badge err';unavailable.style.display='block';details.style.display='none';renderLogs(d);return;}const modeLabel=d.mode==='MODE SIMULATION'?'SIMULATION':d.mode||'ACTIF';mode.style.display='inline-block';mode.textContent=modeLabel;mode.className='badge mode-badge '+(modeLabel==='SIMULATION'?'warn':'ok');unavailable.style.display='none';details.style.display='block';document.getElementById('reason').textContent=d.reason||'';document.getElementById('ramp').textContent=rampText(d);const cycle=document.getElementById('cycle');if(cycle&&d.cycle_duration_s!==undefined&&d.cycle_duration_s!==null){cycle.textContent=`Cycle : ${d.cycle_duration_s.toFixed(2)} s / ${(d.cycle_budget_s||2).toFixed(2)} s · version ${d.version||'--'}`;cycle.className=d.cycle_late?'note err':'note';}renderLogs(d);}catch(e){}}
function renderHealth(d){
 d=d||{};
 const simulation=d.mode==='SIMULATION'||d.mode==='MODE SIMULATION';
 const real=simulation?(d.network_real||null):(d.network_real||d);
 const source=real||{};
 const waiting=simulation&&!real;
 const walls=Array.isArray(source.wallboxes)?source.wallboxes:[];
 const items=[{name:'Onduleur SolarEdge',state:source.health_se||'INDISPONIBLE',health:source.health_se_detail},{name:'Go-E Controller',state:source.health_ctrl||'INDISPONIBLE',health:source.health_ctrl_detail},...['A','B'].map(name=>{const wall=walls.find(w=>w.name===name);return wall?{name:`Borne Go-E Appt ${name}`,state:wall.health?wall.health.state:'INDISPONIBLE',health:wall.health||null,car:wall.car_state,valid:wall.current_valid,mode:wall.mode,setpoint:wall.setpoint,tag:wall.last_scan_serial||wall.last_tag,tag_date:wall.last_scan_at||wall.last_tag_scan}:{name:`Borne Go-E Appt ${name}`,state:'INDISPONIBLE'};})];
 document.getElementById('health_grid').innerHTML=items.map(x=>{
  const unverified=x.state==='NOT_VERIFIED';
  const health=waiting?'<p class="note">Etat réel en attente de la première lecture périodique.</p>':unverified?'<p class="note">Etat réel non vérifié.</p>':x.health?`<p class="note">Erreurs lecture : ${x.health.errors} · erreurs écriture : ${x.health.write_errors}<br>Dernière erreur : ${esc(x.health.last_error||'aucune')}<br>Dernière erreur écriture : ${esc(x.health.last_write_error||'aucune')}</p>`:'<p class="note">État de connexion indisponible.</p>';
  const wall=!simulation&&x.setpoint?`<p class="note">Voiture : ${x.car} · mesure courante : ${x.valid?'valide':'indisponible'}<br>Mode : ${esc(x.mode)} · consigne : ${x.setpoint.phases}P/${x.setpoint.amp}A<br>Dernier scan NFC : ${esc(x.tag||'aucun')} ${x.tag_date?fmtDate(x.tag_date):''}</p>`:'';
  const sourceNote=simulation&&real?'<p class="note">Etat réel — lectures périodiques.</p>':'';
  return `<div class="card"><h3>${esc(x.name)}</h3>${sourceNote}<p>${badge(healthLabel(x.state),x.state)}</p>${health}${wall}</div>`;
 }).join('');
}
async function chargerLogs(){try{const r=await fetch('/api/data',{cache:'no-store'});const d=await r.json()||{};renderLogs(d);}catch(e){document.getElementById('logs_output').textContent='Erreur de lecture des logs';}}
async function copierLogs(){try{await navigator.clipboard.writeText(document.getElementById('logs_output').textContent);}catch(e){}}
async function chargerTrace(){const p=document.getElementById('trace');p.style.display='block';p.textContent='Chargement...';try{const r=await fetch('/api/trace_tail',{cache:'no-store'});p.textContent=await r.text();}catch(e){p.textContent='Erreur de lecture de la trace';}}
async function chargerTags(){try{const r=await fetch('/api/tags',{cache:'no-store'});const d=await r.json();tagsCache=d.tags||[];renderTagsManage();renderTagsHistory();}catch(e){document.getElementById('tags_manage').textContent='Erreur de lecture des tags';document.getElementById('tags_history').textContent='Erreur de lecture de l’historique';}}
function renderTagsManage(){const container=document.getElementById('tags_manage');const rows=tagsCache.map(tag=>{const count=Number(tag.read_count)|| (tag.history||[]).length;return `<tr><td>${esc(tag.serial)}</td><td>${esc(tag.label||'—')}</td><td>${count}</td><td>${fmtDate(tag.last_used)}<button class="danger tag-delete" onclick="supprimerTag('${esc(tag.serial)}')">Supprimer</button></td></tr>`;}).join('');container.innerHTML=`<table><tr><th>Serial NFC</th><th>Libellé</th><th>Nombre de lectures</th><th>Dernière lecture</th></tr>${rows||'<tr><td colspan="4">Aucun tag enregistré.</td></tr>'}</table>`;}
function historyEntries(){const rows=[];tagsCache.forEach(tag=>(tag.history||[]).forEach(entry=>rows.push({serial:tag.serial,label:tag.label,wallbox:entry.wallbox,at:Number(entry.at)||0})));return rows;}
function renderTagsHistory(){const query=document.getElementById('tag_history_filter').value.trim().toLowerCase();const selectedDate=document.getElementById('tag_history_date').value;const sort=document.getElementById('tag_history_sort').value;let rows=historyEntries().filter(row=>(!query||row.serial.toLowerCase().includes(query)||String(row.label).toLowerCase().includes(query))&&(!selectedDate||dateKey(row.at)===selectedDate));if(sort==='date_asc')rows.sort((a,b)=>a.at-b.at);else if(sort==='serial_asc')rows.sort((a,b)=>a.serial.localeCompare(b.serial)||b.at-a.at);else if(sort==='label_asc')rows.sort((a,b)=>String(a.label).localeCompare(String(b.label))||b.at-a.at);else rows.sort((a,b)=>b.at-a.at);const container=document.getElementById('tags_history');container.innerHTML=rows.length?`<table><tr><th>Date</th><th>Tag</th><th>Libellé</th><th>Borne</th></tr>${rows.map(row=>`<tr><td>${fmtDate(row.at)}</td><td>${esc(row.serial)}</td><td>${esc(row.label)}</td><td>${esc(row.wallbox)}</td></tr>`).join('')}</table>`:'<p class="note">Aucun scan ne correspond aux filtres.</p>';}
function validTagSerial(value){const serial=String(value||'').trim();return serial.length>=4&&serial.length<=20&&serial.length%2===0&&/^[0-9a-fA-F]+$/.test(serial);}
function updateTagSaveState(){const button=document.getElementById('tag_save');if(!button)return;const serial=document.getElementById('tag_serial').value;const password=document.getElementById('tag_password').value;button.disabled=!validTagSerial(serial)||!password;}
async function actionTag(action,serial,label){const password=document.getElementById('tag_password').value;if(!password){alert('Saisissez le mot de passe du compte delestage.');return;}try{const r=await fetch('/api/tags',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action,serial,label,password})});const d=await r.json();if(!r.ok){alert(d.error||'Action refusée');return;}document.getElementById('tag_password').value='';document.getElementById('tag_serial').value='';document.getElementById('tag_label').value='';updateTagSaveState();await chargerTags();}catch(e){alert('Erreur réseau : '+e.message);}}
function ajouterTag(){if(document.getElementById('tag_save').disabled)return;actionTag('add',document.getElementById('tag_serial').value.trim(),document.getElementById('tag_label').value.trim());}
function supprimerTag(serial){if(confirm('Supprimer le tag '+serial+' ?'))actionTag('delete',serial,'');}
function lockSimulation(){simulationToken=null;document.getElementById('simulation_locked').style.display='block';document.getElementById('simulation_unlocked').style.display='none';}
async function downloadSimulationPackAfterAuth(){const password=document.getElementById('simulation_password').value;const error=document.getElementById('simulation_auth_error');error.textContent='';if(!password){error.textContent='Saisissez le mot de passe.';return;}try{const r=await fetch('/api/simulation/unlock',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password})});const d=await r.json();if(!r.ok){error.textContent=d.error||'Mot de passe invalide';return;}simulationToken=d.token;document.getElementById('simulation_password').value='';document.getElementById('simulation_locked').style.display='none';document.getElementById('simulation_unlocked').style.display='block';await refreshSimulationStatus();await downloadSimulationPack();}catch(e){error.textContent='Erreur réseau : '+e.message;}}
async function simulationFetch(path){const r=await fetch(path,{headers:{Authorization:'Bearer '+simulationToken},cache:'no-store'});if(r.status===401||r.status===403){lockSimulation();throw new Error('Session dashboard expirée. Reconnectez-vous.');}return r;}
async function refreshSimulationStatus(){if(!simulationToken)return;try{const r=await simulationFetch('/api/simulation/status');const d=await r.json();if(!r.ok)throw new Error(d.error||'Erreur');document.getElementById('simulation_status').textContent=`État : ${d.state||'IDLE'}\nIP du PC : ${d.peer_ip||'aucune'}\nReconnexion restante : ${d.grace_remaining===null||d.grace_remaining===undefined?'—':Math.ceil(d.grace_remaining)+' s'}`;}catch(e){document.getElementById('simulation_status').textContent=e.message;}}
async function downloadSimulationPack(){try{const r=await simulationFetch('/api/simulation/pack');if(!r.ok)throw new Error('Téléchargement refusé');const blob=await r.blob();const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download='Delestage-Simulation.bat';document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);}catch(e){document.getElementById('simulation_status').textContent=e.message;}}
const _sysHistory={};
function _pushSysHistory(key,value){
 if(value===null||value===undefined||!Number.isFinite(Number(value)))return;
 const arr=_sysHistory[key]||(_sysHistory[key]=[]);
 arr.push({t:Date.now(),v:Number(value)});
 const cutoff=Date.now()-5*60*1000;
 while(arr.length&&arr[0].t<cutoff)arr.shift();
 if(arr.length>300)arr.splice(0,arr.length-300);
}
function _scaleBounds(data,unit){
 const values=(data||[]).map(item=>Number(item.v)).filter(value=>Number.isFinite(value));
 if(!values.length)return null;
 let minimum=Math.min(...values);
 let maximum=Math.max(...values);
 if(minimum===maximum){const padding=Math.max(1,Math.abs(minimum)*0.1);minimum-=padding;maximum+=padding;}
 const padding=(maximum-minimum)*0.1;
 if(unit==='%'){
  minimum=Math.max(0,minimum-padding);
  maximum=Math.min(100,maximum+padding);
 }else{
  minimum-=padding;
  maximum+=padding;
 }
 if(maximum<=minimum)maximum=minimum+1;
 const rough=(maximum-minimum)/2;
 const power=Math.pow(10,Math.floor(Math.log10(rough||1)));
 const fraction=rough/power;
 const step=(fraction<=1?1:fraction<=2?2:fraction<=5?5:10)*power;
 return {minimum:Math.floor(minimum/step)*step,maximum:Math.ceil(maximum/step)*step,step};
}
function _sparkTimeTicks(now){
 const cutoff=now-5*60*1000;
 return [0,1,2,3].map(index=>cutoff+(now-cutoff)*index/3);
}
function _sparkValueText(value,unit){
 return `${Number(value).toFixed(1).replace('.',',')} ${unit||''}`.trim();
}
function _drawSparkline(containerId,data,color,unit,options){
 const container=document.getElementById(containerId);
 if(!container)return;
 options=options||{};
 const previousWidth=container.dataset?Number(container.dataset.cssWidth)||600:600;
 const previousHeight=container.dataset?Number(container.dataset.cssHeight)||48:48;
 const w=Math.max(160,Math.round(container.clientWidth||previousWidth));
 const h=Math.max(36,Math.round(container.clientHeight||previousHeight));
 if(container.dataset){container.dataset.cssWidth=w;container.dataset.cssHeight=h;}
 const bounds=_scaleBounds(data,unit);
 if(!bounds){container.innerHTML='';return;}
 const minimum=bounds.minimum;
 const maximum=bounds.maximum;
 const step=bounds.step;
 const now=options.now===undefined?Date.now():options.now;
 const cutoff=now-5*60*1000;
 const timeTicks=options.timeTicks||_sparkTimeTicks(now);
 const showTimeAxis=options.showTimeAxis===true;
 const axisWidth=48;
 const right=Math.max(68,Math.min(92,w*0.26));
 const top=3;
 const bottom=14;
 const chartWidth=Math.max(20,w-axisWidth-right);
 const chartHeight=h-top-bottom;
 const y=value=>top+(maximum-value)/(maximum-minimum)*chartHeight;
 const parts=[];
 const text=(x,yValue,value,anchor='start',size=10,weight='400',fill='#94a3b8',baseline='middle')=>{
  parts.push(`<text x="${x.toFixed(2)}" y="${yValue.toFixed(2)}" text-anchor="${anchor}" dominant-baseline="${baseline}" fill="${fill}" font-family="monospace" font-size="${size}" font-weight="${weight}">${esc(value)}</text>`);
 };
 const tickCount=Math.round((maximum-minimum)/step);
 for(let index=0;index<=tickCount;index++){
  const tick=minimum+index*step;
  const py=y(tick);
  parts.push(`<line x1="${axisWidth}" y1="${py.toFixed(2)}" x2="${axisWidth+chartWidth}" y2="${py.toFixed(2)}" stroke="#334155" stroke-width="1"/>`);
  const digits=step<1?1:0;
  text(2,py,`${tick.toFixed(digits)}${unit||''}`);
 }
 timeTicks.forEach(tick=>{
  const x=axisWidth+(tick-cutoff)/(now-cutoff)*chartWidth;
  parts.push(`<line x1="${x.toFixed(2)}" y1="${top}" x2="${x.toFixed(2)}" y2="${h-bottom}" stroke="#334155" stroke-width="1" stroke-dasharray="3 4"/>`);
 });
 parts.push(`<line x1="${axisWidth}" y1="${top}" x2="${axisWidth}" y2="${h-bottom}" stroke="#475569" stroke-width="1"/>`);
 const visible=(data||[]).filter(item=>item&&Number.isFinite(Number(item.t))&&Number(item.t)>=cutoff&&Number.isFinite(Number(item.v)));
 const points=visible.map(item=>({x:axisWidth+(Number(item.t)-cutoff)/(now-cutoff)*chartWidth,py:y(Number(item.v)),value:Number(item.v),t:Number(item.t)}));
 let latest=null;
 points.forEach(point=>{if(!latest||point.t>=latest.t)latest=point;});
 if(points.length){
  const path=points.map((point,index)=>`${index?'L':'M'}${point.x.toFixed(2)} ${point.py.toFixed(2)}`).join(' ');
  parts.push(`<path d="${path}" fill="none" stroke="${color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>`);
 }
 if(latest){
  parts.push(`<circle cx="${latest.x.toFixed(2)}" cy="${latest.py.toFixed(2)}" r="5" fill="rgba(255,255,255,.22)"/>`);
  parts.push(`<circle cx="${latest.x.toFixed(2)}" cy="${latest.py.toFixed(2)}" r="2.4" fill="#ffffff"/>`);
  const valueText=_sparkValueText(latest.value,unit);
  const textWidth=valueText.length*6;
  const labelX=Math.max(2,Math.min(latest.x+6,w-textWidth-3));
  const labelY=Math.max(top+9,Math.min(h-bottom-9,latest.py));
  parts.push(`<rect x="${(labelX-3).toFixed(2)}" y="${(labelY-9).toFixed(2)}" width="${textWidth+6}" height="18" rx="2" fill="rgba(15,23,42,.88)"/>`);
  text(labelX,labelY,valueText,'start',10,'700','#f8fafc');
 }
 if(showTimeAxis){
  const lastIndex=timeTicks.length-1;
  const indexes=chartWidth<220?[0,lastIndex]:timeTicks.map((_,index)=>index);
  indexes.forEach(index=>{
   const tick=timeTicks[index];
   const date=new Date(tick);
   const label=`${String(date.getHours()).padStart(2,'0')}:${String(date.getMinutes()).padStart(2,'0')}`;
   const x=axisWidth+(tick-cutoff)/(now-cutoff)*chartWidth;
   const labelX=index===0?axisWidth:index===lastIndex?axisWidth+chartWidth:x;
   const anchor=index===0?'start':index===lastIndex?'end':'middle';
   text(labelX,h-2,label,anchor,9,'400','#94a3b8','alphabetic');
  });
 }
 container.innerHTML=`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${w} ${h}" width="100%" height="${h}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="Graphique des cinq dernières minutes">${parts.join('')}</svg>`;
}
function _redrawSysSparklines(){
 const now=Date.now();
 const timeTicks=_sparkTimeTicks(now);
 Object.keys(_sysHistory).forEach(key=>{
  const unit=key==='cpu'?'%':'°C';
  const color=key==='cpu'?'#fbbf24':'#38bdf8';
  _drawSparkline(`spark_${key}`,_sysHistory[key],color,unit,{now,timeTicks,showTimeAxis:key==='cpu'});
 });
}
function metricRow(label,value,color,sparkId,labelClass,rowClass){
 const style=color?' style="color:'+color+'"':'';
 const spark=sparkId?`<div id="${sparkId}" class="sparkline"></div>`:'';
 const rowClassAttr=rowClass?` ${rowClass}`:'';
 return `<div class="metric-row${rowClassAttr}"><div class="metric-label${labelClass?' '+labelClass:''}">${esc(label)}</div><div class="metric-value"${style}>${esc(value)}</div><div class="metric-chart">${spark}</div></div>`;
}
function resourceRow(id,label,value,color,separator){
 const style=color?' style="color:'+color+'"':'';
 const rowClass=separator?' metric-separator':'';
 return `<div class="metric-row resource-metric-row${rowClass}"><div class="metric-label resource-metric-label">${esc(label)}</div><div class="metric-value"${style}>${esc(value)}</div><div class="metric-chart"><div id="${esc(id)}" class="resource-gauge"></div></div></div>`;
}
function cpuColor(value){const number=Number(value);if(!Number.isFinite(number))return '';return number>=80?'#f87171':number>=50?'#fbbf24':'#4ade80';}
async function majSysTemp(){
 const table=document.getElementById('r2s_metrics');
 if(!table)return;
 try{
  const r=await fetch('/api/sys',{cache:'no-store'});
  if(!r.ok){table.innerHTML=`<div class="metric-row"><div class="note">HTTP ${r.status}</div></div>`;return;}
  const d=await r.json();
  const rows=[];
  const temps=Array.isArray(d.temps)?d.temps:[];
  temps.forEach((z,i)=>{
   const col=z.c>=75?'#f87171':z.c>=60?'#fbbf24':'#4ade80';
   const lbl=i===0?'Temp SoC':z.name.replace(/-thermal$/i,'').toUpperCase();
   const key=`temp_${i}`;
   _pushSysHistory(key,z.c);
   rows.push(metricRow(lbl,`${z.c.toFixed(1)} °C`,col,`spark_${key}`));
  });
  const percent=d.cpu&&d.cpu.percent!==null&&d.cpu.percent!==undefined?Number(d.cpu.percent):null;
  const valid=percent!==null&&Number.isFinite(percent);
  if(valid)_pushSysHistory('cpu',percent);
  rows.push(metricRow('%SoC',valid?formatPercent(percent):'mesure en cours...',valid?cpuColor(percent):'','spark_cpu'));
  const ramPercent=d.ram&&d.ram.percent!==null&&d.ram.percent!==undefined?Number(d.ram.percent):null;
  const ramValid=ramPercent!==null&&Number.isFinite(ramPercent);
  rows.push(resourceRow('r2s_ram','% RAM utilisée',ramValid?formatPercent(ramPercent):'—',ramValid?cpuColor(ramPercent):''));
  const emmcPercent=d.emmc&&d.emmc.percent!==null&&d.emmc.percent!==undefined?Number(d.emmc.percent):null;
  const emmcValid=emmcPercent!==null&&Number.isFinite(emmcPercent);
  rows.push(resourceRow('r2s_emmc','% eMMC utilisé',emmcValid?formatPercent(emmcPercent):'—',emmcValid?cpuColor(emmcPercent):'',true));
  table.innerHTML=rows.length?rows.join(''):'<div class="metric-row"><div class="note">Aucune sonde exposée</div></div>';
  setTimeout(_redrawSysSparklines,0);
  renderResourceGauge('r2s_ram',d.ram,'RAM — occupée');
  renderResourceGauge('r2s_emmc',d.emmc,'eMMC — utilisé');
 }catch(e){table.innerHTML=`<div class="metric-row"><div class="note err">Erreur lecture : ${esc(e.message)}</div></div>`;}
}
function wallboxPowerValue(w, simulated){
 if(!w)return null;
 if(w.power_kw!==null&&w.power_kw!==undefined&&Number.isFinite(Number(w.power_kw)))return Number(w.power_kw);
 if(!w.current_valid||!Array.isArray(w.currents))return null;
 if(simulated===true||w.simulated===true){
  const calculated=w.currents.reduce((total,value)=>total+(Number(value)||0),0)*0.230;
  return Number.isFinite(calculated)?calculated:null;
 }
 if(w.voltage_valid&&Array.isArray(w.voltages)&&w.voltages.length===3){
  const voltages=w.voltages.map(value=>Number(value));
  if(voltages.every((value,index)=>Number.isFinite(value)&&value>=0&&((Number(w.currents[index])||0)===0||value>0))){
   const calculated=w.currents.reduce((total,value,index)=>total+(Number(value)||0)*voltages[index],0)/1000;
   return Number.isFinite(calculated)?calculated:null;
  }
 }
 return null;
}
function renderNetworkDiagram(d){
 const container=document.getElementById('network_diagram');
 if(!container)return;
 const walls=Array.isArray(d.wallboxes)?d.wallboxes:[];
 const wallA=walls.find(w=>w.name==='A');
 const wallB=walls.find(w=>w.name==='B');
 const offline=w=>{
  const state=w&&w.health?w.health.state:'INDISPONIBLE';
  return state==='OFFLINE'||state==='INDISPONIBLE';
 };
 const wallboxOffline=w=>offline(w);
 const healthSE=d.health_se||'INDISPONIBLE';
 const healthCtrl=d.health_ctrl||'INDISPONIBLE';
 const healthA=wallA&&wallA.health?wallA.health.state:'INDISPONIBLE';
 const healthB=wallB&&wallB.health?wallB.health.state:'INDISPONIBLE';
 const healthNano=d.health_nano||'HEALTHY';
 const healthTenda=d.health_tenda||'HEALTHY';
 const healthDelta=d.health_delta||'HEALTHY';
 const simulated=d.simulated===true||d.mode==='SIMULATION'||d.mode==='MODE SIMULATION';
 const lineColor=state=>state==='HEALTHY'?'#4ade80':state==='DEGRADED'?'#fbbf24':'#f87171';
 const linkColor=(...states)=>{
  const relevant=simulated?states.filter(state=>state!=='NOT_VERIFIED'):states;
  const worst=relevant.includes('OFFLINE')||relevant.includes('INDISPONIBLE')?'OFFLINE':relevant.includes('DEGRADED')?'DEGRADED':relevant.includes('NOT_VERIFIED')?'NOT_VERIFIED':'HEALTHY';
  return lineColor(worst);
 };
 const connected=w=>w&&(w.car_present===true||(Number(w.car_state)>=2&&Number(w.car_state)<=4));
 const charging=w=>{
  if(!w||!connected(w))return false;
  const off=w.setpoint&&(w.actual?Number(w.actual['337']||w.actual[337])===1:Boolean(w.setpoint.off));
  if(off)return false;
  const currents=Array.isArray(w.currents)?w.currents:[0,0,0];
  return w.current_valid&&currents.some(value=>Number(value)>0.2);
 };
 const phases=w=>{
  if(!w||!w.setpoint)return 0;
  const actual=w.actual&&(w.actual['332']!==undefined?w.actual['332']:w.actual[332]);
  return actual!==undefined?Number(actual):Number(w.setpoint.phases);
 };
 const carVisual=w=>{
  const declaredPhases=Number(w&&w.requested_phase);
  if(declaredPhases===1)return {src:'/api/images/tucson',width:1440,height:810,crop:[93,188,1358,650]};
  return {src:'/api/images/tesla_model3',width:805,height:266,crop:[3,6,799,266]};
 };
 const carA=connected(wallA);
 const carB=connected(wallB);
 const compact=container.clientWidth<650;
 const seNanoColor=linkColor(healthSE,healthNano);
 const nanoColor=linkColor(healthNano,healthTenda);
 const ctrlColor=linkColor(healthCtrl,healthTenda);
 const tendaDeltaColor=linkColor(healthTenda,healthDelta);
 const deltaAColor=linkColor(healthDelta,healthA);
 const deltaBColor=linkColor(healthDelta,healthB);
 const layout=compact?{
  viewBox:'10 0 380 600',
  images:[
   {src:'/api/images/nanopi_r2s',x:70,y:30,w:110,h:75,label:'NanoPi',lx:125,ly:15,ports:[{label:'WAN',x:95,y:120},{label:'LAN',x:155,y:120}]},
   {src:'/api/images/solaredge_se10k',x:239.13,y:30,w:26.74,h:75,label:'SolarEdge',lx:252.5,ly:15,crop:[171,27,159,446],sourceWidth:500,sourceHeight:500},
   {src:'/api/images/goe_controller',x:318.13,y:35,w:43.81,h:45,label:'Go-E Controller',lx:340,ly:15,crop:[290,0,701,720],sourceWidth:1280,sourceHeight:720},
   {src:'/api/images/switch_tenda',x:40,y:174.5,w:110,h:45.56,label:'Switch Tenda',lx:80,ly:250,labelBelow:true,crop:[0,0,990,410],sourceWidth:990,sourceHeight:414},
   {src:'/api/images/switch_delta',x:200,y:173.19,w:110,h:53.62,label:'Switch Delta',lx:255,ly:160}
  ],
  links:[
   {id:'seNano',points:[[239.13,67.5],[210,67.5],[210,128],[171.75,128],[171.75,101.5]],color:seNanoColor},
   {id:'nanoTenda',points:[[144.25,101.5],[144.25,113],[111.5,113],[111.5,174.5]],color:nanoColor},
   {points:[[340,80],[340,140],[120,140],[120,174.5]],color:ctrlColor},
   {points:[[150,200],[200,200]],color:tendaDeltaColor},
   {points:[[280,226.66],[280,260],[59,260],[59,300]],color:deltaAColor},
   {points:[[240,220.74],[240,250],[12,250],[12,434],[59,434],[59,444]],color:deltaBColor}
  ],
  wallboxes:[
   {name:'A',wall:wallA,x:20,y:300,w:78,h:124,car:carA,charge:charging(wallA),phaseCount:phases(wallA),carX:110,carY:300,carW:220,carH:124,carLayout:'horizontal'},
   {name:'B',wall:wallB,x:20,y:444,w:78,h:124,car:carB,charge:charging(wallB),phaseCount:phases(wallB),carX:110,carY:444,carW:220,carH:124,carLayout:'horizontal'}
  ]
} : {
  viewBox:'200 0 1150 280',
  images:[
   {src:'/api/images/nanopi_r2s',x:250,y:30,w:120,h:90,label:'NanoPi R2S',lx:310,ly:15,ports:[{label:'WAN',x:280,y:125},{label:'LAN',x:340,y:125}]},
   {src:'/api/images/solaredge_se10k',x:422.17,y:40,w:35.65,h:100,label:'Onduleur SolarEdge',lx:440,ly:15,crop:[171,27,159,446],sourceWidth:500,sourceHeight:500},
   {src:'/api/images/goe_controller',x:577.19,y:41.25,w:65.72,h:67.5,label:'Go-E Controller',lx:610,ly:15,crop:[290,0,701,720],sourceWidth:1280,sourceHeight:720},
   {src:'/api/images/switch_tenda',x:500,y:179.91,w:120,h:49.7,label:'Switch Tenda',lx:560,ly:264,labelBelow:true,crop:[0,0,990,410],sourceWidth:990,sourceHeight:414},
   {src:'/api/images/switch_delta',x:1050,y:45.72,w:120,h:58.55,label:'Switch Delta',lx:1110,ly:15}
  ],
  links:[
   {id:'seNano',points:[[422.17,90],[380,90],[380,140],[361,140],[361,113.2]],color:seNanoColor},
   {id:'nanoTenda',points:[[331,113.2],[331,155],[530,155],[530,179.91]],color:nanoColor},
   {points:[[610,108.75],[610,150],[560,150],[560,179.91]],color:ctrlColor},
   {points:[[620,204.76],[680,204.76],[680,75],[1050,75]],color:tendaDeltaColor},
   {points:[[1120,101.82],[1120,112],[750,112],[750,130]],color:deltaAColor},
   {points:[[1140,104.05],[1140,122],[1050,122],[1050,130]],color:deltaBColor}
  ],
  wallboxes:[
   {name:'A',wall:wallA,x:700,y:130,w:100,h:120,car:carA,charge:charging(wallA),phaseCount:phases(wallA),carX:820,carY:140,carW:160,carH:100,carLayout:'horizontal'},
   {name:'B',wall:wallB,x:1000,y:130,w:100,h:120,car:carB,charge:charging(wallB),phaseCount:phases(wallB),carX:1120,carY:140,carW:160,carH:100,carLayout:'horizontal'}
  ]
};
layout.wallboxes.forEach(item=>{item.offline=wallboxOffline(item.wall);item.carVisual=carVisual(item.wall);});
const nanoItem=layout.images.find(item=>item.src==='/api/images/nanopi_r2s');
const portY=nanoItem.y+nanoItem.h*(compact?0.90:0.88);
const nanoExitY=compact?nanoItem.y+nanoItem.h+8:nanoItem.y+nanoItem.h+35;
const seExitY=compact?nanoExitY+15:nanoExitY-15;
const portShift=nanoItem.w*0.05;
const wanX=nanoItem.x+nanoItem.w*0.625+portShift;
const lanX=nanoItem.x+nanoItem.w*0.875+portShift;
nanoItem.ports=[{label:'WAN',x:wanX,y:portY},{label:'LAN',x:lanX,y:portY}];
const tendaItem=layout.images.find(item=>item.src==='/api/images/switch_tenda');
const solarItem=layout.images.find(item=>item.src==='/api/images/solaredge_se10k');
const nanoLink=layout.links.find(link=>link.id==='nanoTenda');
const nanoEntryX=tendaItem.x+tendaItem.w*(compact?0.65:0.25);
nanoLink.points=[[wanX,portY+4],[wanX,nanoExitY],[nanoEntryX,nanoExitY],[nanoEntryX,tendaItem.y]];
const seLink=layout.links.find(link=>link.id==='seNano');
const seChannelX=compact?210:380;
const seStartY=solarItem.y+solarItem.h/2;
seLink.points=[[solarItem.x,seStartY],[seChannelX,seStartY],[seChannelX,seExitY],[lanX,seExitY],[lanX,portY+4]];
function roundedPath(points,radius){
 const clean=points.filter((point,index)=>index===0||point[0]!==points[index-1][0]||point[1]!==points[index-1][1]);
 if(clean.length<2)return '';
 let path=`M${clean[0][0]} ${clean[0][1]}`;
 for(let index=1;index<clean.length-1;index++){
  const previous=clean[index-1];
  const current=clean[index];
  const next=clean[index+1];
  const incoming=Math.hypot(current[0]-previous[0],current[1]-previous[1]);
  const outgoing=Math.hypot(next[0]-current[0],next[1]-current[1]);
  const r=Math.min(radius,incoming/2,outgoing/2);
  const beforeX=current[0]+(previous[0]-current[0])/incoming*r;
  const beforeY=current[1]+(previous[1]-current[1])/incoming*r;
  const afterX=current[0]+(next[0]-current[0])/outgoing*r;
  const afterY=current[1]+(next[1]-current[1])/outgoing*r;
  path+=` L${beforeX.toFixed(2)} ${beforeY.toFixed(2)} Q${current[0]} ${current[1]} ${afterX.toFixed(2)} ${afterY.toFixed(2)}`;
 }
 const last=clean[clean.length-1];
 return path+` L${last[0]} ${last[1]}`;
}
const imageSvg=item=>{
 const ports=(item.ports||[]).map(port=>`<text x="${port.x}" y="${port.y}" text-anchor="middle" fill="#94a3b8" font-size="${compact?8:9}" font-family="monospace">${port.label}</text>`).join('');
 const labelY=item.labelBelow?item.y+item.h+14:item.y-6;
 const image=item.crop
  ? `<svg x="${item.x}" y="${item.y}" width="${item.w}" height="${item.h}" viewBox="${item.crop.join(' ')}" preserveAspectRatio="xMidYMid meet"><image href="${item.src}" x="0" y="0" width="${item.sourceWidth}" height="${item.sourceHeight}"/></svg>`
  : `<image href="${item.src}" x="${item.x}" y="${item.y}" width="${item.w}" height="${item.h}" preserveAspectRatio="xMidYMid meet"/>`;
 return `${image}<text x="${item.lx}" y="${labelY}" text-anchor="middle" fill="#94a3b8" font-size="${compact?9:10}" font-family="system-ui,sans-serif">${esc(item.label)}</text>${ports}`;
};
const wallboxSvg=item=>{
  const photoScale=Math.min(item.w/800,item.h/1280);
  const photoWidth=800*photoScale;
  const photoHeight=1280*photoScale;
  const photoX=item.x+(item.w-photoWidth)/2;
  const photoY=item.y+(item.h-photoHeight)/2;
  const cx=photoX+399.3186570662448*photoScale;
  const cy=photoY+868.5275352648889*photoScale;
  const radius=272.443792465552*photoScale;
  const colors=goeLedColors(item.wall||{name:item.name},Date.now());
  let leds='';
  for(let index=0;index<GOE_LED_COUNT;index++){
   const angle=(index*(360/GOE_LED_COUNT)-90)*Math.PI/180;
   const x=cx+radius*Math.cos(angle);
   const y=cy+radius*Math.sin(angle);
   leds+=`<circle cx="${x.toFixed(2)}" cy="${y.toFixed(2)}" r="${compact?2:2.5}" fill="${colors[index]}"/>`;
  }
  const letterY=item.y+item.h*0.43;
  const question=item.offline?`<text class="wallbox-offline" data-wallbox="${esc(item.name)}" x="${cx}" y="${cy}" text-anchor="middle" dominant-baseline="central" dy="-0.10em" fill="#f8fafc" font-size="${compact?34:38}" font-weight="700" font-family="system-ui,sans-serif">?</text>`:'';
  const power=wallboxPowerValue(item.wall,simulated);
  const powerText=charging(item.wall)&&power!==null?power.toFixed(1):'';
  const powerSvg=powerText?`<text class="wallbox-power" x="${photoX+photoWidth*0.74}" y="${cy}" text-anchor="end" dominant-baseline="central" fill="#ffffff" font-size="${compact?10:12}" font-weight="700" font-family="monospace">${powerText}</text>`:'';
  return `<g><image href="/api/goe-core.png" x="${item.x}" y="${item.y}" width="${item.w}" height="${item.h}" preserveAspectRatio="xMidYMid meet"/><text x="${cx}" y="${letterY}" text-anchor="middle" fill="#f8fafc" font-size="${compact?16:18}" font-weight="700" font-family="system-ui,sans-serif">${esc(item.name)}</text>${leds}${question}${powerSvg}</g>`;
 };
 const carSvg=item=>`<image href="${item.carVisual?item.carVisual.src:'/api/images/tesla_model3'}" x="${item.carX}" y="${item.carY}" width="${item.carW}" height="${item.carH}" preserveAspectRatio="xMidYMid meet"/>`;
 const carLines=item=>{
  const count=item.charge?item.phaseCount:0;
  let result='';
  if(item.carLayout==='horizontal'){
   const containedBox=(x,y,w,h,sourceWidth,sourceHeight)=>{
    const scale=Math.min(w/sourceWidth,h/sourceHeight);
    const renderedWidth=sourceWidth*scale;
    const renderedHeight=sourceHeight*scale;
    return {x:x+(w-renderedWidth)/2,y:y+(h-renderedHeight)/2,w:renderedWidth,h:renderedHeight,scale};
   };
   const visibleBox=(box,crop)=>({
    x:box.x+crop[0]*box.scale,
    y:box.y+crop[1]*box.scale,
    w:(crop[2]-crop[0])*box.scale,
    h:(crop[3]-crop[1])*box.scale
   });
   const wallboxPhoto=containedBox(item.x,item.y,item.w,item.h,800,1280);
   const visual=item.carVisual||carVisual(item.wall);
   const carPhoto=containedBox(item.carX,item.carY,item.carW,item.carH,visual.width,visual.height);
   const wallboxVisible=visibleBox(wallboxPhoto,[0,0,800,1280]);
   const carVisible=visibleBox(carPhoto,visual.crop);
   const startX=wallboxVisible.x+wallboxVisible.w;
   const endX=carVisible.x;
   const startY=wallboxVisible.y+wallboxVisible.h/2;
   const endY=carVisible.y+carVisible.h/2;
   const lineY=(startY+endY)/2;
   for(let index=0;index<count;index++){
    const offset=(index-(count-1)/2)*6;
    const points=[[startX,lineY+offset],[endX,lineY+offset]];
    result+=`<path d="${roundedPath(points,6)}" fill="none" stroke="#fbbf24" stroke-width="3" stroke-linecap="round"/>`;
   }
   return result;
  }
  const center=item.x+item.w/2;
  const spacing=compact?8:12;
  for(let index=0;index<count;index++){
   const x=center+(index-(count-1)/2)*spacing;
   result+=`<path d="M${x} ${item.y+item.h} V${item.carY}" fill="none" stroke="#fbbf24" stroke-width="3" stroke-linecap="round"/>`;
  }
  return result;
 };
 let content='';
 layout.links.forEach(link=>{content+=`<path d="${roundedPath(link.points,compact?8:12)}" fill="none" stroke="${link.color}" stroke-width="3" stroke-linejoin="round" stroke-linecap="round"/>`;});
 layout.wallboxes.forEach(item=>{content+=carLines(item);});
 layout.images.forEach(item=>{content+=imageSvg(item);});
 layout.wallboxes.forEach(item=>{
  content+=wallboxSvg(item);
  if(item.car)content+=carSvg(item);
 });
 container.innerHTML=`<svg xmlns="http://www.w3.org/2000/svg" viewBox="${layout.viewBox}" preserveAspectRatio="${compact?'xMidYMid meet':'xMinYMid meet'}" style="display:block;width:100%;height:auto;max-width:100%;" role="img" aria-label="Schéma du réseau">${content}</svg>`;
}
window.addEventListener('resize',()=>{if(latestData)renderNetworkSelection();_redrawSysSparklines();});
document.getElementById('logs_output').addEventListener('scroll',function(){logsFollow=this.scrollHeight-this.scrollTop-this.clientHeight<24;});
renderGauges({});renderWallboxPhotos({});renderHealth({});renderEnergyFlow({});renderTagsManage();renderTagsHistory();updateTagSaveState();setInterval(maj,1000);setInterval(()=>{if(latestData){renderWallboxPhotos(latestData);renderNetworkSelection();}},100);setInterval(majSysTemp,5000);setInterval(()=>{if(simulationToken&&document.getElementById('simulation').classList.contains('active'))refreshSimulationStatus();},5000);maj();majSysTemp();chargerTags();
</script></body></html>"""

HISTORY_TAB = "<button class=\"tab\" onclick=\"showTab('history',this)\">Courbes</button>"
HISTORY_PANEL = r'''<section id="history" class="panel"><div class="card"><h3>Courbes des courants</h3><p class="note">Chargement à la demande, limité à sept jours. Cette fonction ne modifie pas le contrôle temps réel.</p><label for="history_source">Source</label><select id="history_source"><option value="intro">Introduction générale</option><option value="appt_a">Appartement A</option><option value="appt_b">Appartement B</option></select><label for="history_range">Période</label><select id="history_range"><option value="1">24 heures</option><option value="7" selected>7 jours</option></select><div class="actions"><button onclick="chargerHistory()">Actualiser le graphique</button></div><p id="history_status" class="note">Aucune donnée chargée.</p><canvas id="history_chart" width="1000" height="360" style="width:100%;max-width:1000px;height:auto;background:#0f172a"></canvas><script>
function drawHistory(d){
 const canvas=document.getElementById('history_chart');if(!canvas)return;
 const ctx=canvas.getContext('2d');const width=canvas.width;const height=canvas.height;
 ctx.fillStyle='#0f172a';ctx.fillRect(0,0,width,height);
 const points=Array.isArray(d.series)?d.series:[];const colors=['#38bdf8','#fbbf24','#f87171'];
 let minimum=Infinity;let maximum=-Infinity;
 points.forEach(point=>(point.values||[]).forEach(value=>{if(typeof value==='number'&&Number.isFinite(value)){minimum=Math.min(minimum,value);maximum=Math.max(maximum,value);}}));
 if(!points.length||!Number.isFinite(minimum)||!Number.isFinite(maximum)){ctx.fillStyle='#94a3b8';ctx.font='14px monospace';ctx.fillText('Aucune donnée disponible',20,30);return;}
 if(minimum===maximum){minimum-=1;maximum+=1;}
 const pad=42;const x=index=>pad+index*(width-2*pad)/Math.max(1,points.length-1);const y=value=>height-pad-(value-minimum)*(height-2*pad)/(maximum-minimum);
 colors.forEach((color,phase)=>{ctx.beginPath();ctx.strokeStyle=color;ctx.lineWidth=2;let started=false;points.forEach((point,index)=>{const value=(point.values||[])[phase];if(typeof value!=='number'||!Number.isFinite(value)){started=false;return;}const px=x(index);const py=y(value);if(!started){ctx.moveTo(px,py);started=true;}else{ctx.lineTo(px,py);}});ctx.stroke();});
 ctx.fillStyle='#e2e8f0';ctx.font='12px monospace';ctx.fillText(maximum.toFixed(1)+' A',4,16);ctx.fillText(minimum.toFixed(1)+' A',4,height-8);
}
async function chargerHistory(){
 const source=document.getElementById('history_source').value;const days=document.getElementById('history_range').value;const status=document.getElementById('history_status');status.textContent='Chargement...';
 try{const response=await fetch('/api/history?source='+encodeURIComponent(source)+'&days='+encodeURIComponent(days),{cache:'no-store'});const data=await response.json();if(!response.ok)throw new Error(data.error||'Erreur HTTP');drawHistory(data);status.textContent=(data.series||[]).length+' points affichés · résolution '+data.bucket_seconds+' s';}catch(error){status.textContent='Graphique indisponible : '+error.message;}
}
</script></div></section>'''


def render_html():
    tab = HISTORY_TAB if HISTORY_ENABLED else ""
    panel = HISTORY_PANEL if HISTORY_ENABLED else ""
    return HTML.replace("<!-- HISTORY_TAB -->", tab).replace("<!-- HISTORY_PANEL -->", panel)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _response(self, status, body, content_type="application/json; charset=utf-8", headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        headers = dict(headers or {})
        cache_control = headers.pop("Cache-Control", "no-store")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value, status=200):
        self._response(status, json.dumps(value, ensure_ascii=False))

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 32768:
            raise ValueError("Requête JSON invalide")
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _simulation_token(self):
        authorization = self.headers.get("Authorization", "")
        token = authorization[7:].strip() if authorization.startswith("Bearer ") else ""
        if not SIMULATION_MANAGER.authorize(token):
            self._json({"error": "Authentification dashboard requise"}, 401)
            return None
        return token

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/history":
            if not HISTORY_ENABLED:
                self._json({"error": "Route inconnue"}, 404)
                return
            try:
                query = parse_qs(urlparse(self.path).query)
                days = float(query.get("days", ["7"])[0])
                if not 0 < days <= 7:
                    raise ValueError("la période doit être comprise entre 0 et 7 jours")
                max_points = int(query.get("max_points", [str(HISTORY_MAX_POINTS)])[0])
                import history_archive
                end = time.time()
                self._json(history_archive.query_history(
                    HISTORY_DIR,
                    source=query.get("source", ["intro"])[0],
                    start=end - days * 86400,
                    end=end,
                    max_points=max_points,
                ))
            except ImportError:
                self._json({"error": "Module d’historique indisponible"}, 503)
            except (ValueError, TypeError) as exc:
                self._json({"error": str(exc)}, 400)
            except Exception:
                self._json({"error": "Historique indisponible"}, 503)
            return
        if path == "/api/data":
            try:
                with open(STATE_FILE, "rb") as handle:
                    self._response(200, handle.read())
            except OSError:
                self._json({})
            return
        if path == "/api/goe-core.png":
            try:
                with open(GOE_IMAGE_FILE, "rb") as handle:
                    self._response(
                        200,
                        handle.read(),
                        "image/png",
                        {"Cache-Control": "public, max-age=86400"},
                    )
            except OSError:
                self._json({"error": "Image Go-e Core indisponible"}, 404)
            return
        if path.startswith("/api/images/"):
            name = path[len("/api/images/"):]
            if name in IMAGE_FILES:
                filename, content_type = IMAGE_FILES[name]
                filepath = os.path.join(os.path.dirname(os.path.abspath(__file__)), filename)
                try:
                    with open(filepath, "rb") as handle:
                        self._response(
                            200,
                            handle.read(),
                            content_type,
                            {"Cache-Control": "public, max-age=86400"},
                        )
                except OSError:
                    self._json({"error": "Image indisponible"}, 404)
                return
            self._json({"error": "Image inconnue"}, 404)
            return
        if path == "/api/tags":
            try:
                self._json({"tags": TAG_STORE.all()})
            except Exception:
                self._json({"error": "Lecture des tags impossible"}, 500)
            return
        if path == "/api/simulation/status":
            token = self._simulation_token()
            if token is None:
                return
            try:
                self._json(SIMULATION_MANAGER.status(token))
            except PermissionError:
                self._json({"error": "Session dashboard expirée"}, 401)
            except Exception:
                self._json({"error": "Lecture de session impossible"}, 500)
            return
        if path == "/api/simulation/pack":
            token = self._simulation_token()
            if token is None:
                return
            try:
                pack = SIMULATION_MANAGER.create_windows_pack(token)
                self._response(
                    200,
                    pack,
                    "application/octet-stream",
                    {"Content-Disposition": f'attachment; filename="{WINDOWS_PACK_FILENAME}"'},
                )
            except PermissionError:
                self._json({"error": "Session dashboard expirée"}, 401)
            except Exception:
                self._json({"error": "Génération du pack impossible"}, 500)
            return
        if path == "/api/trace_tail":
            try:
                with open(TRACE_COURANTE, "r", encoding="utf-8", errors="replace") as handle:
                    lines = handle.readlines()
                self._response(200, "".join(lines[:1] + lines[-60:]), "text/plain; charset=utf-8")
            except OSError:
                self._response(200, "Aucune trace CSV disponible.", "text/plain; charset=utf-8")
            return
        if path == "/api/trace.csv":
            self._stream_trace()
            return
        if path == "/api/sys":
            zones = []
            for zone in sorted(glob.glob("/sys/class/thermal/thermal_zone*")):
                try:
                    with open(os.path.join(zone, "temp"), "r", encoding="utf-8") as handle:
                        value = float(handle.read().strip())
                    with open(os.path.join(zone, "type"), "r", encoding="utf-8") as handle:
                        name = handle.read().strip()
                    zones.append({"name": name, "c": round(value / (1000.0 if abs(value) > 200 else 1.0), 1)})
                except (OSError, ValueError):
                    continue
            self._json({
                "temps": zones,
                "cpu": {"percent": cpu_percent()},
                "ram": memory_resource(),
                "emmc": storage_resource(),
            })
            return
        if path.startswith("/api/"):
            self._json({"error": "Route inconnue"}, 404)
            return
        self._response(200, render_html(), "text/html; charset=utf-8")

    def _stream_trace(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="trace_bonvillars.csv"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        header_sent = False
        paths = sorted(glob.glob(os.path.join(TRACE_DIR, "trace_*.csv.gz")) + glob.glob(os.path.join(TRACE_DIR, "trace_legacy_*.csv")))
        if os.path.exists(TRACE_COURANTE):
            paths.append(TRACE_COURANTE)
        for path in paths:
            try:
                opener = gzip.open if path.endswith(".gz") else open
                with opener(path, "rb") as handle:
                    for index, line in enumerate(handle):
                        if index == 0 and header_sent:
                            continue
                        header_sent = True
                        self.wfile.write(line)
            except OSError:
                continue

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        try:
            data = self._read_json()
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self._json({"error": str(exc)}, 400)
            return
        try:
            if path == "/api/simulation/unlock":
                token = SIMULATION_MANAGER.unlock(data.get("password", ""))
                if token is None:
                    self._json({"error": "Mot de passe du compte delestage invalide"}, 403)
                    return
                self._json({"token": token, "expires_in": int(SIMULATION_MANAGER.access_seconds)})
                return
            if path == "/api/simulation/agent":
                result = SIMULATION_MANAGER.agent(
                    data.get("action", ""),
                    data.get("token", ""),
                    self.client_address[0],
                    data.get("payload"),
                )
                self._json(result)
                return
            if path == "/api/tags":
                action = data.get("action")
                serial = str(data.get("serial", "")).lower()
                password = data.get("password", "")
                if not pam_auth.authenticate(password):
                    self._json({"error": "Mot de passe du compte delestage invalide"}, 403)
                    return
                try:
                    if action == "add":
                        item = TAG_STORE.add(serial, str(data.get("label", "")))
                        self._json({"ok": True, "tag": item})
                        return
                    if action == "delete":
                        if not TAG_STORE.delete(serial):
                            self._json({"error": "Tag introuvable"}, 404)
                            return
                        self._json({"ok": True})
                        return
                except OSError as exc:
                    self._json({"error": "Stockage des tags indisponible : %s" % (exc.strerror or type(exc).__name__)}, 500)
                    return
                self._json({"error": "Action inconnue"}, 400)
                return
            self._json({"error": "Route inconnue"}, 404)
        except SessionBusy as exc:
            self._json({"error": str(exc)}, 409)
        except PermissionError as exc:
            self._json({"error": str(exc)}, 403)
        except (ValueError, TypeError) as exc:
            self._json({"error": str(exc)}, 400)
        except Exception:
            self._json({"error": "Authentification ou action impossible"}, 500)


if __name__ == "__main__":
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
