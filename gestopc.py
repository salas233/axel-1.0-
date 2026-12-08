"""
GestoPC - Controla Windows con gestos de mano (segundo plano, ícono en bandeja).
Software libre (MIT). Todo se procesa en tu equipo: el video NO se guarda ni se envía.

GESTOS
  Puño -> mano abierta                    : ABRIR ventana  (Win+E por defecto)
  Mano abierta -> puño (mantenerlo)       : CERRAR ventana (Alt+F4)
  Pulgar + índice separados / juntos      : ZOOM (Ctrl + rueda)
  Índice + medio, mover mano arriba/abajo : SCROLL
  Solo índice levantado (pulgar guardado) : MOVER CURSOR
  Desde el modo cursor:
    "OK" (pulgar toca índice, otros 3 dedos estirados) : CLIC / ARRASTRAR / SELECCIONAR
    Pulgar toca el dedo MEDIO (índice, anular y meñique estirados) : DOBLE CLIC

MODO CABEZA (prueba) - se elige en Ajustes o en el menú de la bandeja.
  Es EXCLUSIVO: con el modo cabeza activo no se detectan las manos (y viceversa).
  Mover la cabeza mueve el cursor. Parpadeo largo = clic, boca abierta = arrastrar,
  cejas arriba = clic derecho. Ctrl+Alt+H recentra el punto neutro.

CONTROLES
  Ctrl+Alt+G  -> pausar / reanudar (al pausar se apaga la cámara)
  Ícono de bandeja -> ajustes y calibración, vista previa, iniciar con Windows, salir

INSTALACIÓN (Python 3.10 - 3.12)
  pip install -r requirements.txt
"""
import ctypes
import json
import math
import os
import sys
import threading
import time
import winreg
import winsound
from collections import Counter, deque

try:  # coordenadas reales de pantalla aunque uses escalado de Windows
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

import cv2
import mediapipe as mp
import pystray
from PIL import Image, ImageDraw
from pynput.keyboard import Controller as Keyboard, GlobalHotKeys, Key
from pynput.mouse import Button, Controller as Mouse

VERSION = "1.0.0"
APP_NAME = "GestoPC"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
SCREEN_W = ctypes.windll.user32.GetSystemMetrics(0)
SCREEN_H = ctypes.windll.user32.GetSystemMetrics(1)

# ============================ CONFIGURACIÓN ============================
# Estos valores son los de fábrica. Se pueden cambiar desde la ventana de
# Ajustes (ícono de bandeja) y se guardan en %APPDATA%\GestoPC\config.json
CAMERA_INDEX = 0
FRAME_W, FRAME_H = 640, 480
CAMERA_FPS = 30            # fps pedidos a la cámara (se procesa siempre el frame más reciente)
FPS_IDLE = 10              # fps de análisis cuando no hay manos (ahorra CPU)
IDLE_AFTER_S = 3.0         # segundos sin mano para pasar a modo ahorro
RECOG_LEVEL = 3            # 1 = lento y estable ... 4 = rápido (define HIST_LEN / HIST_MIN)

# --- abrir / cerrar ---
HOLD_S = 0.30              # tiempo mínimo que se mantiene la pose inicial
CLOSE_CONFIRM_S = 0.50     # el puño debe mantenerse este tiempo para cerrar
TRANSITION_MAX_S = 0.9     # tiempo máximo entre una pose y la otra
OPEN_COOLDOWN_S = 0.8      # pausa tras "abrir"
REARM_S = 0.5              # tras "cerrar": bajar la mano / hacer otro gesto

# --- zoom / scroll ---
ZOOM_STEP = 0.10
ZOOM_SMOOTH = 0.4
SCROLL_STEP = 0.05
ACTIVATE_S = 0.10          # la pose debe sostenerse esto antes de mover cursor / scroll

# --- cursor ---
CURSOR_ENABLED = True
ACTIVE_ZONE = (0.20, 0.15, 0.80, 0.70)   # zona de la imagen (espejada) usada por el cursor
CURSOR_MODE = "relative"   # "relative" (como trackpad, sin saltos) o "absolute"
CURSOR_GAIN = 1.4          # (relative) cuánto se mueve el cursor por cada movimiento de mano
CURSOR_MIN_CUTOFF = 1.5    # menor = más firme contra el temblor
CURSOR_BETA = 0.01         # mayor = menos retraso al mover rápido
CLICK_STICKY_PX = 25       # tras apretar, el cursor no se mueve hasta pasar este radio
PINCH_ON = 0.30            # sensibilidad del "OK" (clic)
MIDPINCH_ON = 0.30         # sensibilidad del doble clic (pulgar + medio)
PINCH_HYST = 0.15          # histéresis: el gesto se suelta a PINCH_ON + PINCH_HYST
CURSOR_GRACE_S = 1.0       # tiempo que el cursor "sigue activo" mientras cambiás de gesto
THUMB_RATIO = 1.2          # sensibilidad del pulgar (menor = lo considera extendido más fácil)
EXT_RATIO = 1.08           # sensibilidad de "dedo estirado"

# clic por permanencia (accesibilidad): quedarse quieto con el índice = clic
DWELL_CLICK = False
DWELL_S = 1.0
DWELL_RADIUS = 25

# --- modo de control: "hands" (manos) o "head" (cabeza). Solo uno a la vez. ---
CONTROL_MODE = "hands"

# --- modo cabeza (prueba) ---
HEAD_GAIN = 2.0            # mayor = menos movimiento de cabeza para recorrer la pantalla
HEAD_MIN_CUTOFF = 1.0      # menor = más firme contra el temblor
HEAD_BETA = 0.02           # mayor = menos retraso al mover rápido
HEAD_BLINK_CLICK = True    # ojos cerrados un rato = clic izquierdo
HEAD_BLINK_S = 0.5         # cuánto tienen que estar cerrados (los parpadeos naturales no cuentan)
HEAD_MOUTH_DRAG = True     # boca abierta = mantener el botón (arrastrar / seleccionar)
HEAD_MOUTH_ON = 0.40       # apertura de boca necesaria
HEAD_BROW_RCLICK = True    # cejas levantadas = clic derecho
HEAD_BROW_RATIO = 1.18     # cuánto hay que subirlas respecto a lo normal
HEAD_RANGE_X = 0.10        # fracción del ancho de imagen que equivale a recorrer la pantalla (con gain 1)
HEAD_RANGE_Y = 0.08
HEAD_BLINK_RATIO = 0.60    # ojo "cerrado" = apertura menor a este % de la normal
HEAD_MOUTH_HOLD_S = 0.30
HEAD_BROW_HOLD_S = 0.50

FEEDBACK_SOUND = True
SHOW_PREVIEW = False
TOGGLE_HOTKEY = "<ctrl>+<alt>+g"
RECENTER_HOTKEY = "<ctrl>+<alt>+h"

# Opciones que se pueden ajustar y guardar
TUNABLE_KEYS = [
    "CAMERA_INDEX", "RECOG_LEVEL", "HOLD_S", "CLOSE_CONFIRM_S", "ACTIVATE_S",
    "ZOOM_STEP", "SCROLL_STEP", "CURSOR_MODE", "CURSOR_GAIN", "CURSOR_MIN_CUTOFF",
    "CURSOR_BETA", "CLICK_STICKY_PX", "PINCH_ON", "MIDPINCH_ON", "THUMB_RATIO",
    "EXT_RATIO", "DWELL_CLICK", "DWELL_S", "FEEDBACK_SOUND",
    "CONTROL_MODE", "HEAD_GAIN", "HEAD_MIN_CUTOFF", "HEAD_BETA", "HEAD_BLINK_CLICK",
    "HEAD_BLINK_S", "HEAD_MOUTH_DRAG", "HEAD_MOUTH_ON", "HEAD_BROW_RCLICK", "HEAD_BROW_RATIO",
]
DEFAULTS = {k: globals()[k] for k in TUNABLE_KEYS}
RECOG_MAP = {1: (7, 5), 2: (6, 4), 3: (5, 3), 4: (4, 2)}   # nivel -> (HIST_LEN, HIST_MIN)

