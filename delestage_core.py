import math
import time
from dataclasses import dataclass, field

LIMITE_GLOBALE_A = 48.0
LIMITE_BRANCHE_A = 25.0
MAX_CHARGE_A = 16
MIN_CHARGE_A = 6
BOUCLE_S = 2.0
PART_MONTEE = 0.25
PHASE_SWITCH_DELAY_S = 180.0
HEALTHY = "HEALTHY"
DEGRADED = "DEGRADED"
OFFLINE = "OFFLINE"
NORMAL = "NORMAL"
AUTOCONSOMMATION = "AUTOCONSOMMATION"
PHASE_A_1P = 2
PHASE_B_1P = 3
CAR_ABSENT = 1
CAR_PRESENTS = {2, 3, 4}
CAR_RAMP = {2, 3}
AUTO_TOLERANCE_A = 0.05
VERSION = "2.0.0"


class Health:
    def __init__(self, max_errors=3, stale_after=6.0):
        self.max_errors = max_errors
        self.stale_after = stale_after
        self.errors = 0
        self.write_errors = 0
        self.last_success = None
        self.last_error = None
        self.last_write_error = None

    def read_offline(self, now=None):
        if self.errors >= self.max_errors:
            return True
        if self.last_success is None:
            return False
        now = time.monotonic() if now is None else now
        return now >= self.last_success and now - self.last_success > self.stale_after

    def state(self, now=None):
        if self.read_offline(now):
            return OFFLINE
        if self.last_success is None:
            return DEGRADED
        if self.errors or self.write_errors:
            return DEGRADED
        return HEALTHY

    def read_ok(self, now=None):
        self.errors = 0
        self.last_success = time.monotonic() if now is None else now
        self.last_error = None

    def read_error(self, error):
        self.errors += 1
        self.last_error = str(error)

    def write_ok(self):
        self.write_errors = 0
        self.last_write_error = None

    def write_error(self, error):
        self.write_errors += 1
        self.last_write_error = str(error)

    def as_dict(self, now=None):
        return {
            "state": self.state(now),
            "errors": self.errors,
            "write_errors": self.write_errors,
            "last_error": self.last_error,
            "last_write_error": self.last_write_error,
        }


@dataclass
class Setpoint:
    phases: int = 3
    amp: int = 0
    off: bool = True

    def as_dict(self):
        return {"phases": self.phases, "amp": self.amp, "off": self.off}


