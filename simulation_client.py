import base64
import json
import math
import os
import re
import tempfile
import threading
import time
import tkinter as tk
import urllib.error
import urllib.request
from tkinter import ttk

NANOPI_HOST = "__NANOPI_HOST__"
NANOPI_PORT = "__NANOPI_PORT__"
REGISTRATION_TOKEN = "__REGISTRATION_TOKEN__"
GOE_IMAGE_BASE64 = "__GOE_IMAGE_BASE64__"
URL = "http://%s:%s/api/simulation/agent" % (NANOPI_HOST, NANOPI_PORT)
DATA_URL = "http://%s:%s/api/data" % (NANOPI_HOST, NANOPI_PORT)
SIMULATION_TIME_STEP_S = 60.0

GOE_IMAGE_WIDTH = 800
GOE_IMAGE_HEIGHT = 1280
GOE_PHOTO_SUBSAMPLE = 5
GOE_RING_CENTER_X = 399.3186570662448
GOE_RING_CENTER_Y = 868.5275352648889
GOE_RING_RADIUS = 272.443792665552
GOE_POWER_RIGHT_RATIO = 0.74
GOE_LED_COUNT = 24
BG = "#0f172a"
CARD = "#1e293b"
TEXT = "#e2e8f0"
MUTED = "#94a3b8"
ACCENT = "#38bdf8"
BORDER = "#334155"
CAR_OPTIONS = (
    ("Pas de voiture branchée", "absent"),
    ("Voiture branchée compatible triphasé", "triphase"),
    ("Voiture branchée monophasé uniquement", "monophase"),
    ("Voiture branchée mais pas de charge demandée (en pause)", "pause"),
)
CAR_STATES = {"absent": 1, "triphase": 2, "monophase": 2, "pause": 4}


def delivered_current(setpoint, requested, connected, paused):
    if not connected or paused:
        return 0.0
    if setpoint is None:
        return None
    return max(0.0, min(float(setpoint), float(requested)))


def aggregate_appt_b(base, keba_enabled, keba_requested):
    extra = float(keba_requested) if keba_enabled else 0.0
    return [round((float(value) + extra) * 2) / 2 for value in base]


def aggregate_intro(common, appt_a, appt_b):
    return [
        round((float(common[index]) + float(appt_a[index]) + float(appt_b[index])) * 2) / 2
        for index in range(3)
    ]


def format_amp(value, suffix=" A/ph"):
    if value is None:
        return "indisponible"
    try:
        return "%.1f%s" % (float(value), suffix)
    except (TypeError, ValueError):
        return "indisponible"


def goe_blend(level):
    ratio = max(0.0, min(1.0, float(level or 0.0)))
    base = (43, 48, 58)
    blue = (51, 181, 255)
    return "#%02x%02x%02x" % tuple(
        int(base[index] + (blue[index] - base[index]) * ratio + 0.5)
        for index in range(3)
    )


def goe_led_colors(wall, now_ms):
    colors = ["#2b303a"] * GOE_LED_COUNT
    setpoint = wall.get("setpoint")
    health = wall.get("health") or {}
    if not setpoint or health.get("state") == "OFFLINE":
        return colors
    currents = wall.get("currents") if isinstance(wall.get("currents"), list) else [0.0, 0.0, 0.0]
    try:
        max_current = max(float(value) for value in currents)
    except (TypeError, ValueError):
        max_current = 0.0
    try:
        car_state = int(wall.get("car_state", 0))
    except (TypeError, ValueError):
        car_state = 0
    connected = wall.get("car_present") is True or 2 <= car_state <= 4
    actual = wall.get("actual") or {}
    force = actual.get("337", actual.get(337))
    off = int(force) == 1 if force is not None else bool(setpoint.get("off"))
    charging = not off and connected and bool(wall.get("current_valid")) and max_current > 0.2
    if off:
        phase = (now_ms % 2400) / 1000.0
        level = phase / 1.2 if phase < 1.2 else (2.4 - phase) / 1.2
        for index in range(6):
            colors[index] = goe_blend(level)
    elif not connected:
        for index in range(6):
            colors[index] = "#33b5ff"
    elif not charging:
        for index in range(6):
            colors[index] = "#33b5ff"
    else:
        speed = 0.08 + 0.22 * max(0.0, min(1.0, (max_current - 6.0) / 10.0))
        head = int((now_ms / 1000.0) * speed * GOE_LED_COUNT) % GOE_LED_COUNT
        try:
            phases = int(actual.get("332", actual.get(332, setpoint.get("phases", 3))))
        except (TypeError, ValueError):
            phases = 3
        heads = [head] if phases == 1 else [head, (head + 8) % GOE_LED_COUNT, (head + 16) % GOE_LED_COUNT]
        for center in heads:
            colors[center] = "#33b5ff"
            colors[(center - 1) % GOE_LED_COUNT] = "#0077e6"
            colors[(center - 2) % GOE_LED_COUNT] = "#0a4a8f"
    return colors


