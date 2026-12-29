#!/usr/bin/env python3
import json
import os
import socket
import struct
import threading
import time

state = {
    "base_a": [4.0, 5.0, 4.0],
    "base_b": [6.0, 5.0, 6.0],
    "offset": [0.0, 0.0, 0.0],
    "car_a": 2,
    "car_b": 2,
    "rfid_a": "000000000000000000",
    "rfid_b": "000000000000000000",
    "fail": {"se": False, "ctrl": False, "wba": False, "wbb": False},
    "se_hr": {40191: 0, 40192: 0, 40193: 0, 40194: 65535},
    "ctrl_ir": [0] * 12,
    "wba_hr": {299: 6, 300: 6, 332: 2, 337: 0},
    "wba_ir": {100: 2, 327: 0, 328: 0, 329: 0, 330: 0, 331: 0},
    "wbb_hr": {299: 6, 300: 6, 332: 2, 337: 0},
    "wbb_ir": {100: 2, 327: 0, 328: 0, 329: 0, 330: 0, 331: 0},
}
lock = threading.Lock()
SCENARIO_FILE = os.environ.get("DELESTAGE_SIMU_SCENARIO")


def f32_words(value):
    return struct.unpack(">HH", struct.pack(">f", float(value)))


def u32_words(value):
    value = max(0, int(round(value * 10.0)))
    return [(value >> 16) & 0xFFFF, value & 0xFFFF]


def i16_words(value):
    value = int(round(value * 10.0))
    return value & 0xFFFF


def rfid_words(serial):
    raw = bytes.fromhex(serial)
    raw = raw + b"\0" * (10 - len(raw))
    return list(struct.unpack(">5H", raw))


def load_scenario():
    if not SCENARIO_FILE or not os.path.exists(SCENARIO_FILE):
        return
    try:
        with open(SCENARIO_FILE, "r", encoding="utf-8") as handle:
            scenario = json.load(handle)
        for key in ("base_a", "base_b", "offset"):
            if key in scenario:
                values = [float(value) for value in scenario[key]]
                if len(values) == 3:
                    state[key] = values
        for key in ("car_a", "car_b"):
            if key in scenario:
                state[key] = int(scenario[key])
        for key in ("rfid_a", "rfid_b"):
            if key in scenario:
                state[key] = str(scenario[key]).lower()
        for key, value in scenario.get("fail", {}).items():
            if key in state["fail"]:
                state["fail"][key] = bool(value)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return


def wallbox_currents(prefix):
    holding = state[prefix + "_hr"]
    amp = float(holding.get(299, 6))
    phase_mode = int(holding.get(332, 2))
    force = int(holding.get(337, 0))
    if force == 1 or amp < 6:
        return [0.0, 0.0, 0.0]
    if phase_mode == 1:
        phase = 2 if prefix == "wba" else 3
        result = [0.0, 0.0, 0.0]
        result[phase - 1] = min(amp, 16.0)
        return result
    return [min(amp, 16.0)] * 3


def update_device_values():
    load_scenario()
    with lock:
        ia = wallbox_currents("wba")
        ib = wallbox_currents("wbb")
        pa = [state["base_a"][index] + ia[index] for index in range(3)]
        pb = [state["base_b"][index] + ib[index] for index in range(3)]
        intro = [pa[index] + pb[index] + state["offset"][index] for index in range(3)]
        state["ctrl_ir"] = list(
            f32_words(pa[0]) + f32_words(pa[1]) + f32_words(pa[2])
            + f32_words(pb[0]) + f32_words(pb[1]) + f32_words(pb[2])
        )
        for index in range(3):
            state["se_hr"][40191 + index] = i16_words(intro[index])
        for prefix, currents, car, rfid in (
            ("wba", ia, state["car_a"], state["rfid_a"]),
            ("wbb", ib, state["car_b"], state["rfid_b"]),
        ):
            input_registers = state[prefix + "_ir"]
            input_registers[100] = car
            for index, value in enumerate(currents):
                words = u32_words(value)
                input_registers[114 + index * 2] = words[0]
                input_registers[114 + index * 2 + 1] = words[1]
            words = rfid_words(rfid)
            for index, value in enumerate(words):
                input_registers[327 + index] = value


def handle_client(conn, device):
    with conn:
        if state["fail"].get(device, False):
            return
        while True:
            try:
                header = conn.recv(7)
                if len(header) < 7:
                    return
                tid, pid, length, uid = struct.unpack(">HHHB", header)
                pdu = conn.recv(length - 1)
                if len(pdu) < 1:
                    return
                fc = pdu[0]
                with lock:
                    if state["fail"].get(device, False):
                        return
                    if fc in (3, 4):
                        address, count = struct.unpack(">HH", pdu[1:5])
                        registers = []
                        for current in range(address, address + count):
                            if device == "se":
                                registers.append(state["se_hr"].get(current, 0))
                            elif device == "ctrl":
                                index = current - 1010
                                registers.append(state["ctrl_ir"][index] if 0 <= index < 12 else 0)
                            else:
                                prefix = "wba" if device == "wba" else "wbb"
                                source = state[prefix + "_hr"] if fc == 3 else state[prefix + "_ir"]
                                registers.append(source.get(current, 0))
                        response_pdu = struct.pack(">BB", fc, len(registers) * 2) + b"".join(
                            struct.pack(">H", value) for value in registers
                        )
                    elif fc == 16:
                        address, count, byte_count = struct.unpack(">HHB", pdu[1:6])
                        values = struct.unpack(">" + "H" * count, pdu[6:6 + count * 2])
                        if device in ("wba", "wbb"):
                            prefix = "wba" if device == "wba" else "wbb"
                            for index, value in enumerate(values):
                                if address + index in (299, 332, 337):
                                    state[prefix + "_hr"][address + index] = value
                        response_pdu = struct.pack(">BHH", fc, address, count)
                    else:
                        response_pdu = struct.pack(">BB", fc | 0x80, 1)
                response = struct.pack(">HHHB", tid, pid, len(response_pdu) + 1, uid) + response_pdu
                conn.sendall(response)
            except (OSError, struct.error):
                return


def serve(port, device):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))
    server.listen(5)
    while True:
        conn, _ = server.accept()
        threading.Thread(target=handle_client, args=(conn, device), daemon=True).start()


def main():
    for key, value in (
        ("se", os.environ.get("SIMU_FAIL_SE")),
        ("ctrl", os.environ.get("SIMU_FAIL_CTRL")),
        ("wba", os.environ.get("SIMU_FAIL_A")),
        ("wbb", os.environ.get("SIMU_FAIL_B")),
    ):
        if value:
            state["fail"][key] = value == "1"
    for port, device in ((11502, "se"), (15020, "ctrl"), (15021, "wba"), (15022, "wbb")):
        threading.Thread(target=serve, args=(port, device), daemon=True).start()
    print("Simulateur Modbus TCP loopback : 11502, 15020, 15021, 15022")
    while True:
        update_device_values()
        time.sleep(0.2)


if __name__ == "__main__":
    main()
