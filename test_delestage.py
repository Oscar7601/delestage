import unittest

import delestage_core as c


def healthy_state(name, car=2, phases=3, amp=6, mode=c.NORMAL):
    state = c.WallboxState(name=name, car_state=car, mode=mode)
    state.health.read_ok()
    state.setpoint = c.Setpoint(phases=phases, amp=amp, off=amp == 0)
    state.current_valid = True
    state.last_currents_valid = True
    state.currents = c.phase_currents(state.setpoint, name)
    state.last_currents = list(state.currents)
    return state


def measurements(intro=None, appt_a=None, appt_b=None):
    return c.Measurements(
        intro=list(intro or [0.0, 0.0, 0.0]),
        appt_a=list(appt_a or [0.0, 0.0, 0.0]),
        appt_b=list(appt_b or [0.0, 0.0, 0.0]),
        intro_valid=True,
        ctrl_valid=True,
    )


class HealthTests(unittest.TestCase):
    def test_read_and_write_errors_are_independent(self):
        health = c.Health(max_errors=3, stale_after=100)
        health.read_ok(now=10)
        health.write_error("write failed")
        self.assertEqual(health.state(now=11), c.DEGRADED)
        health.read_ok(now=12)
        self.assertEqual(health.state(now=12), c.DEGRADED)
        health.write_ok()
        self.assertEqual(health.state(now=12), c.HEALTHY)

    def test_offline_after_repeated_errors(self):
        health = c.Health(max_errors=3)
        health.read_ok(now=10)
        for _ in range(3):
            health.read_error("timeout")
        self.assertEqual(health.state(now=11), c.OFFLINE)

    def test_write_degraded_can_recover_without_a_new_read(self):
        health = c.Health(max_errors=3, stale_after=100)
        health.read_ok(now=10)
        for _ in range(3):
            health.write_error("write failed")
        self.assertEqual(health.state(now=11), c.DEGRADED)
        self.assertFalse(health.read_offline(now=11))
        health.write_ok()
        self.assertEqual(health.state(now=11), c.HEALTHY)


class RampTests(unittest.TestCase):
    def test_inactive_wallbox_does_not_consume_turn(self):
        states = {
            "A": healthy_state("A", car=1),
            "B": healthy_state("B", car=2),
        }
        self.assertEqual(c.next_ramp_turn(states, "A"), "B")
        self.assertEqual(c.next_ramp_turn(states, "B"), "B")

    def test_two_active_wallboxes_alternate(self):
        states = {"A": healthy_state("A"), "B": healthy_state("B")}
        self.assertEqual(c.next_ramp_turn(states, None), "A")
        self.assertEqual(c.next_ramp_turn(states, "A"), "B")
        self.assertEqual(c.next_ramp_turn(states, "B"), "A")

    def test_no_active_wallbox_has_no_turn(self):
        states = {"A": healthy_state("A", car=1), "B": healthy_state("B", car=1)}
        self.assertIsNone(c.next_ramp_turn(states))

    def test_decision_clock_is_explicit(self):
        states = {"A": healthy_state("A"), "B": healthy_state("B")}
        for state in states.values():
            state.health.read_ok(now=100.0)
        self.assertEqual(c.next_ramp_turn(states, now=101.0), "A")
        self.assertIsNone(c.next_ramp_turn(states, now=107.0))

    def test_inactive_wallbox_does_not_consume_allocation_turn(self):
        states = {
            "A": healthy_state("A", car=1, amp=0),
            "B": healthy_state("B", phases=3, amp=6),
        }
        data = measurements(intro=[6, 6, 6], appt_a=[0, 0, 0], appt_b=[6, 6, 6])
        first = c.allocate(states, data, "A")
        second = c.allocate(states, data, "B")
        self.assertEqual(first.ramp_turn, "B")
        self.assertEqual(second.ramp_turn, "B")
        self.assertGreater(second.setpoints["B"].amp, 6)
        self.assertTrue(second.setpoints["A"].off)

    def test_increment_uses_quarter_and_minimum(self):
        self.assertEqual(c.ramp_increment(20, 6), 5)
        self.assertEqual(c.ramp_increment(0.9, 6), 0)
        self.assertEqual(c.ramp_increment(1, 6), 1)
        self.assertEqual(c.ramp_increment(3.9, 6), 1)
        self.assertEqual(c.ramp_increment(4, 6), 1)
        self.assertEqual(c.ramp_increment(100, 15), 1)

    def test_proportional_shares_respect_apartment_envelopes(self):
        share_a, share_b = c.proportional_shares(10, 5, 10)
        self.assertAlmostEqual(share_a, 20.0 / 3.0)
        self.assertAlmostEqual(share_b, 10.0 / 3.0)


