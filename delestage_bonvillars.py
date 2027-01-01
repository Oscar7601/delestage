#!/usr/bin/env python3
import collections
import copy
import csv
import gzip
import json
import logging
import math
import os
import socket
import struct
import sys
import threading
import time
import urllib.request
from datetime import datetime

from pymodbus.client import ModbusTcpClient

from delestage_core import (
    AUTOCONSOMMATION,
    HEALTHY,
    Health,
    MAX_CHARGE_A,
    MIN_CHARGE_A,
    NORMAL,
    OFFLINE,
    PHASE_SWITCH_DELAY_S,
    VERSION,
    Allocation,
    Measurements,
    Setpoint,
    WallboxState,
    allocate,
    base_values,
    clear_phase_cooldown,
    finite_vector,
    fixed_phase,
    off_setpoint,
    restart_phase_cooldown,
    triphase_margin,
    update_phase_readiness as core_update_phase_readiness,
    within_limits,
)
from tag_store import TagStore
from simulation_pack import SimulationPackManager

MODE_SIMU = "--simu" in sys.argv or os.environ.get("DELESTAGE_SIMU") == "1"

if MODE_SIMU:
    IP_GOE_CTRL, PORT_CTRL = "127.0.0.1", 15020
    IP_WALLBOX_A, PORT_WB_A = "127.0.0.1", 15021
    IP_WALLBOX_B, PORT_WB_B = "127.0.0.1", 15022
    IP_SOLAREDGE, PORT_SOLAREDGE = "127.0.0.1", 11502
else:
    IP_GOE_CTRL, PORT_CTRL = "192.168.50.10", 502
    IP_WALLBOX_A, PORT_WB_A = "192.168.50.21", 502
    IP_WALLBOX_B, PORT_WB_B = "192.168.50.22", 502
    IP_SOLAREDGE, PORT_SOLAREDGE = "192.168.1.50", 1502

UNIT_ID = 1
BOUCLE_S = 2.0
SIMULATION_BOUCLE_S = 1.0
TIMEOUT_MODBUS_S = 1.0
TIMEOUT_HTTP_S = 1.5
API_POLL_S = 10.0
WALLBOX_IDLE_CAR_POLL_S = 10.0
WALLBOX_IDLE_FULL_POLL_S = 60.0
WALLBOX_IDLE_HEALTH_STALE_S = 20.0
WALLBOX_ACTIVE_HEALTH_STALE_S = 6.0
NFC_POLL_S = 5.0
NFC_HTTP_POLL_S = 30.0
NFC_PENDING_WINDOW_S = 60.0
REG_CTRL_VOLTAGES = 1000
REG_CTRL_SENSORS = 1010
REG_GOE_CAR_STATE = 100
REG_GOE_VOLT_L1 = 108
REG_GOE_AMP_L1 = 114
REG_GOE_RFID_CARD = 327
REG_GOE_AMP_SET = 299
REG_GOE_AMP_EEPROM = 300
REG_GOE_PHASE_MODE = 332
REG_GOE_FORCE_STATE = 337
VOLATILE_WRITE_REGISTERS = {REG_GOE_AMP_SET, REG_GOE_PHASE_MODE, REG_GOE_FORCE_STATE}
REG_SE_METER_I_L1 = 40191
FORCE_OFF = 1
FORCE_ON = 2
OFF_CURRENT_TOLERANCE_A = 0.2

TRACE_DIR = os.environ.get("DELESTAGE_TRACE_DIR", "/dev/shm")
TRACE_COURANTE = os.path.join(TRACE_DIR, "trace_courante.csv")
STATE_FILE = os.environ.get("DELESTAGE_STATE", "/dev/shm/etat_temps_reel.json")
SIMULATION_STATE_FILE = os.environ.get("DELESTAGE_SIMULATION_STATE", "/dev/shm/delestage_simulation_session.json")
DETECTION_DIR = os.environ.get("DELESTAGE_DETECTION_DIR", "/dev/shm")
SIMULATION_GRACE_S = 120.0
REAL_SAMPLER_POLL_S = 5.0
TAGS_FILE = os.environ.get("DELESTAGE_TAGS", "/opt/delestage/tags.json")
TRACE_ARCHIVES_MAX = 72
TRACE_HEADER = [
    "ts_iso", "version", "mode", "intro_l1", "intro_l2", "intro_l3",
    "appt_a_l1", "appt_a_l2", "appt_a_l3", "appt_b_l1", "appt_b_l2", "appt_b_l3",
    "health_se", "health_ctrl", "health_a", "health_b",
    "car_a", "car_b", "current_a_l1", "current_a_l2", "current_a_l3",
    "current_b_l1", "current_b_l2", "current_b_l3",
    "set_a_ph", "set_a_amp", "set_a_off", "set_b_ph", "set_b_amp", "set_b_off",
    "target_a_ph", "target_a_amp", "target_a_off", "target_b_ph", "target_b_amp", "target_b_off",
    "ramp_turn", "cycle_duration_s", "cycle_late", "constrained", "reason", "fallback", "tag_a", "tag_b",
]

DASH_LOGS = collections.deque(maxlen=300)
HTTP_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def detection_marker(name):
    return os.path.join(DETECTION_DIR, "delestage_detected_%s" % name.lower())


def wallbox_was_detected(name):
    try:
        return os.path.exists(detection_marker(name))
    except OSError:
        return False


def mark_wallbox_detected(name):
    os.makedirs(DETECTION_DIR, exist_ok=True)
    with open(detection_marker(name), "w", encoding="ascii") as handle:
        handle.write("1\n")


class DashLogHandler(logging.Handler):
    def emit(self, record):
        if record.name.startswith("pymodbus"):
            return
        DASH_LOGS.append(self.format(record))


logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logging.getLogger("pymodbus").setLevel(logging.CRITICAL)
_dash_handler = DashLogHandler()
_dash_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S"))
logging.getLogger().addHandler(_dash_handler)


def to_int16(value):
    return value - 65536 if value >= 32768 else value


def to_uint32(high, low):
    return (high << 16) | low


def to_float32(high, low):
    return struct.unpack(">f", struct.pack(">HH", high, low))[0]


def lire_holding(client, address, count=1):
    if not client.connected and not client.connect():
        raise IOError("connexion Modbus impossible")
    response = client.read_holding_registers(address, count=count, slave=UNIT_ID)
    if response.isError():
        raise IOError("erreur lecture holding @%s" % address)
    return response.registers


def lire_input(client, address, count=1):
    if not client.connected and not client.connect():
        raise IOError("connexion Modbus impossible")
    response = client.read_input_registers(address, count=count, slave=UNIT_ID)
    if response.isError():
        raise IOError("erreur lecture input @%s" % address)
    return response.registers


def ecrire_registre(client, address, value):
    if address not in VOLATILE_WRITE_REGISTERS:
        raise ValueError("écriture Modbus non volatile interdite @%s" % address)
    response = client.write_registers(address, [int(value)], slave=UNIT_ID)
    if response.isError():
        raise IOError("erreur écriture @%s=%s" % (address, value))


def sd_notify(message):
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(message.encode("utf-8"), address)
    except OSError:
        pass


def atomic_json(path, value):
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False)
        handle.write("\n")
    os.chmod(temporary, 0o666)
    os.replace(temporary, path)


