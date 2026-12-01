import ast
import ctypes
import ctypes.util
import json
import math
import operator
import re
import time
from pathlib import Path

# Must be set before any other Kivy import creates the window — this
# turns off desktop-only multitouch emulation, where right-click shows
# a red dot simulating a second finger (for testing pinch gestures
# without real touch hardware). It doesn't affect real touchscreens.
from kivy.config import Config
Config.set("input", "mouse", "mouse,multitouch_on_demand")

from kivy.animation import Animation
from kivy.app import App
from kivy.clock import Clock
from kivy.core.clipboard import Clipboard
from kivy.core.window import Window
from kivy.graphics import Color, Line, Rectangle, RoundedRectangle
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.dropdown import DropDown
from kivy.uix.gridlayout import GridLayout
from kivy.uix.label import Label
from kivy.uix.modalview import ModalView
from kivy.uix.scrollview import ScrollView
from kivy.uix.spinner import Spinner, SpinnerOption
from kivy.uix.textinput import TextInput
from kivy.uix.widget import Widget
from kivy.utils import escape_markup, platform

from theme import (
    BG,
    DIVIDER,
    DROPDOWN_BG,
    ERROR,
    GLOW_ALPHA,
    GLOW_COLOR,
    KEY_STYLES,
    MUTED,
    PANEL,
    TEXT,
)

# Haptics are optional: plyer isn't available on every platform/build,
# so fall back to doing nothing rather than crashing if it's missing.
try:
    from plyer import vibrator
except Exception:
    vibrator = None


class _UIEdgeInsets(ctypes.Structure):
    _fields_ = [
        ("top", ctypes.c_double),
        ("left", ctypes.c_double),
        ("bottom", ctypes.c_double),
        ("right", ctypes.c_double),
    ]


class _CGRect(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_double),
        ("y", ctypes.c_double),
        ("width", ctypes.c_double),
        ("height", ctypes.c_double),
    ]


class _IOSBridge:
    """Lightweight ctypes bridge to UIKit for iOS haptics and safe-area insets."""

    def __init__(self):
        self._initialized = False
        self._available = False
        self._objc = None
        self._msg_id = None
        self._msg_id_long = None
        self._msg_id_idx = None
        self._msg_bool = None
        self._msg_bool_id = None
        self._msg_void = None
        self._msg_insets = None
        self._msg_rect = None
        self._impact_generator = None
        self._pyobjus_generator = None
        self._audio_play_sound = None

    def _ensure_init(self):
        if self._initialized:
            return self._available
        self._initialized = True
        if platform != "ios":
            return False

        # Optional AudioToolbox fallback for iOS Taptic Engine (1519 = light peek).
        try:
            for lib_path in (
                None,
                "/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox",
            ):
                try:
                    at = ctypes.CDLL(lib_path)
                    fn = getattr(at, "AudioServicesPlaySystemSound", None)
                    if fn is not None:
                        fn.argtypes = [ctypes.c_uint32]
                        fn.restype = None
                        self._audio_play_sound = fn
                        break
                except Exception:
                    continue
        except Exception:
            pass

        try:
            objc = None
            for candidate in (
                None,
                ctypes.util.find_library("objc"),
                "/usr/lib/libobjc.A.dylib",
            ):
                if candidate is None or isinstance(candidate, str):
                    try:
                        lib = ctypes.CDLL(candidate)
                        if hasattr(lib, "objc_getClass") and hasattr(lib, "objc_msgSend"):
                            objc = lib
                            break
                    except Exception:
                        continue
            if objc is None:
                return False

            objc.objc_getClass.argtypes = [ctypes.c_char_p]
            objc.objc_getClass.restype = ctypes.c_void_p
            objc.sel_registerName.argtypes = [ctypes.c_char_p]
            objc.sel_registerName.restype = ctypes.c_void_p

            fn_id = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
            fn_id_long = ctypes.CFUNCTYPE(
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long
            )
            fn_id_ulong = ctypes.CFUNCTYPE(
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong
            )
            fn_bool = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
            fn_bool_id = ctypes.CFUNCTYPE(
                ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p
            )
            fn_void = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)
            fn_insets = ctypes.CFUNCTYPE(_UIEdgeInsets, ctypes.c_void_p, ctypes.c_void_p)
            fn_rect = ctypes.CFUNCTYPE(_CGRect, ctypes.c_void_p, ctypes.c_void_p)

            msg_addr = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
            self._objc = objc
            self._msg_id = fn_id(msg_addr)
            self._msg_id_long = fn_id_long(msg_addr)
            self._msg_id_idx = fn_id_ulong(msg_addr)
            self._msg_bool = fn_bool(msg_addr)
            self._msg_bool_id = fn_bool_id(msg_addr)
            self._msg_void = fn_void(msg_addr)
            self._msg_insets = fn_insets(msg_addr)
            self._msg_rect = fn_rect(msg_addr)
            self._available = True
        except Exception:
            self._available = False
        return self._available

    def _sel(self, name):
        return self._objc.sel_registerName(name)

    def trigger_impact(self):
        if platform != "ios":
            return

        # Path 1: pyobjus if bundled in the kivy-ios build.
        try:
            if self._pyobjus_generator is None:
                from pyobjus import autoclass  # type: ignore

                cls = autoclass("UIImpactFeedbackGenerator")
                # UIImpactFeedbackStyleMedium = 1
                self._pyobjus_generator = cls.alloc().initWithStyle_(1)
            if self._pyobjus_generator:
                self._pyobjus_generator.prepare()
                self._pyobjus_generator.impactOccurred()
                return
        except Exception:
            self._pyobjus_generator = False

        # Path 2: ctypes Objective-C runtime bridge.
        if self._ensure_init():
            try:
                if not self._impact_generator:
                    cls = self._objc.objc_getClass(b"UIImpactFeedbackGenerator")
                    if cls:
                        alloc = self._msg_id(cls, self._sel(b"alloc"))
                        # UIImpactFeedbackStyleMedium = 1
                        gen = self._msg_id_long(alloc, self._sel(b"initWithStyle:"), 1)
                        if gen:
                            self._msg_void(gen, self._sel(b"retain"))
                            self._impact_generator = gen

                if self._impact_generator:
                    self._msg_void(self._impact_generator, self._sel(b"prepare"))
                    self._msg_void(self._impact_generator, self._sel(b"impactOccurred"))
                    return
            except Exception:
                pass

        # Path 3: AudioToolbox Taptic Engine system sound fallback.
        if self._audio_play_sound is not None:
            try:
                self._audio_play_sound(1519)
            except Exception:
                pass

    def _get_key_window(self):
        ui_app_cls = self._objc.objc_getClass(b"UIApplication")
        if not ui_app_cls:
            return None
        shared_app = self._msg_id(ui_app_cls, self._sel(b"sharedApplication"))
        if not shared_app:
            return None

        sel_resp = self._sel(b"respondsToSelector:")
        if self._msg_bool_id(shared_app, sel_resp, self._sel(b"connectedScenes")):
            scenes = self._msg_id(shared_app, self._sel(b"connectedScenes"))
            if scenes:
                all_objs = self._msg_id(scenes, self._sel(b"allObjects"))
                count = ctypes.c_ulong(
                    self._msg_id(all_objs, self._sel(b"count")) or 0
                ).value
                for idx in range(count):
                    scene = self._msg_id_idx(
                        all_objs, self._sel(b"objectAtIndex:"), idx
                    )
                    if scene and self._msg_bool_id(
                        scene, sel_resp, self._sel(b"windows")
                    ):
                        windows = self._msg_id(scene, self._sel(b"windows"))
                        w_count = ctypes.c_ulong(
                            self._msg_id(windows, self._sel(b"count")) or 0
                        ).value
                        for w_idx in range(w_count):
                            win = self._msg_id_idx(
                                windows, self._sel(b"objectAtIndex:"), w_idx
                            )
                            if win and self._msg_bool(
                                win, self._sel(b"isKeyWindow")
                            ):
                                return win
                        if w_count > 0:
                            return self._msg_id_idx(
                                windows, self._sel(b"objectAtIndex:"), 0
                            )

        win = self._msg_id(shared_app, self._sel(b"keyWindow"))
        if win:
            return win
        windows = self._msg_id(shared_app, self._sel(b"windows"))
        if windows:
            w_count = ctypes.c_ulong(
                self._msg_id(windows, self._sel(b"count")) or 0
            ).value
            if w_count > 0:
                return self._msg_id_idx(windows, self._sel(b"objectAtIndex:"), 0)
        return None

    def get_safe_area_insets(self):
        """Return (top, left, bottom, right) safe-area insets in Kivy pixels."""
        if not self._ensure_init():
            return (0.0, 0.0, 0.0, 0.0)
        try:
            win = self._get_key_window()
            if not win:
                return (0.0, 0.0, 0.0, 0.0)
            if not self._msg_bool_id(
                win, self._sel(b"respondsToSelector:"), self._sel(b"safeAreaInsets")
            ):
                return (0.0, 0.0, 0.0, 0.0)

            insets = self._msg_insets(win, self._sel(b"safeAreaInsets"))
            scale = dp(1)
            screen_cls = self._objc.objc_getClass(b"UIScreen")
            if screen_cls:
                main_screen = self._msg_id(screen_cls, self._sel(b"mainScreen"))
                if main_screen:
                    bounds = self._msg_rect(main_screen, self._sel(b"bounds"))
                    if bounds.height > 0 and Window.height > 0:
                        scale = Window.height / bounds.height

            vals = (insets.top, insets.left, insets.bottom, insets.right)
            if any((not math.isfinite(v) or v < 0 or v > 150) for v in vals):
                return (0.0, 0.0, 0.0, 0.0)
            return tuple(v * scale for v in vals)
        except Exception:
            return (0.0, 0.0, 0.0, 0.0)