def load_goe_photo():
    data = base64.b64decode(GOE_IMAGE_BASE64)
    handle = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    path = handle.name
    try:
        with handle:
            handle.write(data)
        return tk.PhotoImage(file=path)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def wallbox_display(wall):
    if not isinstance(wall, dict) or not isinstance(wall.get("setpoint"), dict):
        return None
    setpoint = wall["setpoint"]
    actual = wall.get("actual") if isinstance(wall.get("actual"), dict) else {}
    current_valid = bool(wall.get("current_valid", False))
    try:
        currents = [max(0.0, float(value)) for value in wall.get("currents", [0.0, 0.0, 0.0])]
        if len(currents) != 3:
            raise ValueError("trois phases requises")
    except (TypeError, ValueError):
        currents = [0.0, 0.0, 0.0]
        current_valid = False
    try:
        car_state = int(wall.get("car_state", 0))
    except (TypeError, ValueError):
        car_state = 0
    car_present = wall.get("car_present") is True or car_state in (2, 3, 4)
    force = actual.get("337", actual.get(337))
    try:
        off = int(force) == 1 if force is not None else bool(setpoint.get("off", True))
    except (TypeError, ValueError):
        off = bool(setpoint.get("off", True))
    phase_value = actual.get("332", actual.get(332))
    try:
        if phase_value is not None:
            phases = 1 if int(phase_value) == 1 else 3
        else:
            phases = 1 if int(setpoint.get("phases", 3)) == 1 else 3
    except (TypeError, ValueError):
        phases = 3
    power = wall.get("power_kw")
    if power is None and current_valid:
        power = sum(currents) * 0.230
    try:
        power = float(power) if power is not None else None
        if power is not None and not math.isfinite(power):
            power = None
    except (TypeError, ValueError):
        power = None
    try:
        cooldown_total = float(wall.get("phase_cooldown_total", 180.0)) or 180.0
        raw_remaining = wall.get("phase_cooldown_remaining")
        cooldown_remaining = None if raw_remaining is None else max(0.0, min(cooldown_total, float(raw_remaining)))
    except (TypeError, ValueError):
        cooldown_total = 180.0
        cooldown_remaining = None
    normalized = dict(wall)
    normalized["actual"] = actual
    normalized["currents"] = currents
    normalized["current_valid"] = current_valid
    return {
        "wall": normalized,
        "phases": phases,
        "off": off,
        "current_valid": current_valid,
        "car_present": car_present,
        "car_state": car_state,
        "max_current": max(currents) if current_valid else 0.0,
        "power_kw": power,
        "cooldown_remaining": cooldown_remaining,
        "cooldown_total": cooldown_total,
    }


def phase_current_values(name, phases, amp, off=False):
    if off:
        return [0.0, 0.0, 0.0]
    try:
        amp = float(amp)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(amp) or amp < 0:
        return None
    try:
        phases = int(phases)
    except (TypeError, ValueError):
        phases = 3
    if phases == 1:
        fixed = 2 if str(name).upper() == "A" else 3
        return [amp if phase == fixed else 0.0 for phase in (1, 2, 3)]
    return [amp, amp, amp]


def wallbox_table_values(wall):
    if not isinstance(wall, dict):
        return None, None, None
    setpoint = wall.get("setpoint")
    name = wall.get("name", "A")
    if isinstance(setpoint, dict):
        limit = phase_current_values(
            name,
            setpoint.get("phases", 3),
            setpoint.get("amp", 0),
            bool(setpoint.get("off")),
        )
    else:
        limit = None
    measured = None
    if wall.get("current_valid"):
        try:
            values = [float(value) for value in wall.get("currents", [])]
            if len(values) == 3 and all(math.isfinite(value) and value >= 0 for value in values):
                measured = values
        except (TypeError, ValueError):
            pass
    requested = None
    raw_requested = wall.get("requested_currents")
    if isinstance(raw_requested, list) and len(raw_requested) == 3:
        try:
            values = [float(value) for value in raw_requested]
            if all(math.isfinite(value) and value >= 0 for value in values):
                requested = values
        except (TypeError, ValueError):
            pass
    if requested is None and wall.get("requested_current") is not None:
        phases = wall.get("requested_phase")
        try:
            phases = int(phases)
        except (TypeError, ValueError):
            phases = setpoint.get("phases", 3) if isinstance(setpoint, dict) else 3
        if phases not in (1, 3):
            phases = 3
        requested = phase_current_values(name, phases, wall.get("requested_current"))
    return limit, measured, requested


