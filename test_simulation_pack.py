import ast
import ast
import base64
import json
import math
import os
import tempfile
import unittest

from simulation_pack import SessionBusy, SimulationPackManager
from tag_store import TagStore


class SimulationPackTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.state_file = os.path.join(self.directory.name, "session.json")
        self.manager = SimulationPackManager(
            state_file=self.state_file,
            pack_path=os.path.join(os.path.dirname(__file__), "simulation_client.py"),
            nano_host="192.168.50.1",
            nano_port=8080,
            authenticator=lambda password: password == "test-password",
        )

    def tearDown(self):
        self.directory.cleanup()

    def unlock(self):
        token = self.manager.unlock("test-password", now=100)
        self.assertIsNotNone(token)
        return token

    def registration_token(self, pack):
        tree = ast.parse(pack.decode("utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "REGISTRATION_TOKEN" for target in node.targets):
                return ast.literal_eval(node.value)
        self.fail("Jeton de pack introuvable")

    def test_password_gate_and_pack_rendering(self):
        self.assertIsNone(self.manager.unlock("wrong", now=100))
        access = self.unlock()
        self.assertTrue(self.manager.authorize(access, now=100))
        self.assertFalse(self.manager.authorize("wrong", now=100))
        with self.assertRaises(PermissionError):
            self.manager.create_pack("wrong", now=100)
        pack = self.manager.create_pack(access, now=100)
        compile(pack, "Delestage-Simulation.py", "exec")
        self.assertIn(b'NANOPI_HOST = "192.168.50.1"', pack)
        self.assertIn(b"NANOPI_PORT = 8080", pack)
        self.assertNotIn(b"test-password", pack)
        self.assertNotIn(b'"keba_b":', pack)
        registration = self.registration_token(pack)
        with open(self.state_file, encoding="utf-8") as handle:
            stored = handle.read()
        self.assertNotIn(registration, stored)
        self.assertNotIn("test-password", stored)

    def test_windows_pack_contains_extractable_python(self):
        access = self.unlock()
        pack = self.manager.create_windows_pack(access, now=100)
        self.assertTrue(pack.startswith(b"@echo off"))
        self.assertIn(b"\r\n", pack)
        self.assertIn(b"pyw -3", pack)
        lines = pack.decode("ascii").splitlines()
        start = lines.index(":PYTHON_BASE64") + 1
        end = lines.index(":END_PYTHON_BASE64")
        python = base64.b64decode("".join(lines[start:end]))
        compile(python, "Delestage-Simulation.pyw", "exec")
        self.assertIn(b'NANOPI_HOST = "192.168.50.1"', python)
        self.assertNotIn(b"test-password", pack)

    def test_pack_embeds_the_goe_photo(self):
        access = self.unlock()
        pack = self.manager.create_pack(access, now=100)
        self.assertNotIn(b"__GOE_IMAGE_BASE64__", pack)
        tree = ast.parse(pack.decode("utf-8"))
        encoded = None
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "GOE_IMAGE_BASE64"
                for target in node.targets
            ):
                encoded = ast.literal_eval(node.value)
        self.assertIsNotNone(encoded)
        with open(os.path.join(os.path.dirname(__file__), "goe_core.png"), "rb") as handle:
            self.assertEqual(base64.b64decode(encoded), handle.read())

    def test_single_session_start_ack_stop_and_recovery(self):
        access = self.unlock()
        first = self.registration_token(self.manager.create_pack(access, now=100))
        second = self.registration_token(self.manager.create_pack(access, now=100))
        registered = self.manager.agent("register", first, "192.168.50.60", now=101)
        self.assertEqual(registered["state"], "READY")
        session_id = registered["session_id"]
        with self.assertRaises(SessionBusy):
            self.manager.agent("register", second, "192.168.50.61", now=101)
        heartbeat = self.manager.agent(
            "heartbeat",
            first,
            "192.168.50.60",
            {
                "intro": [1, 2, 3],
                "appt_a": [4, 5, 6],
                "appt_b": [0, 0, 0],
                "car": {"A": 2, "B": 1},
                "phases": {"A": 1, "B": 3},
                "request": {"A": 10, "B": 6.5},
            },
            now=102,
        )
        self.assertEqual(heartbeat["state"], "READY")
        requested = self.manager.agent("start", first, "192.168.50.60", now=103)
        self.assertEqual(requested["state"], "START_REQUESTED")
        self.assertNotEqual(requested["state"], "ACTIVE")
        active = self.manager.acknowledge_start(session_id, now=104)
        self.assertEqual(active["state"], "ACTIVE")
        stopped = self.manager.agent("stop", first, "192.168.50.60", now=105)
        self.assertEqual(stopped["state"], "STOP_REQUESTED")
        self.manager.complete_recovery(now=106)
        reused = self.manager.agent("register", second, "192.168.50.61", now=107)
        self.assertEqual(reused["state"], "READY")
        self.assertNotEqual(reused["session_id"], session_id)

    def test_start_carries_payload_for_remote_clients(self):
        access = self.unlock()
        token = self.registration_token(self.manager.create_pack(access, now=100))
        self.manager.agent("register", token, "100.64.0.2", now=100)
        payload = {
            "intro": [1, 2, 3],
            "appt_a": [4, 5, 6],
            "appt_b": [0, 0, 0],
            "car": {"A": 2, "B": 1},
            "phases": {"A": 1, "B": 3},
            "request": {"A": 10, "B": 0},
        }
        requested = self.manager.agent("start", token, "100.64.0.2", payload, now=101)
        self.assertEqual(requested["state"], "START_REQUESTED")
        snapshot = self.manager.controller_snapshot(now=101)
        self.assertEqual(snapshot["payload"], payload)
        with self.assertRaises(ValueError):
            self.manager.agent("start", token, "100.64.0.2", {"intro": [0]}, now=102)
        self.assertEqual(self.manager.controller_snapshot(now=102)["state"], "START_REQUESTED")

    def test_grace_expiry_forces_recovery(self):
        access = self.unlock()
        token = self.registration_token(self.manager.create_pack(access, now=100))
        self.manager.agent("register", token, "192.168.50.60", now=100)
        self.manager.agent("start", token, "192.168.50.60", now=101)
        self.assertEqual(self.manager.snapshot(now=222)["state"], "GRACE")
        with self.assertRaises(PermissionError):
            self.manager.agent("heartbeat", token, "192.168.50.60", now=222)
        self.assertEqual(self.manager.snapshot(now=222)["state"], "RECOVERY")
        self.manager.complete_recovery(now=223)
        self.assertEqual(self.manager.snapshot(now=223)["state"], "IDLE")

    def test_advance_time_is_exact_and_does_not_extend_real_grace(self):
        access = self.unlock()
        token = self.registration_token(self.manager.create_pack(access, now=100))
        self.manager.agent("register", token, "192.168.50.60", now=100)
        self.manager.agent("start", token, "192.168.50.60", now=101)
        self.manager.acknowledge_start(self.manager.snapshot(now=101)["session_id"], now=102)
        before = self.manager.controller_snapshot(now=103)
        first = self.manager.agent("advance_time", token, "192.168.50.60", {"seconds": 60}, now=103)
        second = self.manager.agent("advance_time", token, "192.168.50.60", {"seconds": 60}, now=104)
        self.assertEqual(first["time_offset"], 60.0)
        self.assertEqual(second["time_offset"], 120.0)
        self.assertEqual(second["last_heartbeat"], before["last_heartbeat"])
        snapshot = self.manager.controller_snapshot(now=104)
        self.assertEqual(snapshot["time_offset"], 120.0)
        self.assertEqual(snapshot["last_heartbeat"], before["last_heartbeat"])
        self.assertEqual(self.manager.controller_snapshot(now=222)["state"], "RECOVERY")
        self.manager.complete_recovery(now=223)
        self.assertEqual(self.manager.snapshot(now=223)["time_offset"], 0.0)

    def test_advance_time_validation(self):
        access = self.unlock()
        token = self.registration_token(self.manager.create_pack(access, now=100))
        self.manager.agent("register", token, "192.168.50.60", now=100)
        for payload in ({"seconds": 59}, {"seconds": True}, {"seconds": 60, "extra": 1}, []):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.manager.agent("advance_time", token, "192.168.50.60", payload, now=101)
        self.assertEqual(self.manager.snapshot(now=101)["time_offset"], 0.0)
        advanced = self.manager.agent("advance_time", token, "192.168.50.60", now=101)
        self.assertEqual(advanced["time_offset"], 60.0)

    def test_payload_validation(self):
        access = self.unlock()
        token = self.registration_token(self.manager.create_pack(access, now=100))
        self.manager.agent("register", token, "192.168.50.60", now=100)
        invalid_payloads = [
            {"unknown": 1},
            {"intro": [0, float("nan"), 0]},
            {"appt_a": [-1, 0, 0]},
            {"car": {"A": 9}},
            {"phases": {"A": 2}},
            {"phases": {"A": True}},
            {"request": {"A": -1}},
            {"request": {"A": 17}},
            {"request": {"A": True}},
            {"request": {"C": 1}},
            {"nfc": {"wallbox": "C", "serial": "b1269277"}},
            {"keba_b": True},
            {"keba_b": 1},
        ]
        for payload in invalid_payloads:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.manager.agent("heartbeat", token, "192.168.50.60", payload, now=101)

    def test_gui_aggregation_and_delivered_current(self):
        path = os.path.join(os.path.dirname(__file__), "simulation_client.py")
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read(), filename=path)
        names = {"delivered_current", "aggregate_appt_b", "aggregate_intro", "format_amp"}
        functions = [
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name in names
        ]
        namespace = {}
        exec(compile(ast.Module(body=functions, type_ignores=[]), path, "exec"), namespace)
        aggregate = namespace["aggregate_appt_b"]
        aggregate_intro = namespace["aggregate_intro"]
        delivered = namespace["delivered_current"]
        self.assertEqual(aggregate([1, 2, 3], True, 13), [14, 15, 16])
        self.assertEqual(aggregate([1, 2, 3], False, 13), [1, 2, 3])
        self.assertEqual(aggregate([1.5, 2.5, 3.5], True, 6.5), [8, 9, 10])
        self.assertEqual(aggregate_intro([1, 2, 3], [4, 5, 6], [7, 8, 9]), [12, 15, 18])
        self.assertEqual(aggregate_intro([1.5, 2.5, 3.5], [0.5, 1.5, 2.5], [2.0, 3.0, 4.0]), [4.0, 7.0, 10.0])
        self.assertEqual(aggregate_intro([10, 10, 10], [22, 22, 22], [33, 33, 33]), [65, 65, 65])
        self.assertEqual(delivered(6, 10, True, False), 6)
        self.assertEqual(delivered(10, 6, True, False), 6)
        self.assertEqual(delivered(10, 6, False, False), 0)
        self.assertEqual(delivered(10, 6, True, True), 0)
        self.assertIsNone(delivered(None, 10, True, False))
        self.assertEqual(namespace["format_amp"](None), "indisponible")
        self.assertEqual(namespace["format_amp"]("invalid"), "indisponible")

    def test_gui_requests_start_automatically_when_opened(self):
        path = os.path.join(os.path.dirname(__file__), "simulation_client.py")
        with open(path, encoding="utf-8") as handle:
            source = handle.read()
        automatic_start = source.index("self.client.start_after_register = True")
        registration = source.index("self.client.register()")
        self.assertLess(automatic_start, registration)

    def test_gui_visual_and_controls_are_updated(self):
        path = os.path.join(os.path.dirname(__file__), "simulation_client.py")
        with open(path, encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("import base64", source)
        self.assertIn('text="Communs"', source)
        self.assertIn('"intro_common"', source)
        self.assertIn('"PAC + PV + Batterie (pour pompe à chaleur)"', source)
        self.assertNotIn('("intro", "Introduction générale"', source)
        self.assertIn("value=16.0", source)
        self.assertIn('tk.StringVar(value="absent")', source)
        self.assertIn("GOE_POWER_RIGHT_RATIO = 0.74", source)
        self.assertIn("GOE_PHOTO_SUBSAMPLE = 5", source)
        self.assertIn('background=[("active", "#24364d")', source)
        self.assertIn('style="Card.TFrame"', source)
        self.assertIn('style="Card.TLabelframe"', source)
        self.assertIn("wraplength=360", source)
        self.assertNotIn("self.goe_widgets[name].pack(anchor=tk.E)", source)
        self.assertIn('fill="#ffffff"', source)
        self.assertNotIn('text="kW"', source)
        self.assertNotIn("kW |", source)
        self.assertIn('text="Quitter"', source)
        self.assertEqual(source.count('text="+1 minute"'), 1)
        self.assertIn('header = ttk.Frame(frame)', source)
        self.assertIn('self.cooldown_bar', source)
        self.assertIn("class WallboxCurrentTable", source)
        self.assertIn('"Limite automate"', source)
        self.assertIn('"Mesuré"', source)
        self.assertIn('"Demande VE"', source)
        self.assertNotIn("Demande voiture (GUI)", source)
        self.assertIn('Cooldown triphasé', source)
        self.assertIn('def advance_time(self):', source)
        self.assertIn('"advance_time", {"seconds": int(SIMULATION_TIME_STEP_S)}', source)
        self.assertIn("daemon=False", source)
        self.assertIn("def _stop_on_close", source)
        self.assertIn("self.power_id", source)
        self.assertIn('anchor="e"', source)
        self.assertNotIn("_position_power_digits", source)
        self.assertNotIn("power_integer_id", source)
        self.assertNotIn("power_fraction_id", source)
        self.assertIn('root.state("zoomed")', source)
        self.assertNotIn("-fullscreen", source)
        self.assertIn("root.after(1000, self.heartbeat_loop)", source)

    def test_gui_table_maps_single_phase_vehicle_request(self):
        path = os.path.join(os.path.dirname(__file__), "simulation_client.py")
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read(), filename=path)
        functions = [
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name in {"phase_current_values", "wallbox_table_values"}
        ]
        namespace = {"math": math}
        exec(compile(ast.Module(body=functions, type_ignores=[]), path, "exec"), namespace)
        wall = {
            "name": "A",
            "setpoint": {"phases": 1, "amp": 6, "off": False},
            "current_valid": True,
            "currents": [0.0, 6.0, 0.0],
            "requested_current": 16,
            "requested_phase": 1,
        }
        limit, measured, requested = namespace["wallbox_table_values"](wall)
        self.assertEqual(limit, [0.0, 6.0, 0.0])
        self.assertEqual(measured, [0.0, 6.0, 0.0])
        self.assertEqual(requested, [0.0, 16.0, 0.0])
        wall["name"] = "B"
        self.assertEqual(namespace["wallbox_table_values"](wall)[2], [0.0, 0.0, 16.0])
        wall["requested_phase"] = 3
        self.assertEqual(namespace["wallbox_table_values"](wall)[2], [16.0, 16.0, 16.0])

    def test_gui_led_states_match_dashboard_behavior(self):
        path = os.path.join(os.path.dirname(__file__), "simulation_client.py")
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read(), filename=path)
        functions = [
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name in {"goe_blend", "goe_led_colors"}
        ]
        namespace = {"GOE_LED_COUNT": 24}
        exec(compile(ast.Module(body=functions, type_ignores=[]), path, "exec"), namespace)
        colors_for = namespace["goe_led_colors"]
        wall = {
            "setpoint": {"phases": 3, "amp": 16, "off": True},
            "actual": {337: 1, 332: 3},
            "health": {"state": "HEALTHY"},
            "currents": [0.0, 0.0, 0.0],
            "current_valid": True,
            "car_present": True,
            "car_state": 2,
        }
        off_colors = colors_for(wall, 1000)
        self.assertNotEqual(off_colors[0], "#2b303a")
        self.assertEqual(off_colors[6], "#2b303a")
        self.assertEqual(colors_for(wall, 0)[0], "#2b303a")
        self.assertEqual(colors_for(wall, 1200)[0], "#33b5ff")
        wall["car_present"] = False
        wall["car_state"] = 1
        off_without_car = colors_for(wall, 1000)
        self.assertNotEqual(off_without_car[0], "#33b5ff")
        wall["car_present"] = True
        wall["car_state"] = 2
        wall["setpoint"]["off"] = False
        wall["actual"][337] = 2
        neutral_colors = colors_for(wall, 1000)
        self.assertEqual(neutral_colors[:6], ["#33b5ff"] * 6)
        wall["currents"] = [16.0, 16.0, 16.0]
        charging_colors = colors_for(wall, 1000)
        self.assertEqual(charging_colors[7], "#33b5ff")
        self.assertEqual(charging_colors[15], "#33b5ff")
        self.assertEqual(charging_colors[23], "#33b5ff")

    def test_gui_wallbox_visual_uses_nano_phase_current_and_power(self):
        path = os.path.join(os.path.dirname(__file__), "simulation_client.py")
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read(), filename=path)
        functions = [
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name in {"wallbox_display", "goe_blend", "goe_led_colors"}
        ]
        widget = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "GoECoreWidget")
        method = next(node for node in widget.body if isinstance(node, ast.FunctionDef) and node.name == "mettre_a_jour")
        namespace = {
            "math": math,
            "GOE_LED_COUNT": 24,
            "MUTED": "#94a3b8",
            "ACCENT": "#38bdf8",
            "time": type("FakeTime", (), {"time": staticmethod(lambda: 1.0)}),
        }
        exec(compile(ast.Module(body=functions + [method], type_ignores=[]), path, "exec"), namespace)

        class FakeLabel:
            def config(self, **kwargs):
                self.options = kwargs

        class FakeBar:
            def __init__(self):
                self.value = 0.0
                self.maximum = 180.0

            def configure(self, **kwargs):
                for key, value in kwargs.items():
                    setattr(self, key, value)

            def __setitem__(self, key, value):
                setattr(self, key, value)

        class FakeWidget:
            def __init__(self):
                self.lbl_cooldown = FakeLabel()
                self.cooldown_bar = FakeBar()

            def _appliquer_leds(self, colors):
                self.colors = colors

            def _appliquer_info(self, text, color):
                self.info = (text, color)

            def _appliquer_power(self, value):
                self.power = value

        wall = {
            "setpoint": {"phases": 3, "amp": 16, "off": False},
            "actual": {337: 2, 332: 1},
            "health": {"state": "HEALTHY"},
            "currents": [0.0, 6.0, 0.0],
            "current_valid": True,
            "power_kw": 1.38,
            "phase_cooldown_remaining": 90.0,
            "phase_cooldown_total": 180.0,
            "car_present": True,
            "car_state": 2,
        }
        fake = FakeWidget()
        namespace["mettre_a_jour"](fake, wall)
        self.assertEqual(fake.info[0], "1P (En charge)")
        self.assertEqual(fake.power, 1.38)
        self.assertEqual(sum(color != "#2b303a" for color in fake.colors), 3)
        self.assertEqual(fake.cooldown_bar.value, 90.0)
        self.assertEqual(fake.lbl_cooldown.options["text"], "Cooldown triphasé : 90 s / 180 s")
        wall["actual"][332] = 2
        wall["currents"] = [6.0, 6.0, 6.0]
        wall["power_kw"] = 4.14
        wall["phase_cooldown_remaining"] = 0.0
        namespace["mettre_a_jour"](fake, wall)
        self.assertEqual(fake.info[0], "3P (En charge)")
        self.assertEqual(sum(color != "#2b303a" for color in fake.colors), 9)
        self.assertEqual(fake.lbl_cooldown.options["text"], "Triphasé disponible")
        wall["car_present"] = False
        wall["car_state"] = 1
        wall["setpoint"]["off"] = False
        wall["actual"][337] = 2
        wall["currents"] = [0.0, 0.0, 0.0]
        wall["power_kw"] = 0.0
        namespace["mettre_a_jour"](fake, wall)
        self.assertIn("En attente branchement VE", fake.info[0])
        self.assertEqual(fake.colors[:6], ["#33b5ff"] * 6)

    def test_gui_close_sends_stop_asynchronously_even_when_busy(self):
        path = os.path.join(os.path.dirname(__file__), "simulation_client.py")
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read(), filename=path)
        client_class = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "SimulationClient")
        methods = [
            node for node in client_class.body
            if isinstance(node, ast.FunctionDef) and node.name in {"close", "_stop_on_close"}
        ]

        class FakeThread:
            instances = []

            def __init__(self, target, daemon):
                self.target = target
                self.daemon = daemon
                self.instances.append(self)

            def start(self):
                return None

        class FakeThreading:
            Thread = FakeThread

        namespace = {"threading": FakeThreading}
        exec(compile(ast.Module(body=methods, type_ignores=[]), path, "exec"), namespace)

        class Root:
            destroyed = False

            def destroy(self):
                self.destroyed = True

        class App:
            def __init__(self):
                self.root = Root()

        class FakeClient:
            def __init__(self):
                self.closing = False
                self.heartbeat_active = True
                self.registered = True
                self.busy = True
                self.app = App()
                self.requests = []
                self._stop_on_close = lambda: namespace["_stop_on_close"](self)
                self.close = lambda: namespace["close"](self)

            def request(self, action, timeout):
                self.requests.append((action, timeout))
                return {"state": "STOP_REQUESTED"}

        fake = FakeClient()
        fake.close()
        self.assertTrue(fake.app.root.destroyed)
        self.assertEqual(fake.requests, [])
        thread = FakeThread.instances[-1]
        self.assertFalse(thread.daemon)
        thread.target()
        self.assertEqual(fake.requests, [("stop", 1.0)])
        fake.close()
        self.assertEqual(len(FakeThread.instances), 1)

    def test_gui_power_text_uses_one_decimal_and_unavailable_placeholder(self):
        path = os.path.join(os.path.dirname(__file__), "simulation_client.py")
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read(), filename=path)
        widget = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "GoECoreWidget")
        method = next(node for node in widget.body if isinstance(node, ast.FunctionDef) and node.name == "_appliquer_power")
        namespace = {"math": math}
        exec(compile(ast.Module(body=[method], type_ignores=[]), path, "exec"), namespace)

        class Canvas:
            def __init__(self):
                self.config = []

            def itemconfig(self, item, **kwargs):
                self.config.append((item, kwargs))

        class FakeWidget:
            def __init__(self):
                self.canvas = Canvas()
                self.power_id = 1

        fake = FakeWidget()
        namespace["_appliquer_power"](fake, 12.34)
        self.assertEqual(fake.canvas.config, [(1, {"text": "12.3"})])
        fake.canvas.config.clear()
        namespace["_appliquer_power"](fake, None)
        self.assertEqual(fake.canvas.config, [(1, {"text": "--.-"})])

    def test_controller_snapshot_exposes_payload_and_expires_after_grace(self):
        access = self.unlock()
        token = self.registration_token(self.manager.create_pack(access, now=100))
        registered = self.manager.agent("register", token, "192.168.50.60", now=100)
        payload = {"intro": [1, 2, 3], "appt_a": [4, 5, 6], "appt_b": [0, 0, 0], "request": {"A": 6}}
        self.manager.agent("heartbeat", token, "192.168.50.60", payload, now=101)
        self.manager.agent("start", token, "192.168.50.60", now=102)
        snapshot = self.manager.controller_snapshot(now=103)
        self.assertEqual(snapshot["state"], "START_REQUESTED")
        self.assertEqual(snapshot["payload"], payload)
        self.assertNotIn("token_hash", snapshot)
        self.manager.acknowledge_start(registered["session_id"], now=104)
        self.assertEqual(self.manager.controller_snapshot(now=105)["state"], "ACTIVE")
        self.assertEqual(self.manager.controller_snapshot(now=225)["state"], "RECOVERY")

    def test_pending_pack_survives_dashboard_restart(self):
        access = self.unlock()
        token = self.registration_token(self.manager.create_pack(access, now=100))
        restarted = SimulationPackManager(
            state_file=self.state_file,
            pack_path=self.manager.pack_path,
            authenticator=self.manager.authenticator,
        )
        result = restarted.agent("register", token, "192.168.50.60", now=101)
        self.assertEqual(result["state"], "READY")


class TagHistoryTests(unittest.TestCase):
    def test_history_is_recorded_per_wallbox_and_reloaded(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tags.json")
            store = TagStore(path)
            serial = "000000000000b1269277"
            store.add(serial, "Voiture")
            store.touch(serial, 123.0, wallbox="A")
            store.touch(serial, 124.0, wallbox="B")
            reloaded = TagStore(path).all()[0]
            self.assertEqual(reloaded["last_used"], 124.0)
            self.assertEqual(reloaded["read_count"], 2)
            self.assertEqual(
                reloaded["history"],
                [{"wallbox": "A", "at": 123.0}, {"wallbox": "B", "at": 124.0}],
            )

    def test_read_count_survives_history_trimming(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tags.json")
            store = TagStore(path)
            serial = "000000000000b1269277"
            store.add(serial)
            for index in range(101):
                store.touch(serial, float(index), wallbox="A")
            reloaded = TagStore(path).all()[0]
            self.assertEqual(reloaded["read_count"], 101)
            self.assertEqual(len(reloaded["history"]), 100)


if __name__ == "__main__":
    unittest.main()