_IOS = _IOSBridge()


def _vibrate_device():
    if platform == "ios":
        _IOS.trigger_impact()
        return
    if platform != "android" or vibrator is None:
        return
    try:
        vibrator.vibrate(0.02)
    except Exception:
        pass


SYMBOL_FONT = str(
    Path(__file__).parent / "assets" / "fonts" / "seguisym.ttf"
)
_SYMBOL_FONT_EXISTS = Path(SYMBOL_FONT).exists()

OPERATORS = ("+", "−", "×", "÷", "^", "%")
BINARY_OPERATORS = ("+", "−", "×", "÷", "^")
FUNCTION_TOKENS = ("factorial(", "sqrt(", "sin(", "cos(", "tan(", "log(", "ln(")

# --------------------------------------------------
# UNIT CONVERSION
# --------------------------------------------------

UNIT_CATEGORIES = {
    "Length": {
        "mm": 0.001,
        "cm": 0.01,
        "m": 1,
        "km": 1000,
        "in": 0.0254,
        "ft": 0.3048,
        "yd": 0.9144,
        "mi": 1609.344,
    },

    "Weight": {
        "mg": 0.000001,
        "g": 0.001,
        "kg": 1,
        "t": 1000,
        "oz": 0.028349523125,
        "lb": 0.45359237,
    },

    "Area": {
        "mm²": 0.000001,
        "cm²": 0.0001,
        "m²": 1,
        "km²": 1000000,
        "hectare": 10000,
        "acre": 4046.8564224,
        "ft²": 0.09290304,
    },

    "Volume": {
        "ml": 0.001,
        "l": 1,
        "m³": 1000,
        "tsp": 0.00492892,
        "tbsp": 0.0147868,
        "cup": 0.236588,
        "pt": 0.473176,
        "qt": 0.946353,
        "gal (US)": 3.785411784,
    },

    "Time": {
        "ms": 0.001,
        "s": 1,
        "min": 60,
        "hr": 3600,
        "day": 86400,
        "wk": 604800,
        "year (365 days)": 31536000,
    },

    "Data": {
        "bit": 0.125,
        "byte": 1,
        "KB": 1000,
        "MB": 1000000,
        "GB": 1000000000,
        "TB": 1000000000000,
        "KiB": 1024,
        "MiB": 1048576,
        "GiB": 1073741824,
        "TiB": 1099511627776,
    },

    "Speed": {
        "m/s": 1,
        "km/h": 1 / 3.6,
        "mph": 0.44704,
        "knot": 0.5144444444,
    },

    "Temperature": ("°C", "°F", "K"),

    "Pressure": { 
        "Pa": 1,
        "kPa": 1000,
        "MPa": 1000000,
        "bar": 100000,
        "atm": 101325,
        "psi": 6894.757293,
    },

    "Energy": {
        "J": 1,
        "kJ": 1000,
        "cal": 4.184,
        "kcal": 4184,
        "Wh": 3600,
        "kWh": 3600000,
    },

    "Power": {
        "W": 1,
        "kW": 1000,
        "MW": 1000000,
        "hp": 745.699872,
    },

    "Force": {
        "N": 1,
        "kN": 1000,
        "lbf": 4.4482216153,
    },

    "Angle": {
        "radian": 1,
        "degree": math.pi / 180,
        "gradian": math.pi / 200,
    },

    "Fuel Consumption": (
        "L/100 km",
        "km/L",
        "mpg (US)",
        "mpg (UK)",
    ),
}


def convert_temperature(value, from_unit, to_unit):
    if from_unit == "°F":
        celsius = (value - 32) * 5 / 9
    elif from_unit == "K":
        celsius = value - 273.15
    else:
        celsius = value

    if to_unit == "°F":
        return celsius * 9 / 5 + 32
    if to_unit == "K":
        return celsius + 273.15

    return celsius


def convert_fuel_consumption(value, from_unit, to_unit):
    if value <= 0:
        raise ValueError("Value must be positive")

    # Convert everything to L/100 km first.
    if from_unit == "L/100 km":
        base = value
    elif from_unit == "km/L":
        base = 100 / value
    elif from_unit == "mpg (US)":
        base = 235.214583 / value
    elif from_unit == "mpg (UK)":
        base = 282.480936 / value
    else:
        raise ValueError("Invalid fuel unit")

    # Convert from L/100 km to the target unit.
    if to_unit == "L/100 km":
        return base
    if to_unit == "km/L":
        return 100 / base
    if to_unit == "mpg (US)":
        return 235.214583 / base
    if to_unit == "mpg (UK)":
        return 282.480936 / base

    raise ValueError("Invalid fuel unit")


def convert_units(category, value, from_unit, to_unit):
    if category == "Temperature":
        return convert_temperature(value, from_unit, to_unit)

    if category == "Fuel Consumption":
        return convert_fuel_consumption(value, from_unit, to_unit)

    units = UNIT_CATEGORIES[category]
    base_value = value * units[from_unit]

    return base_value / units[to_unit]

# --------------------------------------------------
# SAFE EVALUATION
# --------------------------------------------------

_EXPR_TOKEN_RE = re.compile(
    r"\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?|[a-zA-Z_]+|\*\*|[()+\-*/%]|\S"
)
_FUNC_NAMES = frozenset({"sin", "cos", "tan", "sqrt", "log", "ln", "factorial", "abs"})
_CONST_NAMES = frozenset({"pi", "e"})


def _insert_implicit_multiplication(expression):
    tokens = _EXPR_TOKEN_RE.findall(expression)
    if len(tokens) < 2:
        return expression

    out = [tokens[0]]
    for curr in tokens[1:]:
        prev = out[-1]
        prev_is_num = prev[0].isdigit() or (len(prev) > 1 and prev[0] == ".")
        curr_is_num = curr[0].isdigit() or (len(curr) > 1 and curr[0] == ".")
        prev_ends_value = prev == ")" or prev in _CONST_NAMES or prev_is_num
        curr_starts_value = (
            curr == "("
            or curr in _CONST_NAMES
            or curr in _FUNC_NAMES
            or (curr_is_num and (prev == ")" or prev in _CONST_NAMES))
        )
        if prev_ends_value and curr_starts_value:
            out.append("*")
        out.append(curr)
    return "".join(out)


def _safe_sin(x):
    return 0.0 if x % 180 == 0 else math.sin(math.radians(x))


def _safe_cos(x):
    return 0.0 if (x - 90) % 180 == 0 else math.cos(math.radians(x))


def _safe_tan(x):
    if (x - 90) % 180 == 0:
        raise ValueError("Undefined")
    return 0.0 if x % 180 == 0 else math.tan(math.radians(x))


def _safe_factorial(n):
    if isinstance(n, bool) or not isinstance(n, (int, float)):
        raise ValueError()
    if isinstance(n, float):
        if not math.isfinite(n) or not n.is_integer():
            raise ValueError()
        n = int(n)
    if n < 0 or n > 500:
        raise ValueError("Factorial out of range")
    return math.factorial(n)


def safe_evaluate(expression):
    expression = (
        expression.replace("×", "*")
        .replace("÷", "/")
        .replace("−", "-")
        .replace("^", "**")
        .replace("π", "pi")
    )
    expression = _insert_implicit_multiplication(expression)

    functions = {
        "sin": _safe_sin,
        "cos": _safe_cos,
        "tan": _safe_tan,
        "sqrt": math.sqrt,
        "log": math.log10,
        "ln": math.log,
        "factorial": _safe_factorial,
        "abs": abs,
    }

    constants = {"pi": math.pi, "e": math.e}

    binary = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.Pow: operator.pow,
        ast.Mod: operator.mod,
    }

    unary = {ast.UAdd: operator.pos, ast.USub: operator.neg}

    def calculate(node):
        if isinstance(node, ast.Expression):
            return calculate(node.body)

        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
                return node.value
            raise ValueError()

        if isinstance(node, ast.Name):
            if node.id in constants:
                return constants[node.id]
            raise ValueError()

        if isinstance(node, ast.BinOp):
            operation = binary.get(type(node.op))
            if operation is None:
                raise ValueError()
            left = calculate(node.left)
            right = calculate(node.right)
            if isinstance(node.op, ast.Pow):
                if abs(left) > 1 and abs(right) > 1000:
                    if abs(right) * math.log10(abs(left)) > 1000:
                        raise OverflowError()
                if left < 0 and isinstance(right, float) and not right.is_integer():
                    raise ValueError("Complex result")
            return operation(left, right)

        if isinstance(node, ast.UnaryOp):
            operation = unary.get(type(node.op))
            if operation is None:
                raise ValueError()
            return operation(calculate(node.operand))

        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name):
                raise ValueError()
            function = functions.get(node.func.id)
            if function is None or len(node.args) != 1:
                raise ValueError()
            return function(calculate(node.args[0]))

        raise ValueError()

    open_brackets = expression.count("(")
    close_brackets = expression.count(")")

    if open_brackets > close_brackets:
        expression += ")" * (open_brackets - close_brackets)

    result = calculate(ast.parse(expression, mode="eval"))

    if isinstance(result, bool) or not isinstance(result, (int, float)):
        raise ValueError()

    if isinstance(result, float) and not math.isfinite(result):
        raise ValueError()

    return result


