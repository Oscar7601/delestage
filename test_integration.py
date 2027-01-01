import os
import struct
import tempfile
import unittest
from unittest import mock

import delestage_core as c
from tag_store import TagStore

try:
    import delestage_bonvillars as app
except ModuleNotFoundError:
    app = None


class FakeResponse:
    def __init__(self, registers=None, error=False):
        self.registers = registers or []
        self.error = error

    def isError(self):
        return self.error


class FakeClient:
    def __init__(self):
        self.connected = True
        self.registers = {299: 6, 300: 6, 332: 2, 337: 0}
        self.writes = []
        self.reads = []
        self.input_values = {}

    def read_holding_registers(self, address, count=1, slave=1):
        self.reads.append(("holding", address, count))
        return FakeResponse([self.registers.get(address + index, 0) for index in range(count)])

    def read_input_registers(self, address, count=1, slave=1):
        self.reads.append(("input", address, count))
        if address in self.input_values:
            return FakeResponse(self.input_values[address][:count])
        return FakeResponse([0] * count)

    def write_registers(self, address, values, slave=1):
        self.writes.append((address, list(values)))
        for index, value in enumerate(values):
            self.registers[address + index] = value
        return FakeResponse()

    def close(self):
        self.connected = False


class FailingClient(FakeClient):
    def connect(self):
        self.connected = False
        return False

    def read_holding_registers(self, address, count=1, slave=1):
        raise OSError("borne absente")

    def read_input_registers(self, address, count=1, slave=1):
        raise OSError("borne absente")

    def write_registers(self, address, values, slave=1):
        raise OSError("borne absente")


class TagStoreTests(unittest.TestCase):
    def test_add_touch_delete_and_corruption_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tags.json")
            store = TagStore(path)
            serial = "b1269277" + "0" * 12
            store.add("B1269277", "A")
            store.touch(serial, 123.0)
            self.assertEqual(store.all()[0]["serial"], serial)
            self.assertEqual(store.all()[0]["last_used"], 123.0)
            self.assertTrue(store.delete(serial))
            self.assertEqual(store.all(), [])
            store.add("B1269277")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("not json")
            self.assertEqual(store.all(), [])
            with self.assertRaises(Exception):
                store.add("000000000000b1998f77")

    def test_reads_do_not_require_a_writable_lock_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tags.json")
            store = TagStore(path)
            serial = "b1269277" + "0" * 12
            store.add(serial)
            real_open = open

            def read_only_open(file, mode="r", *args, **kwargs):
                if str(file).endswith(".lock") and "a" in mode:
                    raise OSError(30, "Read-only file system")
                return real_open(file, mode, *args, **kwargs)

            with mock.patch("builtins.open", side_effect=read_only_open):
                self.assertEqual(store.all()[0]["serial"], serial)