@dataclass
class WallboxState:
    name: str
    health: Health = field(default_factory=Health)
    car_state: int = 0
    currents: list = field(default_factory=lambda: [0.0, 0.0, 0.0])
    last_currents: list = field(default_factory=lambda: [0.0, 0.0, 0.0])
    current_valid: bool = False
    voltages: list = field(default_factory=lambda: [0.0, 0.0, 0.0])
    voltage_valid: bool = False
    voltage_source: str = None
    last_currents_valid: bool = False
    mode: str = NORMAL
    setpoint: Setpoint = field(default_factory=Setpoint)
    actual: dict = field(default_factory=dict)
    api: dict = field(default_factory=dict)
    last_tag: str = None
    last_tag_scan: float = None
    auto_blocked_cycles: int = 0
    last_rfid: str = None
    last_lrr: object = None
    nfc_initialized: bool = False
    last_nfc_poll: float = None
    last_nfc_http_poll: float = None
    last_car_read: float = None
    last_full_read: float = None
    last_scan_serial: str = None
    last_scan_at: float = None
    last_scan_known: bool = False
    pending_auto_tag: str = None
    pending_auto_since: float = None
    phase_switch_ready: bool = True
    mono_since: float = None
    phase_cooldown_until: float = None
    phase_forbidden_signature: object = None
    phase_history: list = field(default_factory=list)
    initialized: bool = False
    detected_since_boot: bool = False
    resync: bool = True
    last_written: object = None
    control_inhibited: bool = False
    requested_current: object = None
    requested_phase: object = None
    simulated: bool = False

    @property
    def car_present(self):
        return self.car_state in CAR_PRESENTS

    def eligible_at(self, now=None):
        return not self.control_inhibited and self.car_state in CAR_RAMP and self.health.state(now) != OFFLINE

    def ramp_eligible_at(self, now=None):
        return not self.control_inhibited and self.car_state in CAR_RAMP and self.health.state(now) == HEALTHY

    @property
    def eligible(self):
        return self.eligible_at()

    @property
    def ramp_eligible(self):
        return self.ramp_eligible_at()

    @property
    def active_phases(self):
        if self.setpoint.off or self.setpoint.amp <= 0:
            return []
        if self.setpoint.phases == 3:
            return [1, 2, 3]
        return [fixed_phase(self.name)]

    def current_estimate(self):
        if self.current_valid:
            return list(self.currents)
        if self.last_currents_valid:
            estimated = list(self.last_currents)
            commanded = phase_currents(self.setpoint, self.name)
            if any(value > 0 for value in estimated) or not self.setpoint.off:
                return [max(estimated[index], commanded[index]) for index in range(3)]
        if not self.setpoint.off:
            return phase_currents(self.setpoint, self.name)
        return [float(MAX_CHARGE_A)] * 3

    def requested_currents(self):
        if self.requested_current is None:
            return None
        try:
            amp = float(self.requested_current)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(amp) or amp < 0:
            return None
        phases = self.requested_phase if self.requested_phase in (1, 3) else self.setpoint.phases
        if phases not in (1, 3):
            phases = 3
        setpoint = Setpoint(phases=phases, amp=amp, off=False)
        return [round(value, 2) for value in phase_currents(setpoint, self.name)]

    def power_kw(self):
        if not self.current_valid or len(self.currents) != 3:
            return None
        if self.simulated:
            return round(sum(self.currents) * 230.0 / 1000.0, 3)
        if not self.voltage_valid or len(self.voltages) != 3:
            return None
        try:
            currents = [float(value) for value in self.currents]
            voltages = [float(value) for value in self.voltages]
        except (TypeError, ValueError):
            return None
        if any(not math.isfinite(value) for value in currents + voltages):
            return None
        if any(value < 0 for value in voltages):
            return None
        if any(current != 0 and voltage <= 0 for current, voltage in zip(currents, voltages)):
            return None
        return round(sum(current * voltage for current, voltage in zip(currents, voltages)) / 1000.0, 3)

    def as_dict(self, now=None):
        reference = time.monotonic() if now is None else now
        remaining = 0.0
        if self.phase_cooldown_until is not None:
            remaining = max(0.0, float(self.phase_cooldown_until) - float(reference))
        return {
            "name": self.name,
            "health": self.health.as_dict(now),
            "car_state": self.car_state,
            "car_present": self.car_present,
            "eligible": self.eligible_at(now),
            "ramp_eligible": self.ramp_eligible_at(now),
            "currents": [round(value, 2) for value in self.currents],
            "power_kw": self.power_kw(),
            "current_valid": self.current_valid,
            "voltages": [round(value, 2) for value in self.voltages],
            "voltage_valid": self.voltage_valid,
            "voltage_source": self.voltage_source,
            "mode": self.mode,
            "setpoint": self.setpoint.as_dict(),
            "actual": self.actual,
            "api": self.api,
            "last_tag": self.last_tag,
            "last_tag_scan": self.last_tag_scan,
            "last_scan_serial": self.last_scan_serial,
            "last_scan_at": self.last_scan_at,
            "last_scan_known": self.last_scan_known,
            "pending_auto_tag": self.pending_auto_tag,
            "pending_auto_since": self.pending_auto_since,
            "auto_blocked_cycles": self.auto_blocked_cycles,
            "phase_switch_ready": self.phase_switch_ready,
            "phase_cooldown_remaining": round(remaining, 1),
            "phase_cooldown_total": PHASE_SWITCH_DELAY_S,
            "control_inhibited": self.control_inhibited,
            "requested_current": self.requested_current,
            "requested_phase": self.requested_phase,
            "requested_currents": self.requested_currents(),
            "simulated": self.simulated,
        }


@dataclass
class Measurements:
    intro: list = field(default_factory=lambda: [0.0, 0.0, 0.0])
    appt_a: list = field(default_factory=lambda: [0.0, 0.0, 0.0])
    appt_b: list = field(default_factory=lambda: [0.0, 0.0, 0.0])
    intro_valid: bool = False
    ctrl_valid: bool = False


@dataclass
class Allocation:
    setpoints: dict
    free_apartment_a: list
    free_apartment_b: list
    free_intro: list
    constrained: bool
    reason: str = ""
    fallback: list = field(default_factory=list)
    ramp_turn: str = None