def format_result(result):
    if isinstance(result, bool):
        raise ValueError()

    if isinstance(result, int):
        if abs(result) >= 10**15:
            try:
                return f"{float(result):.10g}"
            except OverflowError:
                sign = "-" if result < 0 else ""
                s = str(abs(result))
                return f"{sign}{s[0]}.{s[1:10].rstrip('0') or '0'}e+{len(s) - 1}"
        return str(result)

    if isinstance(result, float):
        if not math.isfinite(result):
            raise ValueError()
        if result == 0:
            return "0"
        if abs(result) >= 1e12 or abs(result) < 1e-9:
            formatted = f"{result:.10g}"
            return "0" if formatted == "-0" else formatted
        rounded = round(result, 10)
        if rounded == 0:
            return "0"
        if rounded.is_integer():
            return str(int(rounded))
        return f"{rounded:.10f}".rstrip("0").rstrip(".")

    return str(result)


# --------------------------------------------------
# WIDGETS
# --------------------------------------------------

class KeyButton(Button):
    """Rounded key with a soft glow that fades in on press.

    Pass ``icon`` ("history", "ruler" or "scan") to draw a small vector
    glyph instead of (or alongside) the text label. Icons are drawn with
    Line/RoundedRectangle so they look identical on every device, with
    no dependency on a font having the right glyph.
    """

    GLOW_PAD = dp(10)
    ICON_LINE_WIDTH = dp(1.6)
    _last_non_mouse_touch = (0.0, 0.0, 0.0)

    def __init__(self, text, kind="num", font_size="24sp", icon=None, **kwargs):
        super().__init__(text=text, **kwargs)

        normal, pressed, foreground = KEY_STYLES[kind]
        self._normal = normal
        self._pressed = pressed
        self._icon = icon
        self._icon_graphics = {}
        self._last_press_time = 0.0

        self.background_normal = ""
        self.background_down = ""
        self.background_color = (0, 0, 0, 0)
        self.color = foreground
        self.font_size = font_size
        self.bold = kind in ("op", "eq", "func")

        with self.canvas.before:
            # Soft halo, larger than the key and invisible until pressed.
            self._glow_color = Color(*GLOW_COLOR[:3], 0)
            self._glow_rect = RoundedRectangle(pos=self.pos, size=self.size)

            # The key itself.
            self._color = Color(*normal)
            self._rect = RoundedRectangle(pos=self.pos, size=self.size)

            # An optional vector icon drawn on top of the key fill.
            if icon:
                self._icon_color = Color(*foreground)
                self._icon_graphics = self._build_icon_graphics(icon)

        self.bind(pos=self._redraw, size=self._redraw, state=self._on_state)
        self._redraw()

    def _build_icon_graphics(self, icon):
        width = self.ICON_LINE_WIDTH

        if icon == "history":
            return {
                "arc": Line(width=width, cap="round", joint="round"),
                "arrow": Line(width=width, cap="round", joint="round"),
            }

        if icon == "ruler":
            return {
                "body": Line(width=width, cap="round"),
                "ticks": [Line(width=width, cap="round") for _ in range(4)],
            }

        if icon == "scan":
            return {
                "frame": Line(width=width, joint="round"),
                "spark_h": Line(width=width, cap="round"),
                "spark_v": Line(width=width, cap="round"),
            }

        if icon == "swap":
            return {
                "top": Line(width=width, cap="round", joint="round"),
                "bottom": Line(width=width, cap="round", joint="round"),
            }

        if icon == "back":
            return {"chevron": Line(width=width, cap="round", joint="round")}

        if icon in ("arrow_up", "arrow_down"):
            return {
                "stem": Line(width=width, cap="round"),
                "head": Line(width=width, cap="round", joint="round"),
            }

        if icon == "haptic":
            return {
                "phone": Line(width=width, joint="round"),
                "wave_left": Line(width=width, cap="round"),
                "wave_right": Line(width=width, cap="round"),
            }

        return {}

    def on_touch_down(self, touch):
        if self.disabled or not self.collide_point(*touch.pos):
            return False
        if getattr(touch, "is_mouse_scrolling", False):
            return False

        now = time.monotonic()
        device = getattr(touch, "device", "")
        if device != "mouse":
            KeyButton._last_non_mouse_touch = (now, touch.x, touch.y)
        else:
            last_t, last_x, last_y = KeyButton._last_non_mouse_touch
            if (now - last_t) < 0.25:
                dx = touch.x - last_x
                dy = touch.y - last_y
                if (dx * dx + dy * dy) < dp(40) ** 2:
                    return False

        if (now - self._last_press_time) < 0.045:
            return False
        self._last_press_time = now

        return super().on_touch_down(touch)

    def _redraw(self, *args):
        self._rect.pos = self.pos
        self._rect.size = self.size
        self._rect.radius = [max(0.0, min(self.width, self.height) * 0.38)]

        self._glow_rect.pos = (
            self.x - self.GLOW_PAD,
            self.y - self.GLOW_PAD,
        )
        glow_w = max(0.0, self.width + self.GLOW_PAD * 2)
        glow_h = max(0.0, self.height + self.GLOW_PAD * 2)
        self._glow_rect.size = (glow_w, glow_h)
        self._glow_rect.radius = [max(0.0, min(glow_w, glow_h) * 0.38)]

        if self._icon and self.width > 0 and self.height > 0:
            self._update_icon()

    def _update_icon(self):
        cx, cy = self.center
        size = min(self.width, self.height)

        if self._icon == "history":
            self._update_history_icon(cx, cy, size)
        elif self._icon == "ruler":
            self._update_ruler_icon(cx, cy, size)
        elif self._icon == "scan":
            self._update_scan_icon(cx, cy, size)
        elif self._icon == "swap":
            self._update_swap_icon(cx, cy, size)
        elif self._icon == "back":
            self._update_back_icon(cx, cy, size)
        elif self._icon in ("arrow_up", "arrow_down"):
            self._update_vertical_arrow_icon(cx, cy, size, self._icon)
        elif self._icon == "haptic":
            self._update_haptic_icon(cx, cy, size)

    def _update_history_icon(self, cx, cy, size):
        radius = size * 0.28
        start_deg, end_deg = 55, 330

        self._icon_graphics["arc"].circle = (
            cx, cy, radius, start_deg, end_deg, 48
        )

        start_rad = math.radians(start_deg)
        tip_x = cx + radius * math.cos(start_rad)
        tip_y = cy + radius * math.sin(start_rad)

        wing = size * 0.11
        tangent = start_rad + math.radians(90)

        wing1_x = tip_x - wing * math.cos(tangent - 0.6)
        wing1_y = tip_y - wing * math.sin(tangent - 0.6)
        wing2_x = tip_x - wing * math.cos(tangent + 0.6)
        wing2_y = tip_y - wing * math.sin(tangent + 0.6)

        self._icon_graphics["arrow"].points = [
            wing1_x, wing1_y, tip_x, tip_y, wing2_x, wing2_y,
        ]

    def _update_ruler_icon(self, cx, cy, size):
        half = size * 0.30
        x1, y1 = cx - half, cy - half
        x2, y2 = cx + half, cy + half

        self._icon_graphics["body"].points = [x1, y1, x2, y2]

        tick_len = size * 0.10
        positions = (0.18, 0.36, 0.54, 0.72)

        for tick, t in zip(self._icon_graphics["ticks"], positions):
            bx = x1 + (x2 - x1) * t
            by = y1 + (y2 - y1) * t
            tick.points = [
                bx - tick_len * 0.5, by + tick_len * 0.5,
                bx + tick_len * 0.5, by - tick_len * 0.5,
            ]

    def _update_scan_icon(self, cx, cy, size):
        side = size * 0.52
        x = cx - side / 2
        y = cy - side / 2
        radius = side * 0.22

        self._icon_graphics["frame"].rounded_rectangle = (
            x, y, side, side, radius
        )

        spark_x = x + side * 0.82
        spark_y = y + side * 0.18
        spark = size * 0.09

        self._icon_graphics["spark_h"].points = [
            spark_x - spark, spark_y, spark_x + spark, spark_y,
        ]
        self._icon_graphics["spark_v"].points = [
            spark_x, spark_y - spark, spark_x, spark_y + spark,
        ]

    def _update_swap_icon(self, cx, cy, size):
        half = size * 0.22
        arrow = size * 0.09

        top_y = cy + half * 0.55
        self._icon_graphics["top"].points = [
            cx - half, top_y,
            cx + half, top_y,
            cx + half - arrow, top_y + arrow,
        ]

        bottom_y = cy - half * 0.55
        self._icon_graphics["bottom"].points = [
            cx + half, bottom_y,
            cx - half, bottom_y,
            cx - half + arrow, bottom_y - arrow,
        ]

    def _update_back_icon(self, cx, cy, size):
        # A simple "<" chevron for the converter's back button.
        half = size * 0.20
        self._icon_graphics["chevron"].points = [
            cx + half, cy + half,
            cx - half, cy,
            cx + half, cy - half,
        ]

    def _update_vertical_arrow_icon(self, cx, cy, size, icon):
        # A stem with an arrowhead, pointing up or down — used for the
        # converter keypad's increment/decrement keys.
        half = size * 0.24
        wing = size * 0.10

        if icon == "arrow_up":
            tip_y, base_y = cy + half, cy - half
        else:
            tip_y, base_y = cy - half, cy + half

        self._icon_graphics["stem"].points = [cx, base_y, cx, tip_y]

        wing_y = tip_y - wing if icon == "arrow_up" else tip_y + wing
        self._icon_graphics["head"].points = [
            cx - wing, wing_y, cx, tip_y, cx + wing, wing_y,
        ]

    def _update_haptic_icon(self, cx, cy, size):
        # A small phone outline with short "vibration" ticks on each
        # side, like a standard vibrate-mode icon.
        phone_w = size * 0.26
        phone_h = size * 0.46
        x = cx - phone_w / 2
        y = cy - phone_h / 2
        radius = phone_w * 0.3

        self._icon_graphics["phone"].rounded_rectangle = (
            x, y, phone_w, phone_h, radius
        )

        wave_x_offset = phone_w * 0.75
        wave_len = size * 0.14

        self._icon_graphics["wave_left"].points = [
            cx - wave_x_offset, cy - wave_len / 2,
            cx - wave_x_offset, cy + wave_len / 2,
        ]
        self._icon_graphics["wave_right"].points = [
            cx + wave_x_offset, cy - wave_len / 2,
            cx + wave_x_offset, cy + wave_len / 2,
        ]

    def _on_state(self, *args):
        pressed = self.state == "down"
        target_color = self._pressed if pressed else self._normal
        target_glow = GLOW_ALPHA if pressed else 0

        if pressed and not self.disabled:
            app = App.get_running_app()
            if app:
                app.trigger_haptic()

        Animation.cancel_all(self._color)
        Animation.cancel_all(self._glow_color)
        Animation(
            r=target_color[0], g=target_color[1], b=target_color[2],
            d=0.05 if pressed else 0.18,
        ).start(self._color)
        Animation(
            a=target_glow,
            d=0.05 if pressed else 0.22,
        ).start(self._glow_color)

    def set_style(self, kind):
        normal, pressed, foreground = KEY_STYLES[kind]
        self._normal = normal
        self._pressed = pressed
        self.color = foreground
        if self._icon and hasattr(self, "_icon_color"):
            self._icon_color.rgba = foreground
        if self.state != "down":
            self._color.rgb = normal[:3]