@unittest.skipIf(app is None, "pymodbus non installé")
class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.detection_directory = tempfile.TemporaryDirectory()
        self.detection_patch = mock.patch.object(app, "DETECTION_DIR", self.detection_directory.name)
        self.detection_patch.start()

    def tearDown(self):
        self.detection_patch.stop()
        self.detection_directory.cleanup()

    def test_wallbox_current_mapping_is_l1_l2_l3(self):
        client = FakeClient()
        client.input_values[100] = [2]
        client.input_values[114] = [0, 12, 0, 34, 0, 56]
        client.input_values[327] = [0, 0, 0, 0, 0]
        state = c.WallboxState("A")
        self.assertTrue(app.read_wallbox(client, state, 10.0))
        self.assertEqual(state.currents, [1.2, 3.4, 5.6])

    def test_controller_is_read_only(self):
        client = FakeClient()
        client.input_values[app.REG_CTRL_SENSORS] = [0] * 12
        health = c.Health()
        currents_a, currents_b, ok = app.read_controller(client, health, 10.0)
        self.assertTrue(ok)
        self.assertEqual(currents_a, [0.0, 0.0, 0.0])
        self.assertEqual(currents_b, [0.0, 0.0, 0.0])
        self.assertEqual(client.reads, [("input", app.REG_CTRL_SENSORS, 12)])
        self.assertEqual(client.writes, [])

    def test_controller_voltage_registers_are_read_as_float32(self):
        client = FakeClient()
        values = []
        for voltage in (230.0, 231.0, 232.0):
            values.extend(struct.unpack(">HH", struct.pack(">f", voltage)))
        client.input_values[app.REG_CTRL_VOLTAGES] = values
        self.assertEqual(app.read_controller_voltages(client), [230.0, 231.0, 232.0])
        self.assertEqual(client.reads, [("input", app.REG_CTRL_VOLTAGES, 6)])
        self.assertEqual(client.writes, [])

    def test_wallbox_voltage_fallback_and_mode_specific_power(self):
        client = FakeClient()
        values = []
        for voltage in (230, 231, 232):
            values.extend([(voltage >> 16) & 0xFFFF, voltage & 0xFFFF])
        client.input_values[app.REG_GOE_VOLT_L1] = values
        self.assertEqual(app.read_wallbox_voltages(client), [230, 231, 232])
        state = c.WallboxState("A", currents=[6.0, 3.0, 0.0], current_valid=True)
        states = {"A": state}
        app.update_voltage_sources(states, FakeClient(), {"A": client}, False)
        self.assertTrue(state.voltage_valid)
        self.assertEqual(state.voltage_source, "wallbox")
        self.assertEqual(state.power_kw(), 2.073)
        state.simulated = True
        self.assertEqual(state.power_kw(), 2.07)
        state.simulated = False
        state.voltage_valid = False
        self.assertIsNone(state.power_kw())
        state.currents = [6.0, 0.0, 0.0]
        state.voltages = [230.0, 0.0, 0.0]
        state.voltage_valid = True
        self.assertEqual(state.power_kw(), 1.38)

    def test_wallbox_idle_read_is_light_and_never_reads_eeprom_or_rfid_in_control_cycle(self):
        client = FakeClient()
        state = c.WallboxState("A")
        self.assertTrue(app.read_wallbox(client, state, 10.0, full=False))
        self.assertEqual(client.reads, [("input", app.REG_GOE_CAR_STATE, 1)])
        self.assertFalse(state.current_valid)
        client.reads.clear()
        self.assertTrue(app.read_wallbox(client, state, 11.0, full=True))
        addresses = [address for _, address, _ in client.reads]
        self.assertNotIn(app.REG_GOE_AMP_EEPROM, addresses)
        self.assertNotIn(app.REG_GOE_RFID_CARD, addresses)
        state.car_state = 1
        state.mode = c.NORMAL
        state.last_full_read = 100.0
        self.assertFalse(app.wallbox_needs_full_read(state, 105.0))
        self.assertFalse(app.wallbox_needs_full_read(state, 110.0))
        self.assertTrue(app.wallbox_needs_full_read(state, 160.0))
        state.car_state = 2
        self.assertTrue(app.wallbox_needs_full_read(state, 105.0))

    def test_api_status_distinguishes_allowed_and_requested_current(self):
        status = app.api_status({"acu": "6", "amp": "16", "car": "2", "alw": 1, "adi": 0})
        self.assertTrue(status["valid"])
        self.assertEqual(status["allowed_current"], 6.0)
        self.assertEqual(status["requested_current"], 16.0)
        self.assertEqual(status["car_state"], "2")
        self.assertIsNone(app.api_amp("invalid"))
        self.assertIsNone(app.api_amp(True))
        self.assertIsNone(app.api_amp(33))
        self.assertFalse(app.api_status({"lrr": 1})["valid"])

    def test_update_api_status_handles_success_and_failure(self):
        state = c.WallboxState("A")
        original = app.http_status
        try:
            app.http_status = lambda ip: (True, {"acu": 6, "amp": 16})
            app.update_api_status(state, "127.0.0.1")
            self.assertTrue(state.api["valid"])
            self.assertEqual(state.api["allowed_current"], 6.0)
            app.http_status = lambda ip: (False, {"error": "timeout"})
            app.update_api_status(state, "127.0.0.1")
            self.assertFalse(state.api["valid"])
            self.assertEqual(state.api["error"], "timeout")
        finally:
            app.http_status = original

    def test_active_write_uses_only_volatile_registers(self):
        client = FakeClient()
        state = c.WallboxState("A")
        state.health.read_ok(now=10.0)
        state.actual = dict(client.registers)
        state.initialized = True
        target = c.Setpoint(phases=1, amp=16, off=False)
        self.assertTrue(app.send_setpoint(client, state, target, 11.0, resync=True))
        self.assertEqual(client.registers[299], 16)
        self.assertEqual(client.registers[332], 1)
        self.assertEqual(client.registers[337], 2)
        self.assertNotIn(300, [address for address, values in client.writes])
        self.assertEqual(state.health.state(11.0), c.HEALTHY)

    def test_only_changed_volatile_register_is_written_and_read_back(self):
        client = FakeClient()
        client.registers.update({299: 6, 332: 1, 337: 2})
        state = c.WallboxState("A")
        state.health.read_ok(now=10.0)
        state.actual = dict(client.registers)
        state.initialized = True
        state.last_written = (1, 6, 0)
        target = c.Setpoint(phases=1, amp=16, off=False)
        self.assertTrue(app.send_setpoint(client, state, target, 11.0))
        self.assertEqual(client.writes, [(app.REG_GOE_AMP_SET, [16])])
        self.assertEqual(client.reads, [("holding", app.REG_GOE_AMP_SET, 1)])
        with self.assertRaises(ValueError):
            app.ecrire_registre(client, app.REG_GOE_AMP_EEPROM, 16)
        self.assertNotIn(app.REG_GOE_AMP_EEPROM, [address for address, _ in client.writes])

    def test_off_write_does_not_write_zero_amps(self):
        client = FakeClient()
        client.registers[337] = 2
        state = c.WallboxState("A")
        state.health.read_ok(now=10.0)
        state.actual = dict(client.registers)
        state.initialized = True
        target = c.Setpoint(phases=3, amp=0, off=True)
        self.assertTrue(app.send_setpoint(client, state, target, 11.0, resync=True))
        self.assertEqual(client.registers[337], 1)
        self.assertEqual(client.registers[299], 6)
        self.assertNotIn(299, [address for address, values in client.writes])

    def test_force_off_verifies_real_readback(self):
        client = FakeClient()
        client.registers[337] = 2
        client.input_values[100] = [2]
        state = c.WallboxState("A", car_state=2)
        state.health.read_ok(now=10.0)
        self.assertTrue(app.force_off_and_verify(client, state, 11.0))
        self.assertEqual(client.registers[337], 1)
        self.assertTrue(state.setpoint.off)
        self.assertEqual(state.actual[app.REG_GOE_FORCE_STATE], app.FORCE_OFF)

    def test_off_register_alone_does_not_confirm_while_current_flows(self):
        client = FakeClient()
        client.registers[337] = 2
        client.input_values[100] = [2]
        client.input_values[114] = [0, 60, 0, 0, 0, 0]
        state = c.WallboxState("A", car_state=2)
        self.assertFalse(app.force_off_and_verify(client, state, 11.0))
        self.assertEqual(client.registers[app.REG_GOE_FORCE_STATE], app.FORCE_OFF)

    def test_detection_marker_is_restored_for_new_state(self):
        app.mark_wallbox_detected("A")
        self.assertTrue(app.wallbox_was_detected("A"))
        self.assertFalse(app.wallbox_was_detected("B"))

    def test_simulation_ignores_wallbox_never_detected(self):
        states = {"A": c.WallboxState("A"), "B": c.WallboxState("B")}
        clients = {"A": FailingClient(), "B": FailingClient()}
        results = app.verify_simulation_wallboxes(clients, states, 10.0)
        self.assertEqual(results, {"A": True, "B": True})
        self.assertFalse(any(state.detected_since_boot for state in states.values()))
        self.assertEqual(clients["A"].writes, [])
        self.assertEqual(clients["B"].writes, [])

    def test_simulation_detects_then_verifies_wallbox_off(self):
        states = {"A": c.WallboxState("A"), "B": c.WallboxState("B")}
        wall_a = FakeClient()
        wall_a.input_values[100] = [2]
        clients = {"A": wall_a, "B": FailingClient()}
        results = app.verify_simulation_wallboxes(clients, states, 10.0)
        self.assertEqual(results, {"A": True, "B": True})
        self.assertTrue(states["A"].detected_since_boot)
        self.assertEqual(wall_a.registers[app.REG_GOE_FORCE_STATE], app.FORCE_OFF)
        self.assertEqual(clients["B"].writes, [])

    def test_simulation_rejects_detected_wallbox_when_off_cannot_be_verified(self):
        states = {
            "A": c.WallboxState("A", detected_since_boot=True),
            "B": c.WallboxState("B"),
        }
        wall_a = FakeClient()
        wall_a.input_values[100] = [2]
        wall_a.input_values[114] = [0, 60, 0, 0, 0, 0]
        clients = {"A": wall_a, "B": FailingClient()}
        results = app.verify_simulation_wallboxes(clients, states, 10.0)
        self.assertFalse(results["A"])
        self.assertTrue(results["B"])

    def test_simulation_allocation_limits_delivered_current_to_vehicle_request(self):
        states = {"A": c.WallboxState("A", car_state=2), "B": c.WallboxState("B", car_state=1)}
        payload = {
            "intro": [0, 0, 0],
            "appt_a": [0, 0, 0],
            "appt_b": [0, 0, 0],
            "car": {"A": 2, "B": 1},
            "phases": {"A": 3, "B": 3},
            "request": {"A": 6, "B": 16},
        }
        measurements = app.simulation_measurements(payload)
        self.assertTrue(measurements.intro_valid)
        self.assertTrue(measurements.ctrl_valid)
        app.prepare_simulation_states(states, payload, 10.0)
        allocation = c.Allocation(
            setpoints={"A": c.Setpoint(phases=3, amp=16, off=False), "B": c.Setpoint(phases=3, amp=0, off=True)},
            free_apartment_a=[0, 0, 0],
            free_apartment_b=[0, 0, 0],
            free_intro=[0, 0, 0],
            constrained=False,
        )
        app.apply_simulation_allocation(states, allocation, payload, 11.0)
        self.assertEqual(states["A"].currents, [6.0, 6.0, 6.0])
        self.assertEqual(states["B"].currents, [0.0, 0.0, 0.0])
        self.assertEqual(states["A"].setpoint.amp, 16)

    def test_simulation_dashboard_adds_actual_wallbox_currents_per_phase(self):
        states = {
            "A": c.WallboxState("A", currents=[6.0, 0.0, 0.0], current_valid=True),
            "B": c.WallboxState("B", currents=[2.0, 4.0, 0.0], current_valid=True),
        }
        measurements = c.Measurements(
            intro=[1.0, 2.0, 3.0], appt_a=[4.0, 5.0, 6.0], appt_b=[7.0, 8.0, 9.0],
            intro_valid=True, ctrl_valid=True,
        )
        display = app.simulation_dashboard_measurements(measurements, states)
        self.assertEqual(display.intro, [9.0, 6.0, 3.0])
        self.assertEqual(display.appt_a, [10.0, 5.0, 6.0])
        self.assertEqual(display.appt_b, [9.0, 12.0, 9.0])

    def test_simulation_cycle_limits_total_apartment_current(self):
        payload = {
            "intro": [13, 13, 13],
            "appt_a": [3, 4, 2],
            "appt_b": [13, 13, 13],
            "car": {"A": 2, "B": 2},
            "phases": {"A": 3, "B": 3},
            "request": {"A": 16, "B": 16},
        }
        states = {"A": c.WallboxState("A", car_state=2), "B": c.WallboxState("B", car_state=2)}
        for state in states.values():
            state.simulated = True
            state.current_valid = True
            state.currents = [16.0, 16.0, 16.0]
            state.setpoint = c.Setpoint(phases=3, amp=16, off=False)
        base = app.simulation_measurements(payload)
        app.prepare_simulation_states(states, payload, 10.0)

        def allocate_fn(measurements, now):
            return c.allocate(states, measurements, now=now)

        allocation, display = app.allocate_simulation_cycle(states, base, payload, 11.0, allocate_fn)
        self.assertEqual(allocation.setpoints["B"].amp, 12)
        self.assertEqual(display.appt_b, [25.0, 25.0, 25.0])

    def test_simulation_ramp_uses_remaining_apartment_margin(self):
        payload = {
            "intro": [0, 0, 0],
            "appt_a": [8, 3, 10],
            "appt_b": [3, 6, 4.5],
            "car": {"A": 2, "B": 2},
            "phases": {"A": 3, "B": 3},
            "request": {"A": 16, "B": 16},
        }
        states = {"A": c.WallboxState("A", car_state=2), "B": c.WallboxState("B", car_state=2)}
        previous_turn = None
        for cycle in range(17):
            base = app.simulation_measurements(payload)
            app.prepare_simulation_states(states, payload, float(cycle))

            def allocate_fn(measurements, now):
                return c.allocate(states, measurements, previous_turn, now=now)

            allocation, display = app.allocate_simulation_cycle(
                states, base, payload, float(cycle + 1), allocate_fn
            )
            previous_turn = allocation.ramp_turn
        self.assertEqual(states["A"].currents, [15.0, 15.0, 15.0])
        self.assertEqual(display.appt_a, [23.0, 18.0, 25.0])

    def test_simulation_monophase_transition_does_not_stick_at_minimum(self):
        payload = {
            "intro": [13, 13, 13],
            "appt_a": [3, 4, 2],
            "appt_b": [13, 13, 13],
            "car": {"A": 2, "B": 2},
            "phases": {"A": 1, "B": 3},
            "request": {"A": 16, "B": 16},
        }
        states = {"A": c.WallboxState("A", car_state=2), "B": c.WallboxState("B", car_state=2)}
        for state in states.values():
            state.simulated = True
            state.current_valid = True
            state.currents = [16.0, 16.0, 16.0]
            state.setpoint = c.Setpoint(phases=3, amp=16, off=False)
            state.health.read_ok(now=0.0)
        previous_turn = "B"
        for cycle in range(11):
            base = app.simulation_measurements(payload)
            app.prepare_simulation_states(states, payload, float(cycle))

            def allocate_fn(measurements, now):
                return c.allocate(states, measurements, previous_turn, now=now)

            allocation, _ = app.allocate_simulation_cycle(
                states, base, payload, float(cycle + 1), allocate_fn
            )
            previous_turn = allocation.ramp_turn
        self.assertEqual(states["A"].setpoint.phases, 1)
        self.assertEqual(states["A"].currents, [0.0, 16.0, 0.0])

    def test_simulation_compatible_phase_falls_back_to_single_phase(self):
        for name, apartment in (("A", [20, 5, 7.5]), ("B", [16, 20, 14])):
            with self.subTest(name=name):
                payload = {
                    "intro": [13, 13, 13],
                    "appt_a": [9.5, 5, 7.5],
                    "appt_b": [16, 19, 14],
                    "car": {"A": 1, "B": 1},
                    "phases": {"A": 3, "B": 3},
                    "request": {"A": 16, "B": 16},
                }
                payload["appt_a" if name == "A" else "appt_b"] = apartment
                payload["car"][name] = 2
                states = {"A": c.WallboxState("A", car_state=1), "B": c.WallboxState("B", car_state=1)}
                state = states[name]
                state.car_state = 2
                state.simulated = True
                state.current_valid = True
                state.currents = [6.0, 6.0, 6.0]
                state.setpoint = c.Setpoint(phases=3, amp=6, off=False)
                state.health.read_ok(now=0.0)
                base = app.simulation_measurements(payload)
                app.prepare_simulation_states(states, payload, 1.0)
                allocation, _ = app.allocate_simulation_cycle(
                    states, base, payload, 2.0,
                    lambda measurements, now: c.allocate(states, measurements, "B", now=now),
                )
                self.assertEqual(allocation.setpoints[name].phases, 1)
                self.assertFalse(allocation.setpoints[name].off)
                self.assertEqual(state.currents, [0.0, 6.0, 0.0] if name == "A" else [0.0, 0.0, 6.0])

    def test_simulation_compatible_phase_returns_to_three_phase_when_safe(self):
        payload = {
            "intro": [13, 13, 13],
            "appt_a": [9.5, 5, 7.5],
            "appt_b": [16, 10, 14],
            "car": {"A": 1, "B": 2},
            "phases": {"A": 3, "B": 3},
            "request": {"A": 16, "B": 16},
        }
        states = {"A": c.WallboxState("A", car_state=1), "B": c.WallboxState("B", car_state=2)}
        state = states["B"]
        state.simulated = True
        state.current_valid = True
        state.currents = [0.0, 0.0, 6.0]
        state.setpoint = c.Setpoint(phases=1, amp=6, off=False)
        state.phase_switch_ready = False
        state.mono_since = 0.0
        state.phase_cooldown_until = 1.0
        state.health.read_ok(now=0.0)
        base = app.simulation_measurements(payload)
        app.prepare_simulation_states(states, payload, 1.0)
        allocation, _ = app.allocate_simulation_cycle(
            states, base, payload, 2.0,
            lambda measurements, now: c.allocate(states, measurements, "B", now=now),
        )
        self.assertEqual(allocation.setpoints["B"].phases, 3)
        self.assertEqual(state.currents, [6.0, 6.0, 6.0])

    def test_simulation_phase_cooldown_boundary(self):
        payload = {
            "intro": [0, 0, 0],
            "appt_a": [0, 0, 0],
            "appt_b": [0, 0, 0],
            "car": {"A": 2, "B": 1},
            "phases": {"A": 3, "B": 3},
            "request": {"A": 16, "B": 0},
        }
        states = {"A": c.WallboxState("A", car_state=2), "B": c.WallboxState("B", car_state=1)}
        state = states["A"]
        state.simulated = True
        state.current_valid = True
        state.currents = [0.0, 6.0, 0.0]
        state.last_currents_valid = True
        state.setpoint = c.Setpoint(phases=1, amp=6, off=False)
        state.requested_phase = 3
        state.phase_switch_ready = False
        state.mono_since = 0.0
        state.phase_cooldown_until = 180.0
        states["B"].current_valid = True
        for state in states.values():
            state.health.read_ok(now=0.0)
        base = app.simulation_measurements(payload)
        for now, expected in ((179.0, 1), (180.0, 3)):
            app.prepare_simulation_states(states, payload, now)
            allocation, _ = app.allocate_simulation_cycle(
                states, base, payload, now,
                lambda measurements, clock: c.allocate(states, measurements, "A", now=clock),
            )
            self.assertEqual(allocation.setpoints["A"].phases, expected)

    def test_phase_cooldowns_are_independent_and_reset_per_event(self):
        states = {
            "A": c.WallboxState("A", car_state=2),
            "B": c.WallboxState("B", car_state=2),
        }
        states["A"].currents = [0.0, 6.0, 0.0]
        states["B"].currents = [0.0, 0.0, 6.0]
        for state in states.values():
            state.current_valid = True
            state.setpoint = c.Setpoint(phases=1, amp=6, off=False)
            state.requested_phase = 3
            state.health.read_ok(now=100.0)
        measurements = c.Measurements(
            intro=[20, 20, 20],
            appt_a=[30, 20, 20],
            appt_b=[0, 0, 0],
            intro_valid=True,
            ctrl_valid=True,
        )
        app.update_triphase_forbidden_events(states, measurements, 100.0, {"A": 3, "B": 3})
        self.assertEqual(states["A"].phase_cooldown_until, 280.0)
        self.assertIsNone(states["B"].phase_cooldown_until)
        app.update_triphase_forbidden_events(states, measurements, 110.0, {"A": 3, "B": 1})
        self.assertEqual(states["A"].phase_cooldown_until, 280.0)
        self.assertEqual(states["B"].phase_cooldown_until, 290.0)
        measurements.appt_a[0] = 31
        app.update_triphase_forbidden_events(states, measurements, 120.0, {"A": 3, "B": 3})
        self.assertEqual(states["A"].phase_cooldown_until, 300.0)
        self.assertEqual(states["B"].phase_cooldown_until, 290.0)
        app.update_triphase_forbidden_events(states, measurements, 130.0, {"A": 1, "B": 3})
        self.assertEqual(states["A"].phase_cooldown_until, 310.0)
        self.assertEqual(states["B"].phase_cooldown_until, 290.0)
        measurements.appt_a[0] = 32
        app.update_triphase_forbidden_events(states, measurements, 140.0, {"A": 1, "B": 3})
        self.assertEqual(states["A"].phase_cooldown_until, 320.0)
        self.assertEqual(states["B"].phase_cooldown_until, 290.0)

    def test_simulation_respects_requested_single_phase_mapping(self):
        states = {"A": c.WallboxState("A", car_state=2), "B": c.WallboxState("B", car_state=1)}
        payload = {
            "intro": [0, 0, 0], "appt_a": [0, 0, 0], "appt_b": [0, 0, 0],
            "car": {"A": 2, "B": 1}, "phases": {"A": 1, "B": 3},
            "request": {"A": 6, "B": 0},
        }
        measurements = app.simulation_measurements(payload)
        app.prepare_simulation_states(states, payload, 10.0)
        allocation = c.Allocation(
            setpoints={"A": c.Setpoint(phases=3, amp=16, off=False), "B": c.Setpoint(phases=3, amp=0, off=True)},
            free_apartment_a=[0, 0, 0], free_apartment_b=[0, 0, 0], free_intro=[0, 0, 0], constrained=False,
        )
        app.constrain_simulation_phases(states, measurements, allocation, payload, 11.0)
        app.apply_simulation_allocation(states, allocation, payload, 11.0)
        self.assertEqual(allocation.setpoints["A"].phases, 1)
        self.assertEqual(states["A"].currents, [0.0, 6.0, 0.0])

    def test_simulated_nfc_scan_activates_autoconsumption(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TagStore(os.path.join(directory, "tags.json"))
            serial = "000000000000b1269277"
            store.add(serial)
            state = c.WallboxState("A", car_state=2, simulated=True)
            payload = {"nfc": {"wallbox": "A", "serial": serial}}
            app.process_simulation_nfc(state, payload, store, 123.0)
            self.assertEqual(state.mode, c.AUTOCONSOMMATION)
            self.assertEqual(store.find(serial)["last_used"], 123.0)

    def test_nfc_before_connection_activates_only_within_60_seconds(self):
        serial = "000000000000b1269277"
        for elapsed, expected in ((59.0, True), (61.0, False)):
            with self.subTest(elapsed=elapsed), tempfile.TemporaryDirectory() as directory:
                store = TagStore(os.path.join(directory, "tags.json"))
                store.add(serial)
                state = c.WallboxState("A", car_state=1)
                state.nfc_initialized = True
                state.last_rfid = "0" * 20
                state.actual = {"rfid": serial}
                with mock.patch.object(app, "http_lrr", return_value=(True, 1)):
                    app.process_nfc(state, "127.0.0.1", store, 11.0, wall_now=100.0)
                self.assertEqual(state.mode, c.NORMAL)
                self.assertEqual(state.pending_auto_tag, serial)
                state.car_state = 2
                self.assertEqual(app.activate_pending_nfc(state, store, 100.0 + elapsed), expected)
                self.assertEqual(state.mode, c.AUTOCONSOMMATION if expected else c.NORMAL)
                self.assertEqual(store.find(serial)["read_count"], 1)

    def test_simulated_nfc_scan_before_connection_is_deferred(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TagStore(os.path.join(directory, "tags.json"))
            serial = "000000000000b1269277"
            store.add(serial)
            state = c.WallboxState("A", car_state=1, simulated=True)
            app.process_simulation_nfc(state, {"nfc": {"wallbox": "A", "serial": serial}}, store, 100.0)
            self.assertEqual(state.pending_auto_tag, serial)
            self.assertEqual(state.mode, c.NORMAL)
            state.car_state = 2
            app.process_simulation_nfc(state, {}, store, 120.0)
            self.assertEqual(state.mode, c.AUTOCONSOMMATION)

    def test_first_nfc_scan_is_prefilled_without_activating_autoconsumption(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TagStore(os.path.join(directory, "tags.json"))
            serial = "aaaaaaaaaaaaaaaaaaaa"
            state = c.WallboxState("A", car_state=2)
            state.actual = {"rfid": serial}
            with mock.patch.object(app, "http_lrr", return_value=(False, None)):
                app.process_nfc(state, "127.0.0.1", store, 11.0, wall_now=100.0)
            self.assertEqual(state.last_scan_serial, serial)
            self.assertEqual(state.last_scan_at, 100.0)
            self.assertFalse(state.last_scan_known)
            self.assertEqual(state.mode, c.NORMAL)
            self.assertIsNone(state.last_tag)

    def test_unknown_nfc_scan_is_available_for_dashboard_prefill(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TagStore(os.path.join(directory, "tags.json"))
            serial = "aaaaaaaaaaaaaaaaaaaa"
            state = c.WallboxState("A", car_state=2)
            state.nfc_initialized = True
            state.last_rfid = "0" * 20
            state.actual = {"rfid": serial}
            with mock.patch.object(app, "http_lrr", return_value=(True, 1)):
                app.process_nfc(state, "127.0.0.1", store, 11.0, wall_now=100.0)
            self.assertEqual(state.last_scan_serial, serial)
            self.assertEqual(state.last_scan_at, 100.0)
            self.assertFalse(state.last_scan_known)
            self.assertEqual(state.as_dict()["last_scan_serial"], serial)

    def test_nfc_prefill_survives_read_only_tag_storage(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TagStore(os.path.join(directory, "tags.json"))
            serial = "aaaaaaaaaaaaaaaaaaaa"
            state = c.WallboxState("A", car_state=2)
            state.nfc_initialized = True
            state.last_rfid = "0" * 20
            state.actual = {"rfid": serial}
            with mock.patch.object(store, "find", side_effect=OSError(30, "Read-only file system")), mock.patch.object(app, "http_lrr", return_value=(False, None)):
                app.process_nfc(state, "127.0.0.1", store, 11.0, wall_now=100.0)
            self.assertEqual(state.last_scan_serial, serial)
            self.assertEqual(state.last_scan_at, 100.0)
            self.assertFalse(state.last_scan_known)
            self.assertEqual(state.mode, c.NORMAL)

    def test_known_nfc_scan_survives_read_only_history_update(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TagStore(os.path.join(directory, "tags.json"))
            serial = "aaaaaaaaaaaaaaaaaaaa"
            store.add(serial)
            state = c.WallboxState("A", car_state=2)
            state.nfc_initialized = True
            state.last_rfid = "0" * 20
            state.actual = {"rfid": serial}
            with mock.patch.object(store, "touch", side_effect=OSError(30, "Read-only file system")), mock.patch.object(app, "http_lrr", return_value=(True, 1)):
                app.process_nfc(state, "127.0.0.1", store, 11.0, wall_now=100.0)
            self.assertEqual(state.last_scan_serial, serial)
            self.assertTrue(state.last_scan_known)
            self.assertEqual(state.mode, c.AUTOCONSOMMATION)

    def test_recovery_does_not_block_verified_wallbox_when_other_is_unreachable(self):
        class FailingClient(FakeClient):
            def read_holding_registers(self, address, count=1, slave=1):
                raise IOError("hors ligne")

            def read_input_registers(self, address, count=1, slave=1):
                raise IOError("hors ligne")

            def write_registers(self, address, values, slave=1):
                raise IOError("hors ligne")

        good = FakeClient()
        good.input_values[100] = [2]
        bad = FailingClient()
        states = {"A": c.WallboxState("A", car_state=2), "B": c.WallboxState("B", car_state=2)}
        self.assertTrue(app.recover_wallbox(good, states["A"], 10.0))
        self.assertFalse(app.recover_wallbox(bad, states["B"], 10.0))
        self.assertFalse(states["A"].control_inhibited)
        self.assertTrue(states["B"].control_inhibited)
        measurements = c.Measurements([0, 0, 0], [0, 0, 0], [0, 0, 0], True, True)
        allocation = c.allocate(states, measurements, now=11.0)
        self.assertTrue(allocation.setpoints["B"].off)

    def energy_states(self, currents_a=(1.0, 1.0, 1.0), currents_b=(1.0, 0.0, 0.0), voltage_source="controller"):
        states = {
            "A": c.WallboxState("A", car_state=2, currents=list(currents_a), current_valid=True),
            "B": c.WallboxState("B", car_state=2, currents=list(currents_b), current_valid=True),
        }
        for state in states.values():
            state.voltages = [230.0, 230.0, 230.0]
            state.voltage_valid = True
            state.voltage_source = voltage_source
        return states

    def energy_measurements(self, intro=(10.0, 10.0, 10.0), appt_a=(4.0, 4.0, 4.0), appt_b=(3.0, 3.0, 3.0)):
        return c.Measurements(list(intro), list(appt_a), list(appt_b), True, True)

    def test_energy_data_snapshot_transmits_raw_measurements(self):
        states = self.energy_states()
        payload = app.energy_data_snapshot(states, self.energy_measurements(), True, True)
        self.assertFalse(payload["simulated"])
        self.assertEqual(payload["intro"], [10.0, 10.0, 10.0])
        self.assertEqual(payload["appt_a"], [4.0, 4.0, 4.0])
        self.assertEqual(payload["appt_b"], [3.0, 3.0, 3.0])
        self.assertEqual(payload["wallboxes"][0]["currents"], [1.0, 1.0, 1.0])
        self.assertEqual(payload["wallboxes"][0]["voltages"], [230.0, 230.0, 230.0])
        self.assertEqual(payload["wallboxes"][0]["voltage_source"], "controller")
        for wallbox in payload["wallboxes"]:
            self.assertNotIn("power_kw", wallbox)
        self.assertNotIn("energy_flow", payload)

    def test_energy_data_transmits_availability_flags(self):
        measurements = self.energy_measurements()
        measurements.intro_valid = False
        measurements.ctrl_valid = False
        payload = app.energy_data_snapshot(self.energy_states(), measurements, False, False)
        self.assertFalse(payload["intro_ok"])
        self.assertFalse(payload["ctrl_ok"])
        self.assertFalse(payload["intro_valid"])
        self.assertFalse(payload["ctrl_valid"])

    def test_dashboard_publishes_real_and_simulated_energy_raw_data(self):
        states = self.energy_states()
        measurements = self.energy_measurements()
        allocation = c.allocate(states, measurements, now=10.0)
        real = app.dashboard_state(states, measurements, allocation, True, True, 10.0, "ACTIF")
        self.assertEqual(real["energy_data"]["real"]["intro"], [10.0, 10.0, 10.0])
        self.assertIsNone(real["energy_data"]["simulated"])
        self.assertNotIn("energy_flow", real)

        simulated_states = self.energy_states(voltage_source=None)
        for state in simulated_states.values():
            state.simulated = True
            state.voltage_valid = False
        real_raw = app.energy_data_snapshot(states, measurements, True, True)
        simulated_allocation = c.allocate(simulated_states, measurements, now=10.0)
        simulated = app.dashboard_state(
            simulated_states, measurements, simulated_allocation, True, True, 10.0, "SIMULATION",
            real_energy_data=real_raw,
        )
        self.assertIs(simulated["energy_data"]["real"], real_raw)
        self.assertTrue(simulated["energy_data"]["simulated"]["simulated"])
        self.assertFalse(simulated["energy_data"]["simulated"]["wallboxes"][0]["voltage_valid"])
        self.assertNotIn("power_kw", simulated["energy_data"]["simulated"]["wallboxes"][0])

    def test_dashboard_and_trace_expose_version_and_cycle_metrics(self):
        states = {"A": c.WallboxState("A", car_state=1), "B": c.WallboxState("B", car_state=1)}
        for state in states.values():
            state.health.read_ok(now=10.0)
            state.current_valid = True
            state.voltages = [230.0, 230.0, 230.0]
            state.voltage_valid = True
            state.voltage_source = "controller"
        data = c.Measurements([0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], True, True)
        allocation = c.allocate(states, data, now=10.0)
        dashboard = app.dashboard_state(states, data, allocation, True, True, 10.0, "TEST", cycle_duration=2.5)
        self.assertEqual(dashboard["version"], c.VERSION)
        self.assertEqual(dashboard["cycle_duration_s"], 2.5)
        self.assertTrue(dashboard["cycle_late"])
        self.assertEqual(dashboard["available_phases"], [48.0, 48.0, 48.0])
        self.assertFalse(dashboard["envelope_unavailable"])
        self.assertFalse(dashboard["network_real"]["simulated"])
        self.assertIsNone(dashboard["network_simulated"])
        self.assertEqual(states["A"].as_dict(10.0)["power_kw"], 0.0)
        states["A"].currents = [6.0, 0.0, 0.0]
        self.assertEqual(states["A"].as_dict(10.0)["power_kw"], 1.38)
        row = app.trace_row("TEST", data, states, allocation, 10.0, cycle_duration=2.5)
        self.assertEqual(row["version"], c.VERSION)
        self.assertEqual(row["cycle_duration_s"], 2.5)
        self.assertEqual(row["cycle_late"], 1)

    def test_simulation_health_is_not_reported_as_real_health(self):
        states = {"A": c.WallboxState("A", simulated=True), "B": c.WallboxState("B", simulated=True)}
        for state in states.values():
            state.current_valid = True
            state.health.read_ok(now=10.0)
        measurements = c.Measurements([1, 2, 3], [4, 5, 6], [7, 8, 9], True, True)
        allocation = c.allocate(states, measurements, now=10.0)
        dashboard = app.dashboard_state(states, measurements, allocation, True, True, 10.0, "SIMULATION")
        self.assertEqual(dashboard["health_se"], app.SIMULATION_HEALTH)
        self.assertEqual(dashboard["health_ctrl"], app.SIMULATION_HEALTH)
        self.assertIsNone(dashboard["ok_a"])
        for wallbox in dashboard["wallboxes"]:
            self.assertEqual(wallbox["health"]["state"], app.SIMULATION_HEALTH)
        row = app.trace_row("SIMULATION", measurements, states, allocation, 10.0)
        self.assertEqual(row["health_se"], app.SIMULATION_HEALTH)
        self.assertEqual(row["health_a"], app.SIMULATION_HEALTH)
        invalid = c.Measurements([0, 0, 0], [0, 0, 0], [0, 0, 0], False, False)
        allocation.free_intro = [80.0, 80.0, 80.0]
        dashboard = app.dashboard_state(states, invalid, allocation, False, False, 10.0, "ACTIF")
        self.assertIsNone(dashboard["intro_l1"])
        self.assertEqual(dashboard["appt_a"], [None, None, None])
        self.assertIsNone(dashboard["available_phases"])
        self.assertTrue(dashboard["envelope_unavailable"])

    def test_real_sampler_is_read_only_and_does_not_record_detection(self):
        clients = {name: FakeClient() for name in ("se", "ctrl", "A", "B")}
        clients["A"].input_values[100] = [2]
        clients["A"].input_values[114] = [0, 60, 0, 0, 0, 0]
        sampler = app.RealNetworkSampler(lambda: clients)
        stop_event = mock.Mock()
        stop_event.is_set.return_value = False
        sampler._generation = 1
        with mock.patch.object(app, "mark_wallbox_detected") as marker:
            sampler._poll(clients, stop_event, 1)
        snapshot = sampler.snapshot()
        self.assertIsNotNone(snapshot)
        self.assertFalse(snapshot["simulated"])
        self.assertEqual(snapshot["wallboxes"][0]["car_state"], 2)
        self.assertEqual(snapshot["wallboxes"][0]["currents"], [6.0, 0.0, 0.0])
        energy = sampler.energy_snapshot()
        self.assertIsNotNone(energy)
        self.assertFalse(energy["simulated"])
        self.assertEqual(energy["wallboxes"][0]["currents"], [6.0, 0.0, 0.0])
        self.assertNotIn("power_kw", energy["wallboxes"][0])
        marker.assert_not_called()
        for client in clients.values():
            self.assertEqual(client.writes, [])
        sampler._snapshot = None
        sampler._energy_snapshot = None
        sampler._generation = 2
        sampler._poll(clients, stop_event, 1)
        self.assertIsNone(sampler.snapshot())
        self.assertIsNone(sampler.energy_snapshot())

    def test_dashboard_keeps_real_and_simulated_network_snapshots(self):
        states = {
            "A": c.WallboxState("A", car_state=2, simulated=True),
            "B": c.WallboxState("B", car_state=1, simulated=True),
        }
        measurements = c.Measurements([1, 2, 3], [4, 5, 6], [7, 8, 9], True, True)
        allocation = c.allocate(states, measurements, now=10.0)
        real_network = {
            "mode": "ACTIF",
            "health_se": c.OFFLINE,
            "wallboxes": [{"name": "A", "car_state": 1}],
        }
        simulated_network = {
            "mode": "SIMULATION",
            "health_se": app.SIMULATION_HEALTH,
            "wallboxes": [{"name": "A", "car_state": 2}],
        }
        dashboard = app.dashboard_state(
            states, measurements, allocation, True, True, 10.0, "SIMULATION",
            real_network=real_network, simulated_network=simulated_network,
        )
        self.assertIs(dashboard["network_real"], real_network)
        self.assertIs(dashboard["network_simulated"], simulated_network)
        self.assertEqual(dashboard["network_real"]["health_se"], c.OFFLINE)
        self.assertEqual(dashboard["network_simulated"]["wallboxes"][0]["car_state"], 2)
        self.assertEqual(dashboard["wallboxes"][0]["health"]["state"], app.SIMULATION_HEALTH)

    def test_main_confirms_simulation_only_after_off_verification(self):
        class FakeSession:
            def __init__(self):
                self.state = "START_REQUESTED"
                self.acknowledged = 0
                self.recoveries = 0
                self.payload = {
                    "intro": [0, 0, 0],
                    "appt_a": [0, 0, 0],
                    "appt_b": [0, 0, 0],
                    "car": {"A": 2, "B": 1},
                    "phases": {"A": 3, "B": 3},
                    "request": {"A": 6, "B": 0},
                }

            def controller_snapshot(self, now):
                return {"state": self.state, "session_id": "session", "payload": self.payload}

            def acknowledge_start(self, session_id, now):
                self.acknowledged += 1
                self.state = "ACTIVE"

            def complete_recovery(self, now):
                self.recoveries += 1
                self.state = "IDLE"

        session = FakeSession()
        se = FakeClient()
        ctrl = FakeClient()
        wall_a = FakeClient()
        wall_b = FakeClient()
        sampler_clients = [FakeClient() for _ in range(4)]
        for client in (wall_a, wall_b):
            client.input_values[100] = [2]
        published = []

        def stop_after_first_cycle(_seconds):
            if session.state == "ACTIVE":
                session.state = "STOP_REQUESTED"
                return
            raise KeyboardInterrupt

        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(app, "MODE_SIMU", False), \
                mock.patch.object(app, "SimulationPackManager", return_value=session), \
                mock.patch.object(app, "ModbusTcpClient", side_effect=[se, ctrl, wall_a, wall_b] + sampler_clients), \
                mock.patch.object(app, "TRACE_DIR", directory), \
                mock.patch.object(app, "TRACE_COURANTE", os.path.join(directory, "trace.csv")), \
                mock.patch.object(app, "STATE_FILE", os.path.join(directory, "state.json")), \
                mock.patch.object(app, "TAGS_FILE", os.path.join(directory, "tags.json")), \
                mock.patch.object(app, "atomic_json", side_effect=lambda path, value: published.append(value)), \
                mock.patch.object(app.time, "sleep", side_effect=stop_after_first_cycle):
            app.main()
        self.assertEqual(session.acknowledged, 1)
        self.assertEqual(session.recoveries, 1)
        self.assertEqual(published[0]["mode"], "SIMULATION")
        self.assertEqual(published[0]["intro_l1"], 6.0)
        self.assertEqual(published[0]["appt_a"][0], 6.0)
        self.assertEqual(published[-1]["mode"], "ACTIF")
        self.assertEqual(wall_a.registers[app.REG_GOE_FORCE_STATE], app.FORCE_OFF)
        self.assertEqual(wall_b.registers[app.REG_GOE_FORCE_STATE], app.FORCE_OFF)
        for client in (wall_a, wall_b):
            self.assertNotIn(app.REG_GOE_AMP_SET, [address for address, values in client.writes])
            self.assertNotIn(app.REG_GOE_PHASE_MODE, [address for address, values in client.writes])

    def test_main_allows_simulation_when_no_equipment_was_detected(self):
        class FakeSession:
            def __init__(self):
                self.state = "START_REQUESTED"
                self.acknowledged = 0
                self.payload = {
                    "intro": [0, 0, 0],
                    "appt_a": [0, 0, 0],
                    "appt_b": [0, 0, 0],
                    "car": {"A": 2, "B": 1},
                    "phases": {"A": 3, "B": 3},
                    "request": {"A": 6, "B": 0},
                }

            def controller_snapshot(self, now):
                return {"state": self.state, "session_id": "session", "payload": self.payload}

            def acknowledge_start(self, session_id, now):
                self.acknowledged += 1
                self.state = "ACTIVE"

        session = FakeSession()
        clients = [FailingClient() for _ in range(8)]
        published = []

        def stop_after_simulation(_seconds):
            raise KeyboardInterrupt

        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(app, "MODE_SIMU", False), \
                mock.patch.object(app, "SimulationPackManager", return_value=session), \
                mock.patch.object(app, "ModbusTcpClient", side_effect=clients), \
                mock.patch.object(app, "TRACE_DIR", directory), \
                mock.patch.object(app, "TRACE_COURANTE", os.path.join(directory, "trace.csv")), \
                mock.patch.object(app, "STATE_FILE", os.path.join(directory, "state.json")), \
                mock.patch.object(app, "TAGS_FILE", os.path.join(directory, "tags.json")), \
                mock.patch.object(app, "atomic_json", side_effect=lambda path, value: published.append(value)), \
                mock.patch.object(app.time, "sleep", side_effect=stop_after_simulation):
            app.main()
        self.assertEqual(session.acknowledged, 1)
        self.assertEqual(published[0]["mode"], "SIMULATION")
        for client in clients:
            self.assertEqual(client.writes, [])

    def test_wallbox_dashboard_exposes_cooldown_remaining(self):
        state = c.WallboxState("A", phase_cooldown_until=180.0, phase_switch_ready=False)
        payload = state.as_dict(now=120.0)
        self.assertEqual(payload["phase_cooldown_remaining"], 60.0)
        self.assertEqual(payload["phase_cooldown_total"], c.PHASE_SWITCH_DELAY_S)
        self.assertEqual(state.as_dict(now=180.0)["phase_cooldown_remaining"], 0.0)

    def test_runtime_buffers_are_bounded(self):
        self.assertEqual(app.DASH_LOGS.maxlen, 300)
        self.assertEqual(app.TRACE_ARCHIVES_MAX, 72)
        if "DELESTAGE_TRACE_DIR" not in os.environ:
            self.assertTrue(app.TRACE_DIR.startswith("/dev/shm"))
        if "DELESTAGE_STATE" not in os.environ:
            self.assertTrue(app.STATE_FILE.startswith("/dev/shm"))
        if "DELESTAGE_SIMULATION_STATE" not in os.environ:
            self.assertTrue(app.SIMULATION_STATE_FILE.startswith("/dev/shm"))

    def test_registered_tag_activates_auto_without_toggle(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TagStore(os.path.join(directory, "tags.json"))
            serial = "000000000000b1269277"
            store.add(serial)
            state = c.WallboxState("A", car_state=2)
            state.health.read_ok(now=10.0)
            state.initialized = True
            state.nfc_initialized = True
            state.last_rfid = "00000000000000000000"
            state.last_lrr = 1
            state.actual = {"rfid": serial}
            original = app.http_lrr
            app.http_lrr = lambda ip: (True, 2)
            try:
                app.process_nfc(state, "127.0.0.1", store, 11.0, wall_now=123.0)
                self.assertEqual(state.mode, c.AUTOCONSOMMATION)
                self.assertEqual(state.last_tag_scan, 123.0)
                app.http_lrr = lambda ip: (True, 3)
                app.process_nfc(state, "127.0.0.1", store, 12.0, wall_now=124.0)
                self.assertEqual(state.mode, c.AUTOCONSOMMATION)
                self.assertEqual(state.last_tag_scan, 124.0)
            finally:
                app.http_lrr = original
            self.assertIsNotNone(store.find(serial)["last_used"])


if __name__ == "__main__":
    unittest.main()