def finite_vector(values, maximum=300.0, signed=False):
    if len(values) != 3:
        raise ValueError("trois phases requises")
    result = [float(value) for value in values]
    if any(not math.isfinite(value) or abs(value) > maximum for value in result):
        raise ValueError("mesure incohérente")
    if not signed and any(value < 0 for value in result):
        raise ValueError("mesure négative incohérente")
    return result


def fixed_phase(name):
    return PHASE_A_1P if name == "A" else PHASE_B_1P


def clear_phase_cooldown(state):
    state.phase_switch_ready = True
    state.mono_since = None
    state.phase_cooldown_until = None


def restart_phase_cooldown(state, now):
    if now is None:
        now = time.monotonic()
    state.phase_switch_ready = False
    state.mono_since = now
    state.phase_cooldown_until = now + PHASE_SWITCH_DELAY_S


def update_phase_readiness(state, now):
    if now is None:
        now = time.monotonic()
    deadline = state.phase_cooldown_until
    if deadline is None and state.mono_since is not None:
        deadline = state.mono_since + PHASE_SWITCH_DELAY_S
        state.phase_cooldown_until = deadline
    if deadline is None:
        return
    if now >= deadline:
        clear_phase_cooldown(state)
    else:
        state.phase_switch_ready = False


def phase_switch_ready_at(state, now):
    update_phase_readiness(state, now)
    return state.phase_switch_ready


def phase_currents(setpoint, name):
    result = [0.0, 0.0, 0.0]
    if setpoint.off or setpoint.amp <= 0:
        return result
    phases = [1, 2, 3] if setpoint.phases == 3 else [fixed_phase(name)]
    for phase in phases:
        result[phase - 1] = float(setpoint.amp)
    return result


def effective_currents(setpoint, name, states=None, now=None):
    if states is not None and (not states[name].current_valid or states[name].health.state(now) != HEALTHY):
        return states[name].current_estimate()
    return phase_currents(setpoint, name)


def within_limits(setpoint_a, setpoint_b, base_a, base_b, base_intro, states=None, now=None):
    currents_a = effective_currents(setpoint_a, "A", states, now)
    currents_b = effective_currents(setpoint_b, "B", states, now)
    for phase in range(3):
        if base_a[phase] + currents_a[phase] > LIMITE_BRANCHE_A + 0.001:
            return False
        if base_b[phase] + currents_b[phase] > LIMITE_BRANCHE_A + 0.001:
            return False
        if base_intro[phase] + currents_a[phase] + currents_b[phase] > LIMITE_GLOBALE_A + 0.001:
            return False
    return True


def max_safe_amp(name, phases, other, base_a, base_b, base_intro, minimum=0, states=None, now=None):
    for amp in range(MAX_CHARGE_A, minimum - 1, -1):
        candidate = Setpoint(phases=phases, amp=amp, off=False)
        setpoint_a = candidate if name == "A" else Setpoint(phases=other.phases, amp=other.amp, off=other.off)
        setpoint_b = candidate if name == "B" else Setpoint(phases=other.phases, amp=other.amp, off=other.off)
        if within_limits(setpoint_a, setpoint_b, base_a, base_b, base_intro, states, now):
            return amp
    return 0


def next_ramp_turn(states, previous_turn=None, now=None):
    eligible = [name for name in ("A", "B") if states[name].ramp_eligible_at(now)]
    if not eligible:
        return None
    if len(eligible) == 1:
        return eligible[0]
    if previous_turn not in eligible:
        return eligible[0]
    return eligible[1] if eligible[0] == previous_turn else eligible[0]


def ramp_increment(free_envelope, current_amp):
    if free_envelope < 1.0:
        return 0
    increment = max(1, int(math.floor(free_envelope * PART_MONTEE)))
    return min(increment, MAX_CHARGE_A - current_amp)


def proportional_shares(free_a, free_b, available, cap=MAX_CHARGE_A):
    free_a = max(0.0, min(float(free_a), float(cap)))
    free_b = max(0.0, min(float(free_b), float(cap)))
    target = min(max(0.0, available), free_a + free_b, 2.0 * cap)
    share_a = 0.0
    share_b = 0.0
    for _ in range(4):
        remaining = target - share_a - share_b
        if remaining <= 0.001:
            break
        capacity_a = max(0.0, free_a - share_a)
        capacity_b = max(0.0, free_b - share_b)
        total_capacity = capacity_a + capacity_b
        if total_capacity <= 0.001:
            break
        added_a = min(capacity_a, remaining * capacity_a / total_capacity)
        added_b = min(capacity_b, remaining - added_a)
        share_a += added_a
        share_b += added_b
        if added_a <= 0.001 and added_b <= 0.001:
            break
    return share_a, share_b


