import fcntl
import json
import os
import re
import tempfile
import threading
import time


class TagStore:
    def __init__(self, path):
        self.path = path
        self.lock_path = path + ".lock"
        self._local_lock = threading.RLock()

    @staticmethod
    def normalize(serial):
        value = str(serial).lower()
        if not re.fullmatch(r"[0-9a-f]{4,20}", value) or len(value) % 2:
            raise ValueError("Tag NFC invalide : utiliser 4 à 20 caractères hexadécimaux pairs")
        return value + "0" * (20 - len(value))

    @staticmethod
    def variants(serial):
        value = str(serial).lower()
        if not re.fullmatch(r"[0-9a-f]{4,20}", value) or len(value) % 2:
            raise ValueError("Tag NFC invalide : utiliser 4 à 20 caractères hexadécimaux pairs")
        if len(value) == 20:
            return {value}
        return {value, value.ljust(20, "0"), value.rjust(20, "0")}

    @staticmethod
    def _matches(item, candidates):
        if item["serial"] in candidates:
            return True
        return any(alias in candidates for alias in item.get("aliases", []))

    def _read_unlocked(self, strict=False):
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, dict) or not isinstance(data.get("tags", []), list):
                if strict:
                    raise ValueError("Structure des tags invalide")
                return {"tags": []}
            tags = []
            for item in data.get("tags", []):
                if not isinstance(item, dict):
                    continue
                try:
                    serial = self.normalize(item.get("serial", ""))
                    aliases = set()
                    for alias in item.get("aliases", []):
                        aliases.update(self.variants(alias))
                except (ValueError, TypeError):
                    continue
                history = []
                raw_history = item.get("history", [])
                if not isinstance(raw_history, list):
                    raw_history = []
                for entry in raw_history:
                    if not isinstance(entry, dict):
                        continue
                    try:
                        history.append({
                            "wallbox": str(entry.get("wallbox", ""))[:1],
                            "at": float(entry["at"]),
                        })
                    except (KeyError, TypeError, ValueError):
                        continue
                try:
                    read_count = max(0, int(item.get("read_count", len(history))))
                except (TypeError, ValueError):
                    read_count = len(history)
                read_count = max(read_count, len(history))
                tags.append({
                    "serial": serial,
                    "label": str(item.get("label", ""))[:80],
                    "last_used": item.get("last_used"),
                    "read_count": read_count,
                    "aliases": sorted(aliases),
                    "history": history[-100:],
                })
            return {"tags": tags}
        except FileNotFoundError:
            return {"tags": []}
        except (json.JSONDecodeError, OSError):
            if strict:
                raise
            return {"tags": []}

    def _write_unlocked(self, data):
        directory = os.path.dirname(os.path.abspath(self.path)) or "."
        os.makedirs(directory, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".tags_", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o666)
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _locked(self):
        self._local_lock.acquire()
        handle = None
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.lock_path)) or ".", exist_ok=True)
            handle = open(self.lock_path, "a+", encoding="utf-8")
            try:
                os.chmod(self.lock_path, 0o666)
            except OSError:
                pass
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            return handle
        except Exception:
            if handle is not None:
                handle.close()
            self._local_lock.release()
            raise

    def _read_locked(self):
        self._local_lock.acquire()
        handle = None
        try:
            try:
                handle = open(self.lock_path, "r", encoding="utf-8")
                fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
            except FileNotFoundError:
                pass
            except OSError:
                if handle is not None:
                    handle.close()
                    handle = None
            return self._read_unlocked()["tags"]
        finally:
            if handle is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                handle.close()
            self._local_lock.release()

    def all(self):
        return self._read_locked()

    def find(self, serial):
        try:
            candidates = self.variants(serial)
        except ValueError:
            return None
        for item in self.all():
            if self._matches(item, candidates):
                return item
        return None

    def add(self, serial, label=""):
        canonical = self.normalize(serial)
        candidates = self.variants(serial)
        handle = self._locked()
        try:
            data = self._read_unlocked(strict=True)
            for item in data["tags"]:
                if self._matches(item, candidates):
                    if label:
                        item["label"] = str(label)[:80]
                    item["aliases"] = sorted(set(item.get("aliases", [])) | candidates)
                    self._write_unlocked(data)
                    return item
            item = {
                "serial": canonical,
                "label": str(label)[:80],
                "last_used": None,
                "read_count": 0,
                "aliases": sorted(candidates - {canonical}),
            }
            data["tags"].append(item)
            data["tags"].sort(key=lambda entry: entry["serial"])
            self._write_unlocked(data)
            return item
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()
            self._local_lock.release()

    def delete(self, serial):
        candidates = self.variants(serial)
        handle = self._locked()
        try:
            data = self._read_unlocked(strict=True)
            before = len(data["tags"])
            data["tags"] = [item for item in data["tags"] if not self._matches(item, candidates)]
            if len(data["tags"]) == before:
                return False
            self._write_unlocked(data)
            return True
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()
            self._local_lock.release()

    def touch(self, serial, when=None, wallbox=None):
        candidates = self.variants(serial)
        when = time.time() if when is None else when
        handle = self._locked()
        try:
            data = self._read_unlocked(strict=True)
            for item in data["tags"]:
                if self._matches(item, candidates):
                    item["last_used"] = when
                    if wallbox is not None:
                        item.setdefault("history", []).append({"wallbox": str(wallbox)[:1], "at": when})
                        item["history"] = item["history"][-100:]
                        item["read_count"] = int(item.get("read_count", 0)) + 1
                    self._write_unlocked(data)
                    return item
            return None
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()
            self._local_lock.release()