class TraceWriter:
    def __init__(self, path):
        self.path = path
        self.hour = None
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                header = handle.readline().strip()
            if header != ",".join(TRACE_HEADER):
                archive = os.path.join(
                    os.path.dirname(path),
                    "trace_legacy_%s.csv" % datetime.now().strftime("%Y%m%d_%H%M%S"),
                )
                os.replace(path, archive)

    def _rotate(self, hour):
        if not os.path.exists(self.path):
            return
        destination = os.path.join(
            os.path.dirname(self.path),
            "trace_%s.csv.gz" % hour,
        )
        temporary = destination + ".tmp"
        with open(self.path, "rb") as source, gzip.open(temporary, "wb", compresslevel=6) as target:
            while True:
                block = source.read(65536)
                if not block:
                    break
                target.write(block)
        os.replace(temporary, destination)
        os.unlink(self.path)
        archives = sorted(
            os.path.join(os.path.dirname(self.path), name)
            for name in os.listdir(os.path.dirname(self.path))
            if name.startswith("trace_") and name.endswith(".csv.gz")
        )
        for old in archives[:-TRACE_ARCHIVES_MAX]:
            try:
                os.unlink(old)
            except OSError:
                pass

    def write(self, row):
        hour = datetime.now().strftime("%Y%m%d_%H")
        if self.hour is not None and hour != self.hour:
            self._rotate(self.hour)
        self.hour = hour
        new_file = not os.path.exists(self.path)
        with open(self.path, "a", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=TRACE_HEADER)
            if new_file:
                writer.writeheader()
            writer.writerow(row)
            handle.flush()


def setpoint_from_actual(actual):
    phases = 1 if actual.get(REG_GOE_PHASE_MODE) == 1 else 3
    amp = int(actual.get(REG_GOE_AMP_SET, 0))
    force = int(actual.get(REG_GOE_FORCE_STATE, 0))
    if force == FORCE_OFF or amp < MIN_CHARGE_A:
        return Setpoint(phases=phases, amp=0, off=True)
    return Setpoint(phases=phases, amp=max(MIN_CHARGE_A, min(MAX_CHARGE_A, amp)), off=False)


def setpoint_key(setpoint):
    return (setpoint.phases, setpoint.amp, int(setpoint.off))


def read_inverter(client, health, now, quiet=False):
    try:
        values = lire_holding(client, REG_SE_METER_I_L1, count=4)
        factor = 10.0 ** to_int16(values[3])
        currents = finite_vector([to_int16(value) * factor for value in values[:3]], signed=True)
        health.read_ok(now)
        return currents, True
    except Exception as exc:
        health.read_error(exc)
        client.close()
        if not quiet:
            logging.warning("Onduleur indisponible : %s", exc)
        return [0.0, 0.0, 0.0], False


def read_controller(client, health, now, quiet=False):
    try:
        values = lire_input(client, REG_CTRL_SENSORS, count=12)
        currents = [
            abs(to_float32(values[index], values[index + 1]))
            for index in range(0, 12, 2)
        ]
        finite_vector(currents[:3])
        finite_vector(currents[3:])
        health.read_ok(now)
        return currents[:3], currents[3:], True
    except Exception as exc:
        health.read_error(exc)
        client.close()
        if not quiet:
            logging.warning("go-e Controller indisponible : %s", exc)
        return [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], False


def read_controller_voltages(client, quiet=False):
    try:
        values = lire_input(client, REG_CTRL_VOLTAGES, count=6)
        voltages = [
            to_float32(values[index], values[index + 1])
            for index in range(0, 6, 2)
        ]
        finite_vector(voltages, maximum=1000.0)
        return voltages
    except Exception as exc:
        if not quiet:
            logging.warning("Tensions du go-e Controller indisponibles : %s", exc)
        return None


def read_wallbox_voltages(client, quiet=False):
    try:
        values = lire_input(client, REG_GOE_VOLT_L1, count=6)
        voltages = [
            to_uint32(values[index], values[index + 1])
            for index in range(0, 6, 2)
        ]
        finite_vector(voltages, maximum=1000.0)
        return voltages
    except Exception as exc:
        if not quiet:
            logging.warning("Tensions de la borne indisponibles : %s", exc)
        return None


def update_voltage_sources(states, controller_client, wallbox_clients, ctrl_ok, quiet=True):
    controller_voltages = read_controller_voltages(controller_client, quiet=quiet) if ctrl_ok else None
    for state in states.values():
        state.voltages = list(controller_voltages) if controller_voltages is not None else [0.0, 0.0, 0.0]
        state.voltage_valid = controller_voltages is not None
        state.voltage_source = "controller" if controller_voltages is not None else None
    if controller_voltages is not None:
        return
    for name, state in states.items():
        if not state.current_valid:
            continue
        voltages = read_wallbox_voltages(wallbox_clients[name], quiet=quiet)
        if voltages is not None:
            state.voltages = voltages
            state.voltage_valid = True
            state.voltage_source = "wallbox"


def wallbox_needs_full_read(state, now):
    return (
        state.last_full_read is None
        or state.car_present
        or state.mode != NORMAL
        or now - state.last_full_read >= WALLBOX_IDLE_FULL_POLL_S
    )


def read_wallbox(client, state, now, full=True, record_detection=True, quiet=False):
    was_simulated = state.simulated
    state.simulated = False
    state.requested_current = None
    state.requested_phase = None
    if was_simulated:
        clear_phase_cooldown(state)
        state.phase_forbidden_signature = None
        state.last_full_read = None
        state.last_car_read = None
        state.last_nfc_poll = None
        state.last_nfc_http_poll = None
        state.pending_auto_tag = None
        state.pending_auto_since = None
    was_healthy = state.health.state(now) == HEALTHY
    try:
        car_state = int(lire_input(client, REG_GOE_CAR_STATE, count=1)[0])
        state.car_state = car_state
        state.last_car_read = now
        if not state.detected_since_boot and record_detection:
            state.detected_since_boot = True
            try:
                mark_wallbox_detected(state.name)
            except OSError as exc:
                logging.warning("Détection de la borne %s non persistée : %s", state.name, exc)
        state.actual["car_state"] = car_state
        if not full:
            state.current_valid = False
            state.health.read_ok(now)
            return True
        raw_currents = lire_input(client, REG_GOE_AMP_L1, count=6)
        currents = [
            to_uint32(raw_currents[0], raw_currents[1]) / 10.0,
            to_uint32(raw_currents[2], raw_currents[3]) / 10.0,
            to_uint32(raw_currents[4], raw_currents[5]) / 10.0,
        ]
        currents = finite_vector(currents)
        holding = {
            REG_GOE_AMP_SET: lire_holding(client, REG_GOE_AMP_SET, count=1)[0],
            REG_GOE_PHASE_MODE: lire_holding(client, REG_GOE_PHASE_MODE, count=1)[0],
            REG_GOE_FORCE_STATE: lire_holding(client, REG_GOE_FORCE_STATE, count=1)[0],
        }
        rfid = state.actual.get("rfid")
        lrr = state.actual.get("lrr")
        state.last_currents = list(state.currents)
        state.last_currents_valid = True
        state.currents = currents
        state.current_valid = True
        state.actual = dict(holding)
        if rfid is not None:
            state.actual["rfid"] = rfid
        if lrr is not None:
            state.actual["lrr"] = lrr
        state.actual.pop(REG_GOE_AMP_EEPROM, None)
        state.health.read_ok(now)
        state.last_full_read = now
        if not state.initialized:
            state.setpoint = setpoint_from_actual(state.actual)
            state.initialized = True
            state.resync = True
        elif not was_healthy:
            state.resync = True
        state.actual["car_state"] = state.car_state
        return True
    except Exception as exc:
        state.current_valid = False
        state.health.read_error(exc)
        client.close()
        if not quiet:
            logging.warning("Borne %s illisible : %s", state.name, exc)
        return False


def read_nfc(client, state):
    try:
        registers = lire_input(client, REG_GOE_RFID_CARD, count=5)
        state.actual["rfid"] = b"".join(struct.pack(">H", value) for value in registers).hex()
        return True
    except Exception:
        return False