def base_values(states, measurements):
    estimate_a = states["A"].current_estimate()
    estimate_b = states["B"].current_estimate()
    base_a = [max(0.0, measurements.appt_a[index] - estimate_a[index]) for index in range(3)]
    base_b = [max(0.0, measurements.appt_b[index] - estimate_b[index]) for index in range(3)]
    base_intro = [measurements.intro[index] - estimate_a[index] - estimate_b[index] for index in range(3)]
    free_a = [max(0.0, LIMITE_BRANCHE_A - value) for value in base_a]
    free_b = [max(0.0, LIMITE_BRANCHE_A - value) for value in base_b]
    free_intro = [LIMITE_GLOBALE_A - value for value in base_intro]
    return base_a, base_b, base_intro, free_a, free_b, free_intro


def triphase_margin(name, states, measurements):
    base_a, base_b, base_intro, _, _, _ = base_values(states, measurements)
    other_name = "B" if name == "A" else "A"
    candidate = Setpoint(phases=3, amp=MIN_CHARGE_A, off=False)
    other = states[other_name].setpoint
    setpoint_a = candidate if name == "A" else other
    setpoint_b = candidate if name == "B" else other
    currents_a = phase_currents(setpoint_a, "A")
    currents_b = phase_currents(setpoint_b, "B")
    apartment_base = base_a if name == "A" else base_b
    own_currents = currents_a if name == "A" else currents_b
    margins = []
    for index in range(3):
        margins.append(LIMITE_BRANCHE_A - apartment_base[index] - own_currents[index])
        margins.append(
            LIMITE_GLOBALE_A
            - base_intro[index]
            - currents_a[index]
            - currents_b[index]
        )
    return min(margins)


def off_setpoint(state):
    return Setpoint(phases=state.setpoint.phases, amp=0, off=True)


def predicted_intro(base_intro, setpoint_a, setpoint_b, states=None, now=None):
    currents_a = effective_currents(setpoint_a, "A", states, now)
    currents_b = effective_currents(setpoint_b, "B", states, now)
    return [base_intro[index] + currents_a[index] + currents_b[index] for index in range(3)]


def ramp_free_envelope(name, states, base_a, base_b, base_intro, automatic=False, now=None):
    state = states[name]
    predicted = predicted_intro(base_intro, states["A"].setpoint, states["B"].setpoint, states, now)
    phases = [1, 2, 3] if state.setpoint.phases == 3 else [fixed_phase(name)]
    if automatic:
        return max(0.0, min(-predicted[phase - 1] for phase in phases))
    own_currents = phase_currents(state.setpoint, name)
    apartment_base = base_a if name == "A" else base_b
    values = []
    for phase in phases:
        index = phase - 1
        values.append(LIMITE_GLOBALE_A - predicted[index])
        values.append(LIMITE_BRANCHE_A - apartment_base[index] - own_currents[index])
    return max(0.0, min(values))


def _candidate_setpoints(state, automatic, selected, free_normal, free_auto, normal_override=False, now=None):
    if state.control_inhibited or not state.car_present or state.health.state(now) == OFFLINE:
        return [off_setpoint(state)]
    current = state.setpoint
    phase_switch_ready = phase_switch_ready_at(state, now)
    if state.car_state == 4:
        return [current]
    result = []
    if not automatic or normal_override:
        result.append(off_setpoint(state))
    healthy = state.health.state(now) == HEALTHY
    if current.off:
        if not healthy:
            return result
        if automatic and not normal_override:
            if selected:
                result.append(Setpoint(phases=1, amp=MIN_CHARGE_A, off=False))
                if phase_switch_ready:
                    result.append(Setpoint(phases=3, amp=MIN_CHARGE_A, off=False))
            else:
                result.append(off_setpoint(state))
        elif selected:
            result.append(Setpoint(phases=1, amp=MIN_CHARGE_A, off=False))
            if phase_switch_ready:
                result.append(Setpoint(phases=3, amp=MIN_CHARGE_A, off=False))
        return result
    for amp in range(MIN_CHARGE_A, MAX_CHARGE_A + 1):
        if amp < current.amp or amp == current.amp:
            result.append(Setpoint(phases=current.phases, amp=amp, off=False))
        elif selected and healthy:
            envelope = free_auto if automatic and not normal_override else free_normal
            if amp <= current.amp + ramp_increment(envelope, current.amp):
                result.append(Setpoint(phases=current.phases, amp=amp, off=False))
    if current.phases == 3:
        result.append(Setpoint(phases=1, amp=MIN_CHARGE_A, off=False))
    elif selected and healthy and phase_switch_ready:
        result.append(Setpoint(phases=3, amp=MIN_CHARGE_A, off=False))
    return result


