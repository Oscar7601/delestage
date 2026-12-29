#!/usr/bin/env python3
import collections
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
    VERSION,
    Allocation,
    Measurements,
    Setpoint,
    WallboxState,
    allocate,
    finite_vector,
    off_setpoint,
)
from tag_store import TagStore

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
TIMEOUT_MODBUS_S = 1.0
TIMEOUT_HTTP_S = 1.5
API_POLL_S = 10.0
PHASE_SWITCH_DELAY_S = 180.0
REG_CTRL_SENSORS = 1010
REG_GOE_CAR_STATE = 100
REG_GOE_AMP_L1 = 114
REG_GOE_RFID_CARD = 327
REG_GOE_AMP_SET = 299
REG_GOE_AMP_EEPROM = 300
REG_GOE_PHASE_MODE = 332
REG_GOE_FORCE_STATE = 337
REG_SE_METER_I_L1 = 40191
FORCE_OFF = 1
FORCE_ON = 2

TRACE_DIR = os.environ.get("DELESTAGE_TRACE_DIR", "/dev/shm")
TRACE_COURANTE = os.path.join(TRACE_DIR, "trace_courante.csv")
STATE_FILE = os.environ.get("DELESTAGE_STATE", "/dev/shm/etat_temps_reel.json")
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


def read_inverter(client, health, now):
    try:
        values = lire_holding(client, REG_SE_METER_I_L1, count=4)
        factor = 10.0 ** to_int16(values[3])
        currents = finite_vector([to_int16(value) * factor for value in values[:3]], signed=True)
        health.read_ok(now)
        return currents, True
    except Exception as exc:
        health.read_error(exc)
        client.close()
        logging.warning("Onduleur indisponible : %s", exc)
        return [0.0, 0.0, 0.0], False


def read_controller(client, health, now):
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
        logging.warning("go-e Controller indisponible : %s", exc)
        return [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], False


def read_wallbox(client, state, now):
    was_healthy = state.health.state(now) == HEALTHY
    try:
        car_state = lire_input(client, REG_GOE_CAR_STATE, count=1)[0]
        raw_currents = lire_input(client, REG_GOE_AMP_L1, count=6)
        currents = [
            to_uint32(raw_currents[0], raw_currents[1]) / 10.0,
            to_uint32(raw_currents[2], raw_currents[3]) / 10.0,
            to_uint32(raw_currents[4], raw_currents[5]) / 10.0,
        ]
        currents = finite_vector(currents)
        holding = {
            REG_GOE_AMP_SET: lire_holding(client, REG_GOE_AMP_SET, count=1)[0],
            REG_GOE_AMP_EEPROM: lire_holding(client, REG_GOE_AMP_EEPROM, count=1)[0],
            REG_GOE_PHASE_MODE: lire_holding(client, REG_GOE_PHASE_MODE, count=1)[0],
            REG_GOE_FORCE_STATE: lire_holding(client, REG_GOE_FORCE_STATE, count=1)[0],
        }
        rfid_registers = lire_input(client, REG_GOE_RFID_CARD, count=5)
        rfid = b"".join(struct.pack(">H", value) for value in rfid_registers).hex()
        if state.current_valid:
            state.last_currents = list(state.currents)
            state.last_currents_valid = True
        state.currents = currents
        state.current_valid = True
        state.car_state = int(car_state)
        state.actual = dict(holding)
        state.actual["rfid"] = rfid
        state.health.read_ok(now)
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
        logging.warning("Borne %s illisible : %s", state.name, exc)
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
    http_ok, data = http_status(ip)
    if http_ok:
        state.api = api_status(data)
    else:
        state.api = {"valid": False, "error": data.get("error", "API indisponible")}


def process_nfc(state, ip, tag_store, now, wall_now=None):
    http_ok, lrr = http_lrr(ip)
    if http_ok:
        state.actual["lrr"] = lrr
    rfid = state.actual.get("rfid")
    previous_rfid = state.last_rfid
    previous_lrr = state.last_lrr
    if not state.nfc_initialized:
        state.last_rfid = rfid
        state.last_lrr = lrr if http_ok else previous_lrr
        state.nfc_initialized = True
        return
    lrr_event = (
        previous_lrr is not None and lrr is not None and previous_lrr != lrr
    )
    rfid_event = bool(rfid and previous_rfid and rfid != previous_rfid)
    state.last_rfid = rfid
    if http_ok:
        state.last_lrr = lrr
    if not (lrr_event or rfid_event) or not rfid or set(rfid) == {"0"}:
        return
    item = tag_store.find(rfid)
    if item is None:
        logging.info("Tag NFC non enregistré ignoré sur borne %s", state.name)
        return
    state.last_tag = rfid
    state.last_tag_scan = time.time() if wall_now is None else wall_now
    tag_store.touch(rfid, state.last_tag_scan, wallbox=state.name)
    if not state.car_present:
        logging.info("Tag %s sur borne %s ignoré : aucune voiture connectée", rfid, state.name)
        return
    if state.mode != AUTOCONSOMMATION:
        state.mode = AUTOCONSOMMATION
        state.resync = True
        logging.info("Autoconsommation activée sur borne %s par tag %s", state.name, rfid)