class WallboxCurrentTable(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, style="Card.TFrame")
        self.value_labels = {"limit": [], "measured": [], "requested": []}
        self.columnconfigure(0, minsize=110)
        for column in range(1, 4):
            self.columnconfigure(column, weight=1, uniform="wallbox-current")
        self._cell(0, 0, "")
        self._cell(0, 1, "Courants", columnspan=3, heading=True)
        self._cell(1, 0, "")
        for column, text in enumerate(("L1", "L2", "L3"), 1):
            self._cell(1, column, text, heading=True)
        for row, key, text in (
            (2, "limit", "Limite automate"),
            (3, "measured", "Mesuré"),
            (4, "requested", "Demande VE"),
        ):
            self._cell(row, 0, text, anchor=tk.W)
            for column in range(1, 4):
                self.value_labels[key].append(self._cell(row, column, "--"))

    def _cell(self, row, column, text, columnspan=1, heading=False, anchor=tk.CENTER):
        label = tk.Label(
            self,
            text=text,
            bg=CARD,
            fg=MUTED if heading or not text else TEXT,
            font=("Consolas", 9, "bold") if heading else ("Consolas", 9),
            anchor=anchor,
            padx=2,
            pady=1,
        )
        label.grid(row=row, column=column, columnspan=columnspan, sticky="nsew")
        return label

    def update(self, wall):
        for key, values in zip(("limit", "measured", "requested"), wallbox_table_values(wall)):
            for column, label in enumerate(self.value_labels[key]):
                text = "--" if values is None else "%.1f A" % values[column]
                label.config(text=text)


class GoECoreWidget(ttk.Frame):
    def __init__(self, parent, nom_borne):
        super().__init__(parent, style="Card.TFrame")
        self.nom_borne = nom_borne
        self._last_info = None
        self._last_leds = ["#2b303a"] * GOE_LED_COUNT
        self.photo = load_goe_photo().subsample(GOE_PHOTO_SUBSAMPLE)
        self.canvas = tk.Canvas(
            self,
            width=self.photo.width(),
            height=self.photo.height(),
            bg=CARD,
            highlightthickness=0,
        )
        self.canvas.create_image(0, 0, image=self.photo, anchor=tk.NW)
        self.led_ids = []
        scale_x = self.photo.width() / GOE_IMAGE_WIDTH
        scale_y = self.photo.height() / GOE_IMAGE_HEIGHT
        led_radius = max(1.5, 3.5 * self.photo.width() / 240.0)
        for index in range(GOE_LED_COUNT):
            angle = math.radians(index * (360.0 / GOE_LED_COUNT) - 90.0)
            x = (GOE_RING_CENTER_X + GOE_RING_RADIUS * math.cos(angle)) * scale_x
            y = (GOE_RING_CENTER_Y + GOE_RING_RADIUS * math.sin(angle)) * scale_y
            led = self.canvas.create_oval(x - led_radius, y - led_radius, x + led_radius, y + led_radius, fill="#2b303a", outline="")
            self.led_ids.append(led)
        power_right_x = self.photo.width() * GOE_POWER_RIGHT_RATIO
        power_y = GOE_RING_CENTER_Y * scale_y
        power_font_size = max(10, int(round(self.photo.width() * 0.083)))
        power_font = ("Consolas", power_font_size, "bold")
        self.power_id = self.canvas.create_text(
            power_right_x, power_y,
            text="0.0", anchor="e", fill="#ffffff", font=power_font,
        )
        self.lbl_cooldown = tk.Label(
            self,
            text="Cooldown triphasé : --",
            font=("Consolas", 9),
            bg=CARD,
            fg=MUTED,
        )
        self.cooldown_bar = ttk.Progressbar(
            self,
            orient="horizontal",
            mode="determinate",
            maximum=180,
        )
        self.lbl_info = tk.Label(
            self,
            text="3P",
            font=("Consolas", 10, "bold"),
            bg=CARD,
            fg=TEXT,
        )
        self.canvas.pack()
        self.lbl_info.pack(pady=(2, 0))
        self.lbl_cooldown.pack(pady=(2, 0))
        self.cooldown_bar.pack(fill=tk.X, pady=(0, 2))

    def _appliquer_leds(self, couleurs):
        for index, couleur in enumerate(couleurs):
            if couleur != self._last_leds[index]:
                self._last_leds[index] = couleur
                self.canvas.itemconfig(self.led_ids[index], fill=couleur)

    def _appliquer_info(self, texte, couleur):
        key = (texte, couleur)
        if key != self._last_info:
            self._last_info = key
            self.lbl_info.config(text=texte, fg=couleur)

    def _appliquer_power(self, value):
        if value is None:
            text = "--.-"
        else:
            try:
                number = float(value)
            except (TypeError, ValueError):
                text = "--.-"
            else:
                text = "%.1f" % max(0.0, number) if math.isfinite(number) else "--.-"
        self.canvas.itemconfig(self.power_id, text=text)

    def mettre_a_jour(self, wall):
        display = wallbox_display(wall)
        if display is None:
            self._appliquer_leds(["#2b303a"] * GOE_LED_COUNT)
            self._appliquer_info("Consigne NanoPi indisponible", MUTED)
            self._appliquer_power(None)
            self.lbl_cooldown.config(text="Cooldown triphasé : indisponible")
            self.cooldown_bar.configure(maximum=180)
            self.cooldown_bar["value"] = 0
            return
        self._appliquer_leds(goe_led_colors(display["wall"], time.time() * 1000.0))
        remaining = display["cooldown_remaining"]
        total = display["cooldown_total"]
        self.cooldown_bar.configure(maximum=total)
        self.cooldown_bar["value"] = remaining or 0.0
        if remaining is None:
            cooldown_text = "Cooldown triphasé : indisponible"
        elif remaining <= 0:
            cooldown_text = "Triphasé disponible"
        else:
            cooldown_text = "Cooldown triphasé : %.0f s / %.0f s" % (remaining, total)
        self.lbl_cooldown.config(text=cooldown_text)
        phases = display["phases"]
        if not display["car_present"]:
            info = "%dP (En attente branchement VE)" % phases
            info_color = "#fbbf24"
        elif display["off"]:
            info = "%dP (Off)" % phases
            info_color = "#fbbf24"
        elif not display["current_valid"]:
            info = "Mesure NanoPi indisponible"
            info_color = MUTED
        elif display["car_state"] == 4:
            info = "%dP (Pause)" % phases
            info_color = "#fbbf24"
        elif display["max_current"] <= 0.2:
            info = "%dP (En attente)" % phases
            info_color = "#fbbf24"
        else:
            info = "%dP (En charge)" % phases
            info_color = ACCENT
        self._appliquer_info(info, info_color)
        self._appliquer_power(display["power_kw"] if display["current_valid"] else None)