def candidate_setpoints(state, automatic, selected, free_normal, free_auto, normal_override=False, now=None):
    candidates = _candidate_setpoints(state, automatic, selected, free_normal, free_auto, normal_override, now)
    if not getattr(state, "simulated", False):
        return candidates
    requested = getattr(state, "requested_phase", None)
    if requested != 1:
        return candidates
    return [candidate for candidate in candidates if candidate.off or candidate.phases == 1]


def candidate_lists(states, base_a, base_b, base_intro, selected, normal_override=False, now=None):
    result = {}
    for name in ("A", "B"):
        state = states[name]
        automatic = state.mode == AUTOCONSOMMATION and state.eligible_at(now) and not normal_override
        free_normal = ramp_free_envelope(name, states, base_a, base_b, base_intro, False, now)
        free_auto = ramp_free_envelope(name, states, base_a, base_b, base_intro, True, now)
        result[name] = candidate_setpoints(state, automatic, selected == name, free_normal, free_auto, normal_override, now)
    return result


def auto_objective(setpoint_a, setpoint_b, base_intro, auto_names=("A", "B"), states=None, now=None):
    predicted = predicted_intro(base_intro, setpoint_a, setpoint_b, states, now)
    for name in auto_names:
        setpoint = setpoint_a if name == "A" else setpoint_b
        if setpoint.off:
            return False
        phases = [1, 2, 3] if setpoint.phases == 3 else [fixed_phase(name)]
        if any(predicted[phase - 1] > AUTO_TOLERANCE_A for phase in phases):
            return False
    return True


def switch_count(state, candidate):
    if state.setpoint.off or candidate.off:
        return 0
    return int(state.setpoint.phases != candidate.phases)


def power(setpoint):
    if setpoint.off:
        return 0
    return setpoint.amp * (3 if setpoint.phases == 3 else 1)


def make_allocation(states, values, targets, constrained, reason, fallback=None, ramp_turn=None):
    base_a, base_b, base_intro, free_a, free_b, free_intro = values
    return Allocation(targets, free_a, free_b, free_intro, constrained, reason, fallback or [], ramp_turn)


