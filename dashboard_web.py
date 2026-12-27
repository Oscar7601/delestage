#!/usr/bin/env python3
import json
import glob
import os, gzip, glob
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TRACE_DIR = "/dev/shm"
TRACE_COURANTE = "/dev/shm/trace_courante.csv"

HTML = r"""<!DOCTYPE html><html lang="fr"><head><link rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Cpath fill='%23f59e0b' d='M36 4L12 36h18l-4 24 26-34H34z'/%3E%3C/svg%3E"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Délestage Bonvillars</title>
<style>
body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;margin:0;padding:16px}
.top{display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid #334155;padding-bottom:12px;margin-bottom:16px;flex-wrap:wrap;gap:8px}
.badge{background:#1e293b;padding:4px 10px;border-radius:12px;font-size:13px;border:1px solid #334155}
.ok{color:#4ade80;border-color:#166534}.err{color:#f87171;border-color:#991b1b}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px;margin-bottom:16px}
.card{background:#1e293b;border:1px solid #334155;border-radius:10px;padding:14px;margin-bottom:14px}
.card h3{margin:0 0 10px 0;font-size:15px;color:#94a3b8;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px}
.val{font-size:22px;font-weight:700;margin-bottom:8px}
.bar-bg{position:relative;background:#0f172a;height:8px;border-radius:4px;overflow:hidden;margin:4px 0 8px 0}.mk{position:absolute;top:0;bottom:0;width:2px;pointer-events:none}.scale-note{font-size:11px;color:#94a3b8;margin-top:2px}
.bar{height:100%;background:#38bdf8;transition:width .3s}
.logs{background:#020617;border:1px solid #334155;border-radius:8px;padding:12px;font-family:monospace;font-size:12px;height:210px;overflow-y:auto;white-space:pre-wrap}
.actions{display:flex;gap:8px;flex-wrap:wrap}
.btn{background:#0f172a;color:#e2e8f0;border:1px solid #475569;border-radius:6px;padding:4px 10px;font-size:12px;cursor:pointer;text-decoration:none}
.btn:hover{border-color:#38bdf8;color:#38bdf8}
</style></head><body>
<div class="top"><div><strong>⚡ Délestage Dynamique — Bonvillars</strong> <span id="mode" class="badge">...</span></div>
</div>
<div class="grid">
<div style="display:flex;flex-direction:column;gap:14px;height:100%"><div class="card" style="flex:1"><h3>INTRO GÉNÉRALE (0–63 A)</h3><div id="intro" class="val">-- / -- / -- A</div>
<div>L1: <span id="il1">0</span>A<div class="bar-bg"><div id="bl1" class="bar"></div><div class="mk" style="left:76.19%;background:#f59e0b" title="Cible automate 48 A"></div><div class="mk" style="left:79.37%;background:#ef4444" title="Fusibles 50 A"></div></div></div>
<div>L2: <span id="il2">0</span>A<div class="bar-bg"><div id="bl2" class="bar"></div><div class="mk" style="left:76.19%;background:#f59e0b" title="Cible automate 48 A"></div><div class="mk" style="left:79.37%;background:#ef4444" title="Fusibles 50 A"></div></div></div>
<div>L3: <span id="il3">0</span>A<div class="bar-bg"><div id="bl3" class="bar"></div><div class="mk" style="left:76.19%;background:#f59e0b" title="Cible automate 48 A"></div><div class="mk" style="left:79.37%;background:#ef4444" title="Fusibles 50 A"></div></div></div><div class="scale-note">Cible automate : <span style="color:#f59e0b">48 A</span> · Fusibles : <span style="color:#ef4444">50 A</span> · Échelle : 63 A</div></div><div class="card" style="display:flex;flex-direction:column;justify-content:center;gap:8px"><h3 style="margin-bottom:2px">STATUTS DE CONNEXION</h3><div style="display:flex;flex-direction:column;gap:6px;align-items:flex-start"><span id="s_se" class="badge">Onduleur SolarEdge</span><span id="s_ctrl" class="badge">go-e Controller</span></div></div><div class="card" style="display:flex;flex-direction:column;justify-content:center;gap:6px"><h3 style="margin-bottom:2px">TEMPÉRATURE R2S PLUS</h3><div id="r2s_temps" style="font:600 12px monospace;color:#94a3b8">Lecture...</div></div></div>
<div class="card"><h3>APPT A (0–32 A)</h3><div id="appta" class="val">-- / -- / -- A</div>
<div>L1: <span id="al1">0</span>A<div class="bar-bg"><div id="bal1" class="bar"></div><div class="mk" style="left:78.13%;background:#f59e0b" title="Cible automate 25 A"></div></div></div>
<div>L2: <span id="al2">0</span>A<div class="bar-bg"><div id="bal2" class="bar"></div><div class="mk" style="left:78.13%;background:#f59e0b" title="Cible automate 25 A"></div></div></div>
<div>L3: <span id="al3">0</span>A<div class="bar-bg"><div id="bal3" class="bar"></div><div class="mk" style="left:78.13%;background:#f59e0b" title="Cible automate 25 A"></div></div></div><div class="scale-note">Cible automate : <span style="color:#f59e0b">25 A</span> · Disjoncteur : 32 A</div><div style="text-align:center;margin-top:12px;padding-top:10px;border-top:1px solid #334155"><svg id="goe_a" width="140" height="174" viewBox="0 0 165 205"></svg><div id="goe_a_txt" style="font:700 12px monospace;margin-top:2px">0.00 kW | 0.0 A/ph | 3P</div><div style="font-size:11px;color:#94a3b8">Consigne : <span id="ca">--</span></div><div style="margin-top:6px"><span id="s_a" class="badge">Borne go-e A</span></div><span id="ra" style="display:none"></span></div></div>
<div class="card"><h3>APPT B (0–32 A + Keba)</h3><div id="apptb" class="val">-- / -- / -- A</div>
<div>L1: <span id="bl1b">0</span>A<div class="bar-bg"><div id="bbl1" class="bar"></div><div class="mk" style="left:78.13%;background:#f59e0b" title="Cible automate 25 A"></div></div></div>
<div>L2: <span id="bl2b">0</span>A<div class="bar-bg"><div id="bbl2" class="bar"></div><div class="mk" style="left:78.13%;background:#f59e0b" title="Cible automate 25 A"></div></div></div>
<div>L3: <span id="bl3b">0</span>A<div class="bar-bg"><div id="bbl3" class="bar"></div><div class="mk" style="left:78.13%;background:#f59e0b" title="Cible automate 25 A"></div></div></div><div class="scale-note">Cible automate : <span style="color:#f59e0b">25 A</span> · Disjoncteur : 32 A</div><div style="text-align:center;margin-top:12px;padding-top:10px;border-top:1px solid #334155"><svg id="goe_b" width="140" height="174" viewBox="0 0 165 205"></svg><div id="goe_b_txt" style="font:700 12px monospace;margin-top:2px">0.00 kW | 0.0 A/ph | 3P</div><div style="font-size:11px;color:#94a3b8">Consigne : <span id="cb">--</span></div><div style="margin-top:6px"><span id="s_b" class="badge">Borne go-e B</span></div><span id="rb" style="display:none"></span></div></div>

</div>
<div class="card">
<h3><span>JOURNAL TEMPS RÉEL &amp; TRACE AUDIT (72 H RAM)</span>
<span class="actions">
<button type="button" class="btn" onclick="copierLogs()">Copier le journal</button>
<button type="button" class="btn" onclick="chargerApercuTrace()">Aperçu 60 dernières lignes CSV</button>
<a class="btn" href="/api/trace.csv" download="trace_bonvillars.csv">Télécharger CSV (72 h)</a>
</span></h3>
<div id="logs" class="logs">En attente...</div>
<pre id="trace_preview" class="logs" style="display:none;margin-top:10px;height:180px"></pre>
</div>
<script>
function sb(id,ok,txt){const e=document.getElementById(id);e.textContent=txt+(ok?' OK':' HS');e.className='badge '+(ok?'ok':'err');}
function bar(id,v,max,warn,crit){const e=document.getElementById(id);if(!e)return;const p=Math.min(100,Math.max(0,(v/max)*100));e.style.width=p+'%';e.style.background=v>=crit?'#ef4444':(v>=warn?'#f59e0b':'#38bdf8');}
async function copierLogs(){try{await navigator.clipboard.writeText(document.getElementById('logs').textContent);}catch(e){}}
async function chargerApercuTrace(){
  const pre=document.getElementById('trace_preview');
  pre.style.display='block';
  pre.textContent='Chargement...';
  try{
    const r=await fetch('/api/trace_tail',{cache:'no-store'});
    pre.textContent=await r.text();
  }catch(e){pre.textContent='Erreur de lecture de la trace.';}
}
async function maj(){try{const r=await fetch('/api/data',{cache:'no-store'});const d=await r.json();if(d.intro_l1===undefined)return;
document.getElementById('mode').textContent=d.mode||'ACTIF';
sb('s_se',d.ok_se,'Onduleur SolarEdge');sb('s_ctrl',d.ok_ctrl,'go-e Controller');sb('s_a',d.ok_a,'Borne go-e A');sb('s_b',d.ok_b,'Borne go-e B');
document.getElementById('intro').textContent=`${d.intro_l1.toFixed(1)} / ${d.intro_l2.toFixed(1)} / ${d.intro_l3.toFixed(1)} A`;
['1','2','3'].forEach(i=>{const v=d['intro_l'+i];document.getElementById('il'+i).textContent=v.toFixed(1);bar('bl'+i,v,63,48,50);});
document.getElementById('appta').textContent=d.appt_a.map(x=>x.toFixed(1)).join(' / ')+' A';
[0,1,2].forEach(i=>{document.getElementById('al'+(i+1)).textContent=d.appt_a[i].toFixed(1);bar('bal'+(i+1),d.appt_a[i],32,25,32);});
document.getElementById('apptb').textContent=d.appt_b.map(x=>x.toFixed(1)).join(' / ')+' A';
[0,1,2].forEach(i=>{document.getElementById('bl'+(i+1)+'b').textContent=d.appt_b[i].toFixed(1);bar('bbl'+(i+1),d.appt_b[i],32,25,32);});
document.getElementById('ca').textContent=`${d.cons_a_ph}P / ${d.cons_a_amp}A`;
document.getElementById('ra').textContent=`${d.reel_a_amp.toFixed(1)}A (${d.reel_a_kw.toFixed(2)} kW)`;
document.getElementById('cb').textContent=`${d.cons_b_ph}P / ${d.cons_b_amp}A`;
document.getElementById('rb').textContent=`${d.reel_b_amp.toFixed(1)}A (${d.reel_b_kw.toFixed(2)} kW)`;
if(d.logs)document.getElementById('logs').textContent=d.logs.join('\n');
}catch(e){}}
setInterval(maj,1000);maj();

const _goe = {};
function _initGoe(id, label) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.getElementById(id);
  if (!svg) return;
  const el = (tag, attrs) => {
    const e = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    svg.appendChild(e);
    return e;
  };
  el("rect", {x:75, y:2, width:15, height:16, fill:"#22252a"});
  el("rect", {x:72, y:12, width:21, height:10, fill:"#343840"});
  el("rect", {x:24, y:20, width:117, height:160, rx:16, ry:16, fill:"#1c1e22"});
  const t1 = el("text", {x:82.5, y:41, fill:"#d0d4dc", "font-size":13, "font-weight":"bold", "font-family":"Arial,sans-serif", "text-anchor":"middle"});
  t1.textContent = "go-e";
  const t2 = el("text", {x:82.5, y:54, fill:"#8a92a0", "font-size":9, "font-family":"Arial,sans-serif", "text-anchor":"middle"});
  t2.textContent = label;
  const cx = 82.5, cy = 108;
  el("circle", {cx, cy, r:39, fill:"#121316", stroke:"#2e323b", "stroke-width":2});
  el("circle", {cx, cy, r:25, fill:"#23262d", stroke:"#3c414d", "stroke-width":1.5});
  [[cx-7,cy-13,2.8],[cx+7,cy-13,2.8],[cx-13,cy-2,3.6],[cx,cy-2,3.6],[cx+13,cy-2,3.6],[cx-9,cy+11,3.6],[cx+9,cy+11,3.6]].forEach(([bx,by,br]) => {
    el("circle", {cx:bx, cy:by, r:br, fill:"#0d0e11", stroke:"#4a505e"});
  });
  const leds = [];
  for (let i = 0; i < 24; i++) {
    const a = (i * 15 - 90) * Math.PI / 180;
    leds.push(el("circle", {cx:(cx + 32 * Math.cos(a)).toFixed(1), cy:(cy + 32 * Math.sin(a)).toFixed(1), r:2.2, fill:"#2b303a"}));
  }
  el("circle", {cx:82.5, cy:163.5, r:6.5, fill:"#252830", stroke:"#454b59"});
  el("rect", {x:72, y:178, width:21, height:9, fill:"#343840"});
  el("rect", {x:75, y:185, width:15, height:18, fill:"#22252a"});
  _goe[id] = {leds, idx:0, amp:0, ph:3, kw:0};
}
_initGoe("goe_a", "Borne A (1P->L2)");
_initGoe("goe_b", "Borne B (1P->L3)");
function _tickGoe() {
  for (const [id, st] of Object.entries(_goe)) {
    const n = st.leds.length;
    for (let i = 0; i < n; i++) st.leds[i].setAttribute("fill", "#2b303a");
    const txt = document.getElementById(id + "_txt");
    if (st.amp <= 0.2) {
      for (let i = 0; i < n; i += 4) st.leds[i].setAttribute("fill", "#5c6470");
      if (txt) { txt.textContent = `0.00 kW | 0.0 A/ph | ${st.ph}P`; txt.style.color = "#94a3b8"; }
    } else {
      st.idx = (st.idx + 1) % n;
      const heads = st.ph === 1 ? [st.idx] : [st.idx, (st.idx + 8) % n, (st.idx + 16) % n];
      for (const t of heads) {
        st.leds[(t - 2 + n) % n].setAttribute("fill", "#0a4a8f");
        st.leds[(t - 1 + n) % n].setAttribute("fill", "#0077e6");
        st.leds[t].setAttribute("fill", "#33b5ff");
      }
      if (txt) { txt.textContent = `${st.kw.toFixed(2)} kW | ${st.amp.toFixed(1)} A/ph | ${st.ph}P`; txt.style.color = "#38bdf8"; }
    }
  }
}
setInterval(_tickGoe, 180);
const _origMaj = maj;
maj = async function() {
  await _origMaj();
  const parse = (s) => (s || "").match(/([0-9.]+)A \(([0-9.]+) kW\)/);
  const ma = parse(document.getElementById("ra")?.textContent);
  const mb = parse(document.getElementById("rb")?.textContent);
  const pa = (document.getElementById("ca")?.textContent || "").startsWith("1P") ? 1 : 3;
  const pb = (document.getElementById("cb")?.textContent || "").startsWith("1P") ? 1 : 3;
  if (_goe.goe_a && ma) { _goe.goe_a.amp = parseFloat(ma[1]); _goe.goe_a.kw = parseFloat(ma[2]); _goe.goe_a.ph = pa; }
  if (_goe.goe_b && mb) { _goe.goe_b.amp = parseFloat(mb[1]); _goe.goe_b.kw = parseFloat(mb[2]); _goe.goe_b.ph = pb; }
};

function _syncGoe() {
  const parse = (t) => (t || "").match(/([0-9.]+)A \(([0-9.]+) kW\)/);
  const ma = parse(document.getElementById("ra")?.textContent);
  const mb = parse(document.getElementById("rb")?.textContent);
  const pa = (document.getElementById("ca")?.textContent || "").startsWith("1P") ? 1 : 3;
  const pb = (document.getElementById("cb")?.textContent || "").startsWith("1P") ? 1 : 3;
  if (_goe.goe_a && ma) { _goe.goe_a.amp = parseFloat(ma[1]); _goe.goe_a.kw = parseFloat(ma[2]); _goe.goe_a.ph = pa; }
  if (_goe.goe_b && mb) { _goe.goe_b.amp = parseFloat(mb[1]); _goe.goe_b.kw = parseFloat(mb[2]); _goe.goe_b.ph = pb; }
}
setInterval(_syncGoe, 250);

async function _majSysTemp() {
  const box = document.getElementById('r2s_temps');
  if (!box) return;
  try {
    const r = await fetch('/api/sys', {cache: 'no-store'});
    if (!r.ok) { box.textContent = 'HTTP ' + r.status; return; }
    const d = await r.json();
    if (!d.temps || !d.temps.length) { box.textContent = 'Aucune sonde exposée'; return; }
    box.innerHTML = d.temps.map(z => {
      const col = z.c >= 75 ? '#f87171' : (z.c >= 60 ? '#fbbf24' : '#4ade80');
      const lbl = z.name.replace(/-thermal$/i, '').toUpperCase();
      return `<div style="display:flex;justify-content:space-between"><span>${lbl}</span><span style="color:${col}">${z.c.toFixed(1)} &deg;C</span></div>`;
    }).join('');
  } catch (e) {
    box.textContent = 'Erreur lecture : ' + e.message;
  }
}
setInterval(_majSysTemp, 5000);
_majSysTemp();
</script></body></html>"""