class SafetyTests(unittest.TestCase):
    def test_limits_are_enforced_per_phase(self):
        base = [0.0, 0.0, 0.0]
        self.assertTrue(c.within_limits(c.Setpoint(3, 16, False), c.Setpoint(3, 16, False), base, base, base))
        self.assertFalse(c.within_limits(c.Setpoint(3, 16, False), c.Setpoint(3, 16, False), [0, 0, 17], base, base))
        self.assertFalse(c.within_limits(c.Setpoint(3, 16, False), c.Setpoint(3, 16, False), base, base, [0, 0, 17]))

    def test_single_phase_uses_fixed_phase(self):
        self.assertEqual(c.phase_currents(c.Setpoint(1, 16, False), "A"), [0.0, 16.0, 0.0])
        self.assertEqual(c.phase_currents(c.Setpoint(1, 16, False), "B"), [0.0, 0.0, 16.0])

    def test_unreachable_wallbox_is_not_counted_as_zero(self):
        state = healthy_state("A", amp=12)
        state.current_valid = False
        self.assertEqual(state.current_estimate(), [12.0, 12.0, 12.0])

    def test_critical_measurement_failure_turns_both_off(self):
        states = {"A": healthy_state("A"), "B": healthy_state("B")}
        data = measurements()
        data.intro_valid = False
        allocation = c.allocate(states, data)
        self.assertTrue(allocation.setpoints["A"].off)
        self.assertTrue(allocation.setpoints["B"].off)
        self.assertEqual(allocation.setpoints["A"].amp, 0)
        self.assertEqual(allocation.setpoints["B"].amp, 0)

    def test_low_three_phase_margin_can_use_single_phase(self):
        states = {
            "A": healthy_state("A", phases=3, amp=6),
            "B": healthy_state("B", car=1, amp=0),
        }
        data = measurements(intro=[49, 26, 26], appt_a=[6, 16, 6], appt_b=[0, 0, 0])
        allocation = c.allocate(states, data, "B")
        self.assertFalse(allocation.setpoints["A"].off)
        self.assertEqual(allocation.setpoints["A"].phases, 1)
        self.assertGreaterEqual(allocation.setpoints["A"].amp, 6)
        self.assertLessEqual(allocation.setpoints["A"].amp, 16)

    def test_wallbox_never_exceeds_16_amps(self):
        states = {"A": healthy_state("A", phases=1, amp=15), "B": healthy_state("B", car=1, amp=0)}
        data = measurements(intro=[0, -100, 0], appt_a=[0, 15, 0], appt_b=[0, 0, 0])
        allocation = c.allocate(states, data, "A")
        self.assertLessEqual(allocation.setpoints["A"].amp, 16)

    def test_offline_wallbox_current_remains_in_safety_prediction(self):
        states = {
            "A": healthy_state("A", phases=3, amp=12),
            "B": healthy_state("B", phases=3, amp=6),
        }
        states["A"].current_valid = False
        states["A"].health.errors = 3
        data = measurements(intro=[40, 40, 40], appt_a=[12, 12, 12], appt_b=[6, 6, 6])
        allocation = c.allocate(states, data, "A")
        self.assertLessEqual(allocation.setpoints["B"].amp, 8)

    def test_offline_wallbox_does_not_automatically_stop_other(self):
        states = {
            "A": healthy_state("A", phases=3, amp=12),
            "B": healthy_state("B", phases=3, amp=6),
        }
        states["A"].current_valid = False
        states["A"].health.errors = 3
        data = measurements(intro=[20, 20, 20], appt_a=[12, 12, 12], appt_b=[6, 6, 6])
        allocation = c.allocate(states, data, "A")
        self.assertFalse(allocation.setpoints["B"].off)
        self.assertGreaterEqual(allocation.setpoints["B"].amp, 6)