def allocate_normal(states, measurements, selected, normal_override=False, now=None):
    values = base_values(states, measurements)
    base_a, base_b, base_intro, free_a, free_b, free_intro = values
    lists = candidate_lists(states, base_a, base_b, base_intro, selected, normal_override, now)
    pairs = []
    for setpoint_a in lists["A"]:
        for setpoint_b in lists["B"]:
            if within_limits(setpoint_a, setpoint_b, base_a, base_b, base_intro, states, now):
                pairs.append((setpoint_a, setpoint_b))
    if not pairs:
        targets = {"A": off_setpoint(states["A"]), "B": off_setpoint(states["B"])}
        return make_allocation(states, values, targets, True, "aucune consigne sécurisée", ramp_turn=selected)
    max_active = max(int(not a.off) + int(not b.off) for a, b in pairs)
    pairs = [pair for pair in pairs if int(not pair[0].off) + int(not pair[1].off) == max_active]
    if max_active == 0:
        targets = {"A": off_setpoint(states["A"]), "B": off_setpoint(states["B"])}
        return make_allocation(states, values, targets, True, "bornes non éligibles", ramp_turn=selected)
    off_a = Setpoint(phases=states["A"].setpoint.phases, amp=0, off=True)
    off_b = Setpoint(phases=states["B"].setpoint.phases, amp=0, off=True)
    max_a = max_safe_amp("A", 3, off_b, base_a, base_b, base_intro, MIN_CHARGE_A, states, now)
    max_b = max_safe_amp("B", 3, off_a, base_a, base_b, base_intro, MIN_CHARGE_A, states, now)
    constrained = min(free_intro) < max_a + max_b
    if constrained:
        phase_index = min(range(3), key=lambda index: free_intro[index])
        desired_a, desired_b = proportional_shares(free_a[phase_index], free_b[phase_index], max(0.0, free_intro[phase_index]))
    scored = []
    for setpoint_a, setpoint_b in pairs:
        total_power = power(setpoint_a) + power(setpoint_b)
        switches = switch_count(states["A"], setpoint_a) + switch_count(states["B"], setpoint_b)
        if constrained and max_active == 2:
            currents_a = phase_currents(setpoint_a, "A")
            currents_b = phase_currents(setpoint_b, "B")
            error = abs(currents_a[phase_index] - desired_a) + abs(currents_b[phase_index] - desired_b)
            score = (-round(error, 3), total_power, -switches)
        else:
            score = (total_power, -switches, -abs(setpoint_a.amp - states["A"].setpoint.amp) - abs(setpoint_b.amp - states["B"].setpoint.amp))
        scored.append((score, setpoint_a, setpoint_b))
    _, setpoint_a, setpoint_b = max(scored, key=lambda item: item[0])
    reason = "répartition proportionnelle" if constrained else "enveloppe disponible"
    return make_allocation(states, values, {"A": setpoint_a, "B": setpoint_b}, constrained, reason, ramp_turn=selected)


def allocate_auto_single(name, states, measurements, selected, now=None):
    other_name = "B" if name == "A" else "A"
    values = base_values(states, measurements)
    base_a, base_b, base_intro, free_a, free_b, free_intro = values
    lists = candidate_lists(states, base_a, base_b, base_intro, selected, now=now)
    other_off = off_setpoint(states[other_name])
    options = []
    for candidate in lists[name]:
        waiting = states[name].setpoint.off and candidate.off and selected != name
        if candidate.off and not waiting:
            continue
        setpoint_a = candidate if name == "A" else other_off
        setpoint_b = candidate if name == "B" else other_off
        if not within_limits(setpoint_a, setpoint_b, base_a, base_b, base_intro, states, now):
            continue
        if not waiting and not auto_objective(setpoint_a, setpoint_b, base_intro, (name,), states, now):
            continue
        current_phase = int(not states[name].setpoint.off and states[name].setpoint.phases == candidate.phases)
        score = (0 if waiting else 1, current_phase, power(candidate), -switch_count(states[name], candidate))
        options.append((score, candidate))
    if not options:
        return None
    _, selected_candidate = max(options, key=lambda item: item[0])
    targets = {"A": off_setpoint(states["A"]), "B": off_setpoint(states["B"])}
    targets[name] = selected_candidate
    reason = "autoconsommation borne unique"
    if selected_candidate.off:
        reason += " ; attente du tour de montée"
    return make_allocation(states, values, targets, True, reason, ramp_turn=selected)


def allocate_mixed(auto_name, states, measurements, selected, now=None):
    normal_name = "B" if auto_name == "A" else "A"
    if not states[normal_name].eligible_at(now):
        result = allocate_auto_single(auto_name, states, measurements, selected, now)
        if result is not None:
            return result
        fallback = allocate_normal(states, measurements, selected, True, now)
        fallback.fallback = [auto_name]
        fallback.reason += " ; retour Normal autoconsommation"
        return fallback
    values = base_values(states, measurements)
    base_a, base_b, base_intro, free_a, free_b, free_intro = values
    lists = candidate_lists(states, base_a, base_b, base_intro, selected, now=now)
    options = []
    for auto_candidate in lists[auto_name]:
        auto_waiting = states[auto_name].setpoint.off and auto_candidate.off and selected != auto_name
        if auto_candidate.off and not auto_waiting:
            continue
        for normal_candidate in lists[normal_name]:
            if normal_candidate.off:
                continue
            setpoint_a = auto_candidate if auto_name == "A" else normal_candidate
            setpoint_b = auto_candidate if auto_name == "B" else normal_candidate
            if not within_limits(setpoint_a, setpoint_b, base_a, base_b, base_intro, states, now):
                continue
            if not auto_waiting and not auto_objective(setpoint_a, setpoint_b, base_intro, (auto_name,), states, now):
                continue
            normal_power_value = power(normal_candidate)
            normal_switches = switch_count(states[normal_name], normal_candidate)
            auto_phase = int(not states[auto_name].setpoint.off and states[auto_name].setpoint.phases == auto_candidate.phases)
            score = (0 if auto_waiting else 1, normal_power_value, -normal_switches, auto_phase, power(auto_candidate), -switch_count(states[auto_name], auto_candidate))
            options.append((score, setpoint_a, setpoint_b))
    if not options:
        fallback = allocate_normal(states, measurements, selected, True, now)
        fallback.fallback = [auto_name]
        fallback.reason += " ; retour Normal autoconsommation"
        return fallback
    _, setpoint_a, setpoint_b = max(options, key=lambda item: item[0])
    reason = "priorité Normal et autoconsommation"
    if (setpoint_a.off and states["A"].setpoint.off) or (setpoint_b.off and states["B"].setpoint.off):
        reason += " ; attente du tour de montée"
    return make_allocation(states, values, {"A": setpoint_a, "B": setpoint_b}, True, reason, ramp_turn=selected)


