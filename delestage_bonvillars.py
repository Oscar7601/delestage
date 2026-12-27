#!/usr/bin/env python3
import os, sys, json, time, gzip, glob, socket, struct, logging, threading, collections
from datetime import datetime
from operator import itemgetter
from pymodbus.client import ModbusTcpClient

MODE_SIMU = ("--simu" in sys.argv) or (os.environ.get("DELESTAGE_SIMU") == "1")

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

UNIT_ID_SE = 1
LIMITE_GLOBALE_A, LIMITE_BRANCHE_A, LIMITE_BRANCHE_B = 48.0, 25.0, 25.0
MARGE_SECOURS_SE_A, MAX_CHARGE_A, MIN_CHARGE_A = 8.0, 16, 6
BOUCLE_S, TIMEOUT_MODBUS_S = 2, 0.8
DELAI_HAUSSE_S, DELAI_VERS_1P_S, DELAI_VERS_3P_S = 15, 4, 180
SEUIL_RETOUR_3P_A, MAX_REMONTEES_3P_PAR_HEURE = 8, 4
FENETRE_QUOTA_3P_S, MAX_ERREURS_DEVICE, CYCLES_CONFIRM_MONO = 3600, 3, 3
SEUIL_COURANT_MONO_A = float(MIN_CHARGE_A) - 0.5
INTERVALLE_VERIF_EEPROM_S = 600

REG_CTRL_SENSORS, REG_GOE_CAR_STATE, REG_GOE_AMP_L1 = 1010, 100, 114
REG_GOE_AMP_SET, REG_GOE_AMP_EEPROM = 299, 300
REG_GOE_PHASE_MODE, REG_GOE_FORCE_STATE, REG_SE_METER_I_L1 = 332, 337, 40191

TRACE_SCHEMA_VER = "v2"
TRACE_DIR = "/dev/shm"
TRACE_COURANTE = "/dev/shm/trace_courante.csv"
TRACE_TMP = "/dev/shm/.trace_courante.tmp"
TRACE_ROTATE_TMP = "/dev/shm/.trace_a_compresser.csv"
TRACE_MAX_ARCHIVES = 72
TRACE_FLUSH_CYCLES = 5
TRACE_HEADER = (
    "ts_iso,monotonic_s,dt_s,mode,ok_se,ok_ctrl,ok_a,ok_b,"
    "err_se,err_ctrl,err_wb_a,err_wb_b,act_a,act_b,"
    "tete_l1,tete_l2,tete_l3,p4,p5,p6,p7,p8,p9,"
    "ia1,ia2,ia3,ib1,ib2,ib3,"
    "disp_l1,disp_l2,disp_l3,plaf_a_3p,plaf_a_1p,plaf_b_3p,plaf_b_1p,"
    "mono_a,mono_b,rem_a,rem_b,quota_3p_a,quota_3p_b,"
    "cible_ph_a,cible_amp_a,cible_ph_b,cible_amp_b,"
    "cons_ph_a,cons_amp_a,cons_ph_b,cons_amp_b,"
    "timer_switch_a,timer_hausse_a,timer_switch_b,timer_hausse_b\n"
)

_TRACE_BUF = collections.deque(maxlen=1800)
_TRACE_HEURE = None
_TRACE_COMPTEUR = 0

HISTORIQUE_REMONTEES_3P_A, HISTORIQUE_REMONTEES_3P_B = [], []
DASH_LOGS = collections.deque(maxlen=200)

class _DashLogHandler(logging.Handler):
    def emit(self, record):
        if record.name.startswith("pymodbus"):
            return
        DASH_LOGS.append(self.format(record))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logging.getLogger("pymodbus").setLevel(logging.CRITICAL)
_dh = _DashLogHandler()
_dh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S"))
logging.getLogger().addHandler(_dh)

def _verifier_compatibilite_trace():
    try:
        if os.path.exists(TRACE_COURANTE):
            with open(TRACE_COURANTE, "r", encoding="utf-8", errors="replace") as f:
                entete = f.readline()
            if entete != TRACE_HEADER:
                horodatage = datetime.fromtimestamp(time.time()).strftime("%Y%m%d_%H%M%S")
                archive_ancienne = os.path.join(TRACE_DIR, f"trace_legacy_{horodatage}.csv")
                os.replace(TRACE_COURANTE, archive_ancienne)
                logging.info(f"Ancien schema CSV deplace vers {archive_ancienne}")
    except Exception:
        pass