class H(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def _streamer_csv(self):
        self.send_response(200)
        self.send_header("Content-Type","text/csv; charset=utf-8")
        self.send_header("Content-Disposition",'attachment; filename="trace_bonvillars.csv"')
        self.send_header("Cache-Control","no-store")
        self.end_headers()
        entete_envoye = False
        archives = sorted(glob.glob(os.path.join(TRACE_DIR, "trace_*.csv.gz")))
        for path in archives:
            try:
                with gzip.open(path, "rb") as gz:
                    premiere = True
                    for ligne in gz:
                        if premiere:
                            premiere = False
                            if entete_envoye:
                                continue
                            entete_envoye = True
                        self.wfile.write(ligne)
            except Exception:
                continue
        if os.path.exists(TRACE_COURANTE):
            try:
                with open(TRACE_COURANTE, "rb") as f:
                    premiere = True
                    for ligne in f:
                        if premiere:
                            premiere = False
                            if entete_envoye:
                                continue
                            entete_envoye = True
                        self.wfile.write(ligne)
            except Exception:
                pass

    def _envoyer_tail_csv(self):
        self.send_response(200)
        self.send_header("Content-Type","text/plain; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.end_headers()
        if not os.path.exists(TRACE_COURANTE):
            self.wfile.write(b"Aucune trace CSV disponible pour l'heure en cours.")
            return
        try:
            with open(TRACE_COURANTE, "rb") as f:
                lignes = f.readlines()
            if not lignes:
                return
            sortie = lignes[:1] + lignes[-60:] if len(lignes) > 61 else lignes
            self.wfile.writelines(sortie)
        except Exception:
            pass

    def do_GET(self):
        if self.path.startswith("/api/sys"):
            zones = []
            try:
                for zp in sorted(glob.glob("/sys/class/thermal/thermal_zone*")):
                    tp = os.path.join(zp, "temp")
                    if not os.path.isfile(tp):
                        continue
                    raw = open(tp, "r", encoding="utf-8").read().strip()
                    val = float(raw)
                    t_c = round(val / (1000.0 if abs(val) > 200 else 1.0), 1)
                    ty = os.path.join(zp, "type")
                    ztype = open(ty, "r", encoding="utf-8").read().strip() if os.path.isfile(ty) else os.path.basename(zp)
                    zones.append({"name": ztype, "c": t_c})
                body = json.dumps({"temps": zones}).encode("utf-8")
            except Exception as exc:
                body = json.dumps({"temps": [], "err": str(exc)}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/api/data"):
            self.send_response(200)
            self.send_header("Content-Type","application/json; charset=utf-8")
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            self.wfile.write(open("/dev/shm/etat_temps_reel.json","rb").read() if os.path.exists("/dev/shm/etat_temps_reel.json") else b"{}")
        elif self.path.startswith("/api/trace.csv"):
            self._streamer_csv()
        elif self.path.startswith("/api/trace_tail"):
            self._envoyer_tail_csv()
        else:
            self.send_response(200)
            self.send_header("Content-Type","text/html; charset=utf-8")
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            self.wfile.write(HTML.encode("utf-8"))

ThreadingHTTPServer(("192.168.50.1",80),H).serve_forever()