PRESETS = {
    "Predeterminado": dict(DEFAULTS),
    "Temblor / movilidad reducida": {
        "CURSOR_GAIN": 1.0, "CURSOR_MIN_CUTOFF": 0.6, "CURSOR_BETA": 0.005,
        "CLICK_STICKY_PX": 45, "RECOG_LEVEL": 2, "HOLD_S": 0.5, "CLOSE_CONFIRM_S": 1.0,
        "ACTIVATE_S": 0.3, "DWELL_CLICK": True, "DWELL_S": 1.5,
        "HEAD_GAIN": 1.5, "HEAD_MIN_CUTOFF": 0.6, "HEAD_BLINK_S": 0.7,
    },
    "Rápido (usuarios con práctica)": {
        "CURSOR_GAIN": 1.8, "CURSOR_MIN_CUTOFF": 2.5, "RECOG_LEVEL": 4,
        "HOLD_S": 0.2, "CLOSE_CONFIRM_S": 0.4, "ACTIVATE_S": 0.05,
    },
}


def apply_derived():
    """Valores que se calculan a partir de otros ajustes."""
    g = globals()
    g["HIST_LEN"], g["HIST_MIN"] = RECOG_MAP.get(int(RECOG_LEVEL), RECOG_MAP[3])
    g["PINCH_OFF"] = PINCH_ON + PINCH_HYST
    g["MIDPINCH_OFF"] = MIDPINCH_ON + PINCH_HYST


def set_value(key, v):
    d = DEFAULTS[key]
    if isinstance(d, bool):
        v = bool(v)
    elif isinstance(d, int):
        v = int(round(float(v)))
    elif isinstance(d, float):
        v = float(v)
    else:
        v = str(v)
        if key == "CONTROL_MODE" and v not in ("hands", "head"):
            v = "hands"
    globals()[key] = v
    apply_derived()


def settings_path():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, APP_NAME, "config.json")


