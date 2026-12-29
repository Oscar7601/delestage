import base64
import json
import math
import os
import re
import tempfile
import threading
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

GOE_IMAGE_WIDTH = 800
GOE_IMAGE_HEIGHT = 1280
GOE_PHOTO_SUBSAMPLE = 8
GOE_RING_CENTER_X = 399.3186570662448
GOE_RING_CENTER_Y = 868.5275352648889
GOE_RING_RADIUS = 272.443792665552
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


def format_amp(value, suffix=" A/ph"):
    if value is None:
        return "indisponible"
    try:
        return "%.1f%s" % (float(value), suffix)
    except (TypeError, ValueError):
        return "indisponible"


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


class GoECoreWidget(ttk.Frame):
    def __init__(self, parent, nom_borne):
        super().__init__(parent)
        self.nom_borne = nom_borne
        self.angle_idx = 0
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
        self.canvas.pack()
        self.canvas.create_image(0, 0, image=self.photo, anchor=tk.NW)
        self.led_ids = []
        scale_x = self.photo.width() / GOE_IMAGE_WIDTH
        scale_y = self.photo.height() / GOE_IMAGE_HEIGHT
        for index in range(GOE_LED_COUNT):
            angle = math.radians(index * (360.0 / GOE_LED_COUNT) - 90.0)
            x = (GOE_RING_CENTER_X + GOE_RING_RADIUS * math.cos(angle)) * scale_x
            y = (GOE_RING_CENTER_Y + GOE_RING_RADIUS * math.sin(angle)) * scale_y
            led = self.canvas.create_oval(x - 3.2, y - 3.2, x + 3.2, y + 3.2, fill="#2b303a", outline="")
            self.led_ids.append(led)
        self.lbl_info = tk.Label(
            self,
            text="0.00 kW | 0.0 A/ph | 3P",
            font=("Consolas", 9, "bold"),
            bg=CARD,
            fg=TEXT,
        )
        self.lbl_info.pack(pady=(2, 0))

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

    def mettre_a_jour(self, branchee, en_pause, phases, amp_reelle, puissance_kw, en_panne=False):
        couleurs = ["#2b303a"] * GOE_LED_COUNT
        if not branchee:
            for index in range(0, GOE_LED_COUNT, 4):
                couleurs[index] = MUTED
            self._appliquer_leds(couleurs)
            self._appliquer_info("0.00 kW | 0.0 A/ph | %dP" % phases, MUTED)
            return
        if amp_reelle is None:
            self._appliquer_leds(["#1d4e6e"] * GOE_LED_COUNT)
            self._appliquer_info("Consigne NanoPi indisponible", MUTED)
            return
        if en_pause or amp_reelle <= 0.2:
            self._appliquer_leds(["#1d4e6e"] * GOE_LED_COUNT)
            self._appliquer_info(
                "0.00 kW | 0.0 A/ph | %dP (Pause)" % phases,
                "#fbbf24",
            )
            return
        self.angle_idx = (self.angle_idx + 1) % GOE_LED_COUNT
        if phases == 1:
            tetes = [self.angle_idx]
        else:
            tetes = [
                self.angle_idx,
                (self.angle_idx + GOE_LED_COUNT // 3) % GOE_LED_COUNT,
                (self.angle_idx + 2 * GOE_LED_COUNT // 3) % GOE_LED_COUNT,
            ]
        for tete in tetes:
            couleurs[(tete - 2) % GOE_LED_COUNT] = "#0a4a8f"
            couleurs[(tete - 1) % GOE_LED_COUNT] = "#0077e6"
            couleurs[tete] = "#33b5ff"
        self._appliquer_leds(couleurs)
        suffixe = " [EEPROM]" if en_panne else ""
        self._appliquer_info(
            "%.2f kW | %.1f A/ph | %dP%s" % (puissance_kw, amp_reelle, phases, suffixe),
            "#fbbf24" if en_panne else ACCENT,
        )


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
                self.app.after(0, lambda: self.succeeded(action, result))
            except Exception as exc:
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
                self.run("start")
        elif action == "start":
            self.active = result.get("state") == "ACTIVE"
            self.start_heartbeat()
        elif action == "heartbeat":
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
        if not self.registered:
            self.start_after_register = True
            self.run("register")
        else:
            self.run("start")

    def stop(self):
        if self.registered:
            self.run("stop")

    def start_heartbeat(self):
        if not self.heartbeat_active and not self.closing:
            self.heartbeat_active = True
            self.app.root.after(0, self.heartbeat_loop)

    def heartbeat_loop(self):
        if self.closing or not self.registered:
            self.heartbeat_active = False
            return
        self.heartbeat()
        self.app.root.after(5000, self.heartbeat_loop)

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

    def close(self):
        self.closing = True
        self.heartbeat_active = False
        if self.registered and not self.busy:
            try:
                self.request("stop", timeout=1.0)
            except Exception:
                pass
        self.app.root.destroy()


class SimulationApp:
    def __init__(self, root):
        self.root = root
        root.title("Délestage — Simulation technicien")
        root.geometry("1100x900")
        root.minsize(950, 750)
        root.configure(bg=BG)
        self.fields = {}
        self.keba_active = tk.BooleanVar(value=False)
        self.nano_setpoints = {"a": None, "b": None}
        self.nano_currents = {"a": None, "b": None}
        self.nano_api = {"a": None, "b": None}
        self.nano_mode = None
        self.data_busy = False
        self.status = tk.StringVar(value="Session non enregistrée")
        self.error = tk.StringVar(value="")
        self.nfc_pending = False
        self.goe_widgets = {}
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
        style.configure("TButton", background=CARD, foreground=TEXT, bordercolor=BORDER)
        style.configure("TCheckbutton", background=BG, foreground=TEXT)
        style.configure("TRadiobutton", background=BG, foreground=TEXT)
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
        ttk.Label(frame, text="Simulation de charge et de tags NFC").pack(anchor=tk.W)
        ttk.Label(frame, textvariable=self.status).pack(anchor=tk.W, pady=(8, 2))
        ttk.Label(frame, textvariable=self.error, foreground="red").pack(anchor=tk.W)
        measurements = ttk.LabelFrame(frame, text="Mesures simulées (A)", padding=6)
        measurements.pack(fill=tk.X, pady=4)
        for column, (name, label, minimum, maximum) in enumerate((
            ("intro", "Introduction générale", -63, 63),
            ("appt_a", "Appartement A — mesure", 0, 35),
            ("appt_b", "Appartement B — hors Keba", 0, 35),
        )):
            group = ttk.LabelFrame(measurements, text=label, padding=6)
            group.grid(row=0, column=column, padx=6, sticky="nsew")
            measurements.columnconfigure(column, weight=1, uniform="measurements")
            for index in range(3):
                self.add_slider(
                    group,
                    "%s_%d" % (name, index),
                    "L%d" % (index + 1),
                    minimum,
                    maximum,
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
            card = ttk.LabelFrame(row, text=label, padding=6)
            card.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=6)
            self.goe_widgets[name] = GoECoreWidget(card, label)
            self.goe_widgets[name].pack()
            self.wallbox_details[name] = tk.StringVar()
            ttk.Label(
                card,
                textvariable=self.wallbox_details[name],
                justify=tk.LEFT,
                font=("Consolas", 8),
            ).pack(anchor=tk.W, pady=(2, 0))
        ttk.Label(
            wallboxes,
            text="Aperçu local : les demandes et les animations ne sont pas des consignes réelles. Les mesures agrégées sont envoyées au NanoPi.",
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
        ttk.Button(actions, text="Actualiser", command=self.client.heartbeat).pack(side=tk.LEFT, padx=3)
        ttk.Label(
            frame,
            text="Le démarrage est demandé à l'ouverture. Le NanoPi reste maître des bornes réelles et confirme SIMULATION après vérification Off. Fermez cette fenêtre pour demander l'arrêt.",
            wraplength=1040,
        ).pack(anchor=tk.W, pady=4)

    def refresh_nano_data(self):
        if self.data_busy:
            self.root.after(2000, self.refresh_nano_data)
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
        self.update_preview()
        self.root.after(2000, self.refresh_nano_data)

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
        payload = {
            "intro": self.vector("intro"),
            "appt_a": self.vector("appt_a"),
            "appt_b": self.aggregated_appt_b(),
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
            choice = self.fields["car_" + name].get()
            setpoint = self.nano_setpoint(name)
            requested = self.requested_current(name)
            phases = self.phase_count(name)
            connected = choice in ("triphase", "monophase", "pause")
            paused = choice == "pause"
            current = delivered_current(setpoint, requested, connected, paused)
            current_value = 0.0 if current is None else current
            power = current_value * (3 if phases == 3 else 1) * 0.230
            self.goe_widgets[name].mettre_a_jour(
                connected,
                paused or (current is not None and current <= 0.2),
                phases,
                current,
                power,
            )
            raw_setpoint = self.nano_setpoints.get(name)
            if isinstance(raw_setpoint, dict) and raw_setpoint.get("off"):
                setpoint_text = "Off"
            else:
                setpoint_text = format_amp(setpoint)
            actual = self.nano_currents.get(name)
            if actual is None:
                actual_text = "indisponible"
            else:
                try:
                    actual_text = "L1/L2/L3 = %s A" % " / ".join("%.1f" % float(value) for value in actual)
                except (TypeError, ValueError):
                    actual_text = "indisponible"
            api = self.nano_api.get(name)
            if not api or not api.get("valid"):
                api_text = "indisponible"
            else:
                allowed = api.get("allowed_current")
                requested_api = api.get("requested_current")
                api_text = "acu %s · amp %s" % (
                    "—" if allowed is None else format_amp(allowed, " A"),
                    "—" if requested_api is None else format_amp(requested_api, " A"),
                )
            mode = " (%s)" % self.nano_mode if self.nano_mode else ""
            self.wallbox_details[name].set(
                "NanoPi%s : consigne %s\nDemande voiture (GUI) : %.1f A/ph\nDélivré NanoPi : %s\nAPI : %s"
                % (mode, setpoint_text, requested, actual_text, api_text)
            )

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