class SimulationClient:
    def __init__(self, app):
        self.app = app
        self.token = REGISTRATION_TOKEN
        self.registered = False
        self.active = False
        self.closing = False
        self.busy = False
        self.start_after_register = False
        self.heartbeat_active = False
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, action, payload=None, timeout=2.0):
        body = {"token": self.token, "action": action}
        if payload is not None:
            body["payload"] = payload
        request = urllib.request.Request(
            URL,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self.opener.open(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read().decode("utf-8"))
                message = detail.get("error", str(exc))
            except Exception:
                message = str(exc)
            raise RuntimeError(message) from exc

    def run(self, action, payload=None):
        if self.busy or self.closing:
            return False
        self.busy = True

        def worker():
            try:
                result = self.request(action, payload)
                if self.closing:
                    if action in ("register", "start", "heartbeat", "advance_time"):
                        self._stop_on_close()
                    return
                self.app.after(0, lambda: self.succeeded(action, result))
            except Exception as exc:
                if not self.closing:
                    self.app.after(0, lambda: self.failed(action, exc))

        threading.Thread(target=worker, daemon=True).start()
        return True

    def succeeded(self, action, result):
        self.busy = False
        if action == "register":
            self.registered = True
            self.start_heartbeat()
            if self.start_after_register:
                self.start_after_register = False
                self.start()
        elif action == "start":
            self.active = result.get("state") == "ACTIVE"
            self.start_heartbeat()
        elif action in ("heartbeat", "advance_time"):
            self.active = result.get("state") == "ACTIVE"
        elif action == "stop":
            self.active = False
            self.registered = False
            self.heartbeat_active = False
        self.app.show_status(result)

    def failed(self, action, exc):
        self.busy = False
        self.start_after_register = False
        self.app.show_error("%s : %s" % (action, exc))

    def register(self):
        if not self.registered:
            self.run("register")

    def start(self):
        if self.busy:
            return
        try:
            payload = self.app.payload()
        except ValueError as exc:
            self.app.show_error(str(exc))
            return
        if not self.registered:
            self.start_after_register = True
            self.run("register")
        else:
            self.run("start", payload)

    def stop(self):
        if self.registered:
            self.run("stop")

    def advance_time(self):
        if not self.registered or not self.active:
            self.app.show_error("La session doit être active pour avancer le temps simulé.")
            return
        if self.busy:
            self.app.show_error("Une requête est en cours, réessayez dans un instant.")
            return
        self.run("advance_time", {"seconds": int(SIMULATION_TIME_STEP_S)})

    def start_heartbeat(self):
        if not self.heartbeat_active and not self.closing:
            self.heartbeat_active = True
            self.app.root.after(0, self.heartbeat_loop)

    def heartbeat_loop(self):
        if self.closing or not self.registered:
            self.heartbeat_active = False
            return
        self.heartbeat()
        self.app.root.after(1000, self.heartbeat_loop)

    def heartbeat(self):
        if self.closing or not self.registered or self.busy:
            return
        try:
            payload = self.app.payload()
        except ValueError as exc:
            self.app.show_error(str(exc))
            return
        self.run("heartbeat", payload)

    def send_nfc(self):
        if not self.registered or not self.active or self.busy:
            self.app.nfc_pending = False
            self.app.show_error("La session doit être active et le NanoPi doit avoir confirmé la simulation.")
            return
        try:
            payload = self.app.payload()
        except ValueError as exc:
            self.app.nfc_pending = False
            self.app.show_error(str(exc))
            return
        self.run("heartbeat", payload)

    def _stop_on_close(self):
        try:
            self.request("stop", timeout=1.0)
        except Exception:
            pass

    def close(self):
        if self.closing:
            return
        self.closing = True
        self.heartbeat_active = False
        was_registered = self.registered
        self.registered = False
        if was_registered or self.busy:
            threading.Thread(target=self._stop_on_close, daemon=False).start()
        self.app.root.destroy()


def set_dark_title_bar(root):
    if os.name != "nt":
        return
    try:
        import ctypes
        hwnd = root.winfo_id()
        if not hwnd:
            return
        value = ctypes.c_int(1)
        result = ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, 20, ctypes.byref(value), ctypes.sizeof(value)
        )
        if result != 0:
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 19, ctypes.byref(value), ctypes.sizeof(value)
            )
    except (AttributeError, OSError, ValueError):
        pass


