import socket, threading, time, struct

state = {
    "se_hr": {40191: 0, 40192: 0, 40193: 0, 40194: 65535},
    "ctrl_ir": [0] * 12,
    "wba_hr": {299: 6, 300: 6, 332: 2, 337: 0},
    "wba_ir": {100: 2, 114: 0, 115: 0, 116: 0, 117: 0, 118: 0, 119: 0},
    "wbb_hr": {299: 6, 300: 6, 332: 2, 337: 0},
    "wbb_ir": {100: 2, 114: 0, 115: 0, 116: 0, 117: 0, 118: 0, 119: 0},
}
lock = threading.Lock()

def f32_words(val):
    return struct.unpack(">HH", struct.pack(">f", float(val)))

def u32_words(val):
    v = int(round(val * 10.0))
    return [(v >> 16) & 0xFFFF, v & 0xFFFF]

def handle_client(conn, dev):
    with conn:
        while True:
            hdr = conn.recv(7)
            if len(hdr) < 7:
                break
            tid, pid, length, uid = struct.unpack(">HHHB", hdr)
            pdu = conn.recv(length - 1)
            if not pdu:
                break
            fc = pdu[0]
            with lock:
                if fc in (3, 4):
                    addr, count = struct.unpack(">HH", pdu[1:5])
                    regs = []
                    for a in range(addr, addr + count):
                        if dev == "se":
                            regs.append(state["se_hr"].get(a, 0))
                        elif dev == "ctrl":
                            idx = a - 1010
                            regs.append(state["ctrl_ir"][idx] if 0 <= idx < 12 else 0)
                        elif dev == "wba":
                            src = state["wba_hr"] if fc == 3 else state["wba_ir"]
                            regs.append(src.get(a, 0))
                        elif dev == "wbb":
                            src = state["wbb_hr"] if fc == 3 else state["wbb_ir"]
                            regs.append(src.get(a, 0))
                    resp_pdu = struct.pack(">BB", fc, len(regs) * 2) + b"".join(struct.pack(">H", r) for r in regs)
                elif fc == 16:
                    addr, count, byte_cnt = struct.unpack(">HHB", pdu[1:6])
                    vals = struct.unpack(">" + "H" * count, pdu[6:6 + count * 2])
                    if dev in ("wba", "wbb"):
                        dst = state["wba_hr"] if dev == "wba" else state["wbb_hr"]
                        for i, v in enumerate(vals):
                            dst[addr + i] = v
                    resp_pdu = struct.pack(">BHH", fc, addr, count)
                else:
                    resp_pdu = struct.pack(">BB", fc | 0x80, 1)
            resp = struct.pack(">HHHB", tid, pid, len(resp_pdu) + 1, uid) + resp_pdu
            conn.sendall(resp)

def serve(port, dev):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(5)
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=handle_client, args=(conn, dev), daemon=True).start()

for p, d in [(11502, "se"), (15020, "ctrl"), (15021, "wba"), (15022, "wbb")]:
    threading.Thread(target=serve, args=(p, d), daemon=True).start()

print("Simulateur Modbus TCP actif sur 127.0.0.1 (11502, 15020, 15021, 15022).")
t0 = time.monotonic()
while True:
    dt = time.monotonic() - t0
    if 30 <= dt < 75:
        ha, hb = [22.0, 6.0, 5.0], [18.0, 14.0, 14.0]
    else:
        ha, hb = [4.0, 5.0, 4.0], [6.0, 5.0, 6.0]

    with lock:
        amp_a = state["wba_hr"].get(299, 6)
        ph_a = state["wba_hr"].get(332, 2)
        fs_a = state["wba_hr"].get(337, 0)
        ia = [0.0, 0.0, 0.0] if fs_a == 1 else ([float(amp_a)] * 3 if ph_a == 2 else [0.0, float(amp_a), 0.0])

        amp_b = state["wbb_hr"].get(299, 6)
        ph_b = state["wbb_hr"].get(332, 2)
        fs_b = state["wbb_hr"].get(337, 0)
        ib = [0.0, 0.0, 0.0] if fs_b == 1 else ([float(amp_b)] * 3 if ph_b == 2 else [0.0, 0.0, float(amp_b)])

        wa_regs = u32_words(ia[1]) + u32_words(ia[2]) + u32_words(ia[0])
        wb_regs = u32_words(ib[2]) + u32_words(ib[0]) + u32_words(ib[1])
        for i, v in enumerate(wa_regs):
            state["wba_ir"][114 + i] = v
        for i, v in enumerate(wb_regs):
            state["wbb_ir"][114 + i] = v

        pa = [ha[i] + ia[i] for i in range(3)]
        pb = [hb[i] + ib[i] for i in range(3)]
        state["ctrl_ir"] = list(
            f32_words(pa[0]) + f32_words(pa[1]) + f32_words(pa[2]) +
            f32_words(pb[0]) + f32_words(pb[1]) + f32_words(pb[2])
        )
        for i in range(3):
            state["se_hr"][40191 + i] = int(round((pa[i] + pb[i]) * 10.0))

    time.sleep(0.2)