def _compresser_archive_trace(src_path, tag_heure):
    try:
        dst = os.path.join(TRACE_DIR, f"trace_{TRACE_SCHEMA_VER}_{tag_heure}.csv.gz")
        tmp_gz = os.path.join(TRACE_DIR, f".trace_{TRACE_SCHEMA_VER}_{tag_heure}.tmp.gz")
        with open(src_path, "rb") as fin, gzip.open(tmp_gz, "wb", compresslevel=6) as fout:
            while True:
                bloc = fin.read(65536)
                if not bloc:
                    break
                fout.write(bloc)
        os.chmod(tmp_gz, 0o666)
        os.replace(tmp_gz, dst)
        try:
            os.remove(src_path)
        except Exception:
            pass
        archives = sorted(glob.glob(os.path.join(TRACE_DIR, "trace_*.csv.gz")))
        for ancien in archives[:-TRACE_MAX_ARCHIVES]:
            try:
                os.remove(ancien)
            except Exception:
                pass
    except Exception:
        pass

def _ecrire_trace_courante(lignes):
    with open(TRACE_TMP, "w", encoding="utf-8") as tf:
        tf.write(TRACE_HEADER)
        tf.writelines(lignes)
    os.chmod(TRACE_TMP, 0o666)
    os.replace(TRACE_TMP, TRACE_COURANTE)

def enregistrer_trace_cycle(ligne, force_flush=False):
    global _TRACE_HEURE, _TRACE_COMPTEUR
    try:
        heure_actuelle = datetime.fromtimestamp(time.time()).strftime("%Y%m%d_%H")
        if _TRACE_HEURE is None:
            _TRACE_HEURE = heure_actuelle
        elif heure_actuelle != _TRACE_HEURE:
            ancienne_heure = _TRACE_HEURE
            lignes_archive = list(_TRACE_BUF)
            _TRACE_BUF.clear()
            _TRACE_HEURE = heure_actuelle
            _TRACE_COMPTEUR = 0
            if lignes_archive:
                with open(TRACE_ROTATE_TMP, "w", encoding="utf-8") as rf:
                    rf.write(TRACE_HEADER)
                    rf.writelines(lignes_archive)
                os.chmod(TRACE_ROTATE_TMP, 0o666)
                threading.Thread(
                    target=_compresser_archive_trace,
                    args=(TRACE_ROTATE_TMP, ancienne_heure),
                    daemon=True,
                ).start()
        _TRACE_BUF.append(ligne)
        _TRACE_COMPTEUR += 1
        if force_flush or _TRACE_COMPTEUR >= TRACE_FLUSH_CYCLES:
            _TRACE_COMPTEUR = 0
            _ecrire_trace_courante(list(_TRACE_BUF))
    except Exception:
        pass

def sd_notify(msg):
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr: return
    if addr.startswith("@"): addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(msg.encode("utf-8"), addr)
    except Exception:
        pass

def lire_holding(client, addr, count=1, unit=1):
    if not client.connected and not client.connect(): raise IOError("Holding KO")
    res = client.read_holding_registers(addr, count=count, slave=unit)
    if res.isError(): raise IOError(f"Err Holding @{addr}")
    return res.registers

def lire_input(client, addr, count=1, unit=1):
    if not client.connected and not client.connect(): raise IOError("Input KO")
    res = client.read_input_registers(addr, count=count, slave=unit)
    if res.isError(): raise IOError(f"Err Input @{addr}")
    return res.registers

def ecrire_registre_verifie(client, addr, val, unit=1):
    res = client.write_registers(addr, [int(val)], slave=unit)
    if res.isError(): raise IOError(f"Err Ecriture @{addr}={val}")

def to_int16(val): return val - 65536 if val >= 32768 else val
def to_uint32(hi, lo): return (hi << 16) | lo
def to_float32(hi, lo): return struct.unpack(">f", struct.pack(">HH", hi, lo))[0]

