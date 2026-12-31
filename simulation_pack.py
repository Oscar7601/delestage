import base64
import contextlib
import fcntl
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import tempfile
import threading
import time

import pam_auth


WINDOWS_PACK_FILENAME = "Delestage-Simulation.bat"
SIMULATION_TIME_STEP_S = 60.0


def _windows_launcher(content):
    encoded = base64.b64encode(content).decode("ascii")
    payload = [encoded[index:index + 120] for index in range(0, len(encoded), 120)]
    extract = (
        "powershell -NoProfile -Command "
        "\"$lines=[System.IO.File]::ReadAllLines($env:SRC); "
        "$start=[System.Array]::IndexOf($lines,':PYTHON_BASE64')+1; "
        "$end=[System.Array]::IndexOf($lines,':END_PYTHON_BASE64'); "
        "if ($start -le 0 -or $end -lt $start) { exit 2 }; "
        "$encoded=($lines[$start..($end-1)] -join ''); "
        "[System.IO.File]::WriteAllBytes($env:OUT,[System.Convert]::FromBase64String($encoded))\""
    )
    header = [
        "@echo off",
        "setlocal",
        "set \"SRC=%~f0\"",
        "set \"OUT=%TEMP%\\Delestage-Simulation.pyw\"",
        extract,
        "if errorlevel 1 goto :error",
        "where pyw >nul 2>nul",
        "if not errorlevel 1 goto :run_pyw",
        "where pythonw >nul 2>nul",
        "if not errorlevel 1 goto :run_pythonw",
        "where py >nul 2>nul",
        "if not errorlevel 1 goto :run_py",
        "where python >nul 2>nul",
        "if not errorlevel 1 goto :run_python",
        "goto :error",
        ":run_pyw",
        "start \"\" pyw -3 \"%OUT%\"",
        "exit /b 0",
        ":run_pythonw",
        "start \"\" pythonw \"%OUT%\"",
        "exit /b 0",
        ":run_py",
        "start \"\" py -3 \"%OUT%\"",
        "exit /b 0",
        ":run_python",
        "start \"\" python \"%OUT%\"",
        "exit /b 0",
        ":error",
        "echo Python 3 with Tkinter is required. Install it and run this file again.",
        "pause",
        "exit /b 1",
        ":PYTHON_BASE64",
    ]
    return ("\r\n".join(header + payload + [":END_PYTHON_BASE64", ""])).encode("ascii")


class SessionBusy(Exception):
    pass