class ConverterSpinnerOption(SpinnerOption):
    """Dark-themed, iOS-sized option row for unit converter Spinners."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.background_normal = ""
        self.background_down = ""
        self.background_color = (0, 0, 0, 0)
        self.color = TEXT
        self.font_size = "16sp"
        self.size_hint_y = None
        self.height = dp(44)
        self.halign = "left"
        self.valign = "middle"
        self.padding = (dp(14), 0)
        self.bind(size=lambda obj, val: setattr(obj, "text_size", val))

        with self.canvas.before:
            self._bg_color = Color(*DROPDOWN_BG)
            self._bg_rect = Rectangle(pos=self.pos, size=self.size)
        self.bind(
            pos=lambda w, v: setattr(self._bg_rect, "pos", v),
            size=lambda w, v: setattr(self._bg_rect, "size", v),
            state=self._on_option_state,
        )

    def _on_option_state(self, instance, state):
        self._bg_color.rgba = (
            KEY_STYLES["pill"][1] if state == "down" else DROPDOWN_BG
        )


class ConverterSpinnerDropdown(DropDown):
    """Dark rounded dropdown container for unit converter Spinners."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.max_height = dp(264)
        with self.canvas.before:
            Color(*DROPDOWN_BG)
            self._bg = RoundedRectangle(pos=self.pos, size=self.size, radius=[dp(12)])
        self.bind(
            pos=lambda w, v: setattr(self._bg, "pos", v),
            size=lambda w, v: setattr(self._bg, "size", v),
        )


class DisplayInput(TextInput):
    """Read-only calculator display that yields hardware key events to the app."""

    def keyboard_on_key_down(self, window, keycode, text, modifiers):
        return False


def add_rounded_bg(widget, color, radius):
    with widget.canvas.before:
        Color(*color)
        rect = RoundedRectangle(pos=widget.pos, size=widget.size, radius=[radius])

    widget.bind(
        pos=lambda w, v: setattr(rect, "pos", v),
        size=lambda w, v: setattr(rect, "size", v),
    )


def right_label(**kwargs):
    label = Label(halign="right", **kwargs)
    label.bind(size=lambda obj, value: setattr(obj, "text_size", value))
    return label


# --------------------------------------------------
# APP
# --------------------------------------------------