def verifier_eeprom_securite(client, nom):
    try:
        if not client.connected and not client.connect(): return False
        val_actuelle = lire_holding(client, REG_GOE_AMP_EEPROM, count=1, unit=1)[0]
        if val_actuelle != MIN_CHARGE_A:
            ecrire_registre_verifie(client, REG_GOE_AMP_EEPROM, MIN_CHARGE_A, unit=1)
            logging.info(f"EEPROM reg 300 verrouillee a {MIN_CHARGE_A} A sur {nom}")
        return True
    except Exception as e:
        client.close()
        logging.warning(f"Verification EEPROM differee sur {nom} : {e}")
        return False

def envoyer_ordre_borne(client, phases, amp, dernier_etat):
    if not client.connected and not client.connect(): raise IOError("Borne KO")
    if amp < MIN_CHARGE_A:
        cible = (phases, 0, 1)
        if cible != dernier_etat: ecrire_registre_verifie(client, REG_GOE_FORCE_STATE, 1, unit=1)
        return cible
    amp_ok = max(MIN_CHARGE_A, min(int(amp), MAX_CHARGE_A))
    cible = (phases, amp_ok, 0)
    if dernier_etat is None or cible != dernier_etat:
        ecrire_registre_verifie(client, REG_GOE_PHASE_MODE, 2 if phases == 3 else 1, unit=1)
        ecrire_registre_verifie(client, REG_GOE_AMP_SET, amp_ok, unit=1)
        ecrire_registre_verifie(client, REG_GOE_FORCE_STATE, 0, unit=1)
    return cible

def publier_etat_dashboard(etat):
    try:
        tmp = "/dev/shm/.etat_temps_reel.tmp"
        with open(tmp, "w", encoding="utf-8") as jf: json.dump(etat, jf)
        os.chmod(tmp, 0o666)
        os.replace(tmp, "/dev/shm/etat_temps_reel.json")
    except Exception: pass