class SimulationPackManager:
    def __init__(self, state_file, pack_path, nano_host="192.168.50.1", nano_port=80,
                 authenticator=None, grace_seconds=120, access_seconds=900, image_path=None):
        self.state_file = state_file
        self.pack_path = pack_path
        self.image_path = image_path or os.path.join(os.path.dirname(__file__), "goe_core.png")
        self.nano_host = nano_host
        self.nano_port = int(nano_port)
        self.authenticator = authenticator or pam_auth.authenticate
        self.grace_seconds = float(grace_seconds)
        self.access_seconds = float(access_seconds)
        self._local_lock = threading.RLock()
        self._access_tokens = {}

    @staticmethod
    def _hash(token):
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @staticmethod
    def _now(now=None):
        return time.time() if now is None else float(now)

    def _clean_access_tokens(self, now):
        self._access_tokens = {
            key: expiry for key, expiry in self._access_tokens.items() if expiry > now
        }

    def unlock(self, password, now=None):
        now = self._now(now)
        if not isinstance(password, str) or not password:
            return None
        try:
            if not self.authenticator(password):
                return None
        except Exception:
            return None
        token = secrets.token_urlsafe(32)
        with self._local_lock:
            self._clean_access_tokens(now)
            self._access_tokens[self._hash(token)] = now + self.access_seconds
        return token

    def authorize(self, token, now=None):
        if not isinstance(token, str) or not token:
            return False
        now = self._now(now)
        with self._local_lock:
            self._clean_access_tokens(now)
            expiry = self._access_tokens.get(self._hash(token))
            return expiry is not None and expiry > now

    def _locked(self):
        self._local_lock.acquire()
        handle = None
        try:
            directory = os.path.dirname(os.path.abspath(self.state_file)) or "."
            os.makedirs(directory, exist_ok=True)
            handle = open(self.state_file + ".lock", "a+", encoding="utf-8")
            os.chmod(handle.name, 0o600)
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            return handle
        except Exception:
            if handle is not None:
                handle.close()
            self._local_lock.release()
            raise

    @contextlib.contextmanager
    def _session_lock(self):
        handle = self._locked()
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()
            self._local_lock.release()

    def _read_session(self):
        try:
            with open(self.state_file, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return {"state": "IDLE", "pending": {}, "time_offset": 0.0}
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("État de simulation illisible") from exc
        if not isinstance(data, dict) or not isinstance(data.get("state"), str):
            raise RuntimeError("État de simulation invalide")
        if not isinstance(data.get("pending", {}), dict):
            raise RuntimeError("Jetons de simulation invalides")
        offset = data.get("time_offset", 0.0)
        if isinstance(offset, bool) or not isinstance(offset, (int, float)) or not math.isfinite(float(offset)) or offset < 0:
            raise RuntimeError("Horloge de simulation invalide")
        data["time_offset"] = float(offset)
        return data

    def _write_session(self, data):
        directory = os.path.dirname(os.path.abspath(self.state_file)) or "."
        fd, temporary = tempfile.mkstemp(prefix=".simulation_", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.state_file)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _public_session(self, data, now):
        state = data.get("state", "IDLE")
        last = data.get("last_heartbeat")
        if state in ("READY", "START_REQUESTED", "ACTIVE") and last is not None and now - float(last) > self.grace_seconds:
            state = "GRACE"
        grace = None
        if last is not None and state in ("READY", "START_REQUESTED", "ACTIVE", "GRACE"):
            grace = max(0.0, self.grace_seconds - (now - float(last)))
        return {
            "state": state,
            "session_id": data.get("session_id"),
            "peer_ip": data.get("peer_ip"),
            "last_heartbeat": last,
            "started_at": data.get("started_at"),
            "grace_remaining": grace,
            "time_offset": data.get("time_offset", 0.0),
        }

    def snapshot(self, now=None):
        now = self._now(now)
        with self._session_lock():
            return self._public_session(self._read_session(), now)

    def controller_snapshot(self, now=None):
        now = self._now(now)
        with self._session_lock():
            data = self._read_session()
            state = data.get("state", "IDLE")
            if state in ("READY", "START_REQUESTED", "ACTIVE", "STOP_REQUESTED", "GRACE") and self._expired(data, now, self.grace_seconds):
                data["state"] = "RECOVERY"
                self._write_session(data)
                state = "RECOVERY"
            last = data.get("last_heartbeat")
            grace = None
            if last is not None and state in ("READY", "START_REQUESTED", "ACTIVE", "STOP_REQUESTED", "GRACE"):
                grace = max(0.0, self.grace_seconds - (now - float(last)))
            return {
                "state": state,
                "session_id": data.get("session_id"),
                "last_heartbeat": last,
                "grace_remaining": grace,
                "payload": data.get("payload", {}),
                "time_offset": data.get("time_offset", 0.0),
            }

    def status(self, access_token, now=None):
        if not self.authorize(access_token, now):
            raise PermissionError("Session dashboard invalide")
        return self.snapshot(now)

    def create_pack(self, access_token, now=None):
        if not self.authorize(access_token, now):
            raise PermissionError("Session dashboard invalide")
        now = self._now(now)
        registration_token = secrets.token_urlsafe(32)
        with open(self.pack_path, "r", encoding="utf-8") as handle:
            content = handle.read()
        with open(self.image_path, "rb") as handle:
            image_base64 = base64.b64encode(handle.read()).decode("ascii")
        replacements = {
            '"__NANOPI_HOST__"': json.dumps(self.nano_host),
            '"__NANOPI_PORT__"': str(self.nano_port),
            '"__REGISTRATION_TOKEN__"': json.dumps(registration_token),
            '"__GOE_IMAGE_BASE64__"': json.dumps(image_base64),
        }
        for marker, value in replacements.items():
            if marker not in content:
                raise RuntimeError("Gabarit de pack incomplet")
            content = content.replace(marker, value)
        with self._session_lock():
            data = self._read_session()
            pending = data.setdefault("pending", {})
            pending = {key: expiry for key, expiry in pending.items() if expiry > now}
            pending[self._hash(registration_token)] = now + self.access_seconds
            data["pending"] = pending
            self._write_session(data)
        return content.encode("utf-8")

    def create_windows_pack(self, access_token, now=None):
        return _windows_launcher(self.create_pack(access_token, now))

    def _check_session_token(self, data, token):
        expected = data.get("token_hash")
        if not expected or not hmac.compare_digest(expected, self._hash(token)):
            raise PermissionError("Jeton de simulation invalide")

    @staticmethod
    def _payload(payload):
        if payload is None:
            return {}
        if not isinstance(payload, dict):
            raise ValueError("Charge de simulation invalide")
        allowed = {"intro", "appt_a", "appt_b", "car", "phases", "request", "nfc"}
        if set(payload) - allowed:
            raise ValueError("Champ de simulation inconnu")
        try:
            encoded = json.dumps(payload, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("Charge de simulation invalide") from exc
        if len(encoded.encode("utf-8")) > 16384:
            raise ValueError("Charge de simulation trop volumineuse")
        for name in ("intro", "appt_a", "appt_b"):
            if name not in payload:
                continue
            values = payload[name]
            if not isinstance(values, (list, tuple)) or len(values) != 3:
                raise ValueError("Mesure de simulation invalide")
            for value in values:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError("Mesure de simulation non numérique")
                if not math.isfinite(float(value)) or abs(float(value)) > 300:
                    raise ValueError("Mesure de simulation hors plage")
                if name != "intro" and value < 0:
                    raise ValueError("Mesure d'appartement négative")
        if "car" in payload:
            cars = payload["car"]
            if not isinstance(cars, dict) or set(cars) - {"A", "B"}:
                raise ValueError("États de voiture invalides")
            for value in cars.values():
                if isinstance(value, bool) or not isinstance(value, int) or value not in (1, 2, 3, 4):
                    raise ValueError("État de voiture invalide")
        if "phases" in payload:
            phases = payload["phases"]
            if not isinstance(phases, dict) or set(phases) - {"A", "B"}:
                raise ValueError("Mode de phases invalide")
            for value in phases.values():
                if isinstance(value, bool) or not isinstance(value, int) or value not in (1, 3):
                    raise ValueError("Mode de phases invalide")
        if "request" in payload:
            requests = payload["request"]
            if not isinstance(requests, dict) or set(requests) - {"A", "B"}:
                raise ValueError("Demande de courant invalide")
            for value in requests.values():
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError("Demande de courant invalide")
                if not math.isfinite(float(value)) or not 0 <= float(value) <= 16:
                    raise ValueError("Demande de courant hors plage")
        if "nfc" in payload:
            nfc = payload["nfc"]
            if not isinstance(nfc, dict) or set(nfc) != {"wallbox", "serial"}:
                raise ValueError("Scan NFC invalide")
            if nfc["wallbox"] not in ("A", "B"):
                raise ValueError("Borne NFC invalide")
            serial = nfc["serial"]
            if not isinstance(serial, str) or not re.fullmatch(r"[0-9a-f]{4,20}", serial) or len(serial) % 2:
                raise ValueError("Serial NFC invalide")
        return payload

    @staticmethod
    def _expired(data, now, grace_seconds):
        last = data.get("last_heartbeat")
        return last is not None and now - float(last) > grace_seconds

    def _register(self, token, peer_ip, now):
        token_hash = self._hash(token)
        with self._session_lock():
            data = self._read_session()
            state = data.get("state", "IDLE")
            pending = data.setdefault("pending", {})
            pending_valid = pending.get(token_hash, 0) > now
            same_session = data.get("token_hash") == token_hash
            expired = self._expired(data, now, self.grace_seconds)
            if state in ("READY", "START_REQUESTED", "ACTIVE") and expired:
                data["state"] = "RECOVERY"
                self._write_session(data)
                raise PermissionError("Session expirée : reprise de production requise")
            if state == "IDLE" and pending_valid:
                data = {
                    "state": "READY",
                    "session_id": secrets.token_urlsafe(18),
                    "token_hash": token_hash,
                    "peer_ip": str(peer_ip),
                    "last_heartbeat": now,
                    "started_at": now,
                    "payload": {},
                    "time_offset": 0.0,
                    "pending": pending,
                }
                data["pending"].pop(token_hash, None)
                self._write_session(data)
                return self._public_session(data, now)
            if state in ("READY", "START_REQUESTED", "ACTIVE") and same_session:
                pending.pop(token_hash, None)
                data["pending"] = pending
                self._write_session(data)
                return self._public_session(data, now)
            if pending_valid:
                raise SessionBusy("Une session de simulation est déjà active ou en reprise")
            raise PermissionError("Jeton de pack invalide ou expiré")

    def _heartbeat(self, token, peer_ip, payload, now):
        with self._session_lock():
            data = self._read_session()
            self._check_session_token(data, token)
            state = data.get("state")
            if state in ("STOP_REQUESTED", "RECOVERY"):
                return self._public_session(data, now)
            if self._expired(data, now, self.grace_seconds):
                data["state"] = "RECOVERY"
                self._write_session(data)
                raise PermissionError("Session expirée : reprise de production requise")
            data["peer_ip"] = str(peer_ip)
            data["last_heartbeat"] = now
            if payload is not None:
                data["payload"] = self._payload(payload)
            self._write_session(data)
            return self._public_session(data, now)

    def _advance_time(self, token, peer_ip, payload, now):
        if payload is None:
            payload = {"seconds": SIMULATION_TIME_STEP_S}
        if not isinstance(payload, dict) or set(payload) != {"seconds"}:
            raise ValueError("Avance de temps invalide")
        seconds = payload["seconds"]
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(float(seconds)) or float(seconds) != SIMULATION_TIME_STEP_S:
            raise ValueError("L’avance doit être de 60 secondes")
        with self._session_lock():
            data = self._read_session()
            self._check_session_token(data, token)
            state = data.get("state")
            if state not in ("READY", "START_REQUESTED", "ACTIVE", "GRACE"):
                raise PermissionError("La session ne permet pas d’avancer le temps")
            if self._expired(data, now, self.grace_seconds):
                data["state"] = "RECOVERY"
                self._write_session(data)
                raise PermissionError("Session expirée : reprise de production requise")
            data["time_offset"] = float(data.get("time_offset", 0.0)) + SIMULATION_TIME_STEP_S
            self._write_session(data)
            return self._public_session(data, now)

    def _start(self, token, now, payload=None):
        with self._session_lock():
            data = self._read_session()
            self._check_session_token(data, token)
            if payload is not None:
                data["payload"] = self._payload(payload)
            state = data.get("state")
            if state not in ("READY", "START_REQUESTED", "ACTIVE"):
                raise PermissionError("La session ne peut pas démarrer")
            if self._expired(data, now, self.grace_seconds):
                data["state"] = "RECOVERY"
                self._write_session(data)
                raise PermissionError("Session expirée : reprise de production requise")
            if state == "READY":
                data["state"] = "START_REQUESTED"
            data["last_heartbeat"] = now
            self._write_session(data)
            return self._public_session(data, now)

    def acknowledge_start(self, session_id, now=None):
        now = self._now(now)
        with self._session_lock():
            data = self._read_session()
            if data.get("state") not in ("START_REQUESTED", "ACTIVE") or data.get("session_id") != session_id:
                raise PermissionError("Demande de simulation introuvable")
            if self._expired(data, now, self.grace_seconds):
                data["state"] = "RECOVERY"
                self._write_session(data)
                raise PermissionError("Session expirée : reprise de production requise")
            data["state"] = "ACTIVE"
            data["activated_at"] = now
            self._write_session(data)
            return self._public_session(data, now)

    def _stop(self, token, now):
        with self._session_lock():
            data = self._read_session()
            self._check_session_token(data, token)
            if data.get("state") in ("READY", "START_REQUESTED", "ACTIVE"):
                data["state"] = "STOP_REQUESTED"
                data["last_heartbeat"] = now
                self._write_session(data)
            return self._public_session(data, now)

    def begin_recovery(self, now=None):
        now = self._now(now)
        with self._session_lock():
            data = self._read_session()
            if data.get("state") in ("READY", "START_REQUESTED", "ACTIVE", "STOP_REQUESTED", "GRACE"):
                data["state"] = "RECOVERY"
                self._write_session(data)
            return self._public_session(data, now)

    def complete_recovery(self, now=None):
        now = self._now(now)
        with self._session_lock():
            data = self._read_session()
            data = {
                "state": "IDLE",
                "session_id": None,
                "token_hash": None,
                "peer_ip": None,
                "last_heartbeat": None,
                "started_at": None,
                "payload": {},
                "time_offset": 0.0,
                "pending": data.get("pending", {}),
            }
            self._write_session(data)
            return self._public_session(data, now)

    def agent(self, action, token, peer_ip, payload=None, now=None):
        if not isinstance(token, str) or not token:
            raise PermissionError("Jeton de simulation manquant")
        now = self._now(now)
        if action == "register":
            return self._register(token, peer_ip, now)
        if action == "heartbeat":
            return self._heartbeat(token, peer_ip, payload, now)
        if action == "start":
            return self._start(token, now, payload)
        if action == "advance_time":
            return self._advance_time(token, peer_ip, payload, now)
        if action == "stop":
            return self._stop(token, now)
        raise ValueError("Action de simulation inconnue")