def update_phase_readiness(state, now):
    if state.mono_since is not None and now - state.mono_since >= PHASE_SWITCH_DELAY_S:
        state.phase_switch_ready = True
        state.mono_since = None


def note_phase_change(state, previous, target, now):
    if previous.off and target.off:
        return
    if previous.phases == target.phases and not previous.off == target.off:
        if target.off:
            return
    if previous.phases != target.phases or (previous.off != target.off and not target.off):
        state.phase_switch_ready = False
        state.mono_since = now


def send_setpoint(client, state, target, now, resync=False):
    if state.health.read_offline(now):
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
            if resync or state.last_written is None or state.last_written[0] != target.phases or actual.get(REG_GOE_PHASE_MODE) != desired_phase:
                ecrire_registre(client, REG_GOE_PHASE_MODE, desired_phase)
            if resync or state.last_written is None or state.last_written[1] != target.amp or actual.get(REG_GOE_AMP_SET) != target.amp:
                ecrire_registre(client, REG_GOE_AMP_SET, target.amp)
            if resync or state.last_written is None or actual.get(REG_GOE_FORCE_STATE) != FORCE_ON:
                ecrire_registre(client, REG_GOE_FORCE_STATE, FORCE_ON)
            readback = {
                REG_GOE_PHASE_MODE: lire_holding(client, REG_GOE_PHASE_MODE, count=1)[0],
                REG_GOE_AMP_SET: lire_holding(client, REG_GOE_AMP_SET, count=1)[0],
                REG_GOE_FORCE_STATE: lire_holding(client, REG_GOE_FORCE_STATE, count=1)[0],
            }
            expected = (desired_phase, target.amp, FORCE_ON)
            observed = (readback[REG_GOE_PHASE_MODE], readback[REG_GOE_AMP_SET], readback[REG_GOE_FORCE_STATE])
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


def coherent_measurements(measurements, states):
    for name, apartment in (("A", measurements.appt_a), ("B", measurements.appt_b)):
        state = states[name]
        if not state.current_valid:
            continue
        if any(apartment[index] + 2.0 < state.currents[index] for index in range(3)):
            logging.warning("Mesures incohérentes entre borne %s et Controller", name)
            return False
    return True


def dashboard_state(states, measurements, allocation, intro_ok, ctrl_ok, now, mode_label, health_se=None, health_ctrl=None, cycle_duration=None):
    wallboxes = [states[name].as_dict(now) for name in ("A", "B")]
    return {
        "version": VERSION,
        "mode": mode_label,
        "cycle_duration_s": round(cycle_duration, 3) if cycle_duration is not None else None,
        "cycle_budget_s": BOUCLE_S,
        "cycle_late": bool(cycle_duration is not None and cycle_duration > BOUCLE_S),
        "intro_l1": round(measurements.intro[0], 2),
        "intro_l2": round(measurements.intro[1], 2),
        "intro_l3": round(measurements.intro[2], 2),
        "appt_a": [round(value, 2) for value in measurements.appt_a],
        "appt_b": [round(value, 2) for value in measurements.appt_b],
        "cons_a_ph": states["A"].setpoint.phases,
        "cons_a_amp": states["A"].setpoint.amp,
        "cons_b_ph": states["B"].setpoint.phases,
        "cons_b_amp": states["B"].setpoint.amp,
        "reel_a_amp": round(max(states["A"].currents), 2) if states["A"].current_valid else 0.0,
        "reel_b_amp": round(max(states["B"].currents), 2) if states["B"].current_valid else 0.0,
        "reel_a_kw": round(sum(states["A"].currents) * 230.0 / 1000.0, 3) if states["A"].current_valid else 0.0,
        "reel_b_kw": round(sum(states["B"].currents) * 230.0 / 1000.0, 3) if states["B"].current_valid else 0.0,
        "ok_se": bool(intro_ok),
        "ok_ctrl": bool(ctrl_ok),
        "ok_a": bool(states["A"].current_valid and states["A"].health.state(now) != OFFLINE),
        "ok_b": bool(states["B"].current_valid and states["B"].health.state(now) != OFFLINE),
        "wallboxes": wallboxes,
        "health_se": health_se.state(now) if health_se else ("HEALTHY" if intro_ok else "DEGRADED"),
        "health_ctrl": health_ctrl.state(now) if health_ctrl else ("HEALTHY" if ctrl_ok else "DEGRADED"),
        "health_se_detail": health_se.as_dict(now) if health_se else None,
        "health_ctrl_detail": health_ctrl.as_dict(now) if health_ctrl else None,
        "ramp_turn": allocation.ramp_turn,
        "constrained": allocation.constrained,
        "reason": allocation.reason,
        "fallback": allocation.fallback,
        "logs": list(DASH_LOGS),
    }