class RequestedCurrentTests(unittest.TestCase):
    def test_requested_current_is_mapped_to_the_vehicle_phase(self):
        state = c.WallboxState("A", requested_current=16, requested_phase=1)
        self.assertEqual(state.as_dict()["requested_currents"], [0.0, 16.0, 0.0])
        state.name = "B"
        self.assertEqual(state.as_dict()["requested_currents"], [0.0, 0.0, 16.0])
        state.requested_phase = 3
        self.assertEqual(state.as_dict()["requested_currents"], [16.0, 16.0, 16.0])
        state.requested_current = None
        self.assertIsNone(state.as_dict()["requested_currents"])


class AutoconsumptionTests(unittest.TestCase):
    def test_unplug_exits_autoconsumption(self):
        state = healthy_state("A", car=1, mode=c.AUTOCONSOMMATION)
        self.assertFalse(state.car_present)
        self.assertFalse(state.eligible)

    def test_auto_single_phase_target_is_not_off(self):
        states = {
            "A": healthy_state("A", phases=1, amp=6, mode=c.AUTOCONSOMMATION),
            "B": healthy_state("B", car=1, amp=0),
        }
        data = measurements(intro=[0, -10, 0], appt_a=[0, 6, 0], appt_b=[0, 0, 0])
        allocation = c.allocate(states, data, "B")
        self.assertFalse(allocation.setpoints["A"].off)
        self.assertEqual(allocation.setpoints["A"].phases, 1)
        self.assertGreaterEqual(allocation.setpoints["A"].amp, 6)

    def test_auto_falls_back_to_normal_when_objective_impossible(self):
        states = {
            "A": healthy_state("A", phases=1, amp=6, mode=c.AUTOCONSOMMATION),
            "B": healthy_state("B", car=1, amp=0),
        }
        data = measurements(intro=[0, 30, 0], appt_a=[0, 30, 0], appt_b=[0, 0, 0])
        allocation = c.allocate(states, data, "B")
        self.assertIn("A", allocation.fallback)

    def test_mixed_mode_only_constrains_auto_wallbox_phases(self):
        auto = c.Setpoint(phases=1, amp=6, off=False)
        normal = c.Setpoint(phases=3, amp=10, off=False)
        base = [20.0, -16.0, 20.0]
        self.assertTrue(c.auto_objective(auto, normal, base, ("A",)))
        self.assertFalse(c.auto_objective(auto, normal, base, ("A", "B")))

    def test_unknown_zero_current_is_conservative(self):
        state = healthy_state("A", amp=0)
        state.current_valid = False
        state.last_currents_valid = True
        state.currents = [0.0, 0.0, 0.0]
        state.last_currents = [0.0, 0.0, 0.0]
        self.assertEqual(state.current_estimate(), [16.0, 16.0, 16.0])

    def test_auto_waits_for_its_ramp_turn_without_fallback(self):
        states = {
            "A": healthy_state("A", phases=1, amp=0, mode=c.AUTOCONSOMMATION),
            "B": healthy_state("B", phases=3, amp=6, mode=c.NORMAL),
        }
        data = measurements(intro=[0, -20, 0], appt_a=[0, 0, 0], appt_b=[6, 6, 6])
        allocation = c.allocate(states, data, "A")
        self.assertEqual(allocation.ramp_turn, "B")
        self.assertTrue(allocation.setpoints["A"].off)
        self.assertNotIn("A", allocation.fallback)
        next_allocation = c.allocate(states, data, "B")
        self.assertEqual(next_allocation.ramp_turn, "A")
        self.assertFalse(next_allocation.setpoints["A"].off)


if __name__ == "__main__":
    unittest.main()