def allocate_auto_pair(states, measurements, selected, now=None):
    values = base_values(states, measurements)
    base_a, base_b, base_intro, free_a, free_b, free_intro = values
    lists = candidate_lists(states, base_a, base_b, base_intro, selected, now=now)
    predicted_now = predicted_intro(base_intro, states["A"].setpoint, states["B"].setpoint, states, now)
    constrained_phase = max(range(3), key=lambda index: predicted_now[index])
    options = []
    for setpoint_a in lists["A"]:
        waiting_a = states["A"].setpoint.off and setpoint_a.off and selected != "A"
        if setpoint_a.off and not waiting_a:
            continue
        for setpoint_b in lists["B"]:
            waiting_b = states["B"].setpoint.off and setpoint_b.off and selected != "B"
            if setpoint_b.off and not waiting_b:
                continue
            if not within_limits(setpoint_a, setpoint_b, base_a, base_b, base_intro, states, now):
                continue
            active_names = []
            if not waiting_a:
                active_names.append("A")
            if not waiting_b:
                active_names.append("B")
            if active_names and not auto_objective(setpoint_a, setpoint_b, base_intro, tuple(active_names), states, now):
                continue
            currents_a = effective_currents(setpoint_a, "A", states, now)
            currents_b = effective_currents(setpoint_b, "B", states, now)
            total_a = base_a[constrained_phase] + currents_a[constrained_phase]
            total_b = base_b[constrained_phase] + currents_b[constrained_phase]
            error = abs(total_a - total_b)
            switches = switch_count(states["A"], setpoint_a) + switch_count(states["B"], setpoint_b)
            score = (len(active_names), -round(error, 3), -switches, power(setpoint_a) + power(setpoint_b))
            options.append((score, setpoint_a, setpoint_b))
    if not options:
        fallback = allocate_normal(states, measurements, selected, True, now)
        fallback.fallback = ["A", "B"]
        fallback.reason += " ; retour Normal autoconsommation"
        return fallback
    _, setpoint_a, setpoint_b = max(options, key=lambda item: item[0])
    reason = "autoconsommation équitable"
    if (setpoint_a.off and states["A"].setpoint.off) or (setpoint_b.off and states["B"].setpoint.off):
        reason += " ; attente du tour de montée"
    return make_allocation(states, values, {"A": setpoint_a, "B": setpoint_b}, True, reason, ramp_turn=selected)


def allocate(states, measurements, previous_turn=None, now=None):
    selected = next_ramp_turn(states, previous_turn, now)
    if not measurements.intro_valid or not measurements.ctrl_valid:
        values = base_values(states, measurements)
        targets = {"A": off_setpoint(states["A"]), "B": off_setpoint(states["B"])}
        return make_allocation(states, values, targets, True, "mesure critique indisponible", ramp_turn=selected)
    automatic = [name for name in ("A", "B") if states[name].mode == AUTOCONSOMMATION and states[name].eligible_at(now)]
    if len(automatic) == 2:
        return allocate_auto_pair(states, measurements, selected, now)
    if len(automatic) == 1:
        return allocate_mixed(automatic[0], states, measurements, selected, now)
    return allocate_normal(states, measurements, selected, True, now)