def calculer_allocation(act_a, act_b, plaf_a_3p, plaf_b_3p, plaf_a_1p, plaf_b_1p, disp_l1, disp_l2, disp_l3, cur_ph_a, cur_ph_b, mono_a, mono_b, rem_a, rem_b):
    bud_3p, bud_a_1p, bud_b_1p = min(disp_l1, disp_l2, disp_l3), disp_l2, disp_l3
    seuil_a = MIN_CHARGE_A if cur_ph_a == 3 else SEUIL_RETOUR_3P_A
    seuil_b = MIN_CHARGE_A if cur_ph_b == 3 else SEUIL_RETOUR_3P_A
    if not act_a and not act_b: return 3, MIN_CHARGE_A, 3, MIN_CHARGE_A
    if act_a and not act_b:
        if not mono_a and min(plaf_a_3p, bud_3p) >= seuil_a and (cur_ph_a == 3 or rem_a): return 3, min(plaf_a_3p, bud_3p), 3, MIN_CHARGE_A
        if min(plaf_a_1p, bud_a_1p) >= MIN_CHARGE_A: return 1, min(plaf_a_1p, bud_a_1p), 3, MIN_CHARGE_A
        return 1, 0, 3, MIN_CHARGE_A
    if act_b and not act_a:
        if not mono_b and min(plaf_b_3p, bud_3p) >= seuil_b and (cur_ph_b == 3 or rem_b): return 3, MIN_CHARGE_A, 3, min(plaf_b_3p, bud_3p)
        if min(plaf_b_1p, bud_b_1p) >= MIN_CHARGE_A: return 3, MIN_CHARGE_A, 1, min(plaf_b_1p, bud_b_1p)
        return 3, MIN_CHARGE_A, 1, 0
    seuil_duo = max(seuil_a, seuil_b)
    if (not mono_a and not mono_b and plaf_a_3p >= seuil_a and plaf_b_3p >= seuil_b and bud_3p >= (seuil_a + seuil_b) and (cur_ph_a == 3 or rem_a) and (cur_ph_b == 3 or rem_b)):
        a_3p = min(plaf_a_3p, (bud_3p + 1) // 2)
        b_3p = min(plaf_b_3p, bud_3p - a_3p)
        if b_3p < (bud_3p // 2): a_3p = min(plaf_a_3p, bud_3p - b_3p)
        if a_3p >= seuil_duo and b_3p >= seuil_duo: return 3, a_3p, 3, b_3p
    if (mono_a or plaf_a_3p < seuil_a or (cur_ph_a == 1 and not rem_a)) and not mono_b and plaf_a_1p >= MIN_CHARGE_A and plaf_b_3p >= seuil_b:
        b_3p = min(plaf_b_3p, disp_l1, disp_l3, disp_l2 - MIN_CHARGE_A)
        if b_3p >= seuil_b and (cur_ph_b == 3 or rem_b) and min(plaf_a_1p, disp_l2 - b_3p) >= MIN_CHARGE_A: return 1, min(plaf_a_1p, disp_l2 - b_3p), 3, b_3p
    if (mono_b or plaf_b_3p < seuil_b or (cur_ph_b == 1 and not rem_b)) and not mono_a and plaf_b_1p >= MIN_CHARGE_A and plaf_a_3p >= seuil_a:
        a_3p = min(plaf_a_3p, disp_l1, disp_l2, disp_l3 - MIN_CHARGE_A)
        if a_3p >= seuil_a and (cur_ph_a == 3 or rem_a) and min(plaf_b_1p, disp_l3 - a_3p) >= MIN_CHARGE_A: return 3, a_3p, 1, min(plaf_b_1p, disp_l3 - a_3p)
    a_1p = min(plaf_a_1p, bud_a_1p) if plaf_a_1p >= MIN_CHARGE_A else 0
    b_1p = min(plaf_b_1p, bud_b_1p) if plaf_b_1p >= MIN_CHARGE_A else 0
    if a_1p >= MIN_CHARGE_A and b_1p >= MIN_CHARGE_A: return 1, a_1p, 1, b_1p
    if a_1p >= MIN_CHARGE_A: return 1, a_1p, 1, 0
    if b_1p >= MIN_CHARGE_A: return 1, 0, 1, b_1p
    return 1, 0, 1, 0

def main():
    global HISTORIQUE_REMONTEES_3P_A, HISTORIQUE_REMONTEES_3P_B
    _verifier_compatibilite_trace()
    mode_label = "MODE SIMULATION" if MODE_SIMU else "ACTIF"
    logging.info(f"Demarrage delestage Bonvillars [{mode_label}] (schema {TRACE_SCHEMA_VER})...")
    ctrl = ModbusTcpClient(IP_GOE_CTRL, port=PORT_CTRL, timeout=TIMEOUT_MODBUS_S)
    wb_a = ModbusTcpClient(IP_WALLBOX_A, port=PORT_WB_A, timeout=TIMEOUT_MODBUS_S)
    wb_b = ModbusTcpClient(IP_WALLBOX_B, port=PORT_WB_B, timeout=TIMEOUT_MODBUS_S)
    se = ModbusTcpClient(IP_SOLAREDGE, port=PORT_SOLAREDGE, timeout=TIMEOUT_MODBUS_S)
    cur_ph_a, cur_amp_a, cur_ph_b, cur_amp_b = 3, MIN_CHARGE_A, 3, MIN_CHARGE_A
    dernier_etat_a = dernier_etat_b = None
    dernier_check_eeprom_a = dernier_check_eeprom_b = 0.0
    timer_hausse_a = timer_hausse_b = timer_switch_a = timer_switch_b = 0.0
    compteur_mono_a = compteur_mono_b = 0
    HISTORIQUE_REMONTEES_3P_A, HISTORIQUE_REMONTEES_3P_B = [], []
    p1 = p2 = p3 = None
    p4 = p5 = p6 = p7 = p8 = p9 = 0.0
    act_a = act_b = False
    ia1 = ia2 = ia3 = ib1 = ib2 = ib3 = 0.0
    err_se = err_ctrl = err_wb_a = err_wb_b = 0
    derniere_consigne_trace = None
    dernier_maintenant = time.monotonic() - BOUCLE_S
    sd_notify("READY=1")
    while True:
        maintenant = time.monotonic()
        dt_brut = max(0.0, maintenant - dernier_maintenant)
        dt = dt_brut if MODE_SIMU else min(dt_brut, float(BOUCLE_S))
        dernier_maintenant = maintenant
        if (maintenant - dernier_check_eeprom_a) >= INTERVALLE_VERIF_EEPROM_S and verifier_eeprom_securite(wb_a, "Borne A"): dernier_check_eeprom_a = maintenant
        if (maintenant - dernier_check_eeprom_b) >= INTERVALLE_VERIF_EEPROM_S and verifier_eeprom_securite(wb_b, "Borne B"): dernier_check_eeprom_b = maintenant
        try:
            ra, rb, rc, rsf = itemgetter(0, 1, 2, 3)(lire_holding(se, REG_SE_METER_I_L1, count=4, unit=UNIT_ID_SE))
            fact = 10 ** to_int16(rsf)
            p1, p2, p3 = max(0.0, to_int16(ra)*fact), max(0.0, to_int16(rb)*fact), max(0.0, to_int16(rc)*fact)
            err_se = 0
        except Exception as e:
            se.close(); err_se += 1
            if err_se == MAX_ERREURS_DEVICE: logging.warning(f"SolarEdge HS ({e})")
        try:
            r0,r1,r2,r3,r4,r5,r6,r7,r8,r9,r10,r11 = itemgetter(*range(12))(lire_input(ctrl, REG_CTRL_SENSORS, count=12))
            p4, p5, p6, p7, p8, p9 = abs(to_float32(r0,r1)), abs(to_float32(r2,r3)), abs(to_float32(r4,r5)), abs(to_float32(r6,r7)), abs(to_float32(r8,r9)), abs(to_float32(r10,r11))
            err_ctrl = 0
        except Exception as e:
            ctrl.close(); err_ctrl += 1
            if err_ctrl == MAX_ERREURS_DEVICE: logging.error(f"go-e Controller HS ({e})")
        try:
            act_a = lire_input(wb_a, REG_GOE_CAR_STATE, count=1)[0] in (2, 3)
            a0,a1,a2,a3,a4,a5 = itemgetter(0,1,2,3,4,5)(lire_input(wb_a, REG_GOE_AMP_L1, count=6))
            ia1, ia2, ia3, err_wb_a = to_uint32(a4,a5)/10.0, to_uint32(a0,a1)/10.0, to_uint32(a2,a3)/10.0, 0
        except Exception as e:
            wb_a.close(); err_wb_a += 1
            if err_wb_a >= MAX_ERREURS_DEVICE:
                act_a = False; ia1 = ia2 = ia3 = 0.0
                if err_wb_a == MAX_ERREURS_DEVICE: logging.warning(f"Borne A HS ({e}) -> Repli EEPROM")
        try:
            act_b = lire_input(wb_b, REG_GOE_CAR_STATE, count=1)[0] in (2, 3)
            b0,b1,b2,b3,b4,b5 = itemgetter(0,1,2,3,4,5)(lire_input(wb_b, REG_GOE_AMP_L1, count=6))
            ib1, ib2, ib3, err_wb_b = to_uint32(b2,b3)/10.0, to_uint32(b4,b5)/10.0, to_uint32(b0,b1)/10.0, 0
        except Exception as e:
            wb_b.close(); err_wb_b += 1
            if err_wb_b >= MAX_ERREURS_DEVICE:
                act_b = False; ib1 = ib2 = ib3 = 0.0
                if err_wb_b == MAX_ERREURS_DEVICE: logging.warning(f"Borne B HS ({e}) -> Repli EEPROM")
        disp_l1 = disp_l2 = disp_l3 = 0
        plaf_a_3p = plaf_a_1p = plaf_b_3p = plaf_b_1p = 0
        n_ph_a, n_amp_a, n_ph_b, n_amp_b = cur_ph_a, cur_amp_a, cur_ph_b, cur_amp_b
        rem_a = rem_b = True
        if err_ctrl >= MAX_ERREURS_DEVICE:
            cur_ph_a, cur_amp_a, cur_ph_b, cur_amp_b, tete_l1, tete_l2, tete_l3 = 1, MIN_CHARGE_A, 1, MIN_CHARGE_A, 0.0, 0.0, 0.0
            n_ph_a, n_amp_a, n_ph_b, n_amp_b = cur_ph_a, cur_amp_a, cur_ph_b, cur_amp_b
        else:
            tete_l1, tete_l2, tete_l3 = (p4+p7+MARGE_SECOURS_SE_A, p5+p8+MARGE_SECOURS_SE_A, p6+p9+MARGE_SECOURS_SE_A) if (p1 is None or err_se >= MAX_ERREURS_DEVICE) else (p1, p2, p3)
            if not act_a:
                compteur_mono_a = 0
                cur_amp_a = MIN_CHARGE_A
                timer_switch_a = 0.0
                timer_hausse_a = 0.0
            else:
                pa_etabli = sum(1 for i in (ia1, ia2, ia3) if i >= SEUIL_COURANT_MONO_A)
                pa_actif = sum(1 for i in (ia1, ia2, ia3) if i > 2.5)
                pn = sum(1 for i in (ia1, ia2, ia3) if i < 0.5)
                if pa_actif >= 2:
                    compteur_mono_a = 0
                elif cur_ph_a == 3 and cur_amp_a >= MIN_CHARGE_A and pa_etabli == 1 and pn == 2:
                    compteur_mono_a = min(CYCLES_CONFIRM_MONO, compteur_mono_a + 1)
            if not act_b:
                compteur_mono_b = 0
                cur_amp_b = MIN_CHARGE_A
                timer_switch_b = 0.0
                timer_hausse_b = 0.0
            else:
                pb_etabli = sum(1 for i in (ib1, ib2, ib3) if i >= SEUIL_COURANT_MONO_A)
                pb_actif = sum(1 for i in (ib1, ib2, ib3) if i > 2.5)
                pnb = sum(1 for i in (ib1, ib2, ib3) if i < 0.5)
                if pb_actif >= 2:
                    compteur_mono_b = 0
                elif cur_ph_b == 3 and cur_amp_b >= MIN_CHARGE_A and pb_etabli == 1 and pnb == 2:
                    compteur_mono_b = min(CYCLES_CONFIRM_MONO, compteur_mono_b + 1)
            ha1, ha2, ha3, hb1, hb2, hb3 = max(0.0, p4-ia1), max(0.0, p5-ia2), max(0.0, p6-ia3), max(0.0, p7-ib1), max(0.0, p8-ib2), max(0.0, p9-ib3)
            plaf_a_3p, plaf_b_3p = int(max(0, min(MAX_CHARGE_A, LIMITE_BRANCHE_A - max(ha1,ha2,ha3)))), int(max(0, min(MAX_CHARGE_A, LIMITE_BRANCHE_B - max(hb1,hb2,hb3))))
            plaf_a_1p, plaf_b_1p = int(max(0, min(MAX_CHARGE_A, LIMITE_BRANCHE_A - ha2))), int(max(0, min(MAX_CHARGE_A, LIMITE_BRANCHE_B - hb3)))
            disp_l1, disp_l2, disp_l3 = int(LIMITE_GLOBALE_A - max(0.0, tete_l1-(ia1+ib1))), int(LIMITE_GLOBALE_A - max(0.0, tete_l2-(ia2+ib2))), int(LIMITE_GLOBALE_A - max(0.0, tete_l3-(ia3+ib3)))
            HISTORIQUE_REMONTEES_3P_A = [t for t in HISTORIQUE_REMONTEES_3P_A if (maintenant - t) < FENETRE_QUOTA_3P_S]
            HISTORIQUE_REMONTEES_3P_B = [t for t in HISTORIQUE_REMONTEES_3P_B if (maintenant - t) < FENETRE_QUOTA_3P_S]
            rem_a = len(HISTORIQUE_REMONTEES_3P_A) < MAX_REMONTEES_3P_PAR_HEURE
            rem_b = len(HISTORIQUE_REMONTEES_3P_B) < MAX_REMONTEES_3P_PAR_HEURE
            n_ph_a, n_amp_a, n_ph_b, n_amp_b = calculer_allocation(act_a, act_b, plaf_a_3p, plaf_b_3p, plaf_a_1p, plaf_b_1p, disp_l1, disp_l2, disp_l3, cur_ph_a, cur_ph_b, compteur_mono_a >= CYCLES_CONFIRM_MONO, compteur_mono_b >= CYCLES_CONFIRM_MONO, rem_a, rem_b)
            max_imm_a = min(plaf_a_3p, min(disp_l1,disp_l2,disp_l3)) if cur_ph_a == 3 else min(plaf_a_1p, disp_l2)
            max_imm_b = min(plaf_b_3p, min(disp_l1,disp_l2,disp_l3)) if cur_ph_b == 3 else min(plaf_b_1p, disp_l3)
            if cur_amp_a > max_imm_a: cur_amp_a = max(0, max_imm_a) if cur_ph_a == 1 else max(MIN_CHARGE_A, max_imm_a)
            if cur_amp_b > max_imm_b: cur_amp_b = max(0, max_imm_b) if cur_ph_b == 1 else max(MIN_CHARGE_A, max_imm_b)
            for tag, est_act, n_ph, n_amp, c_ph, c_amp, t_sw, t_ha, hist, max_imm_1p, marge_3p in (
                ("A", act_a, n_ph_a, n_amp_a, cur_ph_a, cur_amp_a, timer_switch_a, timer_hausse_a, HISTORIQUE_REMONTEES_3P_A, max(0, min(plaf_a_1p, disp_l2)), min(plaf_a_3p, disp_l1, disp_l2, disp_l3)),
                ("B", act_b, n_ph_b, n_amp_b, cur_ph_b, cur_amp_b, timer_switch_b, timer_hausse_b, HISTORIQUE_REMONTEES_3P_B, max(0, min(plaf_b_1p, disp_l3)), min(plaf_b_3p, disp_l1, disp_l2, disp_l3)),
            ):
                if not est_act:
                    c_amp, t_sw, t_ha = MIN_CHARGE_A, 0.0, 0.0
                elif n_ph != c_ph:
                    t_sw += dt
                    seuil_sw = DELAI_VERS_3P_S if n_ph > c_ph else DELAI_VERS_1P_S
                    if t_sw >= seuil_sw:
                        if n_ph == 3 and min(n_amp, marge_3p) < SEUIL_RETOUR_3P_A:
                            t_sw = 0.0
                        else:
                            c_ph, c_amp, t_sw, t_ha = n_ph, n_amp, 0.0, 0.0
                            if n_ph == 3:
                                hist.append(maintenant)
                                logging.info(f"Borne {tag} -> Remontee 3P/{c_amp}A")
                            else:
                                logging.warning(f"Borne {tag} -> Passage 1P/{c_amp}A")
                    elif c_ph == 1 and n_ph == 3:
                        cible_1p_attente = int(max_imm_1p) if max_imm_1p >= MIN_CHARGE_A else 0
                        if cible_1p_attente < c_amp:
                            c_amp, t_ha = cible_1p_attente, 0.0
                            logging.warning(f"Borne {tag} -> Delestage 1P/{c_amp}A")
                        elif cible_1p_attente > c_amp:
                            t_ha += dt
                            if t_ha >= DELAI_HAUSSE_S:
                                c_amp, t_ha = cible_1p_attente, 0.0
                                logging.info(f"Borne {tag} -> Hausse 1P/{c_amp}A (attente 3P)")
                        else:
                            t_ha = 0.0
                else:
                    t_sw = 0.0
                    if n_amp < c_amp:
                        c_amp, t_ha = n_amp, 0.0
                        logging.warning(f"Borne {tag} -> Delestage {c_ph}P/{c_amp}A")
                    elif n_amp > c_amp:
                        t_ha += dt
                        if t_ha >= DELAI_HAUSSE_S:
                            c_amp, t_ha = n_amp, 0.0
                            logging.info(f"Borne {tag} -> Hausse {c_ph}P/{c_amp}A")
                    else:
                        t_ha = 0.0
                if tag == "A": cur_ph_a, cur_amp_a, timer_switch_a, timer_hausse_a = c_ph, c_amp, t_sw, t_ha
                else: cur_ph_b, cur_amp_b, timer_switch_b, timer_hausse_b = c_ph, c_amp, t_sw, t_ha
        amp_a_cmd, amp_b_cmd = (cur_amp_a if act_a else MIN_CHARGE_A), (cur_amp_b if act_b else MIN_CHARGE_A)
        try: dernier_etat_a = envoyer_ordre_borne(wb_a, cur_ph_a, amp_a_cmd, dernier_etat_a) if err_wb_a < MAX_ERREURS_DEVICE else None
        except Exception: wb_a.close(); dernier_etat_a = None
        try: dernier_etat_b = envoyer_ordre_borne(wb_b, cur_ph_b, amp_b_cmd, dernier_etat_b) if err_wb_b < MAX_ERREURS_DEVICE else None
        except Exception: wb_b.close(); dernier_etat_b = None
        consigne_courante = (int(cur_ph_a), int(amp_a_cmd), int(cur_ph_b), int(amp_b_cmd))
        changement_consigne = (derniere_consigne_trace is None) or (consigne_courante != derniere_consigne_trace)
        derniere_consigne_trace = consigne_courante
        ts_iso = datetime.fromtimestamp(time.time()).isoformat(timespec="seconds")
        ligne_csv = (
            f"{ts_iso},{maintenant:.1f},{dt:.1f},{mode_label},"
            f"{int(err_se < MAX_ERREURS_DEVICE)},{int(err_ctrl < MAX_ERREURS_DEVICE)},"
            f"{int(err_wb_a < MAX_ERREURS_DEVICE)},{int(err_wb_b < MAX_ERREURS_DEVICE)},"
            f"{int(err_se)},{int(err_ctrl)},{int(err_wb_a)},{int(err_wb_b)},"
            f"{int(act_a)},{int(act_b)},"
            f"{tete_l1:.2f},{tete_l2:.2f},{tete_l3:.2f},"
            f"{p4:.2f},{p5:.2f},{p6:.2f},{p7:.2f},{p8:.2f},{p9:.2f},"
            f"{ia1:.2f},{ia2:.2f},{ia3:.2f},{ib1:.2f},{ib2:.2f},{ib3:.2f},"
            f"{disp_l1},{disp_l2},{disp_l3},"
            f"{plaf_a_3p},{plaf_a_1p},{plaf_b_3p},{plaf_b_1p},"
            f"{int(compteur_mono_a >= CYCLES_CONFIRM_MONO)},{int(compteur_mono_b >= CYCLES_CONFIRM_MONO)},"
            f"{int(rem_a)},{int(rem_b)},{len(HISTORIQUE_REMONTEES_3P_A)},{len(HISTORIQUE_REMONTEES_3P_B)},"
            f"{int(n_ph_a)},{int(n_amp_a)},{int(n_ph_b)},{int(n_amp_b)},"
            f"{int(cur_ph_a)},{int(amp_a_cmd)},{int(cur_ph_b)},{int(amp_b_cmd)},"
            f"{int(round(timer_switch_a))},{int(round(timer_hausse_a))},{int(round(timer_switch_b))},{int(round(timer_hausse_b))}\n"
        )
        enregistrer_trace_cycle(ligne_csv, force_flush=changement_consigne)
        publier_etat_dashboard({"mode": mode_label, "intro_l1": round(tete_l1,1), "intro_l2": round(tete_l2,1), "intro_l3": round(tete_l3,1), "appt_a": [round(p4,1),round(p5,1),round(p6,1)], "appt_b": [round(p7,1),round(p8,1),round(p9,1)], "cons_a_ph": int(cur_ph_a), "cons_a_amp": int(amp_a_cmd), "reel_a_amp": round(max(ia1,ia2,ia3),1), "reel_a_kw": round(((ia1+ia2+ia3)*230.0)/1000.0,2), "cons_b_ph": int(cur_ph_b), "cons_b_amp": int(amp_b_cmd), "reel_b_amp": round(max(ib1,ib2,ib3),1), "reel_b_kw": round(((ib1+ib2+ib3)*230.0)/1000.0,2), "ok_se": err_se < MAX_ERREURS_DEVICE, "ok_ctrl": err_ctrl < MAX_ERREURS_DEVICE, "ok_a": err_wb_a < MAX_ERREURS_DEVICE, "ok_b": err_wb_b < MAX_ERREURS_DEVICE, "logs": list(DASH_LOGS)})
        sd_notify("WATCHDOG=1")
        time.sleep(BOUCLE_S)

if __name__ == "__main__":
    main()