def load_settings():
    """Carga la configuración guardada. Devuelve False si es la primera vez."""
    try:
        with open(settings_path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        apply_derived()
        return False
    for k, v in data.items():
        if k in DEFAULTS:
            try:
                set_value(k, v)
            except (TypeError, ValueError):
                pass
    apply_derived()
    return True


def save_settings():
    try:
        os.makedirs(os.path.dirname(settings_path()), exist_ok=True)
        with open(settings_path(), "w", encoding="utf-8") as f:
            json.dump({k: globals()[k] for k in TUNABLE_KEYS}, f, indent=2, ensure_ascii=False)
    except OSError:
        pass


apply_derived()

# ============================== ACCIONES ===============================
kb = Keyboard()
mouse = Mouse()


def hotkey(*keys):
    for k in keys:
        kb.press(k)
    for k in reversed(keys):
        kb.release(k)


def beep(freq=900, ms=70):
    if FEEDBACK_SOUND:
        try:
            winsound.Beep(freq, ms)
        except Exception:
            pass


def beep_async(freq=900, ms=70):
    threading.Thread(target=beep, args=(freq, ms), daemon=True).start()


def open_window():
    """Cambiá esto por lo que quieras que 'abrir ventana' signifique."""
    # Alternativas: hotkey(Key.cmd, Key.up) maximizar | hotkey(Key.ctrl, 'n') nueva ventana
    hotkey(Key.cmd, "e")      # Explorador de archivos
    beep(1000)


def close_window():
    hotkey(Key.alt, Key.f4)
    beep(500, 120)


def zoom_scroll(steps):
    with kb.pressed(Key.ctrl):
        mouse.scroll(0, steps)


# ============================ CLASIFICADOR =============================
NONE, OPEN, FIST, ZOOM, PEACE, POINT, PINCH, MIDPINCH, OTHER = (
    "none", "open", "fist", "zoom", "peace", "point", "pinch", "midpinch", "other")


def dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def features(p):
    """Medidas de la mano (independientes del tamaño y la rotación). Se usan para
    clasificar y para calibrar."""
    wrist = p[0]
    size = dist(p[0], p[9]) or 1.0

    def r(tip, pip):
        return dist(p[tip], wrist) / (dist(p[pip], wrist) or 1.0)

    return {
        "ext": [r(8, 6), r(12, 10), r(16, 14), r(20, 18)],     # índice, medio, anular, meñique
        "thumb": dist(p[4], p[17]) / (dist(p[2], p[17]) or 1.0),
        "pinch": dist(p[4], p[8]) / size,                       # pulgar - índice
        "midp": dist(p[4], p[12]) / size,                       # pulgar - medio
    }


def classify(p, prev=NONE):
    """p = 21 puntos (x, y) en píxeles."""
    f = features(p)
    idx, mid, rng, pnk = [e > EXT_RATIO for e in f["ext"]]
    thumb = f["thumb"] > THUMB_RATIO
    n = idx + mid + rng + pnk
    pinch_d, midp_d = f["pinch"], f["midp"]

    # "OK": pulgar toca el índice y los otros dedos están estirados -> clic / arrastre
    if (pinch_d < (PINCH_OFF if prev == PINCH else PINCH_ON)
            and pinch_d <= midp_d and (mid + rng + pnk) >= 2):
        return PINCH
    # pulgar toca el medio, índice/anular/meñique estirados -> doble clic
    if (midp_d < (MIDPINCH_OFF if prev == MIDPINCH else MIDPINCH_ON)
            and midp_d < pinch_d and (idx + rng + pnk) >= 2):
        return MIDPINCH
    if n == 4:
        return OPEN
    if n == 0:
        return FIST
    if idx and thumb and n == 1:
        return ZOOM
    if idx and not thumb and n == 1:
        return POINT
    if idx and mid and not rng and not pnk:
        return PEACE
    return OTHER


# ============================== CALIBRACIÓN ============================
CAL_STEPS = [
    ("open", "Mano ABIERTA, todos los dedos estirados"),
    ("fist", "PUÑO cerrado"),
    ("point", "Solo el ÍNDICE levantado, con el pulgar guardado"),
    ("zoom", "Pulgar e índice estirados y separados (forma de L)"),
    ("ok", "Gesto OK: el pulgar toca el ÍNDICE y los otros 3 dedos estirados"),
    ("okmid", "El pulgar toca el dedo MEDIO y los otros 3 dedos estirados"),
]


def _pct(vals, q):
    v = sorted(vals)
    return v[min(len(v) - 1, int(q * len(v)))] if v else None


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


class Calibrator:
    """Mide TU mano en cada gesto y calcula los umbrales a medida."""
    MIN_SAMPLES = 8

    def __init__(self):
        self.data = {k: [] for k, _ in CAL_STEPS}
        self.current = None

    def add(self, f):
        if self.current:
            self.data[self.current].append(f)

    def _ok(self, k):
        return len(self.data[k]) >= self.MIN_SAMPLES

    def compute(self):
        d, res, notes = self.data, {}, []

        if self._ok("open") and self._ok("fist"):
            open_min = _pct([min(f["ext"]) for f in d["open"]], 0.1)
            fist_max = _pct([max(f["ext"]) for f in d["fist"]], 0.9)
            if open_min > fist_max:
                res["EXT_RATIO"] = round(_clamp((open_min + fist_max) / 2, 1.0, 1.4), 3)
            else:
                notes.append("No se distinguió bien la mano abierta del puño.")
        else:
            notes.append("Faltaron datos de mano abierta o puño.")

        if self._ok("point") and self._ok("zoom"):
            tucked = _pct([f["thumb"] for f in d["point"]], 0.9)
            out = _pct([f["thumb"] for f in d["zoom"]], 0.1)
            if out > tucked:
                res["THUMB_RATIO"] = round(_clamp((out + tucked) / 2, 1.0, 2.0), 3)
            else:
                notes.append("No se distinguió bien el pulgar guardado del extendido.")
        else:
            notes.append("Faltaron datos del pulgar.")

        for step, field, key, name in (("ok", "pinch", "PINCH_ON", "OK"),
                                       ("okmid", "midp", "MIDPINCH_ON", "doble clic")):
            if self._ok(step) and self._ok("open"):
                touch = _pct([f[field] for f in d[step]], 0.9)
                apart = _pct([f[field] for f in d["open"]], 0.5)
                if apart > touch * 1.25:
                    res[key] = round(_clamp(touch + 0.35 * (apart - touch), 0.12, 0.5), 3)
                else:
                    notes.append(f"No se distinguió bien el gesto de {name}.")
            else:
                notes.append(f"Faltaron datos del gesto de {name}.")
        return res, notes


# ======================== FILTRO DEL CURSOR ============================
class OneEuro:
    """Filtro 'One Euro': suave cuando vas lento, sin retraso cuando vas rápido."""

    def __init__(self, min_cutoff, beta, dcutoff=1.0):
        self.min_cutoff, self.beta, self.dcutoff = min_cutoff, beta, dcutoff
        self.reset()

    def reset(self):
        self.x, self.dx, self.t = None, 0.0, None

    @staticmethod
    def _alpha(cutoff, dt):
        tau = 1.0 / (2 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def __call__(self, x, t):
        if self.x is None:
            self.x, self.t, self.dx = x, t, 0.0
            return x
        dt = max(t - self.t, 1e-3)
        self.t = t
        dx = (x - self.x) / dt
        self.dx += self._alpha(self.dcutoff, dt) * (dx - self.dx)
        cutoff = self.min_cutoff + self.beta * abs(self.dx)
        self.x += self._alpha(cutoff, dt) * (x - self.x)
        return self.x


# ======================== MÁQUINA DE ESTADOS ===========================
class GestureEngine:
    def __init__(self):
        self.hist = deque(maxlen=HIST_LEN)
        self.raw_pose = NONE
        self.stable = NONE
        self.stable_since = time.time()
        self.anchor, self.anchor_dur, self.anchor_end = None, 0.0, 0.0
        self.need_rearm = False
        self.cooldown_until = 0.0
        self.pending_close = False
        self.close_progress = 0.0
        self.zoom_ref = self.zoom_d = None
        self.scroll_ref = None
        self.frame_h = FRAME_H
        # cursor
        self.cur = None
        self._mode = CURSOR_MODE
        self.fx = OneEuro(CURSOR_MIN_CUTOFF, CURSOR_BETA)
        self.fy = OneEuro(CURSOR_MIN_CUTOFF, CURSOR_BETA)
        self.base = (0, 0)
        self.hand0 = (0.0, 0.0)
        self.cursor_last = 0.0
        self.midfired = False
        self.pressed = False
        self.dragging = False
        self.press_pos = (0, 0)
        self.dwell_anchor = None
        self.dwell_start = 0.0
        self.dwell_done = False

    # ------------------------------------------------------------------
    def update(self, pose, p, now, w, h):
        # ajustes que se pueden cambiar en vivo
        if self.hist.maxlen != HIST_LEN:
            self.hist = deque(self.hist, maxlen=HIST_LEN)
        self.fx.min_cutoff = self.fy.min_cutoff = CURSOR_MIN_CUTOFF
        self.fx.beta = self.fy.beta = CURSOR_BETA
        if self._mode != CURSOR_MODE:
            self._mode, self.cur = CURSOR_MODE, None

        self.frame_h = h
        self.raw_pose = pose
        self.hist.append(pose)
        cand, cnt = Counter(self.hist).most_common(1)[0]
        if cnt >= HIST_MIN and cand != self.stable:
            self._change(cand, now)

        # Rearme (solo tras CERRAR): otro gesto o bajar la mano
        if (self.need_rearm and self.stable not in (OPEN, FIST)
                and now - self.stable_since >= REARM_S):
            self.need_rearm = False

        # Confirmación de cierre (puño sostenido)
        if self.pending_close:
            if self.stable != FIST:
                self.pending_close, self.close_progress = False, 0.0
            else:
                self.close_progress = min(1.0, (now - self.stable_since) / CLOSE_CONFIRM_S)
                if self.close_progress >= 1.0:
                    self.pending_close, self.close_progress = False, 0.0
                    self.need_rearm = True
                    threading.Thread(target=close_window, daemon=True).start()

        # Zoom
        if self.stable == ZOOM and pose == ZOOM:
            self._zoom(p)
        else:
            self.zoom_ref = self.zoom_d = None

        # Scroll
        if self.stable == PEACE and pose == PEACE and now - self.stable_since >= ACTIVATE_S:
            self._scroll(p)
        else:
            self.scroll_ref = None

        # Cursor + clic
        self._cursor_logic(pose, p, now, w, h)

    # ------------------------------------------------------------------
    def _change(self, new, now):
        old = self.stable
        if old in (OPEN, FIST):
            self.anchor, self.anchor_dur, self.anchor_end = old, now - self.stable_since, now
        self.stable, self.stable_since = new, now

        if new in (OPEN, FIST):
            a = self.anchor
            valid = (a and a != new and self.anchor_dur >= HOLD_S
                     and now - self.anchor_end <= TRANSITION_MAX_S)
            self.anchor = None
            if valid and not self.need_rearm and now >= self.cooldown_until:
                if new == OPEN:          # puño -> abierta : abrir
                    self.cooldown_until = now + OPEN_COOLDOWN_S
                    threading.Thread(target=open_window, daemon=True).start()
                else:                    # abierta -> puño : cerrar (con confirmación)
                    self.pending_close = True

    # ------------------------------------------------------------------
    def _zoom(self, p):
        size = dist(p[0], p[9]) or 1.0
        d = dist(p[4], p[8]) / size
        if self.zoom_ref is None:
            self.zoom_ref = self.zoom_d = d
            return
        self.zoom_d += ZOOM_SMOOTH * (d - self.zoom_d)
        steps = int((self.zoom_d - self.zoom_ref) / ZOOM_STEP)
        if steps:
            zoom_scroll(steps)           # separar dedos = acercar
            self.zoom_ref += steps * ZOOM_STEP

    def _scroll(self, p):
        y = p[9][1]
        if self.scroll_ref is None:
            self.scroll_ref = y
            return
        steps = int((self.scroll_ref - y) / (SCROLL_STEP * self.frame_h))
        if steps:
            mouse.scroll(0, steps)       # mano arriba = scroll arriba
            self.scroll_ref -= steps * SCROLL_STEP * self.frame_h

    # ------------------------------------------------------------------
    def _cursor_logic(self, pose, p, now, w, h):
        if not CURSOR_ENABLED:
            return
        in_cursor = self.stable in (POINT, PINCH, MIDPINCH)
        if in_cursor:
            self.cursor_last = now
        elif self.cur is not None and now - self.cursor_last > CURSOR_GRACE_S:
            self.cur = None                      # el cursor deja de estar "activo"
            self.dwell_anchor = None

        # mover: solo se empieza apuntando con el índice; el "OK" sigue moviendo
        if p and self.stable in (POINT, PINCH) and pose in (POINT, PINCH):
            can_move = self.cur is not None or (
                self.stable == POINT and now - self.stable_since >= ACTIVATE_S)
            if can_move:
                self._move_cursor(p, w, h, now)
                self._dwell(now)

        # clic / arrastre (OK)
        want_press = self.stable == PINCH and self.cur is not None
        if want_press and not self.pressed:
            self.pressed, self.dragging = True, False
            self.press_pos = (self.cur[0], self.cur[1])
            mouse.press(Button.left)
            beep_async(1100, 40)
        elif not want_press and self.pressed:
            self.release()

        # doble clic (pulgar + medio), una sola vez por gesto
        if self.stable == MIDPINCH:
            if not self.midfired and self.cur is not None and not self.pressed:
                self.midfired = True
                mouse.click(Button.left, 2)
                beep_async(1300, 60)
        else:
            self.midfired = False

    def _move_cursor(self, p, w, h, now):
        nx = 1 - p[9][0] / w                  # espejado, 0..1
        ny = p[9][1] / h
        x0, y0, x1, y1 = ACTIVE_ZONE
        first = self.cur is None

        if CURSOR_MODE == "absolute":
            tx = min(max((nx - x0) / (x1 - x0), 0.0), 1.0) * (SCREEN_W - 1)
            ty = min(max((ny - y0) / (y1 - y0), 0.0), 1.0) * (SCREEN_H - 1)
        else:   # relative: parte de donde ya está el cursor, sin saltos
            if first:
                self.base = tuple(mouse.position)
                self.hand0 = (nx, ny)
            tx = self.base[0] + (nx - self.hand0[0]) / (x1 - x0) * SCREEN_W * CURSOR_GAIN
            ty = self.base[1] + (ny - self.hand0[1]) / (y1 - y0) * SCREEN_H * CURSOR_GAIN
            tx = min(max(tx, 0.0), SCREEN_W - 1)
            ty = min(max(ty, 0.0), SCREEN_H - 1)

        if first:
            self.fx.reset()
            self.fy.reset()
            self.fx(tx, now)
            self.fy(ty, now)
            self.cur = [tx, ty]
            mouse.position = (int(tx), int(ty))
            return

        fx, fy = self.fx(tx, now), self.fy(ty, now)
        # mientras se aprieta, el cursor queda fijo hasta que realmente arrastrás
        if self.pressed and not self.dragging:
            if math.hypot(tx - self.press_pos[0], ty - self.press_pos[1]) < CLICK_STICKY_PX:
                return
            self.dragging = True
        self.cur = [fx, fy]
        mouse.position = (int(fx), int(fy))

    def _dwell(self, now):
        if not DWELL_CLICK or self.stable != POINT or self.pressed or self.cur is None:
            self.dwell_anchor = None
            return
        c = (self.cur[0], self.cur[1])
        if self.dwell_anchor is None or dist(c, self.dwell_anchor) > DWELL_RADIUS:
            self.dwell_anchor, self.dwell_start, self.dwell_done = c, now, False
        elif not self.dwell_done and now - self.dwell_start >= DWELL_S:
            self.dwell_done = True
            mouse.click(Button.left)
            beep_async(1100, 40)

    def release(self):
        """Suelta el botón del mouse si quedó apretado (al pausar, salir o soltar el gesto)."""
        if self.pressed:
            mouse.release(Button.left)
            self.pressed = False
        self.dragging = False


# ============================ MODO CABEZA ==============================
R_EYE = (33, 160, 158, 133, 153, 144)       # puntos de FaceMesh: ojo derecho
L_EYE = (362, 385, 387, 263, 373, 380)      # ojo izquierdo
NOSE_IDS = (1, 2, 4, 5)                     # promedio de varios puntos = menos temblor


def _ear(p, ids):
    """Apertura del ojo (Eye Aspect Ratio)."""
    a, b, c, d, e, f = (p[i] for i in ids)
    return (dist(b, f) + dist(c, e)) / (2.0 * (dist(a, d) or 1.0))


def nose_point(p):
    return (sum(p[i][0] for i in NOSE_IDS) / len(NOSE_IDS),
            sum(p[i][1] for i in NOSE_IDS) / len(NOSE_IDS))


class HeadEngine:
    """Cursor con la cabeza + clic con gestos de la cara. Solo se usa en modo cabeza."""

    def __init__(self):
        self.fx = OneEuro(HEAD_MIN_CUTOFF, HEAD_BETA)
        self.fy = OneEuro(HEAD_MIN_CUTOFF, HEAD_BETA)
        self.neutral = None
        self.base = (0, 0)
        self.cur = None
        self.last_seen = time.time()
        self.ear_hist = deque(maxlen=150)
        self.brow_hist = deque(maxlen=300)
        self.closed_since = None
        self.blink_fired = False
        self.mouth_since = None
        self.pressed = False
        self.brow_since = None
        self.brow_fired = False
        self.dwell_anchor = None
        self.dwell_start = 0.0
        self.dwell_done = False
        self.state = {"closed": False, "mouth": False, "brow": False}

    def reset_neutral(self):
        """El punto actual de la cabeza pasa a ser el 'centro' y el cursor sigue donde está."""
        self.neutral = None
        self.cur = None
        self.fx.reset()
        self.fy.reset()

    def release(self):
        if self.pressed:
            mouse.release(Button.left)
            self.pressed = False

    def lost(self, now):
        """No se ve la cara."""
        self.release()
        self.closed_since = self.mouth_since = self.brow_since = None
        self.state = {"closed": False, "mouth": False, "brow": False}
        if now - self.last_seen > 2.0:
            self.neutral = None          # al volver, se reengancha donde esté el cursor

    # ------------------------------------------------------------------
    def update(self, p, now, w, h):
        self.fx.min_cutoff = self.fy.min_cutoff = HEAD_MIN_CUTOFF
        self.fx.beta = self.fy.beta = HEAD_BETA
        self.last_seen = now

        eye_d = dist(p[33], p[263]) or 1.0
        vx = -(p[263][1] - p[33][1]) / eye_d          # "hacia abajo" en el plano de la cara
        vy = (p[263][0] - p[33][0]) / eye_d

        # ---- expresiones ----
        ear = (_ear(p, R_EYE) + _ear(p, L_EYE)) / 2.0
        mar = dist(p[13], p[14]) / (dist(p[61], p[291]) or 1.0)
        brow = (((p[168][0] - p[105][0]) + (p[168][0] - p[334][0])) * vx
                + ((p[168][1] - p[105][1]) + (p[168][1] - p[334][1])) * vy) / 2.0 / eye_d

        self.ear_hist.append(ear)
        open_ear = _pct(self.ear_hist, 0.9) if len(self.ear_hist) >= 30 else None
        closed = open_ear is not None and ear < HEAD_BLINK_RATIO * open_ear

        base_brow = _pct(self.brow_hist, 0.5) if len(self.brow_hist) >= 60 else None
        raised = base_brow is not None and base_brow > 0 and brow > base_brow * HEAD_BROW_RATIO
        if not raised and not closed:
            self.brow_hist.append(brow)

        opened = mar > (HEAD_MOUTH_ON - 0.15 if self.pressed else HEAD_MOUTH_ON)
        self.state = {"closed": closed, "mouth": opened, "brow": raised}

        # ---- parpadeo largo = clic izquierdo ----
        if HEAD_BLINK_CLICK and closed:
            if self.closed_since is None:
                self.closed_since, self.blink_fired = now, False
            elif not self.blink_fired and now - self.closed_since >= HEAD_BLINK_S:
                self.blink_fired = True
                mouse.click(Button.left)
                beep_async(1100, 50)
        elif not closed:
            self.closed_since = None

        # ---- boca abierta = mantener botón (arrastrar) ----
        if HEAD_MOUTH_DRAG and opened:
            if self.mouth_since is None:
                self.mouth_since = now
            elif not self.pressed and now - self.mouth_since >= HEAD_MOUTH_HOLD_S:
                self.pressed = True
                mouse.press(Button.left)
                beep_async(1100, 40)
        else:
            self.mouth_since = None
            self.release()

        # ---- cejas arriba = clic derecho ----
        if HEAD_BROW_RCLICK and raised:
            if self.brow_since is None:
                self.brow_since, self.brow_fired = now, False
            elif not self.brow_fired and now - self.brow_since >= HEAD_BROW_HOLD_S:
                self.brow_fired = True
                mouse.click(Button.right)
                beep_async(1300, 50)
        elif not raised:
            self.brow_since = None

        # ---- cursor ----
        nose = nose_point(p)
        nx, ny = 1 - nose[0] / w, nose[1] / h             # espejado, 0..1
        if self.neutral is None:                           # engancha: el cursor no salta
            self.neutral = (nx, ny)
            self.base = tuple(mouse.position)
            self.fx.reset()
            self.fy.reset()
            self.fx(self.base[0], now)
            self.fy(self.base[1], now)
            self.cur = [float(self.base[0]), float(self.base[1])]
            return
        g = max(HEAD_GAIN, 0.1)
        tx = self.base[0] + (nx - self.neutral[0]) / (HEAD_RANGE_X / g) * SCREEN_W
        ty = self.base[1] + (ny - self.neutral[1]) / (HEAD_RANGE_Y / g) * SCREEN_H
        tx = min(max(tx, 0.0), SCREEN_W - 1)
        ty = min(max(ty, 0.0), SCREEN_H - 1)
        fx, fy = self.fx(tx, now), self.fy(ty, now)
        if not closed:                                     # con los ojos cerrados el cursor se queda quieto
            self.cur = [fx, fy]
            mouse.position = (int(fx), int(fy))
            self._dwell(now)

    def _dwell(self, now):
        if not DWELL_CLICK or self.pressed or self.cur is None:
            self.dwell_anchor = None
            return
        c = (self.cur[0], self.cur[1])
        if self.dwell_anchor is None or dist(c, self.dwell_anchor) > DWELL_RADIUS:
            self.dwell_anchor, self.dwell_start, self.dwell_done = c, now, False
        elif not self.dwell_done and now - self.dwell_start >= DWELL_S:
            self.dwell_done = True
            mouse.click(Button.left)
            beep_async(1100, 40)


# ============================ INICIO CON WINDOWS =======================
def _launch_cmd():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    py = sys.executable
    pyw = py.replace("python.exe", "pythonw.exe")
    if os.path.exists(pyw):
        py = pyw
    return f'"{py}" "{os.path.abspath(__file__)}"'


def is_autostart():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


def set_autostart(enable):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enable:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, _launch_cmd())
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except OSError:
                pass


# ============================ CÁMARA (baja latencia) ===================
class Grabber(threading.Thread):
    """Lee la cámara sin parar y guarda solo el frame más reciente (sin cola = sin retraso)."""

    def __init__(self, cap):
        super().__init__(daemon=True)
        self.cap, self.frame, self.fid = cap, None, 0
        self.lock = threading.Lock()
        self.running = True

    def run(self):
        while self.running:
            ok, f = self.cap.read()
            if ok:
                with self.lock:
                    self.frame, self.fid = f, self.fid + 1
            else:
                time.sleep(0.01)

    def latest(self):
        with self.lock:
            return self.frame, self.fid

    def stop(self):
        self.running = False
        self.join(timeout=1.0)
        self.cap.release()


# ======================== VENTANA DE AJUSTES ===========================
SLIDERS = [
    ("CURSOR_GAIN", "Velocidad del cursor", 0.5, 3.0, 0.1,
     "Cuánto se mueve el cursor por cada movimiento de la mano."),
    ("CURSOR_MIN_CUTOFF", "Agilidad del cursor", 0.3, 4.0, 0.1,
     "Izquierda: más firme contra el temblor. Derecha: más ágil."),
    ("CLICK_STICKY_PX", "Tolerancia al hacer clic (píxeles)", 5, 80, 1,
     "Cuánto puede moverse la mano al hacer clic sin que se tome como arrastre."),
    ("RECOG_LEVEL", "Rapidez de reconocimiento", 1, 4, 1,
     "1 = lento y estable. 4 = rápido, pero con más falsos positivos."),
    ("HOLD_S", "Tiempo de pose antes de abrir / cerrar (s)", 0.1, 1.0, 0.05,
     "Cuánto hay que mantener el puño o la mano abierta antes de cambiar."),
    ("CLOSE_CONFIRM_S", "Mantener el puño para cerrar la ventana (s)", 0.2, 2.0, 0.1,
     "Más tiempo = menos cierres accidentales."),
    ("ACTIVATE_S", "Espera antes de mover cursor / scroll (s)", 0.0, 0.6, 0.05,
     "Evita movimientos involuntarios al cambiar de gesto."),
    ("PINCH_ON", "Sensibilidad del gesto OK (clic)", 0.15, 0.50, 0.01,
     "Mayor = se activa con los dedos más separados."),
    ("MIDPINCH_ON", "Sensibilidad del doble clic (pulgar + medio)", 0.15, 0.50, 0.01,
     "Mayor = se activa con los dedos más separados."),
    ("THUMB_RATIO", "Sensibilidad del pulgar", 1.0, 2.0, 0.05,
     "Si apuntando se confunde con zoom, subilo."),
    ("EXT_RATIO", "Sensibilidad de dedos estirados", 1.0, 1.4, 0.01,
     "Mayor = el dedo debe estar más estirado para contar."),
    ("ZOOM_STEP", "Sensibilidad del zoom", 0.04, 0.30, 0.01,
     "Menor = más zoom con menos movimiento de dedos."),
    ("SCROLL_STEP", "Sensibilidad del scroll", 0.02, 0.15, 0.01,
     "Menor = más scroll con menos movimiento de mano."),
    ("DWELL_S", "Tiempo para clic por permanencia (s)", 0.5, 3.0, 0.1,
     "Solo si activás el clic por permanencia."),
]
HEAD_SLIDERS = [
    ("HEAD_GAIN", "Velocidad del cursor con la cabeza", 0.5, 5.0, 0.1,
     "Mayor = menos movimiento de cabeza para recorrer la pantalla."),
    ("HEAD_MIN_CUTOFF", "Agilidad del cursor (cabeza)", 0.3, 4.0, 0.1,
     "Izquierda: más firme contra el temblor. Derecha: más ágil."),
    ("HEAD_BLINK_S", "Ojos cerrados para hacer clic (s)", 0.3, 1.5, 0.05,
     "Más tiempo = menos clics por parpadeos naturales."),
    ("HEAD_MOUTH_ON", "Apertura de boca para arrastrar", 0.25, 0.8, 0.01,
     "Mayor = hay que abrir más la boca."),
    ("HEAD_BROW_RATIO", "Cuánto subir las cejas (clic derecho)", 1.05, 1.5, 0.01,
     "Mayor = hay que subirlas más."),
]
CONTROL_LABELS = {"hands": "Manos", "head": "Cabeza (prueba)"}
MODE_LABELS = {"relative": "Relativo (como un trackpad)",
               "absolute": "Absoluto (la mano marca el punto de la pantalla)"}

HELP_TEXT = """GESTOS
  Puño -> mano abierta: abre el Explorador de archivos.
  Mano abierta -> puño (mantenelo un momento): cierra la ventana activa.
  Pulgar + índice (forma de L), separar o juntar: zoom.
  Índice y medio levantados, mano arriba o abajo: scroll.
  Solo el índice levantado (pulgar guardado): mueve el cursor.
  Desde ahí, gesto OK (pulgar toca el índice, otros dedos estirados): clic.
     Si lo mantenés y movés la mano: arrastrar o seleccionar.
  Pulgar toca el dedo medio (índice, anular y meñique estirados): doble clic.

MODO CABEZA (prueba)
  Se elige en Ajustes ("Modo de control") o en el menú de la bandeja.
  Es exclusivo: con el modo cabeza no se detectan las manos, y al revés.
  Mové la cabeza para mover el cursor (parte desde donde ya está).
  Ojos cerrados un rato (~0,5 s): clic. Boca abierta: mantiene el botón (arrastrar).
  Cejas levantadas: clic derecho. Ctrl+Alt+H: recentra el punto neutro.

ATAJOS
  Ctrl+Alt+G: pausar o reanudar (al pausar se apaga la cámara).
  Ctrl+Alt+H: (modo cabeza) usar la posición actual de la cabeza como centro.
  Ícono de la bandeja: ajustes, vista previa, iniciar con Windows y salir.

CONSEJOS
  - Buena luz de frente y fondo que no se parezca a tu piel.
  - Mano a 40-60 cm de la cámara, a la altura del pecho o del escritorio.
  - Funciona con cualquiera de las dos manos.
  - Si algo no se reconoce bien, usá "Calibrar mis gestos".
  - Con temblor o movilidad reducida, probá el preset correspondiente
    y activá el clic por permanencia.
  - Activá "Vista previa" desde la bandeja para ver qué gesto detecta.
"""

ABOUT_TEXT = f"""{APP_NAME} {VERSION}

Control de la computadora con gestos de mano.
Software libre (licencia MIT).

PRIVACIDAD
Todo se procesa en tu equipo. El video no se guarda
ni se envía a ningún lado, y no se necesita internet.
Mientras el programa está en pausa, la cámara se apaga.

Esta herramienta es una ayuda de accesibilidad y comodidad.
No es un dispositivo médico.

Tus ajustes se guardan en:
{settings_path()}
"""


class SettingsWindow:
    _open = False
    _lock = threading.Lock()

    @classmethod
    def open(cls, app):
        with cls._lock:
            if cls._open:
                return
            cls._open = True
        threading.Thread(target=cls._run, args=(app,), daemon=True).start()

    @classmethod
    def _run(cls, app):
        try:
            cls(app).show()
        except Exception as e:                      # nunca tumbar el programa por la ventana
            print("Error en la ventana de ajustes:", e)
        finally:
            cls._open = False

    def __init__(self, app):
        self.app = app
        self.vars = {}
        self.labels = {}
        self.cancelled = False

    # ---------------------------------------------------------------
    def show(self):
        import tkinter as tk
        from tkinter import messagebox, ttk
        self.tk, self.ttk, self.mb = tk, ttk, messagebox

        root = self.root = tk.Tk()
        root.title(f"{APP_NAME} - Ajustes")
        root.geometry("660x740")
        root.minsize(560, 520)

        nb = ttk.Notebook(root)
        nb.pack(fill="both", expand=True, padx=8, pady=8)
        self._tab_settings(nb)
        self._tab_text(nb, "Gestos", HELP_TEXT)
        self._tab_text(nb, "Acerca de", ABOUT_TEXT)

        bottom = ttk.Frame(root)
        bottom.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(bottom, text="Guardar y cerrar", command=self.close).pack(side="right")
        ttk.Button(bottom, text="Restablecer", command=self.reset).pack(side="right", padx=6)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.mainloop()

    def close(self):
        self.cancelled = True
        if self.app.calibrating:
            self.app.end_calibration()
        save_settings()
        self.root.destroy()

    # ---------------------------------------------------------------
    def _tab_text(self, nb, title, text):
        tk, ttk = self.tk, self.ttk
        f = ttk.Frame(nb)
        nb.add(f, text=title)
        t = tk.Text(f, wrap="word", relief="flat", padx=12, pady=12, font=("Segoe UI", 10))
        t.insert("1.0", text)
        t.config(state="disabled")
        t.pack(fill="both", expand=True)

    def _tab_settings(self, nb):
        tk, ttk = self.tk, self.ttk
        tab = ttk.Frame(nb)
        nb.add(tab, text="Ajustes")

        canvas = tk.Canvas(tab, highlightthickness=0)
        sb = ttk.Scrollbar(tab, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas)
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        win = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        canvas.bind_all("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))

        # --- modo de control, presets y calibración ---
        top = ttk.LabelFrame(inner, text="Modo de control, perfiles y calibración")
        top.pack(fill="x", padx=8, pady=8)
        mrow0 = ttk.Frame(top)
        mrow0.pack(fill="x", padx=8, pady=(6, 0))
        ttk.Label(mrow0, text="Modo de control:").pack(side="left")
        self.cmode = tk.StringVar(value=CONTROL_LABELS.get(CONTROL_MODE, "Manos"))
        cmc = ttk.Combobox(mrow0, textvariable=self.cmode, values=list(CONTROL_LABELS.values()),
                           state="readonly", width=22)
        cmc.pack(side="left", padx=6)
        cmc.bind("<<ComboboxSelected>>", self._control_mode_changed)
        ttk.Label(top, text="Solo funciona un modo a la vez: manos o cabeza.",
                  foreground="#666666").pack(anchor="w", padx=8)
        row = ttk.Frame(top)
        row.pack(fill="x", padx=8, pady=6)
        ttk.Label(row, text="Perfil:").pack(side="left")
        self.preset = tk.StringVar(value="Predeterminado")
        cb = ttk.Combobox(row, textvariable=self.preset, values=list(PRESETS), state="readonly", width=32)
        cb.pack(side="left", padx=6)
        ttk.Button(row, text="Aplicar", command=self.apply_preset).pack(side="left")
        ttk.Button(top, text="Calibrar mis gestos de mano (guiado, ~1 minuto)",
                   command=self.calibrate).pack(fill="x", padx=8, pady=(0, 8))

        # --- deslizadores (manos) ---
        self.steps = {}
        for spec in SLIDERS:
            self._add_slider(inner, *spec)

        # --- opciones ---
        opts = ttk.LabelFrame(inner, text="Opciones")
        opts.pack(fill="x", padx=8, pady=12)
        for key, text in (("DWELL_CLICK", "Clic por permanencia (quedarse quieto con el índice = clic)"),
                          ("FEEDBACK_SOUND", "Sonidos de confirmación")):
            var = tk.BooleanVar(value=globals()[key])
            self.vars[key] = var
            ttk.Checkbutton(opts, text=text, variable=var,
                            command=lambda k=key: set_value(k, self.vars[k].get())).pack(anchor="w", padx=8, pady=3)

        mrow = ttk.Frame(opts)
        mrow.pack(fill="x", padx=8, pady=3)
        ttk.Label(mrow, text="Modo del cursor:").pack(side="left")
        self.mode = tk.StringVar(value=MODE_LABELS[CURSOR_MODE])
        mc = ttk.Combobox(mrow, textvariable=self.mode, values=list(MODE_LABELS.values()),
                          state="readonly", width=48)
        mc.pack(side="left", padx=6)
        mc.bind("<<ComboboxSelected>>", self._mode_changed)

        crow = ttk.Frame(opts)
        crow.pack(fill="x", padx=8, pady=(3, 8))
        ttk.Label(crow, text="Cámara (0 = la primera):").pack(side="left")
        self.cam = tk.StringVar(value=str(CAMERA_INDEX))
        ttk.Spinbox(crow, from_=0, to=5, width=4, textvariable=self.cam,
                    command=lambda: set_value("CAMERA_INDEX", int(self.cam.get() or 0))).pack(side="left", padx=6)

        # --- modo cabeza ---
        hf = ttk.LabelFrame(inner, text="Modo cabeza (prueba)")
        hf.pack(fill="x", padx=8, pady=(0, 12))
        ttk.Label(hf, text="Estos ajustes solo se usan cuando el modo de control es Cabeza.",
                  foreground="#666666").pack(anchor="w", padx=8, pady=(4, 0))
        for key, text in (("HEAD_BLINK_CLICK", "Ojos cerrados un rato = clic izquierdo"),
                          ("HEAD_MOUTH_DRAG", "Boca abierta = mantener el botón (arrastrar / seleccionar)"),
                          ("HEAD_BROW_RCLICK", "Cejas levantadas = clic derecho")):
            var = tk.BooleanVar(value=globals()[key])
            self.vars[key] = var
            ttk.Checkbutton(hf, text=text, variable=var,
                            command=lambda k=key: set_value(k, self.vars[k].get())).pack(anchor="w", padx=8, pady=3)
        for spec in HEAD_SLIDERS:
            self._add_slider(hf, *spec)

    # ---------------------------------------------------------------
    def _add_slider(self, parent, key, label, lo, hi, step, tip):
        tk, ttk = self.tk, self.ttk
        fr = ttk.Frame(parent)
        fr.pack(fill="x", padx=12, pady=(6, 0))
        head = ttk.Frame(fr)
        head.pack(fill="x")
        ttk.Label(head, text=label).pack(side="left")
        val = ttk.Label(head, width=7, anchor="e")
        val.pack(side="right")
        var = tk.DoubleVar(value=globals()[key])
        self.vars[key], self.labels[key], self.steps[key] = var, val, step
        ttk.Scale(fr, from_=lo, to=hi, variable=var, orient="horizontal",
                  command=lambda v, k=key: self._slider(k)).pack(fill="x")
        ttk.Label(fr, text=tip, foreground="#666666", wraplength=560).pack(anchor="w", pady=(0, 4))
        self._show_val(key)

    def _control_mode_changed(self, _e=None):
        for k, label in CONTROL_LABELS.items():
            if label == self.cmode.get():
                self.app.set_mode(k)

    def _show_val(self, key):
        v = globals()[key]
        self.labels[key].config(text=f"{v}" if isinstance(v, int) else f"{v:.2f}")

    def _slider(self, key):
        step = self.steps[key]
        v = round(self.vars[key].get() / step) * step
        set_value(key, round(v, 4))
        self._show_val(key)

    def _mode_changed(self, _e=None):
        for k, label in MODE_LABELS.items():
            if label == self.mode.get():
                set_value("CURSOR_MODE", k)

    def refresh(self):
        for key, var in self.vars.items():
            var.set(globals()[key])
            if key in self.labels:
                self._show_val(key)
        self.mode.set(MODE_LABELS.get(CURSOR_MODE, MODE_LABELS["relative"]))
        self.cmode.set(CONTROL_LABELS.get(CONTROL_MODE, "Manos"))
        self.cam.set(str(CAMERA_INDEX))

    def apply_preset(self):
        for k, v in PRESETS[self.preset.get()].items():
            set_value(k, v)
        self.refresh()

    def reset(self):
        for k, v in DEFAULTS.items():
            set_value(k, v)
        self.refresh()

    # ---------------------------------------------------------------
    def calibrate(self):
        tk, ttk, mb = self.tk, self.ttk, self.mb
        if CONTROL_MODE != "hands":
            mb.showinfo("Calibración",
                        "La calibración es para el modo Manos.\n"
                        "Cambiá el modo de control a Manos y volvé a intentarlo.",
                        parent=self.root)
            return
        if not mb.askokcancel(
                "Calibración",
                "Se encenderá la cámara y vas a ver una ventana con tu imagen.\n\n"
                "Te voy a pedir 6 gestos, uno por vez. Tendrás unos segundos para "
                "prepararlos y luego los mantenés quietos mientras se mide.\n\n"
                "Durante la calibración los gestos no ejecutan acciones.",
                parent=self.root):
            return
        app = self.app
        app.begin_calibration()
        self.cancelled = False
        PREP, REC = 4, 2.5

        win = tk.Toplevel(self.root)
        win.title("Calibración")
        win.geometry("460x260")
        win.attributes("-topmost", True)
        win.transient(self.root)
        win.grab_set()                                   # mientras se calibra, no se toca el resto
        title = ttk.Label(win, font=("Segoe UI", 11, "bold"), wraplength=420, justify="center")
        title.pack(pady=(18, 8), padx=12)
        info = ttk.Label(win, font=("Segoe UI", 16), foreground="#1b7f3b")
        info.pack(pady=6)
        bar = ttk.Progressbar(win, length=380, maximum=len(CAL_STEPS))
        bar.pack(pady=10)

        def cancel():
            self.cancelled = True
            app.end_calibration()
            win.destroy()

        ttk.Button(win, text="Cancelar", command=cancel).pack(pady=6)
        win.protocol("WM_DELETE_WINDOW", cancel)

        def start_step(i):
            if self.cancelled:
                return
            if i >= len(CAL_STEPS):
                return finish()
            key, text = CAL_STEPS[i]
            title.config(text=f"Paso {i + 1} de {len(CAL_STEPS)}\n{text}")
            bar["value"] = i
            countdown(i, PREP)

        def countdown(i, n):
            if self.cancelled:
                return
            if n > 0:
                info.config(text=f"Preparate... {n}")
                win.after(1000, lambda: countdown(i, n - 1))
            else:
                info.config(text="¡Mantenelo quieto!")
                beep_async(1000, 80)
                app.calib.current = CAL_STEPS[i][0]
                win.after(int(REC * 1000), lambda: end_step(i))

        def end_step(i):
            if self.cancelled or not app.calib:
                return
            app.calib.current = None
            beep_async(700, 60)
            start_step(i + 1)

        def finish():
            res, notes = app.calib.compute()
            for k, v in res.items():
                set_value(k, v)
            save_settings()
            app.end_calibration()
            self.refresh()
            lines = ["Calibración terminada."]
            if res:
                lines.append("\nSe ajustaron: " + ", ".join(res))
            if notes:
                lines.append("\nAvisos:\n- " + "\n- ".join(notes))
                lines.append("\nPodés repetirla con mejor luz y gestos más marcados.")
            win.destroy()
            mb.showinfo("Calibración", "\n".join(lines), parent=self.root)

        start_step(0)


# ================================ APP ==================================
def make_icon(active):
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    color = (46, 204, 113, 255) if active else (150, 150, 150, 255)
    d.ellipse((4, 4, 60, 60), fill=color)
    d.ellipse((22, 22, 42, 42), fill=(30, 30, 30, 255))   # "lente" de cámara
    return img


class App:
    def __init__(self):
        self.active = True
        self.preview = SHOW_PREVIEW
        self.stop_evt = threading.Event()
        self.icon = None
        self.calibrating = False
        self.calib = None
        self._prev_preview = False
        self.recenter_flag = False

    def _refresh_icon(self):
        if self.icon:
            self.icon.icon = make_icon(self.active)

    def toggle(self, icon=None, item=None):
        self.active = not self.active
        self._refresh_icon()
        if self.icon:
            try:
                self.icon.notify("Gestos activados" if self.active else "Gestos en pausa (cámara apagada)",
                                 APP_NAME)
            except Exception:
                pass
        beep_async(1200 if self.active else 400, 100)

    def toggle_preview(self, icon=None, item=None):
        self.preview = not self.preview

    def toggle_autostart(self, icon=None, item=None):
        set_autostart(not is_autostart())

    def open_settings(self, icon=None, item=None):
        SettingsWindow.open(self)

    def set_mode(self, mode):
        """Cambia entre manos y cabeza. El bucle de cámara cierra un detector y abre el otro."""
        if mode == CONTROL_MODE:
            return
        set_value("CONTROL_MODE", mode)
        save_settings()
        if self.icon:
            try:
                self.icon.notify("Modo cabeza (prueba)" if mode == "head" else "Modo manos", APP_NAME)
            except Exception:
                pass
        beep_async(1000, 80)

    def recenter(self, icon=None, item=None):
        self.recenter_flag = True
        beep_async(800, 60)

    def begin_calibration(self):
        self.calib = Calibrator()
        self._prev_preview = self.preview
        self.preview = True
        self.active = True
        self._refresh_icon()
        self.calibrating = True

    def end_calibration(self):
        self.calibrating = False
        self.preview = self._prev_preview
        self.calib = None

    def quit(self, icon=None, item=None):
        self.stop_evt.set()
        if self.icon:
            self.icon.stop()

    def run_camera(self):
        engine = GestureEngine()        # modo manos
        head = HeadEngine()             # modo cabeza
        detector = detector_mode = None  # SOLO UN detector de MediaPipe existe a la vez
        cap = grab = None
        opened_idx = None
        last_seen = last_proc = 0.0
        last_id = -1
        win_open = False

        def close_camera():
            nonlocal cap, grab
            if grab:
                grab.stop()
            elif cap:
                cap.release()
            cap = grab = None

        def make_detector(mode):
            if mode == "head":
                return mp.solutions.face_mesh.FaceMesh(
                    max_num_faces=1, refine_landmarks=False,
                    min_detection_confidence=0.6, min_tracking_confidence=0.6)
            return mp.solutions.hands.Hands(
                max_num_hands=1, model_complexity=0,
                min_detection_confidence=0.7, min_tracking_confidence=0.6)

        def stop_detector():
            nonlocal detector, detector_mode
            engine.release()
            head.release()
            if detector:
                detector.close()
            detector = detector_mode = None

        while not self.stop_evt.is_set():
            if not self.active:
                engine.release()
                head.release()
                close_camera()
                if win_open:
                    cv2.destroyAllWindows()
                    win_open = False
                time.sleep(0.2)
                continue

            mode = CONTROL_MODE
            if mode != detector_mode:                 # cambio de modo: se cierra uno y se abre el otro
                stop_detector()
                engine, head = GestureEngine(), HeadEngine()
                detector, detector_mode = make_detector(mode), mode
                last_seen = 0.0

            if cap is not None and opened_idx != CAMERA_INDEX:      # cambió la cámara elegida
                close_camera()

            if cap is None:
                cap = cv2.VideoCapture(CAMERA_INDEX, cv2.CAP_DSHOW)
                cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))  # mantiene 30 fps
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, FRAME_W)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, FRAME_H)
                cap.set(cv2.CAP_PROP_FPS, CAMERA_FPS)
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                if not cap.isOpened():
                    cap.release()
                    cap = None
                    time.sleep(2)
                    continue
                opened_idx = CAMERA_INDEX
                grab = Grabber(cap)
                grab.start()
                last_id = -1

            now = time.time()
            idle = (now - last_seen) > IDLE_AFTER_S and not self.calibrating
            if idle and now - last_proc < 1.0 / FPS_IDLE:
                time.sleep(0.01)
                continue
            frame, fid = grab.latest()
            if frame is None or fid == last_id:
                time.sleep(0.003)
                continue
            last_id, last_proc = fid, now
            h, w = frame.shape[:2]

            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            rgb.flags.writeable = False
            res = detector.process(rgb)
            label, extra = "", ""

            if mode == "head":
                lm = res.multi_face_landmarks[0] if res.multi_face_landmarks else None
                if lm:
                    pts = [(l.x * w, l.y * h) for l in lm.landmark]
                    last_seen = now
                    if self.recenter_flag:
                        self.recenter_flag = False
                        head.reset_neutral()
                    head.update(pts, now, w, h)
                    npt = nose_point(pts)
                    cv2.circle(frame, (int(npt[0]), int(npt[1])), 5, (0, 255, 0), -1)
                    st = head.state
                    label = "CABEZA"
                    extra = (f"ojos: {'CERRADOS' if st['closed'] else 'abiertos'} | "
                             f"boca: {'ABIERTA' if st['mouth'] else 'cerrada'} | "
                             f"cejas: {'ARRIBA' if st['brow'] else 'normal'}")
                else:
                    head.lost(now)
                    label = "CABEZA: no se ve la cara"
            else:
                lm = res.multi_hand_landmarks[0] if res.multi_hand_landmarks else None
                if lm:
                    pts = [(l.x * w, l.y * h) for l in lm.landmark]
                    pose = classify(pts, engine.raw_pose)
                    last_seen = now
                else:
                    pts, pose = None, NONE
                if self.calibrating:             # calibrando: se mide, no se ejecutan acciones
                    engine.release()
                    calib = self.calib
                    if calib and pts:
                        calib.add(features(pts))
                else:
                    engine.update(pose, pts, now, w, h)
                label = "CALIBRANDO" if self.calibrating else f"{pose} | estable: {engine.stable}"
                if lm and self.preview:
                    mp.solutions.drawing_utils.draw_landmarks(
                        frame, lm, mp.solutions.hands.HAND_CONNECTIONS)

            if self.preview:
                frame = cv2.flip(frame, 1)
                if mode == "hands":
                    x0, y0, x1, y1 = ACTIVE_ZONE          # zona del cursor
                    cv2.rectangle(frame, (int(x0 * w), int(y0 * h)), (int(x1 * w), int(y1 * h)),
                                  (255, 200, 0), 1)
                cv2.putText(frame, label, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 0), 2)
                if extra:
                    cv2.putText(frame, extra, (10, 55), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1)
                if mode == "hands" and engine.pending_close:
                    cv2.rectangle(frame, (10, 45), (10 + int(200 * engine.close_progress), 60),
                                  (0, 0, 255), -1)
                    cv2.putText(frame, "CERRANDO...", (220, 60),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
                cv2.imshow(APP_NAME, frame)
                cv2.waitKey(1)
                win_open = True
            elif win_open:
                cv2.destroyAllWindows()
                win_open = False

        stop_detector()
        close_camera()
        cv2.destroyAllWindows()


def main():
    first_run = not load_settings()
    if first_run:
        save_settings()
    app = App()
    threading.Thread(target=app.run_camera, daemon=True).start()
    GlobalHotKeys({TOGGLE_HOTKEY: app.toggle, RECENTER_HOTKEY: app.recenter}).start()

    menu = pystray.Menu(
        pystray.MenuItem(lambda i: "Pausar" if app.active else "Reanudar", app.toggle, default=True),
        pystray.MenuItem("Ajustes y calibración...", app.open_settings),
        pystray.MenuItem("Modo: manos", lambda i, it: app.set_mode("hands"),
                         checked=lambda i: CONTROL_MODE == "hands", radio=True),
        pystray.MenuItem("Modo: cabeza (prueba)", lambda i, it: app.set_mode("head"),
                         checked=lambda i: CONTROL_MODE == "head", radio=True),
        pystray.MenuItem("Vista previa", app.toggle_preview, checked=lambda i: app.preview),
        pystray.MenuItem("Iniciar con Windows", app.toggle_autostart, checked=lambda i: is_autostart()),
        pystray.MenuItem("Salir", app.quit),
    )
    app.icon = pystray.Icon(APP_NAME, make_icon(True), f"{APP_NAME} (Ctrl+Alt+G pausa)", menu)
    if first_run:                      # primera vez: mostrar ajustes y guía de gestos
        SettingsWindow.open(app)
    app.icon.run()


if __name__ == "__main__":
    main()