class CalculatorApp(App):
    SCI_ROW_HEIGHT = dp(46)
    SCI_SPACING = dp(10)

    def build(self):
        Window.clearcolor = BG

        if platform not in ("android", "ios"):
            Window.size = (400, 780)

        self.expression = ""
        self.cursor_index = 0
        self._updating_expression = False
        self.history = []
        self._history_dirty = True
        self.scientific_visible = False
        self.just_calculated = False
        self._backspace_long_press = False
        self._backspace_clock = None
        self._copy_clock = None
        self._copy_touch = None
        self._copy_touch_pos = (0, 0)
        self._copy_source = None
        self._copy_feedback_clock = None
        self._panel_close_events = {}
        self._suppress_converter_events = False
        self._suppressed_touch_uids = set()
        self._last_non_mouse_touch = (0.0, 0.0, 0.0)

        data_dir = Path(self.user_data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        self.history_file = data_dir / "history.json"
        self.settings_file = data_dir / "settings.json"

        self.load_history()
        self.load_settings()

        self.root_layout = BoxLayout(
            orientation="vertical",
            padding=self._compute_root_padding(),
            spacing=dp(10),
        )

        self.root_layout.add_widget(self.build_top_bar())
        self.root_layout.add_widget(self.build_display())
        self.root_layout.add_widget(self.build_scientific())
        self.root_layout.add_widget(self.build_keypad())

        self.build_history_view()
        self.build_unit_converter_view()
        self.apply_saved_settings()
        self.update_display()

        Window.bind(
            size=self._on_window_resize,
            on_key_down=self._on_key_down,
            on_touch_down=self._dedup_touch_down,
            on_touch_move=self._dedup_touch_move,
            on_touch_up=self._dedup_touch_up,
        )
        if platform == "ios":
            Clock.schedule_once(lambda dt: self._apply_safe_area_padding(), 0.1)
            Clock.schedule_once(lambda dt: self._apply_safe_area_padding(), 0.5)

        return self.root_layout

    def _dedup_touch_down(self, window, touch):
        if getattr(touch, "is_mouse_scrolling", False):
            return False
        now = time.monotonic()
        device = getattr(touch, "device", "")
        if device != "mouse":
            self._last_non_mouse_touch = (now, touch.x, touch.y)
            return False

        last_t, last_x, last_y = self._last_non_mouse_touch
        if (now - last_t) < 0.25:
            dx = touch.x - last_x
            dy = touch.y - last_y
            if (dx * dx + dy * dy) < dp(40) ** 2:
                self._suppressed_touch_uids.add(touch.uid)
                return True
        return False

    def _dedup_touch_move(self, window, touch):
        return touch.uid in self._suppressed_touch_uids

    def _dedup_touch_up(self, window, touch):
        if touch.uid in self._suppressed_touch_uids:
            self._suppressed_touch_uids.discard(touch.uid)
            return True
        return False

    def _on_key_down(self, window, key, scancode, codepoint, modifiers):
        mods = set(modifiers or ())
        if "ctrl" in mods or "meta" in mods:
            ch = (codepoint or "").lower()
            if ch == "c":
                self.copy_result_to_clipboard()
                return True
            if ch in ("a", "l"):
                self.clear()
                return True
            return False

        if self.history_view.parent:
            if key == 27:
                self.close_history()
                return True
            return False

        if self.converter_view.parent:
            if key == 27:
                self.close_converter()
                return True
            conv_numpad = {256 + i: str(i) for i in range(10)}
            conv_numpad[266] = "."
            if key in conv_numpad:
                self.converter_keypad(conv_numpad[key])
                return True
            if key == 8:
                self.converter_keypad("⌫")
                return True
            if key == 127 or (codepoint or "").lower() == "c":
                self.converter_keypad("C")
                return True
            if key == 273:
                self.converter_keypad("↑")
                return True
            if key == 274:
                self.converter_keypad("↓")
                return True
            if codepoint and codepoint in "0123456789.":
                self.converter_keypad(codepoint)
                return True
            return False

        numpad_map = {256 + i: str(i) for i in range(10)}
        numpad_map.update({266: ".", 267: "÷", 268: "×", 269: "−", 270: "+"})
        if key in numpad_map:
            self.add_input(numpad_map[key])
            return True

        if key in (13, 271) or codepoint == "=":
            self.calculate()
            return True

        if key == 8:
            self.backspace()
            return True

        if key in (27, 127) or (codepoint or "").lower() == "c":
            self.clear()
            return True

        if key == 276:  # Left arrow
            self.cursor_index = max(0, self.cursor_index - 1)
            self.expression_label.cursor = (self.cursor_index, 0)
            return True

        if key == 275:  # Right arrow
            self.cursor_index = min(len(self.expression), self.cursor_index + 1)
            self.expression_label.cursor = (self.cursor_index, 0)
            return True

        if codepoint:
            if codepoint in "0123456789.()^%":
                self.add_input(codepoint)
                return True
            op_map = {"+": "+", "-": "−", "*": "×", "/": "÷"}
            if codepoint in op_map:
                self.add_input(op_map[codepoint])
                return True
            sci_map = {
                "s": "sin(",
                "t": "tan(",
                "l": "log(",
                "n": "ln(",
                "r": "sqrt(",
                "p": "π",
                "e": "e",
                "!": "factorial(",
            }
            if codepoint in sci_map:
                self.add_input(sci_map[codepoint])
                return True

        return False

    def on_pause(self):
        # On iOS, backgrounding triggers on_pause rather than on_stop,
        # and the OS may terminate suspended apps without calling on_stop.
        self.save_settings()
        self.save_history()
        return True

    def on_stop(self):
        # Belt-and-braces: make sure the latest state is saved even if
        # something skipped an explicit save_settings() call earlier.
        self.save_settings()
        self.save_history()

    def _compute_root_padding(self):
        top, left, bottom, right = _IOS.get_safe_area_insets()
        if platform == "ios" and top <= 0:
            ratio = Window.height / max(Window.width, 1)
            top = dp(48) if ratio >= 1.9 else dp(20)
            bottom = dp(24) if ratio >= 1.9 else dp(16)
        return [
            max(dp(16), left + dp(8)),
            max(dp(14), top + dp(6)),
            max(dp(16), right + dp(8)),
            max(dp(16), bottom + dp(6)),
        ]

    def _apply_safe_area_padding(self):
        pad = self._compute_root_padding()
        self.root_layout.padding = pad
        if hasattr(self, "converter_content"):
            self.converter_content.padding = pad

    def _update_scientific_metrics(self):
        # Keep scientific rows comfortable on shorter screens (e.g. iPhone SE).
        available = max(Window.height - self.root_layout.padding[1] - self.root_layout.padding[3], dp(400))
        row_h = min(dp(46), max(dp(34), available * 0.062))
        self.SCI_ROW_HEIGHT = row_h
        self.scientific_height = row_h * 4 + self.SCI_SPACING * 3
        if self.scientific_visible:
            self.scientific_grid.height = self.scientific_height

    def _on_window_resize(self, *args):
        self._apply_safe_area_padding()
        self._update_scientific_metrics()
        if hasattr(self, "converter_keypad_grid"):
            self.converter_keypad_grid.height = self._compute_converter_keypad_height()
        if hasattr(self, "history_view"):
            self.history_view.size = (Window.width * 0.88, Window.height * 0.72)
            if self.history_view.parent:
                self.history_view.center = Window.center
        self._adjust_display_font_size()

    def _compute_converter_keypad_height(self):
        return min(dp(260), max(dp(190), Window.height * 0.34))

    # ---------------- Top bar ----------------

    def build_top_bar(self):
        bar = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(8))

        self.history_button = KeyButton("", "pill", icon="history",
                                        size_hint_x=None, width=dp(44))
        self.history_button.bind(on_release=self.open_history)

        self.converter_button = KeyButton("", "pill", icon="ruler",
                                          size_hint_x=None, width=dp(44))
        self.converter_button.bind(on_release=self.open_converter)

        self.scientific_button = KeyButton("", "pill", icon="scan",
                                           size_hint_x=None, width=dp(44))
        self.scientific_button.bind(on_release=self.toggle_scientific)

        self.haptics_button = KeyButton("", "pill", icon="haptic",
                                        size_hint_x=None, width=dp(44))
        self.haptics_button.bind(on_release=self.toggle_haptics)
        # self.settings is already loaded by the time this runs (see
        # build()'s call order), so this reflects the saved state
        # immediately rather than defaulting to "off" for a frame.
        if self.settings.get("haptics_enabled", True):
            self.haptics_button.set_style("pill_active")

        bar.add_widget(self.history_button)
        bar.add_widget(self.converter_button)
        bar.add_widget(Widget())
        bar.add_widget(self.haptics_button)
        bar.add_widget(self.scientific_button)
        return bar

    # ---------------- Display ----------------
    def _on_expression_cursor(self, instance, cursor):
        if not self._updating_expression:
            self.cursor_index = cursor[0]

    def _restore_expression_cursor(self, dt):
        index = max(
            0, min(self.cursor_index, len(self.expression))
        )
        self.expression_label.cursor = (index, 0)

    def build_display(self):
        display = BoxLayout(orientation="vertical", size_hint_y=0.30,
                            padding=[dp(6), 0, dp(6), 0], spacing=dp(2))

        self.expression_label = DisplayInput(
            text="",
            readonly=True,
            multiline=False,
            halign="right",
            background_normal="",
            background_active="",
            background_color=(0, 0, 0, 0),
            foreground_color=TEXT,
            cursor_color=(1, 1, 1, 1),
            cursor_width=dp(2),
            cursor_blink=True,
            keyboard_mode="managed",
            use_bubble=False,
            use_handles=False,
            font_size="52sp",
            padding=[dp(4), dp(8), dp(4), dp(8)],
            size_hint_y=0.64,
        )
        self.expression_label.bind(
            cursor=self._on_expression_cursor,
            size=lambda *a: self._adjust_display_font_size(),
            on_touch_down=self._on_result_touch_down,
            on_touch_move=self._on_result_touch_move,
            on_touch_up=self._on_result_touch_up,
        )
        self.preview_label = right_label(
            text="", color=MUTED, font_size="26sp", valign="middle",
            size_hint_y=0.26,
        )
        self.preview_label.bind(
            on_touch_down=self._on_result_touch_down,
            on_touch_move=self._on_result_touch_move,
            on_touch_up=self._on_result_touch_up,
        )

        display.add_widget(self.expression_label)
        display.add_widget(self.preview_label)
        return display

    # ---------------- Scientific rows ----------------

    def build_scientific(self):
        self.scientific_grid = GridLayout(
            cols=4, spacing=self.SCI_SPACING,
            size_hint_y=None, height=0,
        )
        self.scientific_height = (
            self.SCI_ROW_HEIGHT * 4 + self.SCI_SPACING * 3
        )

        keys = [
            ("sin", "sin("), ("cos", "cos("), ("tan", "tan("), ("√", "sqrt("),
            ("x²", "^2"), ("x^y", "^"), ("log", "log("), ("ln", "ln("),
            ("1/x", "1/("), ("n!", "factorial("), ("e", "e"), ("π", "π"),
            ("+/−", "+/−"),
        ]

        for label, value in keys:
            button = KeyButton(label, "sci", font_size="17sp")
            if label == "+/−":
                button.bind(on_release=lambda *a: self.negate())
            else:
                button.bind(on_release=lambda inst, v=value: self.add_input(v))

            self.scientific_grid.add_widget(button)

        self.scientific_grid.opacity = 0
        self.scientific_grid.disabled = True
        return self.scientific_grid

    # ---------------- Main keypad ----------------

    def build_keypad(self):
        keypad = GridLayout(cols=4, spacing=dp(10), size_hint_y=0.62)

        keys = [
            ("C", "func"), ("⌫", "func"), ("( )", "func"), ("%", "func"),
            ("7", "num"), ("8", "num"), ("9", "num"), ("÷", "op"),
            ("4", "num"), ("5", "num"), ("6", "num"), ("×", "op"),
            ("1", "num"), ("2", "num"), ("3", "num"), ("−", "op"),
            ("0", "num"), (".", "num"), ("+", "op"), ("=", "eq"),
        ]

        for label, kind in keys:
            if label in ("C", "⌫"):
                kind = "pastel_red"

            button = KeyButton(label, kind)

            if label == "C":
                button.bind(on_release=lambda *a: self.clear())
            elif label == "⌫":
                if _SYMBOL_FONT_EXISTS:
                    button.font_name = SYMBOL_FONT
                # A quick tap backspaces one character; holding it
                # down clears the whole expression instead.
                button.bind(
                    on_press=self.start_backspace_hold,
                    on_release=self.end_backspace_hold,
                )
            elif label == "( )":
                button.bind(on_release=lambda *a: self.add_parenthesis())
            elif label == "=":
                button.bind(on_release=lambda *a: self.calculate())
            else:
                button.bind(on_release=lambda instance, v=label: self.add_input(v))

            keypad.add_widget(button)

        return keypad

    # ---------------- Panel animations ----------------

    def _cancel_panel_close(self, panel):
        event = self._panel_close_events.pop(panel, None)
        if event is not None:
            Clock.unschedule(event)

    def animate_panel_open(self, panel, direction):
        self._cancel_panel_close(panel)
        if panel.parent:
            return
        panel.open()
        panel.center = Window.center
        panel.do_layout()

        content = panel.children[0]
        target_x = content.x

        content.x = (
            -content.width if direction == "left"
            else Window.width
        )

        Animation.cancel_all(content)
        Animation(
            x=target_x,
            d=0.28,
            t="out_cubic",
        ).start(content)

    def animate_panel_close(self, panel, direction):
        if not panel.parent:
            return
        self._cancel_panel_close(panel)

        content = panel.children[0]
        target_x = (
            -content.width if direction == "left"
            else Window.width
        )

        Animation.cancel_all(content)

        def _finish_dismiss(*args):
            self._cancel_panel_close(panel)
            if panel.parent:
                panel.dismiss()

        animation = Animation(
            x=target_x,
            d=0.24,
            t="in_cubic",
        )
        animation.bind(on_complete=_finish_dismiss)
        animation.start(content)

        self._panel_close_events[panel] = Clock.schedule_once(_finish_dismiss, 0.32)

    def collapse_scientific(self):
        if not self.scientific_visible:
            return

        self.scientific_visible = False
        Animation.cancel_all(self.scientific_grid)
        self.scientific_grid.disabled = True

        Animation(
            height=0,
            opacity=0,
            d=0.22,
            t="out_cubic",
        ).start(self.scientific_grid)

        self.scientific_button.set_style("pill")

    def close_history(self, *args):
        self.animate_panel_close(self.history_view, "left")

    def close_converter(self, *args):
        self.animate_panel_close(self.converter_view, "right")

    # ---------------- History overlay ----------------

    def build_history_view(self):
        self.history_view = ModalView(
            size_hint=(None, None),
            size=(Window.width * 0.88, Window.height * 0.72),
            auto_dismiss=False,
            background="",
            background_color=(0, 0, 0, 0),
            overlay_color=(0, 0, 0, 0.55),
        )
        self.history_view.bind(on_touch_down=self._on_history_view_touch_down)

        content = BoxLayout(orientation="vertical", padding=dp(14), spacing=dp(8))
        add_rounded_bg(content, PANEL, dp(22))

        header = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(8))
        title = Label(text="History", color=TEXT, font_size="18sp",
                      bold=True, halign="left", valign="middle")
        title.bind(size=lambda obj, value: setattr(obj, "text_size", value))

        clear_button = KeyButton(
            "Clear", "pill",
            font_size="14sp",
            size_hint_x=None,
            width=dp(78),
        )
        clear_button.bind(on_release=self.clear_history)

        close_button = KeyButton(
            "×", "pill",
            font_size="22sp",
            size_hint_x=None,
            width=dp(44),
        )
        close_button.bind(on_release=self.close_history)

        header.add_widget(title)
        header.add_widget(clear_button)
        header.add_widget(close_button)

        self.history_list = GridLayout(cols=1, spacing=dp(4), size_hint_y=None)
        self.history_list.bind(minimum_height=self.history_list.setter("height"))

        scroll = ScrollView(bar_width=dp(3))
        scroll.add_widget(self.history_list)

        content.add_widget(header)
        content.add_widget(scroll)
        self.history_view.add_widget(content)

    def _on_history_view_touch_down(self, instance, touch):
        if not instance.collide_point(*touch.pos):
            if self.history_view not in self._panel_close_events:
                self.close_history()
            return True
        return False

    def open_history(self, *args):
        if self.converter_view.parent:
            self.converter_view.dismiss()

        self.collapse_scientific()
        if self._history_dirty:
            self.refresh_history()

        self.animate_panel_open(self.history_view, "left")

    def use_history_entry(self, entry):
        self.expression = str(entry.get("result", ""))
        self.cursor_index = len(self.expression)
        self.just_calculated = True
        self.update_display()
        self.close_history()

    def refresh_history(self):
        self._history_dirty = False
        self.history_list.clear_widgets()

        if not self.history:
            empty = Label(text="No history yet", color=MUTED,
                          size_hint_y=None, height=dp(40))
            self.history_list.add_widget(empty)
            return

        for entry in self.history[:50]:
            expr_text = escape_markup(str(entry.get("expression", "")))
            res_text = escape_markup(str(entry.get("result", "")))
            item = Button(
                text=f"[color=94a0ad]{expr_text}[/color]\n"
                     f"[size=22sp]{res_text}[/size]",
                markup=True,
                halign="right",
                valign="middle",
                color=(0.35, 0.60, 1.0, 1),
                size_hint_y=None,
                height=dp(68),
                background_normal="",
                background_down="",
                background_color=(0, 0, 0, 0),
            )
            item.bind(size=lambda obj, value: setattr(obj, "text_size", (value[0] - dp(12), value[1])))
            item.bind(on_release=lambda inst, e=entry: self.use_history_entry(e))
            self.history_list.add_widget(item)

    # ---------------- Unit converter overlay ----------------

    def build_unit_converter_view(self):
        self.converter_view = ModalView(
            size_hint=(1, 1),
            auto_dismiss=False,
            background="",
            background_color=(0, 0, 0, 0),
            overlay_color=(0, 0, 0, 0),
        )

        self.converter_content = BoxLayout(
            orientation="vertical",
            padding=self._compute_root_padding(),
            spacing=dp(12),
        )
        add_rounded_bg(self.converter_content, (0, 0, 0, 1), 0)

        self.converter_content.add_widget(self._build_converter_header())
        self.converter_content.add_widget(self._build_category_chip_row())
        self.converter_content.add_widget(self._build_unit_row(is_from=True))
        self.converter_content.add_widget(self._build_divider_with_swap())
        self.converter_content.add_widget(self._build_unit_row(is_from=False))
        self.converter_content.add_widget(Widget())
        self.converter_content.add_widget(self._build_converter_keypad())

        self.converter_view.add_widget(self.converter_content)

        self.converter_value_text = "1"
        self.select_category(next(iter(UNIT_CATEGORIES)), save=False)

    def _build_converter_header(self):
        header = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(10))

        back_button = KeyButton("", "pill", icon="back",
                                size_hint_x=None, width=dp(44))
        back_button.bind(on_release=self.close_converter)

        title = Label(text="Unit converter", color=TEXT, font_size="18sp",
                      bold=True, halign="left", valign="middle")
        title.bind(size=lambda obj, value: setattr(obj, "text_size", value))

        header.add_widget(back_button)
        header.add_widget(title)
        return header

    def _build_category_chip_row(self):
        chip_scroll = ScrollView(size_hint_y=None, height=dp(44),
                                 do_scroll_y=False, bar_width=0)

        chip_row = BoxLayout(size_hint_x=None, spacing=dp(8), padding=[0, dp(4), 0, dp(4)])
        chip_row.bind(minimum_width=chip_row.setter("width"))

        self._category_chips = {}
        for name in UNIT_CATEGORIES:
            chip = KeyButton(name, "pill", font_size="14sp")
            chip.size_hint = (None, None)
            chip.height = dp(36)
            chip.width = dp(20) + len(name) * dp(8)
            chip.bind(
                texture_size=lambda inst, ts: setattr(
                    inst, "width", max(dp(56), ts[0] + dp(26))
                )
            )
            chip.bind(on_release=lambda inst, n=name: self.select_category(n))
            self._category_chips[name] = chip
            chip_row.add_widget(chip)

        chip_scroll.add_widget(chip_row)
        return chip_scroll

    def _build_divider(self):
        line = Widget(size_hint_y=None, height=dp(1))
        with line.canvas:
            Color(*DIVIDER)
            rect = Rectangle(pos=line.pos, size=line.size)
        line.bind(
            pos=lambda w, v: setattr(rect, "pos", v),
            size=lambda w, v: setattr(rect, "size", v),
        )
        return line

    def _build_divider_with_swap(self):
        container = BoxLayout(size_hint_y=None, height=dp(36), spacing=dp(10))
        left_wrap = BoxLayout(orientation="vertical")
        left_wrap.add_widget(Widget())
        left_wrap.add_widget(self._build_divider())
        left_wrap.add_widget(Widget())

        swap_button = KeyButton("", "pill", icon="swap",
                                size_hint_x=None, width=dp(44))
        swap_button.bind(on_release=self.swap_converter_units)

        container.add_widget(left_wrap)
        container.add_widget(swap_button)
        return container

    def _build_unit_row(self, is_from):
        row = BoxLayout(orientation="vertical", size_hint_y=None,
                        height=dp(86), spacing=dp(4))

        spinner = Spinner(
            text="", values=[],
            size_hint=(None, None), size=(dp(210), dp(36)),
            background_normal="", background_down="",
            background_color=(0, 0, 0, 0),
            color=MUTED, font_size="16sp",
            halign="left", valign="middle",
            option_cls=ConverterSpinnerOption,
            dropdown_cls=ConverterSpinnerDropdown,
        )
        spinner.bind(size=lambda obj, val: setattr(obj, "text_size", val))
        spinner.bind(text=lambda *a: self.on_unit_spinner_change())

        value_label = right_label(
            text="", color=TEXT,
            font_size="34sp" if is_from else "26sp",
            valign="middle",
        )

        value_box = BoxLayout(size_hint_y=None, height=dp(46),
                              padding=[dp(10), 0, dp(10), 0])
        if is_from:
            add_rounded_bg(value_box, (0.07, 0.19, 0.17, 1), dp(10))
        value_box.add_widget(value_label)

        row.add_widget(spinner)
        row.add_widget(value_box)

        if is_from:
            self.from_unit_spinner = spinner
            self.from_value_label = value_label
        else:
            self.to_unit_spinner = spinner
            self.to_value_label = value_label

        return row

    def _build_converter_keypad(self):
        keypad = GridLayout(
            cols=4, spacing=dp(10),
            size_hint_y=None, height=self._compute_converter_keypad_height(),
        )
        self.converter_keypad_grid = keypad

        keys = [
            ("7", "num", "7"), ("8", "num", "8"),
            ("9", "num", "9"), ("⌫", "func", "⌫"),
            ("4", "num", "4"), ("5", "num", "5"),
            ("6", "num", "6"), ("C", "func", "C"),
            ("1", "num", "1"), ("2", "num", "2"),
            ("3", "num", "3"), ("arrow_up", "func", "↑"),
            ("+/-", "num", "+/-"), ("0", "num", "0"),
            (".", "num", "."), ("arrow_down", "func", "↓"),
        ]

        for label, kind, value in keys:
            if label in ("C", "⌫"):
                kind = "pastel_red"

            if label in ("arrow_up", "arrow_down"):
                button = KeyButton("", kind, icon=label)
            else:
                button = KeyButton(label, kind)

            if label == "⌫" and _SYMBOL_FONT_EXISTS:
                # Match the main keypad: the glyph needs this font or
                # it renders as an empty box on most devices.
                button.font_name = SYMBOL_FONT

            button.bind(on_release=lambda inst, v=value: self.converter_keypad(v))
            keypad.add_widget(button)

        return keypad

    def open_converter(self, *args):
        if self.history_view.parent:
            self.history_view.dismiss()

        self.collapse_scientific()

        self.animate_panel_open(self.converter_view, "right")

    def select_category(self, name, from_unit=None, to_unit=None, save=True):
        self.converter_category = name
        names = list(UNIT_CATEGORIES[name])

        self._suppress_converter_events = True
        try:
            self.from_unit_spinner.values = names
            self.to_unit_spinner.values = names
            self.from_unit_spinner.text = (
                from_unit if from_unit in names else names[0]
            )
            self.to_unit_spinner.text = (
                to_unit if to_unit in names else (names[1] if len(names) > 1 else names[0])
            )
        finally:
            self._suppress_converter_events = False

        for chip_name, chip in self._category_chips.items():
            chip.set_style("pill_active" if chip_name == name else "pill")

        self.update_converter_display()
        if save:
            self._save_converter_settings()

    def swap_converter_units(self, *args):
        self._suppress_converter_events = True
        try:
            old_from = self.from_unit_spinner.text
            self.from_unit_spinner.text = self.to_unit_spinner.text
            self.to_unit_spinner.text = old_from
        finally:
            self._suppress_converter_events = False
        self.on_unit_spinner_change()

    def _save_converter_settings(self):
        self.settings["converter_category"] = self.converter_category
        self.settings["converter_from_unit"] = self.from_unit_spinner.text
        self.settings["converter_to_unit"] = self.to_unit_spinner.text
        self.save_settings()

    def on_unit_spinner_change(self):
        if self._suppress_converter_events:
            return
        self.update_converter_display()
        self._save_converter_settings()

    def converter_keypad(self, key):
        text = self.converter_value_text

        if key == "C":
            text = "0"
        elif key == "⌫":
            text = text[:-1]
            if not text or text == "-":
                text = "0"
        elif key == "+/-":
            if text.startswith("-"):
                text = text[1:] or "0"
            elif text != "0":
                text = "-" + text
        elif key == ".":
            if "." not in text:
                text = "-0." if text == "-" else text + "."
        elif key in ("↑", "↓"):
            try:
                step = 1 if key == "↑" else -1
                text = format_result(float(text or 0) + step)
            except Exception:
                pass
        else:
            if text == "0":
                text = key
            elif text == "-0":
                text = "-" + key
            else:
                text += key

        self.converter_value_text = text
        self.update_converter_display()

    def update_converter_display(self):
        self.from_value_label.text = (
            f"{self.converter_value_text} {self.from_unit_spinner.text}"
        )

        try:
            value = float(self.converter_value_text or 0)
            result = convert_units(
                self.converter_category,
                value,
                self.from_unit_spinner.text,
                self.to_unit_spinner.text,
            )
            self.to_value_label.text = (
                f"{format_result(result)} {self.to_unit_spinner.text}"
            )
            self.to_value_label.color = TEXT
        except Exception:
            self.to_value_label.text = "Invalid input"
            self.to_value_label.color = ERROR

    # --------------------------------------------------
    # DISPLAY
    # --------------------------------------------------

    def _adjust_display_font_size(self):
        if not hasattr(self, "expression_label"):
            return
        length = len(self.expression)
        if length > 22:
            target_sp = 24
        elif length > 16:
            target_sp = 30
        elif length > 11:
            target_sp = 38
        elif length > 7:
            target_sp = 46
        else:
            target_sp = 52

        if self.expression_label.height > 0:
            max_sp = max(20, min(52, int(self.expression_label.height / dp(1.35))))
            target_sp = min(target_sp, max_sp)

        self.expression_label.font_size = f"{target_sp}sp"

    def update_display(self):
        text = self.expression

        # Keep the cursor within the expression.
        self.cursor_index = max(
            0, min(self.cursor_index, len(text))
        )

        # Update the expression without losing the cursor position.
        self._updating_expression = True

        try:
            self.expression_label.text = text
        finally:
            self._updating_expression = False

        # Restore the cursor position after updating the text.
        Clock.schedule_once(self._restore_expression_cursor, 0)

        self.expression_label.color = TEXT
        self._adjust_display_font_size()

        # Update the live calculation preview.
        if self._copy_feedback_clock:
            Clock.unschedule(self._copy_feedback_clock)
            self._copy_feedback_clock = None
        self.preview_label.color = MUTED
        self.preview_label.text = self.live_preview()

    def live_preview(self):
        """Show the running answer in grey while the user is typing."""
        if not self.expression or self.just_calculated:
            return ""
        if self.expression[-1] in OPERATORS + ("(", "-"):
            return ""
        if not re.search(
            r"[+−×÷^%(]|sin|cos|tan|sqrt|log|ln|factorial|π|(?<![0-9.])e(?![+-]?[0-9])",
            self.expression,
        ):
            return ""

        try:
            return format_result(safe_evaluate(self.expression))
        except Exception:
            return ""

    # --------------------------------------------------
    # CLIPBOARD
    # --------------------------------------------------

    def _on_result_touch_down(self, instance, touch):
        if not instance.collide_point(*touch.pos):
            return False

        if self._copy_clock:
            Clock.unschedule(self._copy_clock)
        self._copy_touch = touch
        self._copy_touch_pos = touch.pos
        self._copy_source = instance
        self._copy_clock = Clock.schedule_once(
            lambda dt: self.copy_result_to_clipboard(), 0.55
        )
        return False

    def _on_result_touch_move(self, instance, touch):
        if touch is self._copy_touch and self._copy_clock:
            dx = touch.x - self._copy_touch_pos[0]
            dy = touch.y - self._copy_touch_pos[1]
            if (dx * dx + dy * dy) > dp(10) ** 2:
                Clock.unschedule(self._copy_clock)
                self._copy_clock = None
        return False

    def _on_result_touch_up(self, instance, touch):
        if touch is self._copy_touch:
            self._copy_touch = None
            if self._copy_clock:
                Clock.unschedule(self._copy_clock)
                self._copy_clock = None
        return False

    def copy_result_to_clipboard(self):
        self._copy_clock = None
        text_to_copy = self.expression or "0"
        if (
            self._copy_source is self.preview_label
            and self.preview_label.text
            and self.preview_label.text not in ("Copied!", "Invalid format")
        ):
            text_to_copy = self.preview_label.text

        try:
            Clipboard.copy(text_to_copy)
        except Exception:
            return

        self.trigger_haptic()
        self.flash_copied_feedback()

    def flash_copied_feedback(self):
        if self._copy_feedback_clock:
            Clock.unschedule(self._copy_feedback_clock)

        self.preview_label.text = "Copied!"
        self.preview_label.color = GLOW_COLOR

        self._copy_feedback_clock = Clock.schedule_once(
            self._restore_preview_label, 0.9
        )

    def _restore_preview_label(self, dt=None):
        self._copy_feedback_clock = None
        self.preview_label.color = MUTED
        self.preview_label.text = self.live_preview()

    # --------------------------------------------------
    # INPUT
    # --------------------------------------------------

    def add_input(self, value):
        self.insert_at_cursor(value)

    def insert_at_cursor(self, value):
        if self.just_calculated and value not in OPERATORS and value != "^2":
            self.expression = ""
            self.cursor_index = 0

        self.just_calculated = False

        if value == "%":
            value = "/100"

        index = max(0, min(self.cursor_index, len(self.expression)))

        # Avoid consecutive decimal points within the current number token.
        if value == ".":
            left_num = re.search(r"[\d.]*$", self.expression[:index])
            right_num = re.match(r"[\d.]*", self.expression[index:])
            token = (left_num.group(0) if left_num else "") + (
                right_num.group(0) if right_num else ""
            )
            if "." in token:
                return
            if not (left_num and left_num.group(0)):
                value = "0."

        # Replace trailing binary operator if another binary operator is tapped
        # (while still allowing unary '−' after '(', '×', '÷', or '^').
        if value in BINARY_OPERATORS and index > 0:
            prev_char = self.expression[index - 1]
            if prev_char in BINARY_OPERATORS:
                if not (value == "−" and prev_char in ("×", "÷", "^")):
                    self.expression = (
                        self.expression[:index - 1]
                        + value
                        + self.expression[index:]
                    )
                    self.cursor_index = index
                    self.update_display()
                    return

        self.expression = (
            self.expression[:index]
            + value
            + self.expression[index:]
        )

        self.cursor_index = index + len(value)
        self.update_display()

    def add_parenthesis(self):
        if self.just_calculated:
            self.expression = ""
            self.cursor_index = 0
            self.just_calculated = False

        prefix = self.expression[:self.cursor_index]
        opened = prefix.count("(")
        closed = prefix.count(")")
        last = prefix[-1:] if prefix else ""

        if opened > closed and (last.isdigit() or last in (")", "e", "π")):
            self.insert_at_cursor(")")
        else:
            self.insert_at_cursor("(")

    def negate(self):
        index = max(0, min(self.cursor_index, len(self.expression)))
        prefix = self.expression[:index]
        suffix = self.expression[index:]

        # Negative result produced by calculate() uses leading ASCII '-'.
        if not suffix and re.fullmatch(r"-\d*\.?\d+", prefix):
            new_prefix = prefix[1:]
        else:
            wrapped = re.search(r"\(−(\d*\.?\d+)\)$", prefix)
            plain = re.search(r"(\d*\.?\d+)$", prefix)
            open_neg = re.search(r"\(−$", prefix)
            if wrapped:
                new_prefix = prefix[:wrapped.start()] + wrapped.group(1)
            elif plain:
                new_prefix = prefix[:plain.start()] + f"(−{plain.group(1)})"
            elif open_neg:
                new_prefix = prefix[:open_neg.start()]
            elif not prefix or prefix[-1] in BINARY_OPERATORS + ("(",):
                new_prefix = prefix + "(−"
            else:
                return

        self.expression = new_prefix + suffix
        self.cursor_index = len(new_prefix)
        self.just_calculated = False
        self.update_display()

    def clear(self):
        self.expression = ""
        self.cursor_index = 0
        self.just_calculated = False
        self.update_display()

    def backspace(self):
        index = max(0, min(self.cursor_index, len(self.expression)))
        if index == 0:
            self.just_calculated = False
            return

        prefix = self.expression[:index]
        suffix = self.expression[index:]

        step = 1
        for tok in FUNCTION_TOKENS:
            if prefix.endswith(tok):
                step = len(tok)
                break

        self.expression = prefix[:-step] + suffix
        self.cursor_index = index - step
        self.just_calculated = False
        self.update_display()

    def start_backspace_hold(self, *args):
        self._backspace_long_press = False
        self._backspace_clock = Clock.schedule_once(
            self._trigger_backspace_long_press, 0.55
        )

    def _trigger_backspace_long_press(self, dt):
        self._backspace_long_press = True
        self.clear()

    def end_backspace_hold(self, *args):
        if self._backspace_clock:
            Clock.unschedule(self._backspace_clock)
            self._backspace_clock = None

        # Only backspace on release if the hold never reached the
        # long-press threshold — otherwise this would both clear
        # everything AND then backspace once on release.
        if not self._backspace_long_press:
            self.backspace()

        self._backspace_long_press = False

    def calculate(self, *args):
        if not self.expression:
            return

        original = self.expression

        try:
            result = format_result(safe_evaluate(original))
        except Exception:
            self.preview_label.text = "Invalid format"
            self.preview_label.color = ERROR
            return

        self.history.insert(0, {"expression": original, "result": result})
        self.history = self.history[:100]
        self.save_history()
        self._history_dirty = True
        if self.history_view.parent:
            self.refresh_history()

        self.expression = result
        self.cursor_index = len(result)
        self.just_calculated = True
        self.update_display()

    # --------------------------------------------------
    # TOGGLES
    # --------------------------------------------------

    def toggle_scientific(self, *args):
        if self.history_view.parent:
            self.history_view.dismiss()

        if self.converter_view.parent:
            self.converter_view.dismiss()

        self.scientific_visible = not self.scientific_visible

        Animation.cancel_all(self.scientific_grid)

        if self.scientific_visible:
            self.scientific_grid.disabled = False
            self.scientific_button.set_style("pill_active")

            Animation(
                height=self.scientific_height,
                opacity=1,
                d=0.28,
                t="out_cubic",
            ).start(self.scientific_grid)
        else:
            self.scientific_grid.disabled = True
            self.scientific_button.set_style("pill")

            Animation(
                height=0,
                opacity=0,
                d=0.25,
                t="out_cubic",
            ).start(self.scientific_grid)

        self.settings["scientific_visible"] = self.scientific_visible
        self.save_settings()

    # --------------------------------------------------
    # HISTORY STORAGE
    # --------------------------------------------------

    def _write_json_atomic(self, target_path, data):
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.with_suffix(".tmp")
        tmp_path.write_text(
            json.dumps(data, separators=(",", ":")), encoding="utf-8"
        )
        tmp_path.replace(target_path)

    def load_history(self):
        try:
            if self.history_file.exists():
                loaded = json.loads(self.history_file.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    self.history = [
                        e for e in loaded
                        if isinstance(e, dict) and "expression" in e and "result" in e
                    ]
                else:
                    self.history = []
        except (OSError, json.JSONDecodeError):
            self.history = []

    def save_history(self):
        try:
            self._write_json_atomic(self.history_file, self.history)
        except OSError:
            pass

    def clear_history(self, *args):
        self.history = []
        self.save_history()
        self.refresh_history()

    # --------------------------------------------------
    # SETTINGS STORAGE
    # Remembers the last-used converter category/units and whether
    # scientific mode was open, across app restarts.
    # --------------------------------------------------

    def load_settings(self):
        try:
            if self.settings_file.exists():
                loaded = json.loads(self.settings_file.read_text(encoding="utf-8"))
                self.settings = loaded if isinstance(loaded, dict) else {}
            else:
                self.settings = {}
        except (OSError, json.JSONDecodeError):
            self.settings = {}

    def save_settings(self):
        try:
            self._write_json_atomic(self.settings_file, self.settings)
        except OSError:
            pass

    def apply_saved_settings(self):
        category = self.settings.get("converter_category")

        if category in UNIT_CATEGORIES:
            self.select_category(
                category,
                from_unit=self.settings.get("converter_from_unit"),
                to_unit=self.settings.get("converter_to_unit"),
                save=False,
            )

        if self.settings.get("scientific_visible"):
            # Restore instantly, no slide-open animation, since this
            # is the app's starting state rather than a user action.
            self.scientific_visible = True
            self.scientific_grid.height = self.scientific_height
            self.scientific_grid.opacity = 1
            self.scientific_grid.disabled = False
            self.scientific_button.set_style("pill_active")

    # --------------------------------------------------
    # HAPTICS
    # --------------------------------------------------

    def trigger_haptic(self):
        if self.settings.get("haptics_enabled", True):
            _vibrate_device()

    def toggle_haptics(self, *args):
        enabled = not self.settings.get("haptics_enabled", True)
        self.settings["haptics_enabled"] = enabled
        self.save_settings()

        self.haptics_button.set_style("pill_active" if enabled else "pill")

        if enabled:
            # Buzz once immediately so turning it on is itself the
            # confirmation that it's working.
            _vibrate_device()


if __name__ == "__main__":
    CalculatorApp().run()