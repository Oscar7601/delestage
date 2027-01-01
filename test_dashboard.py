import base64
import csv
import gzip
import http.client
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

import dashboard_web
import history_archive
from simulation_pack import SimulationPackManager
from tag_store import TagStore


def extract_python_pack(pack):
    if not pack.startswith(b"@echo off"):
        return pack
    lines = pack.decode("ascii").splitlines()
    start = lines.index(":PYTHON_BASE64") + 1
    end = lines.index(":END_PYTHON_BASE64")
    return base64.b64decode("".join(lines[start:end]))


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.manager = SimulationPackManager(
            state_file=os.path.join(self.directory.name, "session.json"),
            pack_path=os.path.join(os.path.dirname(__file__), "simulation_client.py"),
            nano_host="192.168.50.1",
            nano_port=8080,
            authenticator=lambda password: password == "test-password",
        )
        self.original_manager = dashboard_web.SIMULATION_MANAGER
        self.original_tags = dashboard_web.TAG_STORE
        dashboard_web.SIMULATION_MANAGER = self.manager
        dashboard_web.TAG_STORE = TagStore(os.path.join(self.directory.name, "tags.json"))
        self.server = dashboard_web.ThreadingHTTPServer(("127.0.0.1", 0), dashboard_web.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        dashboard_web.SIMULATION_MANAGER = self.original_manager
        dashboard_web.TAG_STORE = self.original_tags
        self.directory.cleanup()

    def request(self, method, path, body=None, token=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {}
        if body is not None:
            body = json.dumps(body)
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = "Bearer " + token
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        data = response.read()
        result = (response.status, dict(response.getheaders()), data)
        connection.close()
        return result

    def test_tabs_and_password_protected_pack_download(self):
        status, _, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        for label in ("Vue d'ensemble", "Santé", "Tags NFC", "Mode simulation", "Journaux et traces", "Aperçu CSV — 60 dernières lignes", "Télécharger la trace complète CSV", "Télécharger le pack", "Historique des scans NFC"):
            self.assertIn(label, text)
        self.assertNotIn("showTab('logs'", text)
        self.assertNotIn("Déverrouiller", text)
        self.assertIn("downloadSimulationPackAfterAuth", text)
        self.assertIn('rel="icon"', text)
        self.assertIn("data:image/svg+xml", text)
        self.assertIn("prefillNfcScan", text)
        self.assertIn("at>candidate.at", text)
        self.assertIn("availablePhasesText", text)
        self.assertIn("function rampText", text)
        self.assertIn("L1/L2/L3 : ${availablePhasesText(d.available_phases)} A", text)
        self.assertIn("Enveloppe générale indisponible en raison de l'indisponibilité de l'onduleur", text)
        self.assertIn("envelope_unavailable", text)
        self.assertIn("#ramp{white-space:pre-line}", text)
        self.assertIn("last_scan_serial", text)
        self.assertIn("tag_scan_note", text)
        self.assertIn("NOT_VERIFIED", text)
        self.assertIn("wallboxStatus", text)
        for status in ("Hors-ligne", "Off", "En attente", "En charge (Normal)", "En charge (Autoconsommation)"):
            self.assertIn(status, text)
        self.assertNotIn("Les journaux et les traces sont regroupés ci-dessous.", text)
        self.assertIn("<strong>Delestage-Simulation.bat</strong>", text)
        self.assertIn('id="mode" class="badge mode-badge err">INDISPONIBLE', text)
        self.assertNotIn('id="wall_a"', text)
        self.assertNotIn('id="wall_b"', text)
        self.assertIn("data-photo-automate", text)
        self.assertIn("data-photo-health", text)
        self.assertIn("data-photo-power-value", text)
        self.assertNotIn("data-photo-power-integer", text)
        self.assertNotIn("data-photo-power-fraction", text)
        self.assertNotIn("goe-power-unit", text)
        self.assertNotIn("Puissance : -- kW", text)
        self.assertIn("white-space:pre-wrap", text)
        self.assertIn("overflow-x:hidden", text)
        self.assertIn("resize:vertical;overflow-y:auto;overflow-x:hidden", text)
        self.assertNotIn("Journaux : 15 lignes", text)
        self.assertIn("healthLabel", text)
        self.assertIn("SAIN", text)
        self.assertIn("DÉGRADÉ", text)
        self.assertIn("HORS LIGNE", text)
        self.assertIn("right:26%", text)
        self.assertIn("top:67.8537%", text)
        self.assertIn("power.toFixed(1)", text)
        self.assertIn("textContent=powerText", text)
        self.assertIn("function wallboxPowerValue", text)
        self.assertIn('class="wallbox-power"', text)
        self.assertIn("charging(item.wall)&&power!==null", text)
        self.assertIn("photoWidth*0.74", text)
        self.assertIn("w.voltage_valid", text)
        self.assertIn("w.voltages", text)
        self.assertIn("simulated===true||w.simulated===true", text)
        self.assertNotIn("positionPowerDigits", text)
        self.assertNotIn("actualBoundingBoxRight", text)
        self.assertNotIn("actualBoundingBoxLeft", text)
        self.assertIn("translateY(-50%)", text)
        self.assertIn("data-photo-api", text)
        self.assertIn('class="wallbox-table"', text)
        self.assertIn('colspan="3"', text)
        self.assertIn("Limite automate", text)
        self.assertIn("Mesuré", text)
        self.assertIn("Demande VE", text)
        self.assertIn("data-table-limit", text)
        self.assertIn("data-table-measured", text)
        self.assertIn("data-table-requested", text)
        self.assertNotIn("data-photo-current", text)
        self.assertNotIn("data-photo-setpoint", text)
        self.assertNotIn("data-photo-request", text)
        self.assertNotIn("data-photo-power>", text)
        self.assertIn("goeLedColors", text)
        self.assertIn("now%2400", text)
        self.assertIn("phase<1.2", text)
        self.assertIn("Borne A en monophasé ==&gt; <strong>L2</strong>", text)
        self.assertIn("Borne B en monophasé ==&gt; <strong>L3</strong>", text)
        self.assertIn("Keba en monophasé ==&gt; <strong>L1</strong>", text)
        self.assertIn('class="grid secondary-grid"', text)
        self.assertIn('class="grid tags-grid"', text)
        self.assertIn('id="tag_save" onclick="ajouterTag()" disabled', text)
        self.assertIn('id="tag_label" name="nfc_label" type="text"', text)
        self.assertIn('id="tag_label" name="nfc_label" type="text" placeholder="Voiture / utilisateur" autocomplete="off" data-1p-ignore="true" data-lpignore="true" data-bwignore="true" data-form-type="other"', text)
        self.assertIn('data-bwignore="true"', text)
        self.assertIn("cpuColor", text)
        self.assertIn("metric-table", text)
        self.assertIn("metric-chart", text)
        self.assertNotIn("spark_ram", text)
        self.assertNotIn("spark_emmc", text)
        self.assertIn("resourceRow", text)
        self.assertIn("resourceRow('r2s_ram','% RAM utilisée'", text)
        self.assertIn("resourceRow('r2s_emmc','% eMMC utilisé'", text)
        self.assertIn("% RAM utilisée", text)
        self.assertIn("% eMMC utilisé", text)
        self.assertIn("resource-metric-label", text)
        self.assertIn("resource-metric-row", text)
        self.assertIn(".metric-row.metric-separator", text)
        self.assertNotIn("resource-title", text)
        self.assertIn("WAN", text)
        self.assertIn("LAN", text)
        self.assertIn("roundedPath", text)
        self.assertIn("max-height:calc(100vh - 440px)", text)
        self.assertIn("viewBox", text)
        self.assertIn("data-photo-cooldown", text)
        self.assertIn("En attente branchement VE", text)
        self.assertIn('id="tag_serial" name="nfc_serial" type="text"', text)
        self.assertNotIn("document.activeElement===input", text)
        self.assertIn("Serial NFC</th><th>Libellé</th><th>Nombre de lectures</th><th>Dernière lecture</th>", text)
        self.assertIn("function validTagSerial", text)
        self.assertIn("updateTagSaveState()", text)
        self.assertIn("rows||'<tr><td colspan=\"4\">Aucun tag enregistré.</td></tr>'", text)
        self.assertIn('class="gauge-fill"', text)
        self.assertIn("gaugeValueColor", text)
        self.assertIn("ratio>=0.8", text)
        self.assertIn("renderGauges({});renderWallboxPhotos({});renderHealth({});", text)
        self.assertIn("[{name:'A'},{name:'B'}]", text)
        self.assertIn('/api/goe-core.png', text)
        self.assertIn("value,63,48,50,10", text)
        self.assertIn("value,35,25,32,5", text)
        self.assertIn("function introScaleMin", text)
        self.assertIn("resize:vertical", text)
        self.assertIn("height:14.4em;min-height:14.4em", text)
        self.assertIn("align-self:stretch", text)
        self.assertIn("margin-bottom:8px", text)
        self.assertIn("flex:1 1 auto", text)
        self.assertIn("function renderLogs", text)
        self.assertIn("output.scrollTop=output.scrollHeight", text)
        self.assertIn("renderWallboxTable", text)
        self.assertNotIn("||w.car_state===2", text)
        self.assertNotIn("max-height:85vh", text)
        self.assertIn("renderResourceGauge", text)
        self.assertIn("RESOURCE_COLORS", text)
        self.assertIn("formatBytes", text)
        for element_id in ("r2s_metrics", "health_grid", "tags_manage", "tags_history", "tag_history_filter", "tag_history_date", "tag_history_sort", "control_unavailable", "control_details"):
            self.assertIn(f'id="{element_id}"', text)
        for device in ("Onduleur SolarEdge", "Go-E Controller", "Borne Go-E Appt"):
            self.assertIn(device, text)
        status, _, _ = self.request("POST", "/api/simulation/unlock", {"password": "wrong"})
        self.assertEqual(status, 403)
        status, _, _ = self.request("GET", "/api/simulation/pack")
        self.assertEqual(status, 401)
        status, _, body = self.request("POST", "/api/simulation/unlock", {"password": "test-password"})
        self.assertEqual(status, 200)
        access = json.loads(body)["token"]
        status, headers, pack = self.request("GET", "/api/simulation/pack", token=access)
        self.assertEqual(status, 200)
        self.assertIn("Delestage-Simulation.bat", headers["Content-Disposition"])
        self.assertEqual(headers["Content-Type"], "application/octet-stream")
        python = extract_python_pack(pack)
        compile(python, "Delestage-Simulation.pyw", "exec")
        self.assertNotIn(b"test-password", pack)
        self.assertNotIn(b"test-password", python)
        status, _, body = self.request("GET", "/api/simulation/status", token=access)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["state"], "IDLE")

    def test_history_is_disabled_by_default(self):
        with mock.patch.object(dashboard_web, "HISTORY_ENABLED", False):
            status, _, body = self.request("GET", "/")
            self.assertEqual(status, 200)
            text = body.decode("utf-8")
            self.assertNotIn("showTab('history'", text)
            self.assertNotIn('id="history"', text)
            status, _, _ = self.request("GET", "/api/history")
            self.assertEqual(status, 404)

    def test_history_ui_and_api_are_opt_in(self):
        with tempfile.TemporaryDirectory() as directory:
            start = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
            rows = []
            for index in range(120):
                timestamp = start + timedelta(minutes=index)
                row = {"ts_iso": timestamp.isoformat().replace("+00:00", "Z")}
                for column_index, column in enumerate(history_archive.CURRENT_COLUMNS):
                    row[column] = index + column_index + 1
                rows.append(row)
            source = os.path.join(directory, "trace.csv")
            with open(source, "w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=history_archive.ARCHIVE_HEADER)
                writer.writeheader()
                writer.writerows(rows)
            history_archive.compact_files([source], history_archive.archive_path(directory, start))
            with mock.patch.object(dashboard_web, "HISTORY_ENABLED", True), mock.patch.object(dashboard_web, "HISTORY_DIR", directory):
                status, _, body = self.request("GET", "/")
                self.assertEqual(status, 200)
                self.assertIn("showTab('history'", body.decode("utf-8"))
                self.assertIn('id="history_chart"', body.decode("utf-8"))
                status, _, body = self.request("GET", "/api/history?source=intro&days=1&max_points=10")
                self.assertEqual(status, 200)
                payload = json.loads(body)
                self.assertEqual(payload["source"], "intro")
                self.assertLessEqual(len(payload["series"]), 10)
                status, _, _ = self.request("GET", "/api/history?days=8")
                self.assertEqual(status, 400)

    def test_add_tag_with_label(self):
        serial = "000000000000696b7108"
        with mock.patch.object(dashboard_web.pam_auth, "authenticate", return_value=True):
            status, _, body = self.request("POST", "/api/tags", {
                "action": "add",
                "serial": serial,
                "label": "Tag d'origine borne A",
                "password": "test-password",
            })
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["tag"]["label"], "Tag d'origine borne A")

    def test_cpu_percent_uses_two_proc_stat_samples(self):
        dashboard_web._CPU_SAMPLE = None
        try:
            with mock.patch.object(dashboard_web, "_read_cpu_times", side_effect=[(1000, 400), (1100, 450)]), mock.patch.object(dashboard_web.time, "monotonic", side_effect=[100.0, 101.0]):
                self.assertIsNone(dashboard_web.cpu_percent())
                self.assertEqual(dashboard_web.cpu_percent(), 50.0)
        finally:
            dashboard_web._CPU_SAMPLE = None

    def test_memory_and_storage_categories_are_bounded(self):
        ram = dashboard_web.memory_resource({
            "MemTotal": 1000,
            "MemFree": 100,
            "Buffers": 50,
            "Cached": 200,
            "SReclaimable": 50,
            "Slab": 100,
            "Shmem": 20,
        })
        self.assertEqual(ram["total"], 1024000)
        self.assertEqual(sum(category["value"] for category in ram["categories"]), ram["total"])
        self.assertEqual([category["id"] for category in ram["categories"]], ["used", "cache", "other", "free"])
        storage = dashboard_web.storage_resource(SimpleNamespace(
            f_frsize=4096,
            f_bsize=4096,
            f_blocks=1000,
            f_bfree=400,
            f_bavail=300,
        ))
        self.assertEqual(storage["total"], 4096000)
        self.assertEqual(sum(category["value"] for category in storage["categories"]), storage["total"])
        self.assertEqual([category["id"] for category in storage["categories"]], ["used", "reserved", "other", "free"])
        self.assertEqual(storage["categories"][1]["value"], 409600)

    def test_sys_api_exposes_cpu_ram_and_emmc(self):
        status, _, body = self.request("GET", "/api/sys")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertIn("cpu", payload)
        self.assertIn("ram", payload)
        self.assertIn("emmc", payload)
        self.assertIn("percent", payload["cpu"])

    def test_csv_preview_and_full_download_are_distinct(self):
        with tempfile.TemporaryDirectory() as directory:
            current = os.path.join(directory, "trace_courante.csv")
            with open(current, "w", encoding="utf-8") as handle:
                handle.write("ts,current\n2026-01-01,new\n")
            with gzip.open(os.path.join(directory, "trace_2026-01-01.csv.gz"), "wt", encoding="utf-8") as handle:
                handle.write("ts,current\n2025-12-31,archive\n")
            with mock.patch.object(dashboard_web, "TRACE_DIR", directory), mock.patch.object(dashboard_web, "TRACE_COURANTE", current):
                status, _, preview = self.request("GET", "/api/trace_tail")
                self.assertEqual(status, 200)
                self.assertIn(b"new", preview)
                self.assertNotIn(b"archive", preview)
                status, _, complete = self.request("GET", "/api/trace.csv")
                self.assertEqual(status, 200)
                self.assertIn(b"new", complete)
                self.assertIn(b"archive", complete)

    def test_goe_photo_route_and_embedded_pack(self):
        status, headers, body = self.request("GET", "/api/goe-core.png")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertIn("max-age=86400", headers["Cache-Control"])
        with open(os.path.join(os.path.dirname(__file__), "goe_core.png"), "rb") as handle:
            self.assertEqual(body, handle.read())
        status, _, body = self.request("POST", "/api/simulation/unlock", {"password": "test-password"})
        self.assertEqual(status, 200)
        access = json.loads(body)["token"]
        status, _, pack = self.request("GET", "/api/simulation/pack", token=access)
        self.assertEqual(status, 200)
        python = extract_python_pack(pack)
        self.assertNotIn(b"__GOE_IMAGE_BASE64__", python)
        compile(python, "Delestage-Simulation.pyw", "exec")

    def test_agent_registration_and_single_session_conflict(self):
        status, _, body = self.request("POST", "/api/simulation/unlock", {"password": "test-password"})
        access = json.loads(body)["token"]
        _, _, first_pack = self.request("GET", "/api/simulation/pack", token=access)
        _, _, second_pack = self.request("GET", "/api/simulation/pack", token=access)
        first_token = self.registration_token(first_pack)
        second_token = self.registration_token(second_pack)
        status, _, body = self.request(
            "POST",
            "/api/simulation/agent",
            {"action": "register", "token": first_token},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["state"], "READY")
        status, _, _ = self.request(
            "POST",
            "/api/simulation/agent",
            {"action": "register", "token": second_token},
        )
        self.assertEqual(status, 409)
        status, _, body = self.request("GET", "/api/simulation/status", token=access)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["peer_ip"], "127.0.0.1")

    @staticmethod
    def registration_token(pack):
        import ast
        tree = ast.parse(extract_python_pack(pack).decode("utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "REGISTRATION_TOKEN" for target in node.targets):
                return ast.literal_eval(node.value)
        raise AssertionError("Jeton introuvable")

    def test_health_ui_includes_live_graph_and_network_details(self):
        status, _, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        for fragment in (
            "function _sparkValueText",
            "showTimeAxis:key==='cpu'",
            "latest.x.toFixed(2)",
            "network-legend",
            "/api/goe-core.png",
            "cpuColor(ramPercent)",
            "cpuColor(emmcPercent)",
            "viewBox:'10 0 380 600'",
            'id="network_view_toggle"',
            'id="network_real_label"',
            'id="network_simulated_label"',
            'class="network-toggle"',
            "network-toggle-thumb",
            ">Etat réel</span>",
            ">Etat simulé</span>",
            "justify-content:flex-start",
            "linear-gradient(90deg,#22c55e",
            "#dc2626",
            "affichage état réel",
            "affichage état simulé",
            "function toggleNetworkView()",
            "network_real",
            "network_simulated",
            "renderNetworkSelection",
            "Etat réel — lectures périodiques.",
            "Etat réel en attente de la première lecture périodique.",
            "wallbox-offline",
            "wallboxOffline",
            "states.filter(state=>state!=='NOT_VERIFIED')",
            "visibleBox",
            "[3,6,799,266]",
            "[93,188,1358,650]",
            "/api/images/tucson",
            "const lineY=(startY+endY)/2",
            "dominant-baseline=\"central\"",
            "dy=\"-0.10em\"",
            "compact?16:18",
        ):
            self.assertIn(fragment, text)
        self.assertNotIn("realOffline", text)

    def test_dashboard_ui_refinements(self):
        status, _, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        for fragment in (
            "viewBox=\"0 0 ${w} ${h}\"",
            "font-weight=\"700\"",
            "grid-template-columns:130px 130px",
            "metric-separator",
            "border-top:1px solid #475569",
            'class="sparkline"></div>',
            "border:1px solid #64748b",
            "data-photo-automode=\"NORMAL\"",
            "data-photo-automode=\"AUTOCONSOMMATION\"",
            ".photo-automode.active",
            "data-photo-cooldown-gauge",
            "avant remontée triphasé",
            "Consigne 48A - Fusibles 50A/ph",
            "Consigne 25A - Disjoncteur 32A",
            "/api/images/tucson",
        ):
            self.assertIn(fragment, text)
        self.assertNotIn("Limite automate = consigne", text)
        self.assertNotIn("Triphasé disponible", text)
        status, _, _ = self.request("GET", "/api/images/tucson")
        self.assertEqual(status, 200)
        with open(os.path.join(os.path.dirname(__file__), "Deploy-Delestage.ps1"), encoding="utf-8") as handle:
            self.assertIn('"tucson.webp"', handle.read())

    def test_energy_flow_ui_uses_browser_raw_data(self):
        status, _, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        for fragment in (
            "showTab('energy',this)",
            "Flux d'énergie",
            'id="energy_view_toggle"',
            ">Mode réel</span>",
            ">Mode simulé</span>",
            "function calculateEnergyFlow(raw)",
            "d.energy_data",
            "energyData.real",
            "energyData.simulated",
            "function toggleEnergyView()",
            "syncEnergyView(d.mode)",
            "view:energyView",
            "raw:raw||null",
            "energy-flow-path",
            "animateMotion",
            "data-direction",
            "voltages=[230,230,230]",
            "raw.intro_ok",
            "raw.ctrl_ok",
        ):
            self.assertIn(fragment, text)
        self.assertNotIn("d.energy_flow", text)
        self.assertNotIn("energy_flow_snapshot", text)


if __name__ == "__main__":
    unittest.main()