class SimulationApp:
    def __init__(self, root):
        self.root = root
        root.title("Délestage — Simulation technicien")
        root.geometry("1100x900")
        root.minsize(950, 750)
        root.configure(bg=BG)
        root.state("zoomed")
        root.after(100, lambda: set_dark_title_bar(root))
        self.fields = {}
        self.keba_active = tk.BooleanVar(value=False)
        self.nano_setpoints = {"a": None, "b": None}
        self.nano_currents = {"a": None, "b": None}
        self.nano_api = {"a": None, "b": None}
        self.nano_walls = {"a": None, "b": None}
        self.nano_mode = None
        self.data_busy = False
        self.status = tk.StringVar(value="Session non enregistrée")
        self.error = tk.StringVar(value="")
        self.nfc_pending = False
        self.goe_widgets = {}
        self.wallbox_tables = {}
        self.wallbox_details = {}
        self.client = SimulationClient(self)
        self.configure_style()
        self.build()
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.update_preview()
        root.after(250, self.animate_preview)
        root.after(250, self.refresh_nano_data)
        self.client.start_after_register = True
        self.client.register()

    def after(self, delay, callback):
        self.root.after(delay, callback)

    def configure_style(self):
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=TEXT)
        style.configure(
            "TLabelframe",
            background=BG,
            bordercolor=BORDER,
            lightcolor=BORDER,
            darkcolor=BORDER,
        )
        style.configure("TLabelframe.Label", background=BG, foreground=TEXT)
        style.configure("Card.TFrame", background=CARD)
        style.configure("Card.TLabel", background=CARD, foreground=TEXT)
        style.configure(
            "Card.TLabelframe",
            background=CARD,
            bordercolor=BORDER,
            lightcolor=BORDER,
            darkcolor=BORDER,
        )
        style.configure("Card.TLabelframe.Label", background=CARD, foreground=TEXT)
        style.configure("TButton", background=CARD, foreground=TEXT, bordercolor=BORDER)
        style.configure("TCheckbutton", background=BG, foreground=TEXT)
        style.configure("TRadiobutton", background=BG, foreground=TEXT)
        style.map(
            "TCheckbutton",
            background=[("active", "#24364d"), ("pressed", "#2b425f")],
            foreground=[("active", TEXT), ("pressed", TEXT)],
        )
        style.map(
            "TRadiobutton",
            background=[("active", "#24364d"), ("pressed", "#2b425f")],
            foreground=[("active", TEXT), ("pressed", TEXT)],
        )
        style.configure(
            "TCombobox",
            fieldbackground=CARD,
            background=CARD,
            foreground=TEXT,
            bordercolor=BORDER,
        )

    def add_slider(self, parent, key, label, minimum, maximum, value=0.0, label_width=5):
        variable = tk.DoubleVar(value=value)
        self.fields[key] = variable
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill=tk.X, pady=1)
        tk.Label(
            row,
            text=label,
            bg=CARD,
            fg=MUTED,
            width=label_width,
            anchor="w",
        ).pack(side=tk.LEFT)
        scale = tk.Scale(
            row,
            from_=minimum,
            to=maximum,
            resolution=0.5,
            orient=tk.HORIZONTAL,
            showvalue=False,
            variable=variable,
            command=lambda _value: self.update_preview(),
            length=180,
            sliderlength=12,
            bg=CARD,
            fg=TEXT,
            troughcolor=BORDER,
            activebackground=ACCENT,
            highlightthickness=0,
            borderwidth=0,
        )
        scale.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 4))
        tk.Label(
            row,
            textvariable=variable,
            bg=CARD,
            fg=ACCENT,
            width=5,
            anchor="e",
        ).pack(side=tk.RIGHT)
        return scale

    def build(self):
        frame = ttk.Frame(self.root, padding=8)
        frame.pack(fill=tk.BOTH, expand=True)
        header = ttk.Frame(frame)
        header.pack(fill=tk.X)
        ttk.Label(header, text="Simulation de charge et de tags NFC").pack(side=tk.LEFT)
        ttk.Button(header, text="+1 minute", command=self.client.advance_time).pack(side=tk.RIGHT, padx=3)
        ttk.Label(frame, textvariable=self.status).pack(anchor=tk.W, pady=(8, 2))
        ttk.Label(frame, textvariable=self.error, foreground="red").pack(anchor=tk.W)
        measurements = ttk.LabelFrame(frame, text="Mesures simulées (A)", padding=6)
        measurements.pack(fill=tk.X, pady=4)
        commun = ttk.LabelFrame(measurements, text="Communs", padding=6)
        commun.grid(row=0, column=0, columnspan=2, padx=6, sticky="nsew")
        measurements.columnconfigure(0, weight=1, uniform="measurements")
        measurements.columnconfigure(1, weight=1, uniform="measurements")
        self.add_slider(
            commun,
            "intro_common",
            "PAC + PV + Batterie (pour pompe à chaleur)",
            -63,
            63,
            label_width=38,
        )
        ttk.Label(
            commun,
            text="Communs + charges des appartements envoyés sur L1/L2/L3 ; la Keba est incluse une seule fois dans Appt B.",
            foreground=MUTED,
            wraplength=360,
        ).pack(anchor=tk.W, pady=(4, 0))
        for column, (name, label) in enumerate((
            ("appt_a", "Appartement A — mesure"),
            ("appt_b", "Appartement B — hors Keba"),
        )):
            group = ttk.LabelFrame(measurements, text=label, padding=6)
            group.grid(row=1, column=column, padx=6, sticky="nsew")
            measurements.columnconfigure(column, weight=1, uniform="measurements")
            for index in range(3):
                self.add_slider(
                    group,
                    "%s_%d" % (name, index),
                    "L%d" % (index + 1),
                    0,
                    35,
                )
        states = ttk.LabelFrame(frame, text="État des voitures et bornes", padding=6)
        states.pack(fill=tk.X, pady=4)
        for column, name, label in ((0, "a", "Appartement A"), (1, "b", "Appartement B")):
            group = ttk.LabelFrame(states, text=label, padding=6)
            group.grid(row=0, column=column, padx=6, sticky="nsew")
            states.columnconfigure(column, weight=1, uniform="cars")
            self.fields["car_" + name] = tk.StringVar(value="absent")
            for text, value in CAR_OPTIONS:
                ttk.Radiobutton(
                    group,
                    text=text,
                    variable=self.fields["car_" + name],
                    value=value,
                    command=self.update_preview,
                ).pack(anchor=tk.W, pady=0)
            self.add_slider(
                group,
                "request_" + name,
                "Demande voiture Go-e",
                0,
                16,
                value=16.0,
                label_width=20,
            )
            if name == "b":
                ttk.Checkbutton(
                    group,
                    text="Keba actif (3P)",
                    variable=self.keba_active,
                    command=self.update_preview,
                ).pack(anchor=tk.W, pady=(4, 0))
                self.add_slider(
                    group,
                    "request_keba_b",
                    "Demande Keba",
                    0,
                    13,
                    value=13.0,
                    label_width=20,
                )
                self.appt_b_total = tk.StringVar()
                ttk.Label(
                    group,
                    textvariable=self.appt_b_total,
                    foreground=MUTED,
                    wraplength=500,
                ).pack(anchor=tk.W, pady=(4, 0))
        wallboxes = ttk.LabelFrame(frame, text="Aperçu visuel local — Go-e Core", padding=6)
        wallboxes.pack(fill=tk.X, pady=4)
        row = ttk.Frame(wallboxes)
        row.pack(fill=tk.X)
        for name, label in (("a", "Borne A"), ("b", "Borne B")):
            card = ttk.LabelFrame(row, text=label, padding=6, style="Card.TLabelframe")
            card.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=6)
            content = ttk.Frame(card, style="Card.TFrame")
            content.pack(fill=tk.BOTH, expand=True)
            info = ttk.Frame(content, style="Card.TFrame")
            info.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, anchor=tk.NW, padx=(0, 6))
            self.wallbox_details[name] = tk.StringVar()
            ttk.Label(
                info,
                textvariable=self.wallbox_details[name],
                style="Card.TLabel",
                justify=tk.LEFT,
                font=("Consolas", 10),
                wraplength=280,
            ).pack(anchor=tk.NW)
            self.wallbox_tables[name] = WallboxCurrentTable(info)
            self.wallbox_tables[name].pack(anchor=tk.NW, pady=(6, 0))
            self.goe_widgets[name] = GoECoreWidget(content, label)
            self.goe_widgets[name].pack(side=tk.RIGHT, anchor=tk.E, padx=(6, 0))
        ttk.Label(
            wallboxes,
            text="Les curseurs envoient des demandes au NanoPi ; les LED, les modes et les puissances affichés proviennent de son dernier état.",
            foreground="#475569",
        ).pack(anchor=tk.W, pady=(4, 0))
        nfc = ttk.LabelFrame(frame, text="Scan NFC simulé", padding=6)
        nfc.pack(fill=tk.X, pady=4)
        self.nfc_wallbox = ttk.Combobox(nfc, values=["A", "B"], state="readonly", width=5)
        self.nfc_wallbox.set("A")
        self.nfc_wallbox.pack(side=tk.LEFT)
        self.nfc_serial = ttk.Entry(nfc, width=28)
        self.nfc_serial.pack(side=tk.LEFT, padx=6)
        ttk.Button(nfc, text="Envoyer le scan", command=self.send_nfc).pack(side=tk.LEFT)
        actions = ttk.Frame(frame)
        actions.pack(fill=tk.X, pady=4)
        ttk.Button(actions, text="Enregistrer", command=self.client.register).pack(side=tk.LEFT, padx=3)
        ttk.Button(actions, text="Démarrer", command=self.client.start).pack(side=tk.LEFT, padx=3)
        ttk.Button(actions, text="Arrêter", command=self.client.stop).pack(side=tk.LEFT, padx=3)
        ttk.Button(actions, text="Quitter", command=self.close).pack(side=tk.LEFT, padx=3)
        ttk.Button(actions, text="Actualiser", command=self.client.heartbeat).pack(side=tk.LEFT, padx=3)
        ttk.Label(
            frame,
            text="Le démarrage est demandé à l'ouverture. Le NanoPi reste maître des bornes réelles et confirme SIMULATION après vérification Off. Le bouton +1 minute avance uniquement l'horloge de simulation ; Quitter ou la croix rouge demande immédiatement le retour à ACTIF.",
            wraplength=1040,
        ).pack(anchor=tk.W, pady=4)

    def refresh_nano_data(self):
        if self.data_busy:
            self.root.after(1000, self.refresh_nano_data)
            return
        self.data_busy = True

        def worker():
            try:
                with self.client.opener.open(DATA_URL, timeout=2.0) as response:
                    data = json.loads(response.read().decode("utf-8"))
            except Exception as exc:
                data = {"error": str(exc)}
            try:
                self.after(0, lambda: self.nano_data_loaded(data))
            except tk.TclError:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def nano_data_loaded(self, data):
        self.data_busy = False
        walls = data.get("wallboxes") if isinstance(data, dict) else None
        if isinstance(walls, list):
            by_name = {
                str(wall.get("name", "")).upper(): wall
                for wall in walls
                if isinstance(wall, dict)
            }
            self.nano_mode = data.get("mode")
            for name in ("a", "b"):
                wall = by_name.get(name.upper())
                self.nano_walls[name] = wall if isinstance(wall, dict) else None
                self.nano_setpoints[name] = wall.get("setpoint") if wall else None
                currents = wall.get("currents") if wall else None
                self.nano_currents[name] = (
                    currents if isinstance(currents, list) and len(currents) == 3 else None
                )
                api = wall.get("api") if wall else None
                self.nano_api[name] = api if isinstance(api, dict) else None
        else:
            self.nano_mode = None
            self.nano_setpoints = {"a": None, "b": None}
            self.nano_currents = {"a": None, "b": None}
            self.nano_api = {"a": None, "b": None}
            self.nano_walls = {"a": None, "b": None}
        self.update_preview()
        self.root.after(1000, self.refresh_nano_data)

    def common_vector(self):
        value = round(float(self.fields["intro_common"].get()) * 2) / 2
        return [value, value, value]

    def vector(self, name):
        return [round(float(self.fields["%s_%d" % (name, index)].get()) * 2) / 2 for index in range(3)]

    def phase_count(self, name):
        return 1 if self.fields["car_" + name].get() == "monophase" else 3

    def requested_current(self, name):
        return round(float(self.fields["request_" + name].get()) * 2) / 2

    def nano_setpoint(self, name):
        value = self.nano_setpoints.get(name)
        if isinstance(value, dict):
            if value.get("off"):
                return 0.0
            return value.get("amp")
        return value

    def aggregated_appt_b(self):
        return aggregate_appt_b(
            self.vector("appt_b"),
            bool(self.keba_active.get()),
            float(self.fields["request_keba_b"].get()),
        )

    def payload(self):
        common = self.common_vector()
        appt_a = self.vector("appt_a")
        appt_b = self.aggregated_appt_b()
        payload = {
            "intro": aggregate_intro(common, appt_a, appt_b),
            "appt_a": appt_a,
            "appt_b": appt_b,
            "car": {
                "A": CAR_STATES[self.fields["car_a"].get()],
                "B": CAR_STATES[self.fields["car_b"].get()],
            },
            "phases": {
                "A": self.phase_count("a"),
                "B": self.phase_count("b"),
            },
            "request": {
                "A": self.requested_current("a"),
                "B": self.requested_current("b"),
            },
        }
        if self.nfc_pending:
            serial = self.nfc_serial.get().strip().lower()
            if not re.fullmatch(r"[0-9a-f]{4,20}", serial) or len(serial) % 2:
                raise ValueError("Serial NFC invalide.")
            payload["nfc"] = {"wallbox": self.nfc_wallbox.get(), "serial": serial}
            self.nfc_pending = False
        return payload

    def update_preview(self):
        if len(self.goe_widgets) != 2:
            return
        appt_b = self.aggregated_appt_b()
        keba_request = float(self.fields["request_keba_b"].get())
        keba_delivered = keba_request if self.keba_active.get() else 0.0
        self.appt_b_total.set(
            "Appt B envoyé : L1/L2/L3 = %s A · Keba délivré : %.1f A/ph"
            % (" / ".join("%.1f" % value for value in appt_b), keba_delivered)
        )
        for name in ("a", "b"):
            wall = self.nano_walls.get(name)
            self.goe_widgets[name].mettre_a_jour(wall)
            self.wallbox_tables[name].update(wall)
            api = wall.get("api") if isinstance(wall, dict) else self.nano_api.get(name)
            if not api or not api.get("valid"):
                api_text = "simulation · API réelle ignorée" if self.nano_mode == "SIMULATION" else "indisponible"
            else:
                allowed = api.get("allowed_current")
                requested_api = api.get("requested_current")
                api_text = "acu %s · amp %s" % (
                    "—" if allowed is None else format_amp(allowed, " A"),
                    "—" if requested_api is None else format_amp(requested_api, " A"),
                )
            mode = " (%s)" % self.nano_mode if self.nano_mode else ""
            self.wallbox_details[name].set("NanoPi%s : API : %s" % (mode, api_text))

    def animate_preview(self):
        try:
            self.update_preview()
            self.root.after(250, self.animate_preview)
        except tk.TclError:
            pass

    def send_nfc(self):
        self.nfc_pending = True
        self.client.send_nfc()

    def show_status(self, result):
        self.error.set("")
        if "setpoints" in result and isinstance(result.get("setpoints"), dict):
            values = result["setpoints"]
            self.nano_setpoints = {
                "a": values.get("a", values.get("A")),
                "b": values.get("b", values.get("B")),
            }
        state = result.get("state", "?")
        peer = result.get("peer_ip") or "?"
        grace = result.get("grace_remaining")
        suffix = "" if grace is None else " · reconnexion %.0f s" % grace
        offset = result.get("time_offset")
        if isinstance(offset, (int, float)) and offset > 0:
            suffix += " · temps simulé +%.0f s" % offset
        self.status.set("Session %s · PC %s%s" % (state, peer, suffix))
        self.update_preview()

    def show_error(self, message):
        self.error.set(message)

    def close(self):
        self.client.close()


def main():
    root = tk.Tk()
    SimulationApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