def api_amp(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or not 0 <= number <= 32:
        return None
    return number


def api_status(data):
    if not isinstance(data, dict):
        return {"valid": False}
    allowed = api_amp(data.get("acu"))
    requested = api_amp(data.get("amp"))
    return {
        "valid": allowed is not None or requested is not None,
        "allowed_current": allowed,
        "requested_current": requested,
        "car_state": data.get("car"),
        "allow_charging": data.get("alw"),
        "adapter_16a": data.get("adi"),
    }


def http_status(ip):
    error = None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for filter_value in ("lrr,car,acu,amp,alw,adi", "lrr,car"):
        url = "http://%s/api/status?filter=%s" % (ip, filter_value)
        try:
            with opener.open(url, timeout=TIMEOUT_HTTP_S) as response:
                data = json.loads(response.read().decode("utf-8"))
            if not isinstance(data, dict) or data.get("success") is False:
                raise ValueError("réponse API invalide")
            return True, data
        except Exception as exc:
            error = exc
    return False, {"error": str(error)}


def http_lrr(ip):
    url = "http://%s/api/status?filter=lrr,car" % ip
    try:
        with HTTP_OPENER.open(url, timeout=TIMEOUT_HTTP_S) as response:
            data = json.loads(response.read().decode("utf-8"))
        return True, data.get("lrr")
    except Exception:
        return False, None


def update_api_status(state, ip):
    if state.simulated:
        return
    http_ok, data = http_status(ip)
    if http_ok:
        state.api = api_status(data)
    else:
        state.api = {"valid": False, "error": data.get("error", "API indisponible")}


def activate_autoconsumption(state, rfid):
    if state.mode != AUTOCONSOMMATION:
        state.mode = AUTOCONSOMMATION
        state.resync = True
        logging.info("Autoconsommation activée sur borne %s par tag %s", state.name, rfid)


def handle_nfc_scan(state, rfid, tag_store, wall_now):
    serial = str(rfid).lower()
    if not serial or set(serial) == {"0"}:
        return
    when = time.time() if wall_now is None else wall_now
    state.last_scan_serial = serial
    state.last_scan_at = when
    state.last_scan_known = False
    try:
        item = tag_store.find(serial)
    except OSError as exc:
        state.pending_auto_tag = None
        state.pending_auto_since = None
        logging.warning("Lecture du stockage NFC borne %s impossible : %s", state.name, exc)
        return
    state.last_scan_known = item is not None
    if item is None:
        state.pending_auto_tag = None
        state.pending_auto_since = None
        logging.info("Tag NFC non enregistré ignoré sur borne %s", state.name)
        return
    state.last_tag = serial
    state.last_tag_scan = when
    try:
        tag_store.touch(serial, when, wallbox=state.name)
    except OSError as exc:
        logging.warning("Historique NFC borne %s non mis à jour : %s", state.name, exc)
    if not state.car_present:
        state.pending_auto_tag = serial
        state.pending_auto_since = when
        logging.info("Tag %s sur borne %s : autoconsommation différée de 60 s", serial, state.name)
        return
    state.pending_auto_tag = None
    state.pending_auto_since = None
    activate_autoconsumption(state, serial)


def activate_pending_nfc(state, tag_store, wall_now):
    serial = state.pending_auto_tag
    since = state.pending_auto_since
    if serial is None:
        return False
    if since is None or wall_now - since > NFC_PENDING_WINDOW_S:
        state.pending_auto_tag = None
        state.pending_auto_since = None
        return False
    if not state.car_present:
        return False
    try:
        known = tag_store.find(serial) is not None
    except OSError as exc:
        logging.warning("Lecture du stockage NFC borne %s impossible : %s", state.name, exc)
        return False
    if not known:
        state.pending_auto_tag = None
        state.pending_auto_since = None
        return False
    state.pending_auto_tag = None
    state.pending_auto_since = None
    state.last_tag = serial
    state.last_tag_scan = since
    activate_autoconsumption(state, serial)
    return True


def process_nfc(state, ip, tag_store, now, wall_now=None, http_poll=True):
    when = time.time() if wall_now is None else wall_now
    activate_pending_nfc(state, tag_store, when)
    if http_poll:
        http_ok, lrr = http_lrr(ip)
    else:
        http_ok, lrr = False, None
    if http_ok:
        state.actual["lrr"] = lrr
    rfid = state.actual.get("rfid")
    previous_rfid = state.last_rfid
    previous_lrr = state.last_lrr
    if not state.nfc_initialized:
        state.last_rfid = rfid
        state.last_lrr = lrr if http_ok else previous_lrr
        state.nfc_initialized = True
        if rfid and set(rfid) != {"0"}:
            serial = str(rfid).lower()
            state.last_scan_serial = serial
            state.last_scan_at = when
            state.last_scan_known = False
            try:
                state.last_scan_known = tag_store.find(serial) is not None
            except OSError as exc:
                logging.warning("Lecture du stockage NFC borne %s impossible : %s", state.name, exc)
        return
    lrr_event = (
        previous_lrr is not None and lrr is not None and previous_lrr != lrr
    )
    rfid_event = bool(rfid and rfid != previous_rfid and set(rfid) != {"0"})
    state.last_rfid = rfid
    if http_ok:
        state.last_lrr = lrr
    if not (lrr_event or rfid_event) or not rfid or set(rfid) == {"0"}:
        return
    handle_nfc_scan(state, rfid, tag_store, when)


def poll_nfc(states, clients, tag_store, now, wall_now):
    for name, ip in (("A", IP_WALLBOX_A), ("B", IP_WALLBOX_B)):
        state = states[name]
        if state.simulated or state.control_inhibited or not state.initialized:
            continue
        if state.last_nfc_poll is not None and wall_now - state.last_nfc_poll < NFC_POLL_S:
            continue
        state.last_nfc_poll = wall_now
        http_due = (
            state.last_nfc_http_poll is None
            or wall_now - state.last_nfc_http_poll >= NFC_HTTP_POLL_S
        )
        if http_due:
            state.last_nfc_http_poll = wall_now
        try:
            read_nfc(clients[name], state)
            process_nfc(state, ip, tag_store, now, wall_now, http_poll=http_due)
        except Exception as exc:
            logging.warning("Traitement NFC borne %s impossible : %s", name, exc)


def update_phase_readiness(state, now):
    core_update_phase_readiness(state, now)


def note_phase_change(state, previous, target, now):
    if previous.phases == target.phases:
        return
    if target.phases == 1:
        restart_phase_cooldown(state, now)
    elif not target.off:
        clear_phase_cooldown(state)
    state.phase_forbidden_signature = None


def update_triphase_forbidden_events(states, measurements, now, requested_phases=None):
    for name in ("A", "B"):
        state = states[name]
        if (
            state.car_state not in (2, 3)
            or state.control_inhibited
            or not state.current_valid
            or state.setpoint.phases != 1
        ):
            state.phase_forbidden_signature = None
            continue
        if isinstance(requested_phases, dict):
            requested = requested_phases.get(name, state.requested_phase)
        else:
            requested = state.requested_phase
        if requested not in (1, 3):
            requested = 3
        if not measurements.intro_valid or not measurements.ctrl_valid:
            state.phase_forbidden_signature = None
            continue
        margin = triphase_margin(name, states, measurements)
        margin_forbidden = margin < -0.001
        forbidden = requested == 1 or margin_forbidden
        margin_key = int(math.floor(margin / 0.5)) if margin_forbidden else None
        signature = (requested, forbidden, margin_forbidden, margin_key)
        previous = state.phase_forbidden_signature
        restart = False
        if previous is None:
            restart = forbidden and (
                state.phase_switch_ready
                or (state.phase_cooldown_until is None and state.mono_since is None)
            )
        else:
            previous_requested, previous_forbidden, previous_margin_forbidden, previous_margin = previous
            if margin_forbidden and not previous_margin_forbidden:
                restart = True
            elif requested == 1 and previous_requested != 1:
                restart = True
            elif forbidden and not previous_forbidden:
                restart = True
            elif margin_forbidden and (previous_margin is None or margin_key < previous_margin):
                restart = True
        state.phase_forbidden_signature = signature
        if restart:
            restart_phase_cooldown(state, now)


def send_setpoint(client, state, target, now, resync=False, force=False):
    if not force and state.health.read_offline(now):
        return False
    key = setpoint_key(target)
    actual = state.actual
    if target.off:
        actual_matches = actual.get(REG_GOE_FORCE_STATE) == FORCE_OFF
    else:
        actual_matches = (
            actual.get(REG_GOE_PHASE_MODE) == (2 if target.phases == 3 else 1)
            and actual.get(REG_GOE_AMP_SET) == target.amp
            and actual.get(REG_GOE_FORCE_STATE) == FORCE_ON
        )
    if not resync and state.last_written == key and actual_matches:
        state.health.write_ok()
        return True
    try:
        if not client.connected and not client.connect():
            raise IOError("connexion Modbus impossible")
        if target.off:
            ecrire_registre(client, REG_GOE_FORCE_STATE, FORCE_OFF)
            readback = {
                REG_GOE_FORCE_STATE: lire_holding(client, REG_GOE_FORCE_STATE, count=1)[0]
            }
            if readback[REG_GOE_FORCE_STATE] != FORCE_OFF:
                raise IOError("relecture FORCE_STATE incorrecte")
        else:
            desired_phase = 2 if target.phases == 3 else 1
            written = []
            if resync or state.last_written is None or state.last_written[0] != target.phases or actual.get(REG_GOE_PHASE_MODE) != desired_phase:
                ecrire_registre(client, REG_GOE_PHASE_MODE, desired_phase)
                written.append(REG_GOE_PHASE_MODE)
            if resync or state.last_written is None or state.last_written[1] != target.amp or actual.get(REG_GOE_AMP_SET) != target.amp:
                ecrire_registre(client, REG_GOE_AMP_SET, target.amp)
                written.append(REG_GOE_AMP_SET)
            if resync or state.last_written is None or actual.get(REG_GOE_FORCE_STATE) != FORCE_ON:
                ecrire_registre(client, REG_GOE_FORCE_STATE, FORCE_ON)
                written.append(REG_GOE_FORCE_STATE)
            readback = {
                address: lire_holding(client, address, count=1)[0]
                for address in written
            }
            expected = (desired_phase, target.amp, FORCE_ON)
            observed = (
                readback.get(REG_GOE_PHASE_MODE, actual.get(REG_GOE_PHASE_MODE)),
                readback.get(REG_GOE_AMP_SET, actual.get(REG_GOE_AMP_SET)),
                readback.get(REG_GOE_FORCE_STATE, actual.get(REG_GOE_FORCE_STATE)),
            )
            if observed != expected:
                raise IOError("relecture consigne incorrecte : %s" % (observed,))
        state.actual.update(readback)
        state.health.write_ok()
        state.last_written = key
        return True
    except Exception as exc:
        state.health.write_error(exc)
        state.resync = True
        client.close()
        logging.warning("Écriture borne %s impossible : %s", state.name, exc)
        return False


def force_off_and_verify(client, state, now):
    target = off_setpoint(state)
    send_setpoint(client, state, target, now, resync=True, force=True)
    read_ok = read_wallbox(client, state, now)
    verified = bool(
        read_ok
        and state.current_valid
        and state.actual.get(REG_GOE_FORCE_STATE) == FORCE_OFF
        and all(abs(value) <= OFF_CURRENT_TOLERANCE_A for value in state.currents)
    )
    if verified:
        state.setpoint = target
        state.last_written = setpoint_key(target)
        state.resync = False
    else:
        state.resync = True
    return verified


def verify_simulation_wallboxes(clients, states, now):
    results = {}
    for name in ("A", "B"):
        state = states[name]
        if not state.detected_since_boot:
            read_wallbox(clients[name], state, now, full=False)
        results[name] = (
            force_off_and_verify(clients[name], state, now)
            if state.detected_since_boot
            else True
        )
    return results


def recover_wallbox(client, state, now):
    state.control_inhibited = True
    state.simulated = False
    state.current_valid = False
    state.last_currents_valid = False
    state.setpoint = off_setpoint(state)
    state.mode = NORMAL
    verified = force_off_and_verify(client, state, now)
    if verified:
        state.control_inhibited = False
        state.resync = True
        logging.info("Borne %s vérifiée Off : reprise individuelle autorisée", state.name)
    else:
        state.current_valid = False
        state.last_currents_valid = False
        state.setpoint = off_setpoint(state)
        state.resync = True
        logging.warning("Borne %s reste inhibée : Off non vérifié", state.name)
    return verified


def session_time_offset(session):
    try:
        raw_offset = session.get("time_offset", 0.0)
        if isinstance(raw_offset, bool):
            return 0.0
        offset = float(raw_offset)
    except (AttributeError, TypeError, ValueError):
        return 0.0
    return offset if math.isfinite(offset) and offset >= 0 else 0.0


def simulation_measurements(payload):
    if not isinstance(payload, dict) or not all(name in payload for name in ("intro", "appt_a", "appt_b")):
        return Measurements()
    try:
        intro = finite_vector(payload["intro"], signed=True)
        appt_a = finite_vector(payload["appt_a"])
        appt_b = finite_vector(payload["appt_b"])
    except (TypeError, ValueError):
        return Measurements()
    return Measurements(intro=intro, appt_a=appt_a, appt_b=appt_b, intro_valid=True, ctrl_valid=True)


def simulation_dashboard_measurements(measurements, states):
    currents_a = states["A"].currents if states["A"].current_valid else [0.0, 0.0, 0.0]
    currents_b = states["B"].currents if states["B"].current_valid else [0.0, 0.0, 0.0]
    return Measurements(
        intro=[measurements.intro[index] + currents_a[index] + currents_b[index] for index in range(3)],
        appt_a=[measurements.appt_a[index] + currents_a[index] for index in range(3)],
        appt_b=[measurements.appt_b[index] + currents_b[index] for index in range(3)],
        intro_valid=measurements.intro_valid,
        ctrl_valid=measurements.ctrl_valid,
    )


def prepare_simulation_states(states, payload, now):
    cars = payload.get("car", {}) if isinstance(payload, dict) else {}
    phases = payload.get("phases", {}) if isinstance(payload, dict) else {}
    requests = payload.get("request", {}) if isinstance(payload, dict) else {}
    for name in ("A", "B"):
        state = states[name]
        first_simulation = not state.simulated
        previous_car_state = state.car_state
        previous_requested_phase = state.requested_phase
        previous_setpoint = state.setpoint
        car_state = cars.get(name, 1)
        if car_state not in (1, 2, 3, 4):
            car_state = 1
        phase_count = phases.get(name, state.setpoint.phases if state.setpoint.phases in (1, 3) else 3)
        if phase_count not in (1, 3):
            phase_count = 3
        if first_simulation:
            state.phase_forbidden_signature = None
        if car_state != previous_car_state or (state.setpoint.off and state.setpoint.phases != phase_count):
            state.setpoint = Setpoint(phases=phase_count, amp=0, off=True)
            note_phase_change(state, previous_setpoint, state.setpoint, now)
        if first_simulation:
            state.setpoint = off_setpoint(state)
            state.currents = [0.0, 0.0, 0.0]
            state.last_currents_valid = False
            state.mode = NORMAL
            state.last_rfid = None
        if phase_count == 1 and (first_simulation or previous_requested_phase != 1):
            restart_phase_cooldown(state, now)
            state.phase_forbidden_signature = None
        state.requested_phase = phase_count
        state.simulated = True
        state.car_state = car_state
        if car_state == 1:
            state.mode = NORMAL
        state.requested_current = requests.get(name, 0.0)
        state.control_inhibited = False
        state.current_valid = True
        state.initialized = True
        state.resync = False
        state.mode = NORMAL
        state.health.read_ok(now)
        state.health.write_ok()
        state.api = {"valid": False, "error": "Mesures réelles ignorées en simulation"}


def process_simulation_nfc(state, payload, tag_store, wall_now):
    if not isinstance(payload, dict):
        return
    activate_pending_nfc(state, tag_store, wall_now)
    if "nfc" not in payload:
        return
    event = payload["nfc"]
    if not isinstance(event, dict) or event.get("wallbox") != state.name:
        return
    serial = event.get("serial")
    if not isinstance(serial, str):
        return
    serial = serial.lower()
    if serial == state.last_rfid:
        return
    state.last_rfid = serial
    handle_nfc_scan(state, serial, tag_store, wall_now)


def simulated_actual(setpoint, car_state):
    return {
        REG_GOE_AMP_SET: 0 if setpoint.off else setpoint.amp,
        REG_GOE_PHASE_MODE: setpoint.phases,
        REG_GOE_FORCE_STATE: FORCE_OFF if setpoint.off else FORCE_ON,
        "car_state": car_state,
    }


def constrain_simulation_phases(states, measurements, allocation, payload, now):
    requested_phases = payload.get("phases", {}) if isinstance(payload, dict) else {}
    values = base_values(states, measurements)
    for name in ("A", "B"):
        desired = requested_phases.get(name)
        target = allocation.setpoints[name]
        if target.off or desired != 1 or target.phases == 1:
            continue
        candidate = Setpoint(phases=desired, amp=target.amp, off=False)
        other_name = "B" if name == "A" else "A"
        other = allocation.setpoints[other_name]
        setpoint_a = candidate if name == "A" else other
        setpoint_b = candidate if name == "B" else other
        if within_limits(setpoint_a, setpoint_b, values[0], values[1], values[2], None, now):
            allocation.setpoints[name] = candidate
        else:
            allocation.setpoints[name] = off_setpoint(states[name])


def apply_simulation_allocation(states, allocation, payload, now):
    requests = payload.get("request", {}) if isinstance(payload, dict) else {}
    for name in ("A", "B"):
        state = states[name]
        target = allocation.setpoints[name]
        previous = state.setpoint
        state.setpoint = target
        note_phase_change(state, previous, target, now)
        state.actual = simulated_actual(target, state.car_state)
        requested = requests.get(name, 0.0)
        try:
            requested = float(requested)
        except (TypeError, ValueError):
            requested = 0.0
        if not math.isfinite(requested) or requested < 0:
            requested = 0.0
        if target.off or state.car_state not in (2, 3):
            delivered = 0.0
        else:
            delivered = max(0.0, min(float(target.amp), requested))
        currents = [0.0, 0.0, 0.0]
        if delivered > 0:
            phases = (1, 2, 3) if target.phases == 3 else (fixed_phase(name),)
            for phase in phases:
                currents[phase - 1] = delivered
        state.currents = currents
        state.current_valid = True
        state.health.read_ok(now)
        state.health.write_ok()


def allocate_simulation_cycle(states, base_measurements, payload, now, allocate_fn):
    for state in states.values():
        update_phase_readiness(state, now)
    control_measurements = simulation_dashboard_measurements(base_measurements, states)
    requested_phases = payload.get("phases", {}) if isinstance(payload, dict) else {}
    update_triphase_forbidden_events(states, control_measurements, now, requested_phases)
    allocation = allocate_fn(control_measurements, now)
    constrain_simulation_phases(states, control_measurements, allocation, payload, now)
    apply_simulation_allocation(states, allocation, payload, now)
    return allocation, simulation_dashboard_measurements(base_measurements, states)


def off_allocation(states, reason):
    return Allocation(
        setpoints={"A": off_setpoint(states["A"]), "B": off_setpoint(states["B"])},
        free_apartment_a=[0.0, 0.0, 0.0],
        free_apartment_b=[0.0, 0.0, 0.0],
        free_intro=[0.0, 0.0, 0.0],
        constrained=True,
        reason=reason,
    )


def coherent_measurements(measurements, states):
    for name, apartment in (("A", measurements.appt_a), ("B", measurements.appt_b)):
        state = states[name]
        if not state.current_valid:
            continue
        if any(apartment[index] + 2.0 < state.currents[index] for index in range(3)):
            logging.warning("Mesures incohérentes entre borne %s et Controller", name)
            return False
    return True


SIMULATION_HEALTH = "NOT_VERIFIED"


def simulation_health_detail():
    return {
        "state": SIMULATION_HEALTH,
        "errors": 0,
        "write_errors": 0,
        "last_error": "État réel non vérifié pendant la simulation",
        "last_write_error": None,
        "simulated": True,
    }


class RealNetworkSampler:
    def __init__(self, client_factory, poll_interval=REAL_SAMPLER_POLL_S):
        self.client_factory = client_factory
        self.poll_interval = poll_interval
        self.states = {"A": WallboxState("A"), "B": WallboxState("B")}
        self.health_se = Health()
        self.health_ctrl = Health()
        self._lock = threading.Lock()
        self._generation = 0
        self._stop_event = None
        self._thread = None
        self._snapshot = None
        self._energy_snapshot = None

    def start(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._generation += 1
            self._snapshot = None
            self._energy_snapshot = None
            generation = self._generation
            stop_event = threading.Event()
            self._stop_event = stop_event
            thread = threading.Thread(
                target=self._run,
                args=(stop_event, generation),
                name="delestage-real-sampler",
                daemon=True,
            )
            self._thread = thread
            thread.start()

    def stop(self):
        with self._lock:
            self._generation += 1
            stop_event = self._stop_event
            self._stop_event = None
            self._thread = None
            self._snapshot = None
            self._energy_snapshot = None
        if stop_event is not None:
            stop_event.set()

    def snapshot(self):
        with self._lock:
            return copy.deepcopy(self._snapshot)

    def energy_snapshot(self):
        with self._lock:
            return copy.deepcopy(self._energy_snapshot)

    def _run(self, stop_event, generation):
        clients = None
        try:
            if stop_event.is_set():
                return
            clients = self.client_factory()
            while not stop_event.is_set():
                try:
                    self._poll(clients, stop_event, generation)
                except Exception as exc:
                    logging.warning("Échantillonnage réel impossible : %s", exc)
                stop_event.wait(self.poll_interval)
        except Exception as exc:
            logging.warning("Échantillonneur réel arrêté : %s", exc)
        finally:
            if clients is not None:
                for client in clients.values():
                    try:
                        client.close()
                    except Exception:
                        pass

    def _poll(self, clients, stop_event, generation):
        if stop_event.is_set():
            return
        now = time.monotonic()
        intro, intro_ok = read_inverter(clients["se"], self.health_se, now, quiet=True)
        appt_a, appt_b, ctrl_ok = read_controller(clients["ctrl"], self.health_ctrl, now, quiet=True)
        measurements = Measurements(
            intro=intro,
            appt_a=appt_a,
            appt_b=appt_b,
            intro_valid=intro_ok,
            ctrl_valid=ctrl_ok,
        )
        for name in ("A", "B"):
            if stop_event.is_set():
                return
            read_wallbox(
                clients[name],
                self.states[name],
                now,
                full=True,
                record_detection=False,
                quiet=True,
            )
        update_voltage_sources(self.states, clients["ctrl"], clients, ctrl_ok)
        energy_data = energy_data_snapshot(
            self.states, measurements, intro_ok, ctrl_ok, simulated=False,
        )
        snapshot = network_snapshot(
            self.states,
            now,
            "ACTIF",
            self.health_se,
            self.health_ctrl,
            intro_ok=intro_ok,
            ctrl_ok=ctrl_ok,
        )
        with self._lock:
            if generation == self._generation and not stop_event.is_set():
                self._snapshot = snapshot
                self._energy_snapshot = energy_data


def network_snapshot(states, now, mode_label, health_se=None, health_ctrl=None,
                     intro_ok=False, ctrl_ok=False, simulated=False):
    wallboxes = [states[name].as_dict(now) for name in ("A", "B")]
    if simulated:
        for wallbox in wallboxes:
            wallbox["health"] = simulation_health_detail()
    health_se_state = SIMULATION_HEALTH if simulated else (
        health_se.state(now) if health_se else ("HEALTHY" if intro_ok else "DEGRADED")
    )
    health_ctrl_state = SIMULATION_HEALTH if simulated else (
        health_ctrl.state(now) if health_ctrl else ("HEALTHY" if ctrl_ok else "DEGRADED")
    )
    return {
        "mode": mode_label,
        "wallboxes": wallboxes,
        "health_se": health_se_state,
        "health_ctrl": health_ctrl_state,
        "health_se_detail": simulation_health_detail() if simulated else (health_se.as_dict(now) if health_se else None),
        "health_ctrl_detail": simulation_health_detail() if simulated else (health_ctrl.as_dict(now) if health_ctrl else None),
        "health_nano": "HEALTHY",
        "health_tenda": "HEALTHY",
        "health_delta": "HEALTHY",
        "simulated": simulated,
        "captured_at": time.time(),
    }


def energy_wallbox_data(state):
    return {
        "name": state.name,
        "currents": list(state.currents),
        "current_valid": bool(state.current_valid),
        "car_present": bool(state.car_present),
        "voltages": list(state.voltages),
        "voltage_valid": bool(state.voltage_valid),
        "voltage_source": state.voltage_source,
    }


def energy_data_snapshot(states, measurements, intro_ok, ctrl_ok, simulated=False):
    return {
        "simulated": bool(simulated),
        "intro": list(measurements.intro),
        "appt_a": list(measurements.appt_a),
        "appt_b": list(measurements.appt_b),
        "intro_ok": bool(intro_ok),
        "ctrl_ok": bool(ctrl_ok),
        "intro_valid": bool(measurements.intro_valid),
        "ctrl_valid": bool(measurements.ctrl_valid),
        "wallboxes": [energy_wallbox_data(states[name]) for name in ("A", "B")],
    }


def dashboard_state(states, measurements, allocation, intro_ok, ctrl_ok, now, mode_label, health_se=None, health_ctrl=None, cycle_duration=None, real_network=None, simulated_network=None, real_energy_data=None):
    simulation = mode_label in ("SIMULATION", "MODE SIMULATION")
    if not simulation:
        real_energy_data = energy_data_snapshot(
            states, measurements, intro_ok, ctrl_ok, simulated=False,
        )
    simulated_energy_data = energy_data_snapshot(
        states, measurements, intro_ok, ctrl_ok, simulated=True,
    ) if simulation else None
    wallboxes = [states[name].as_dict(now) for name in ("A", "B")]
    if simulation:
        for wallbox in wallboxes:
            wallbox["health"] = simulation_health_detail()
    result = {
        "version": VERSION,
        "mode": mode_label,
        "cycle_duration_s": round(cycle_duration, 3) if cycle_duration is not None else None,
        "cycle_budget_s": BOUCLE_S,
        "cycle_late": bool(cycle_duration is not None and cycle_duration > BOUCLE_S),
        "intro_l1": round(measurements.intro[0], 2) if intro_ok else None,
        "intro_l2": round(measurements.intro[1], 2) if intro_ok else None,
        "intro_l3": round(measurements.intro[2], 2) if intro_ok else None,
        "appt_a": [round(value, 2) for value in measurements.appt_a] if ctrl_ok else [None, None, None],
        "appt_b": [round(value, 2) for value in measurements.appt_b] if ctrl_ok else [None, None, None],
        "cons_a_ph": states["A"].setpoint.phases,
        "cons_a_amp": states["A"].setpoint.amp,
        "cons_b_ph": states["B"].setpoint.phases,
        "cons_b_amp": states["B"].setpoint.amp,
        "reel_a_amp": round(max(states["A"].currents), 2) if states["A"].current_valid else 0.0,
        "reel_b_amp": round(max(states["B"].currents), 2) if states["B"].current_valid else 0.0,
        "reel_a_kw": states["A"].power_kw() if states["A"].current_valid else 0.0,
        "reel_b_kw": states["B"].power_kw() if states["B"].current_valid else 0.0,
        "ok_se": None if simulation else bool(intro_ok),
        "ok_ctrl": None if simulation else bool(ctrl_ok),
        "ok_a": None if simulation else bool(states["A"].current_valid and states["A"].health.state(now) != OFFLINE),
        "ok_b": None if simulation else bool(states["B"].current_valid and states["B"].health.state(now) != OFFLINE),
        "wallboxes": wallboxes,
        "energy_data": {
            "real": real_energy_data,
            "simulated": simulated_energy_data,
        },
        "health_se": SIMULATION_HEALTH if simulation else (health_se.state(now) if health_se else ("HEALTHY" if intro_ok else "DEGRADED")),
        "health_ctrl": SIMULATION_HEALTH if simulation else (health_ctrl.state(now) if health_ctrl else ("HEALTHY" if ctrl_ok else "DEGRADED")),
        "health_se_detail": simulation_health_detail() if simulation else (health_se.as_dict(now) if health_se else None),
        "health_ctrl_detail": simulation_health_detail() if simulation else (health_ctrl.as_dict(now) if health_ctrl else None),
        "ramp_turn": allocation.ramp_turn,
        "available_phases": [round(max(0.0, value), 2) for value in allocation.free_intro] if intro_ok else None,
        "envelope_unavailable": not intro_ok,
        "constrained": allocation.constrained,
        "reason": allocation.reason,
        "fallback": allocation.fallback,
        "logs": list(DASH_LOGS),
    }
    if real_network is None and not simulation:
        real_network = network_snapshot(
            states, now, mode_label, health_se, health_ctrl,
            intro_ok=intro_ok, ctrl_ok=ctrl_ok,
        )
    if simulated_network is None and simulation:
        simulated_network = network_snapshot(
            states, now, mode_label, health_se, health_ctrl,
            intro_ok=intro_ok, ctrl_ok=ctrl_ok, simulated=True,
        )
    result["network_real"] = real_network
    result["network_simulated"] = simulated_network
    return result


def trace_row(mode_label, measurements, states, allocation, now, health_se=None, health_ctrl=None, cycle_duration=None):
    simulation = mode_label in ("SIMULATION", "MODE SIMULATION")
    row = {
        "ts_iso": datetime.fromtimestamp(time.time()).isoformat(timespec="seconds"),
        "version": VERSION,
        "mode": mode_label,
        "cycle_duration_s": round(cycle_duration, 3) if cycle_duration is not None else "",
        "cycle_late": int(cycle_duration is not None and cycle_duration > BOUCLE_S),
        "ramp_turn": allocation.ramp_turn or "",
        "constrained": int(allocation.constrained),
        "reason": allocation.reason,
        "fallback": ",".join(allocation.fallback),
        "tag_a": states["A"].last_tag or "",
        "tag_b": states["B"].last_tag or "",
    }
    for index, name in enumerate(("intro_l1", "intro_l2", "intro_l3")):
        row[name] = round(measurements.intro[index], 3) if measurements.intro_valid else None
    for prefix, values in (("appt_a", measurements.appt_a), ("appt_b", measurements.appt_b)):
        for index, value in enumerate(values):
            row["%s_l%d" % (prefix, index + 1)] = round(value, 3) if measurements.ctrl_valid else None
    for name in ("A", "B"):
        state = states[name]
        row["health_" + name.lower()] = SIMULATION_HEALTH if simulation else state.health.state(now)
        row["car_" + name.lower()] = state.car_state
        currents = state.currents if state.current_valid else [0.0, 0.0, 0.0]
        for index, value in enumerate(currents):
            row["current_%s_l%d" % (name.lower(), index + 1)] = round(value, 3)
        row["set_%s_ph" % name.lower()] = state.setpoint.phases
        row["set_%s_amp" % name.lower()] = state.setpoint.amp
        row["set_%s_off" % name.lower()] = int(state.setpoint.off)
        target = allocation.setpoints[name]
        row["target_%s_ph" % name.lower()] = target.phases
        row["target_%s_amp" % name.lower()] = target.amp
        row["target_%s_off" % name.lower()] = int(target.off)
    row["health_se"] = SIMULATION_HEALTH if simulation else (health_se.state(now) if health_se else ("HEALTHY" if measurements.intro_valid else "DEGRADED"))
    row["health_ctrl"] = SIMULATION_HEALTH if simulation else (health_ctrl.state(now) if health_ctrl else ("HEALTHY" if measurements.ctrl_valid else "DEGRADED"))
    return row


def start_api_poll(states, name, ip, busy, lock):
    with lock:
        if busy[name]:
            return
        busy[name] = True

    def worker():
        try:
            update_api_status(states[name], ip)
        except Exception as exc:
            states[name].api = {"valid": False, "error": str(exc)}
        finally:
            with lock:
                busy[name] = False

    threading.Thread(target=worker, daemon=True).start()


def main():
    mode_label = "SIMULATION" if MODE_SIMU else "ACTIF"
    logging.info("Démarrage du délestage [%s] version %s", mode_label, VERSION)
    try:
        os.makedirs(TRACE_DIR, exist_ok=True)
        trace = TraceWriter(TRACE_COURANTE)
    except Exception as exc:
        trace = None
        logging.warning("Journal de trace indisponible : %s", exc)
    tag_store = TagStore(TAGS_FILE)
    clients = {
        "se": ModbusTcpClient(IP_SOLAREDGE, port=PORT_SOLAREDGE, timeout=TIMEOUT_MODBUS_S),
        "ctrl": ModbusTcpClient(IP_GOE_CTRL, port=PORT_CTRL, timeout=TIMEOUT_MODBUS_S),
        "A": ModbusTcpClient(IP_WALLBOX_A, port=PORT_WB_A, timeout=TIMEOUT_MODBUS_S),
        "B": ModbusTcpClient(IP_WALLBOX_B, port=PORT_WB_B, timeout=TIMEOUT_MODBUS_S),
    }
    states = {"A": WallboxState("A"), "B": WallboxState("B")}
    for name, state in states.items():
        state.detected_since_boot = wallbox_was_detected(name)
        state.resync = True
    health_se = Health()
    health_ctrl = Health()
    real_sampler = RealNetworkSampler(lambda: {
        "se": ModbusTcpClient(IP_SOLAREDGE, port=PORT_SOLAREDGE, timeout=TIMEOUT_MODBUS_S),
        "ctrl": ModbusTcpClient(IP_GOE_CTRL, port=PORT_CTRL, timeout=TIMEOUT_MODBUS_S),
        "A": ModbusTcpClient(IP_WALLBOX_A, port=PORT_WB_A, timeout=TIMEOUT_MODBUS_S),
        "B": ModbusTcpClient(IP_WALLBOX_B, port=PORT_WB_B, timeout=TIMEOUT_MODBUS_S),
    })
    session_manager = SimulationPackManager(
        state_file=SIMULATION_STATE_FILE,
        pack_path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "simulation_client.py"),
        grace_seconds=SIMULATION_GRACE_S,
    )
    previous_turn = None
    simulation_confirmed = False
    recovery_active = False
    api_busy = {"A": False, "B": False}
    api_lock = threading.Lock()
    next_api_poll = 0.0

    def read_real(read_walls=True, check_coherence=True):
        read_now = time.monotonic()
        intro, intro_ok = read_inverter(clients["se"], health_se, read_now)
        appt_a, appt_b, ctrl_ok = read_controller(clients["ctrl"], health_ctrl, read_now)
        for name in ("A", "B"):
            state = states[name]
            if read_walls:
                idle = not state.car_present and state.mode == NORMAL
                state.health.stale_after = (
                    WALLBOX_IDLE_HEALTH_STALE_S
                    if not state.car_present
                    else WALLBOX_ACTIVE_HEALTH_STALE_S
                )
                full_due = wallbox_needs_full_read(state, read_now)
                poll_interval = WALLBOX_IDLE_CAR_POLL_S if idle else BOUCLE_S
                car_due = (
                    state.last_car_read is None
                    or read_now - state.last_car_read >= poll_interval
                )
                if full_due or car_due:
                    read_wallbox(clients[name], state, read_now, full=full_due)
                elif idle:
                    state.current_valid = False
            update_phase_readiness(state, read_now)
            if read_walls and state.car_state == 1 and state.mode != NORMAL:
                state.mode = NORMAL
                state.resync = True
                logging.info("Borne %s débranchée : retour au mode Normal", name)
        update_voltage_sources(states, clients["ctrl"], clients, ctrl_ok)
        measurements = Measurements(
            intro=intro,
            appt_a=appt_a,
            appt_b=appt_b,
            intro_valid=intro_ok,
            ctrl_valid=ctrl_ok,
        )
        if check_coherence and measurements.intro_valid and measurements.ctrl_valid and not coherent_measurements(measurements, states):
            measurements.ctrl_valid = False
            ctrl_ok = False
        return measurements, intro_ok, ctrl_ok

    def allocate_safe(measurements, now):
        try:
            return allocate(states, measurements, previous_turn, now=now)
        except Exception as exc:
            logging.exception("Erreur interne d'allocation, passage Off : %s", exc)
            return off_allocation(states, "erreur interne : consigne Off")

    try:
        sd_notify("READY=1")
        while True:
            now = time.monotonic()
            wall_now = time.time()
            try:
                session = session_manager.controller_snapshot(wall_now)
            except Exception as exc:
                logging.warning("Session de simulation illisible, reprise sûre : %s", exc)
                session = {"state": "RECOVERY", "payload": {}}
            session_state = session.get("state", "IDLE")
            simulation_session_active = MODE_SIMU or (simulation_confirmed and session_state in ("ACTIVE", "GRACE"))
            if not simulation_session_active:
                real_sampler.stop()
            decision_now = now
            state_now = now
            handled = False
            measurements = None
            allocation = None
            intro_ok = False
            ctrl_ok = False
            mode_label = "SIMULATION" if MODE_SIMU else "ACTIF"

            needs_confirmation = not MODE_SIMU and session_state in ("START_REQUESTED", "ACTIVE") and (
                session_state == "START_REQUESTED" or not simulation_confirmed
            )
            if needs_confirmation:
                handled = True
                measurements = Measurements()
                verified = verify_simulation_wallboxes(clients, states, now)
                payload_ready = simulation_measurements(session.get("payload") or {}).intro_valid
                if all(verified.values()) and payload_ready:
                    try:
                        session_manager.acknowledge_start(session.get("session_id"), wall_now)
                    except Exception as exc:
                        logging.warning("Confirmation de simulation refusée : %s", exc)
                    else:
                        simulation_confirmed = True
                        recovery_active = False
                        logging.info("Simulation confirmée : Off vérifié pour les bornes détectées")
                        session = session_manager.controller_snapshot(wall_now)
                        session_state = session.get("state", "IDLE")
                        handled = False
                if handled:
                    for name in ("A", "B"):
                        states[name].setpoint = off_setpoint(states[name])
                        states[name].resync = True
                    allocation = off_allocation(
                        states,
                        "activation simulation : Off non vérifié" if not all(verified.values()) else "activation simulation : attente des mesures du PC",
                    )

            if not handled and simulation_confirmed and session_state in ("ACTIVE", "GRACE"):
                handled = True
                decision_now = now + session_time_offset(session)
                state_now = decision_now
                payload = session.get("payload") or {}
                base_measurements = simulation_measurements(payload)
                prepare_simulation_states(states, payload, decision_now)
                for name in ("A", "B"):
                    try:
                        process_simulation_nfc(states[name], payload, tag_store, wall_now)
                    except Exception as exc:
                        logging.warning("Scan NFC simulé ignoré sur borne %s : %s", name, exc)
                allocation, measurements = allocate_simulation_cycle(
                    states, base_measurements, payload, decision_now, allocate_safe
                )
                intro_ok = measurements.intro_valid
                ctrl_ok = measurements.ctrl_valid
                mode_label = "SIMULATION"

            if not handled and not MODE_SIMU and session_state in ("RECOVERY", "STOP_REQUESTED"):
                handled = True
                if not recovery_active:
                    recovery_active = True
                    simulation_confirmed = False
                    previous_turn = None
                    for state in states.values():
                        state.control_inhibited = True
                        state.simulated = False
                        state.requested_phase = None
                        state.phase_forbidden_signature = None
                        state.last_full_read = None
                        state.last_car_read = None
                        state.last_nfc_poll = None
                        state.last_nfc_http_poll = None
                        state.pending_auto_tag = None
                        state.pending_auto_since = None
                        clear_phase_cooldown(state)
                        state.mode = NORMAL
                        state.resync = True
                    logging.info("Reprise production : vérification des équipements et des mesures")
                measurements, intro_ok, ctrl_ok = read_real(read_walls=False, check_coherence=False)
                for name in ("A", "B"):
                    recover_wallbox(clients[name], states[name], now)
                if measurements.intro_valid and measurements.ctrl_valid and not coherent_measurements(measurements, states):
                    measurements.ctrl_valid = False
                    ctrl_ok = False
                intro_ok = measurements.intro_valid
                ctrl_ok = measurements.ctrl_valid
                allocation = off_allocation(states, "reprise production : vérification des mesures et des bornes")
                if intro_ok and ctrl_ok:
                    try:
                        session_manager.complete_recovery(wall_now)
                    except Exception as exc:
                        logging.warning("Finalisation de la reprise impossible, nouvelle tentative : %s", exc)
                    else:
                        recovery_active = False
                        logging.info("Reprise production terminée ; bornes non vérifiées restent inhibées")

            if not handled:
                if not MODE_SIMU and now >= next_api_poll:
                    next_api_poll = now + API_POLL_S
                    for name, ip in (("A", IP_WALLBOX_A), ("B", IP_WALLBOX_B)):
                        state = states[name]
                        if state.control_inhibited or (not state.car_present and state.mode == NORMAL):
                            continue
                        start_api_poll(states, name, ip, api_busy, api_lock)
                measurements, intro_ok, ctrl_ok = read_real(read_walls=True)
                for name in ("A", "B"):
                    state = states[name]
                    state.simulated = False
                    if state.control_inhibited:
                        recover_wallbox(clients[name], state, now)
                if measurements.intro_valid and measurements.ctrl_valid and not coherent_measurements(measurements, states):
                    measurements.ctrl_valid = False
                    ctrl_ok = False
                intro_ok = measurements.intro_valid
                ctrl_ok = measurements.ctrl_valid
                update_triphase_forbidden_events(states, measurements, now)
                if not MODE_SIMU:
                    for state in states.values():
                        activate_pending_nfc(state, tag_store, wall_now)
                    poll_nfc(states, clients, tag_store, now, wall_now)
                if session_state in ("IDLE", "READY"):
                    simulation_confirmed = False
                allocation = allocate_safe(measurements, now)
                for name in allocation.fallback:
                    if states[name].mode != NORMAL:
                        logging.info("Borne %s : retour automatique au mode Normal", name)
                    states[name].mode = NORMAL
                    states[name].resync = True
                for name in ("A", "B"):
                    state = states[name]
                    if state.control_inhibited:
                        state.setpoint = off_setpoint(state)
                        continue
                    if state.health.read_offline(now):
                        continue
                    previous = state.setpoint
                    target = allocation.setpoints[name]
                    if send_setpoint(clients[name], state, target, now, state.resync):
                        note_phase_change(state, previous, target, now)
                        state.setpoint = target
                        state.resync = False
                    else:
                        state.setpoint = previous
                        state.resync = True
            simulation_active = mode_label == "SIMULATION" and (
                MODE_SIMU
                or (simulation_confirmed and session_state in ("ACTIVE", "GRACE"))
            )
            if simulation_active:
                try:
                    real_sampler.start()
                except Exception as exc:
                    logging.warning("Démarrage de l'échantillonnage réel impossible : %s", exc)
            if allocation.ramp_turn is not None:
                previous_turn = allocation.ramp_turn
            cycle_duration = time.monotonic() - now
            try:
                real_network = real_sampler.snapshot() if simulation_active else None
                real_energy_data = real_sampler.energy_snapshot() if simulation_active else None
                simulated_network = None
                if simulation_active:
                    simulated_network = network_snapshot(
                        states, state_now, mode_label, health_se, health_ctrl,
                        intro_ok=intro_ok, ctrl_ok=ctrl_ok, simulated=True,
                    )
                published = dashboard_state(
                    states, measurements, allocation, intro_ok, ctrl_ok,
                    state_now, mode_label, health_se, health_ctrl, cycle_duration,
                    real_network=real_network, simulated_network=simulated_network,
                    real_energy_data=real_energy_data,
                )
                atomic_json(STATE_FILE, published)
            except Exception as exc:
                logging.warning("Publication dashboard impossible : %s", exc)
            if trace is not None:
                try:
                    trace.write(trace_row(mode_label, measurements, states, allocation, state_now, health_se, health_ctrl, cycle_duration))
                except Exception as exc:
                    logging.warning("Écriture de trace impossible : %s", exc)
            sd_notify("WATCHDOG=1")
            elapsed = time.monotonic() - now
            if elapsed > BOUCLE_S:
                logging.warning("Cycle de contrôle long : %.2f s pour un budget de %.1f s", elapsed, BOUCLE_S)
            cycle_delay = SIMULATION_BOUCLE_S if mode_label == "SIMULATION" else BOUCLE_S
            delay = cycle_delay - elapsed
            time.sleep(delay if delay > 0.05 else 0.05)
    except KeyboardInterrupt:
        logging.info("Arrêt demandé")
    finally:
        real_sampler.stop()
        for client in clients.values():
            client.close()


if __name__ == "__main__":
    main()