def trace_row(mode_label, measurements, states, allocation, now, health_se=None, health_ctrl=None, cycle_duration=None):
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
        row[name] = round(measurements.intro[index], 3)
    for prefix, values in (("appt_a", measurements.appt_a), ("appt_b", measurements.appt_b)):
        for index, value in enumerate(values):
            row["%s_l%d" % (prefix, index + 1)] = round(value, 3)
    for name in ("A", "B"):
        state = states[name]
        row["health_" + name.lower()] = state.health.state(now)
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
    row["health_se"] = health_se.state(now) if health_se else ("HEALTHY" if measurements.intro_valid else "DEGRADED")
    row["health_ctrl"] = health_ctrl.state(now) if health_ctrl else ("HEALTHY" if measurements.ctrl_valid else "DEGRADED")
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
    for state in states.values():
        state.resync = True
    health_se = Health()
    health_ctrl = Health()
    previous_turn = None
    api_busy = {"A": False, "B": False}
    api_lock = threading.Lock()
    next_api_poll = 0.0
    try:
        sd_notify("READY=1")
        while True:
            now = time.monotonic()
            if not MODE_SIMU and now >= next_api_poll:
                next_api_poll = now + API_POLL_S
                for name, ip in (("A", IP_WALLBOX_A), ("B", IP_WALLBOX_B)):
                    start_api_poll(states, name, ip, api_busy, api_lock)
            intro, intro_ok = read_inverter(clients["se"], health_se, now)
            appt_a, appt_b, ctrl_ok = read_controller(clients["ctrl"], health_ctrl, now)
            critical_ok = intro_ok and ctrl_ok
            wallboxes_read = critical_ok
            for name in ("A", "B"):
                if critical_ok:
                    read_wallbox(clients[name], states[name], now)
                update_phase_readiness(states[name], now)
                if critical_ok and states[name].car_state == 1 and states[name].mode != NORMAL:
                    states[name].mode = NORMAL
                    states[name].resync = True
                    logging.info("Borne %s débranchée : retour au mode Normal", name)
            measurements = Measurements(
                intro=intro,
                appt_a=appt_a,
                appt_b=appt_b,
                intro_valid=intro_ok,
                ctrl_valid=ctrl_ok,
            )
            if measurements.intro_valid and measurements.ctrl_valid and not coherent_measurements(measurements, states):
                measurements.ctrl_valid = False
                ctrl_ok = False
            critical_ok = measurements.intro_valid and measurements.ctrl_valid
            try:
                allocation = allocate(states, measurements, previous_turn, now=now)
            except Exception as exc:
                logging.exception("Erreur interne d'allocation, passage Off : %s", exc)
                allocation = Allocation(
                    setpoints={"A": off_setpoint(states["A"]), "B": off_setpoint(states["B"])},
                    free_apartment_a=[0.0, 0.0, 0.0],
                    free_apartment_b=[0.0, 0.0, 0.0],
                    free_intro=[0.0, 0.0, 0.0],
                    constrained=True,
                    reason="erreur interne : consigne Off",
                )
            for name in allocation.fallback:
                if states[name].mode != NORMAL:
                    logging.info("Borne %s : retour automatique au mode Normal", name)
                states[name].mode = NORMAL
                states[name].resync = True
            for name in ("A", "B"):
                state = states[name]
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
            if critical_ok:
                for name, ip in (("A", IP_WALLBOX_A), ("B", IP_WALLBOX_B)):
                    if not states[name].current_valid:
                        continue
                    try:
                        process_nfc(states[name], ip, tag_store, now, time.time())
                    except Exception as exc:
                        logging.warning("Traitement NFC borne %s impossible : %s", name, exc)
            if not critical_ok and not wallboxes_read:
                for name in ("A", "B"):
                    read_wallbox(clients[name], states[name], time.monotonic())
            if allocation.ramp_turn is not None:
                previous_turn = allocation.ramp_turn
            cycle_duration = time.monotonic() - now
            try:
                atomic_json(STATE_FILE, dashboard_state(states, measurements, allocation, intro_ok, ctrl_ok, now, mode_label, health_se, health_ctrl, cycle_duration))
            except Exception as exc:
                logging.warning("Publication dashboard impossible : %s", exc)
            if trace is not None:
                try:
                    trace.write(trace_row(mode_label, measurements, states, allocation, now, health_se, health_ctrl, cycle_duration))
                except Exception as exc:
                    logging.warning("Écriture de trace impossible : %s", exc)
            sd_notify("WATCHDOG=1")
            elapsed = time.monotonic() - now
            if elapsed > BOUCLE_S:
                logging.warning("Cycle de contrôle long : %.2f s pour un budget de %.1f s", elapsed, BOUCLE_S)
            delay = BOUCLE_S - elapsed
            time.sleep(delay if delay > 0.05 else 0.05)
    except KeyboardInterrupt:
        logging.info("Arrêt demandé")
    finally:
        for client in clients.values():
            client.close()


if __name__ == "__main__":
    main()
