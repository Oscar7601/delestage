#!/usr/bin/env python3
import glob
import gzip
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pam_auth
from tag_store import TagStore

TRACE_DIR = os.environ.get("DELESTAGE_TRACE_DIR", "/dev/shm")
TRACE_COURANTE = os.path.join(TRACE_DIR, "trace_courante.csv")
STATE_FILE = os.environ.get("DELESTAGE_STATE", "/dev/shm/etat_temps_reel.json")
TAGS_FILE = os.environ.get("DELESTAGE_TAGS", "/opt/delestage/tags.json")
TAG_STORE = TagStore(TAGS_FILE)
HOST = os.environ.get("DELESTAGE_DASHBOARD_HOST", "192.168.50.1")
PORT = int(os.environ.get("DELESTAGE_DASHBOARD_PORT", "80"))

HTML = r"""<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Délestage Bonvillars</title>
<style>
body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;margin:0;padding:16px}h1{font-size:20px}.top{display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap}.tabs{display:flex;gap:8px;margin:16px 0;flex-wrap:wrap}.tab,button,.btn{background:#1e293b;color:#e2e8f0;border:1px solid #475569;border-radius:6px;padding:7px 11px;cursor:pointer;text-decoration:none}.tab.active{border-color:#38bdf8;color:#38bdf8}.panel{display:none}.panel.active{display:block}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:12px}.card{background:#1e293b;border:1px solid #334155;border-radius:9px;padding:13px}.card h2,.card h3{font-size:14px;color:#94a3b8;margin:0 0 9px}.big{font-size:21px;font-weight:700}.badge{display:inline-block;border:1px solid #475569;border-radius:12px;padding:3px 8px;font-size:12px}.ok{color:#4ade80;border-color:#166534}.warn{color:#fbbf24;border-color:#92400e}.err{color:#f87171;border-color:#991b1b}.logs{background:#020617;border:1px solid #334155;border-radius:8px;padding:12px;font:12px monospace;height:430px;overflow:auto;white-space:pre-wrap}table{border-collapse:collapse;width:100%;font-size:13px}th,td{text-align:left;padding:7px;border-bottom:1px solid #334155;vertical-align:top}input{background:#0f172a;color:#e2e8f0;border:1px solid #475569;border-radius:5px;padding:7px;margin:3px 0;max-width:100%}label{display:block;font-size:12px;color:#94a3b8;margin-top:7px}.actions{display:flex;gap:7px;flex-wrap:wrap;margin-top:10px}.note{font-size:12px;color:#94a3b8;line-height:1.5}pre{white-space:pre-wrap;font:12px monospace}.danger{color:#f87171}
</style></head><body>
<div class="top"><h1>⚡ Délestage dynamique — Bonvillars</h1><span id="mode" class="badge">Connexion...</span></div>
<div class="tabs"><button class="tab active" onclick="showTab('overview',this)">Vue d'ensemble</button><button class="tab" onclick="showTab('health',this)">Santé</button><button class="tab" onclick="showTab('logs',this)">Logs</button><button class="tab" onclick="showTab('tags',this)">Tags NFC</button></div>
<section id="overview" class="panel active"><div class="grid">
<div class="card"><h3>Introduction générale</h3><div id="intro" class="big">-- / -- / -- A</div><p class="note">Limite logicielle 48 A/phase · fusibles 50 A/phase<br>Valeurs négatives = injection réseau</p></div>
<div class="card"><h3>Appartement A</h3><div id="appta" class="big">--</div><p id="wall_a" class="note">--</p></div>
<div class="card"><h3>Appartement B</h3><div id="apptb" class="big">--</div><p id="wall_b" class="note">--</p></div>
<div class="card"><h3>Contrôle</h3><p id="reason" class="note">--</p><p id="ramp" class="note">--</p><p id="cycle" class="note">--</p><a class="btn" href="/api/trace.csv" download="trace_bonvillars.csv">Télécharger la trace CSV</a></div>
<div class="card"><h3>Température R2S Plus</h3><div id="r2s_temps" class="note">Lecture...</div></div>
</div></section>
<section id="health" class="panel"><div class="grid" id="health_grid"></div></section>
<section id="logs" class="panel"><div class="actions"><button onclick="chargerLogs()">Actualiser</button><button onclick="copierLogs()">Copier</button><button onclick="chargerTrace()">Aperçu CSV</button></div><div id="logs" class="logs">En attente...</div><pre id="trace" class="logs" style="display:none"></pre></section>
<section id="tags" class="panel"><div class="grid"><div class="card"><h3>Enregistrer un tag</h3><label>Serial NFC (hexadécimal)</label><input id="tag_serial" placeholder="ex. 000000000000b1269277"><label>Libellé facultatif</label><input id="tag_label" placeholder="Voiture / utilisateur"><label>Mot de passe du compte delestage</label><input id="tag_password" type="password" autocomplete="current-password"><div class="actions"><button onclick="ajouterTag()">Enregistrer</button></div><p class="note">Le mot de passe est vérifié par PAM et n'est jamais enregistré. Tout tag enregistré peut activer l'autoconsommation sur la borne sur laquelle il est scanné.</p></div>
<div class="card"><h3>Tags enregistrés</h3><div id="tags_list">Chargement...</div></div></div></section>
<script>
function showTab(id,button){document.querySelectorAll('.panel').forEach(e=>e.classList.remove('active'));document.querySelectorAll('.tab').forEach(e=>e.classList.remove('active'));document.getElementById(id).classList.add('active');if(button)button.classList.add('active');if(id==='tags')chargerTags();if(id==='logs')chargerLogs();}
function esc(v){return String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function badge(text,state){let cls=state==='HEALTHY'||state===true?'ok':state==='DEGRADED'?'warn':'err';return `<span class="badge ${cls}">${esc(text)}</span>`;}
function fmtDate(v){return v?new Date(v*1000).toLocaleString('fr-FR'):'Jamais';}
async function maj(){try{const r=await fetch('/api/data',{cache:'no-store'});const d=await r.json();if(d.intro_l1===undefined)return;document.getElementById('mode').textContent=d.mode||'ACTIF';document.getElementById('intro').textContent=`${d.intro_l1.toFixed(1)} / ${d.intro_l2.toFixed(1)} / ${d.intro_l3.toFixed(1)} A`;document.getElementById('appta').textContent=d.appt_a.map(v=>v.toFixed(1)).join(' / ')+' A';document.getElementById('apptb').textContent=d.appt_b.map(v=>v.toFixed(1)).join(' / ')+' A';document.getElementById('reason').textContent=d.reason||'';document.getElementById('ramp').textContent=`Tour de montée : ${d.ramp_turn||'aucun'} · ${d.constrained?'enveloppe générale contrainte':'enveloppe disponible'}`;const cycle=document.getElementById('cycle');if(cycle&&d.cycle_duration_s!==undefined&&d.cycle_duration_s!==null){cycle.textContent=`Cycle : ${d.cycle_duration_s.toFixed(2)} s / ${(d.cycle_budget_s||2).toFixed(2)} s · version ${d.version||'--'}`;cycle.className=d.cycle_late?'note err':'note';}const a=(d.wallboxes||[]).find(w=>w.name==='A'),b=(d.wallboxes||[]).find(w=>w.name==='B');for(const [id,w] of [['wall_a',a],['wall_b',b]]){if(w)document.getElementById(id).textContent=`${w.mode} · ${w.setpoint.phases}P/${w.setpoint.amp}A · ${w.health.state}`;}renderHealth(d);document.getElementById('logs').textContent=(d.logs||[]).join('\n');}catch(e){}}
function renderHealth(d){
 const items=[{name:'Onduleur SolarEdge',state:d.health_se,health:d.health_se_detail},{name:'go-e Controller',state:d.health_ctrl,health:d.health_ctrl_detail},...(d.wallboxes||[]).map(w=>({name:'Borne '+w.name,state:w.health.state,health:w.health,car:w.car_state,valid:w.current_valid,mode:w.mode,setpoint:w.setpoint,tag:w.last_tag,tag_date:w.last_tag_scan}))];
 document.getElementById('health_grid').innerHTML=items.map(x=>{
  const health=x.health?`<p class="note">Erreurs lecture : ${x.health.errors} · erreurs écriture : ${x.health.write_errors}<br>Dernière erreur : ${esc(x.health.last_error||'aucune')}<br>Dernière erreur écriture : ${esc(x.health.last_write_error||'aucune')}</p>`:'';
  const wall=x.setpoint?`<p class="note">Voiture : ${x.car} · mesure courante : ${x.valid?'valide':'indisponible'}<br>Mode : ${esc(x.mode)} · consigne : ${x.setpoint.phases}P/${x.setpoint.amp}A<br>Dernier tag : ${esc(x.tag||'aucun')} ${x.tag_date?fmtDate(x.tag_date):''}</p>`:'';
  return `<div class="card"><h3>${esc(x.name)}</h3><p>${badge(x.state,x.state)}</p>${health}${wall}</div>`;
 }).join('');
}
async function chargerLogs(){try{const r=await fetch('/api/data',{cache:'no-store'});const d=await r.json();document.getElementById('logs').textContent=(d.logs||[]).join('\n');}catch(e){document.getElementById('logs').textContent='Erreur de lecture des logs';}}
async function copierLogs(){try{await navigator.clipboard.writeText(document.getElementById('logs').textContent);}catch(e){}}
async function chargerTrace(){const p=document.getElementById('trace');p.style.display='block';p.textContent='Chargement...';try{const r=await fetch('/api/trace_tail',{cache:'no-store'});p.textContent=await r.text();}catch(e){p.textContent='Erreur de lecture de la trace';}}
async function chargerTags(){try{const r=await fetch('/api/tags',{cache:'no-store'});const d=await r.json();const tags=d.tags||[];document.getElementById('tags_list').innerHTML=tags.length?`<table><tr><th>Serial</th><th>Libellé</th><th>Dernière utilisation</th><th></th></tr>${tags.map(t=>`<tr><td>${esc(t.serial)}</td><td>${esc(t.label)}</td><td>${fmtDate(t.last_used)}</td><td><button class="danger" onclick="supprimerTag('${esc(t.serial)}')">Supprimer</button></td></tr>`).join('')}</table>`:'<p class="note">Aucun tag enregistré.</p>';}catch(e){document.getElementById('tags_list').textContent='Erreur de lecture des tags';}}
async function actionTag(action,serial,label){const password=document.getElementById('tag_password').value;if(!password){alert('Saisissez le mot de passe du compte delestage.');return;}try{const r=await fetch('/api/tags',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action,serial,label,password})});const d=await r.json();if(!r.ok){alert(d.error||'Action refusée');return;}document.getElementById('tag_password').value='';document.getElementById('tag_serial').value='';document.getElementById('tag_label').value='';await chargerTags();}catch(e){alert('Erreur réseau : '+e.message);}}
function ajouterTag(){actionTag('add',document.getElementById('tag_serial').value.trim(),document.getElementById('tag_label').value.trim());}
function supprimerTag(serial){if(confirm('Supprimer le tag '+serial+' ?'))actionTag('delete',serial,'');}
async function majSysTemp(){const box=document.getElementById('r2s_temps');if(!box)return;try{const r=await fetch('/api/sys',{cache:'no-store'});if(!r.ok){box.textContent='HTTP '+r.status;return;}const d=await r.json();if(!d.temps||!d.temps.length){box.textContent='Aucune sonde exposée';return;}box.innerHTML=d.temps.map(z=>{const col=z.c>=75?'#f87171':z.c>=60?'#fbbf24':'#4ade80';const lbl=esc(z.name.replace(/-thermal$/i,'').toUpperCase());return `<div style="display:flex;justify-content:space-between"><span>${lbl}</span><span style="color:${col}">${z.c.toFixed(1)} &deg;C</span></div>`;}).join('');}catch(e){box.textContent='Erreur lecture : '+e.message;}}
setInterval(maj,1000);setInterval(majSysTemp,5000);maj();majSysTemp();chargerTags();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _response(self, status, body, content_type="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value, status=200):
        self._response(status, json.dumps(value, ensure_ascii=False))

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 16384:
            raise ValueError("Requête JSON invalide")
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/data":
            try:
                with open(STATE_FILE, "rb") as handle:
                    self._response(200, handle.read())
            except OSError:
                self._json({})
            return
        if path == "/api/tags":
            try:
                self._json({"tags": TAG_STORE.all()})
            except Exception:
                self._json({"error": "Lecture des tags impossible"}, 500)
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
            self._json({"temps": zones})
            return
        self._response(200, HTML, "text/html; charset=utf-8")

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
        if self.path.split("?", 1)[0] != "/api/tags":
            self._json({"error": "Route inconnue"}, 404)
            return
        try:
            data = self._read_json()
            action = data.get("action")
            serial = str(data.get("serial", "")).lower()
            password = data.get("password", "")
            if not pam_auth.authenticate(password):
                self._json({"error": "Mot de passe du compte delestage invalide"}, 403)
                return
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
            self._json({"error": "Action inconnue"}, 400)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self._json({"error": str(exc)}, 400)
        except OSError as exc:
            self._json({"error": "Erreur de stockage : %s" % exc}, 500)
        except Exception:
            self._json({"error": "Authentification ou action impossible"}, 500)


if __name__ == "__main__":
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
