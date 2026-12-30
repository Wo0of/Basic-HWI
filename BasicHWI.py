from __future__ import annotations

import copy
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import psutil
from PyQt6.QtCore import QObject, QSignalBlocker, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

try:
    import pynvml
except ImportError:
    pynvml = None

BASE_DIR = os.path.dirname(
    sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)
)
CONFIG_FILE = os.path.join(BASE_DIR, "widget_config.json")
ICON_NAME = "icon.ico"
OHM_URL = "http://localhost:8085/data.json"
CPU_TEMP_LABELS = {"CPU Package", "Core (Tctl/Tdie)", "Package"}
BYTES_PER_GB = 1024 ** 3

DEFAULT_CONFIG = {
    "pos_x": 50,
    "pos_y": 50,
    "always_on_top": True,
    "bg_color": "#141414",
    "bg_alpha": 0.45,
    "text_alpha": 1.0,
    "font_family": "Consolas",
    "font_size": 11,
    "refresh_ms": 1000,
    "sections": {
        "cpu": {"show": True, "color": "#00d4ff"},
        "gpu": {"show": True, "color": "#ff9e00"},
        "ram": {"show": True, "color": "#a6e22e"},
    },
}


def resource_path(relative_path: str) -> str:
    """Resolve bundled assets (supports PyInstaller --onefile _MEIPASS and source runs)."""
    base = getattr(sys, "_MEIPASS", BASE_DIR)
    return os.path.join(base, relative_path)


# --- Win32 Z-Order Helper ----------------------------------------------------
if sys.platform == "win32":
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    _HWND_TOPMOST = wintypes.HWND(-1)
    _HWND_NOTOPMOST = wintypes.HWND(-2)
    _SWP_NOSIZE = 0x0001
    _SWP_NOMOVE = 0x0002
    _SWP_NOACTIVATE = 0x0010
    _GWL_EXSTYLE = -20
    _WS_EX_TOPMOST = 0x00000008
    _GW_HWNDPREV = 3
    _CURRENT_PID = os.getpid()
    _SHELL_CLASSES = {
        "Shell_TrayWnd",
        "Shell_SecondaryTrayWnd",
        "Windows.UI.Core.CoreWindow",
        "Progman",
        "WorkerW",
    }

    _user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    _user32.SetWindowPos.restype = wintypes.BOOL
    _user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetWindowLongW.restype = wintypes.LONG
    _user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    _user32.GetWindow.restype = wintypes.HWND
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL

    def set_app_user_model_id(app_id: str) -> None:
        try:
            _shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
        except Exception:
            pass

    def _window_class(hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(64)
        _user32.GetClassNameW(hwnd, buf, 64)
        return buf.value

    def _rects_overlap(a: wintypes.RECT, b: wintypes.RECT) -> bool:
        return not (
            a.right <= b.left or a.left >= b.right or a.bottom <= b.top or a.top >= b.bottom
        )

    def win32_apply_topmost(hwnd: int, topmost: bool) -> None:
        target = _HWND_TOPMOST if topmost else _HWND_NOTOPMOST
        _user32.SetWindowPos(
            hwnd, target, 0, 0, 0, 0, _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE
        )

    def win32_ensure_topmost(hwnd: int) -> None:
        ex_style = _user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        if not (ex_style & _WS_EX_TOPMOST):
            win32_apply_topmost(hwnd, True)
            return

        my_rect = wintypes.RECT()
        if not _user32.GetWindowRect(hwnd, ctypes.byref(my_rect)):
            return

        # Walk upward in Z-order to see if any external window moved in front of us.
        prev = _user32.GetWindow(hwnd, _GW_HWNDPREV)
        steps = 0
        pid = wintypes.DWORD()
        other_rect = wintypes.RECT()

        while prev and steps < 32:
            steps += 1
            if _user32.IsWindowVisible(prev):
                _user32.GetWindowThreadProcessId(prev, ctypes.byref(pid))
                if pid.value != _CURRENT_PID:
                    prev_ex = _user32.GetWindowLongW(prev, _GWL_EXSTYLE)
                    if not (prev_ex & _WS_EX_TOPMOST):
                        win32_apply_topmost(hwnd, True)
                        return
                    if _window_class(prev) not in _SHELL_CLASSES:
                        if _user32.GetWindowRect(prev, ctypes.byref(other_rect)):
                            if _rects_overlap(my_rect, other_rect):
                                win32_apply_topmost(hwnd, True)
                                return
            prev = _user32.GetWindow(prev, _GW_HWNDPREV)
else:
    def set_app_user_model_id(app_id: str) -> None:
        pass

    def win32_apply_topmost(hwnd: int, topmost: bool) -> None:
        pass

    def win32_ensure_topmost(hwnd: int) -> None:
        pass


def deep_merge(base: dict, override: dict) -> dict:
    result = copy.deepcopy(base)
    if not isinstance(override, dict):
        return result
    for key, val in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(val, dict):
            result[key] = deep_merge(result[key], val)
        else:
            result[key] = copy.deepcopy(val)
    return result


def load_config() -> dict:
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
            return deep_merge(DEFAULT_CONFIG, saved)
        except Exception:
            pass
    return copy.deepcopy(DEFAULT_CONFIG)


def save_config(cfg: dict) -> None:
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=4)
    except Exception:
        pass


class HardwareMonitor(QObject):
    """Polls hardware metrics on a single background thread so the GUI stays responsive."""

    stats_updated = pyqtSignal(dict)

    def __init__(self):
        super().__init__()
        self._lock = threading.Lock()
        self._wake_event = threading.Event()
        self._stop_event = threading.Event()
        self._needed_sections: frozenset[str] = frozenset()
        self._busy = False

        self._ohm_retry_at = 0.0
        self._smi_retry_at = 0.0
        self._nvml_handle = self._init_nvml()

        psutil.cpu_percent(interval=None)

        self._thread = threading.Thread(target=self._worker_loop, daemon=True)
        self._thread.start()

    @staticmethod
    def _init_nvml():
        if pynvml is None:
            return None
        try:
            pynvml.nvmlInit()
            return pynvml.nvmlDeviceGetHandleByIndex(0)
        except Exception:
            return None

    def request_update(self, sections: frozenset[str]) -> None:
        if not sections:
            return
        with self._lock:
            if self._busy:
                return
            self._needed_sections = sections
            self._busy = True
        self._wake_event.set()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        self._thread.join(timeout=1.0)
        if self._nvml_handle is not None and pynvml is not None:
            try:
                pynvml.nvmlShutdown()
            except Exception:
                pass
            self._nvml_handle = None

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            self._wake_event.wait()
            self._wake_event.clear()
            if self._stop_event.is_set():
                break

            with self._lock:
                sections = self._needed_sections

            results = {}
            try:
                if "cpu" in sections:
                    results["cpu"] = self._get_cpu_info()
                if "gpu" in sections:
                    results["gpu"] = self._get_gpu_info()
                if "ram" in sections:
                    results["ram"] = self._get_ram_info()
            finally:
                with self._lock:
                    self._busy = False

            if not self._stop_event.is_set():
                self.stats_updated.emit(results)

    def _get_cpu_info(self) -> str:
        now = time.monotonic()
        if now >= self._ohm_retry_at:
            try:
                with urllib.request.urlopen(OHM_URL, timeout=0.25) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                ohm_text = self._parse_ohm_cpu(data)
                if ohm_text:
                    return ohm_text
            except (urllib.error.URLError, OSError, ValueError):
                self._ohm_retry_at = now + 10.0

        return f"{psutil.cpu_percent(interval=None):.0f}%"

    @staticmethod
    def _parse_ohm_cpu(data: dict) -> str | None:
        temp, fan = None, None
        stack = [data]
        while stack:
            node = stack.pop()
            text = node.get("Text", "")
            val = node.get("Value", "")
            if temp is None and text in CPU_TEMP_LABELS and "°C" in val:
                temp = val.replace(".0 ", "").replace(" °C", "°C")
            elif fan is None and ("CPU Fan" in text or text == "Fan #1") and "RPM" in val:
                fan = val
            if temp is not None and fan is not None:
                break
            children = node.get("Children")
            if children:
                stack.extend(reversed(children))

        if temp:
            return f"{temp} ({fan})" if fan else temp
        return None

    def _get_gpu_info(self) -> str:
        if self._nvml_handle is not None and pynvml is not None:
            try:
                temp = pynvml.nvmlDeviceGetTemperature(
                    self._nvml_handle, pynvml.NVML_TEMPERATURE_GPU
                )
                util = pynvml.nvmlDeviceGetUtilizationRates(self._nvml_handle).gpu
                return f"{temp}°C ({util}%)"
            except Exception:
                pass

        now = time.monotonic()
        if now < self._smi_retry_at:
            return "N/A"

        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            out = subprocess.check_output(
                [
                    "nvidia-smi",
                    "--query-gpu=temperature.gpu,utilization.gpu",
                    "--format=csv,noheader,nounits",
                ],
                encoding="utf-8",
                timeout=2.0,
                creationflags=flags,
            )
            first_line = out.strip().splitlines()[0]
            temp, util = [part.strip() for part in first_line.split(",")[:2]]
            if not temp.lstrip("-").isdigit():
                return "N/A"
            return f"{temp}°C ({util}%)" if util.isdigit() else f"{temp}°C"
        except FileNotFoundError:
            self._smi_retry_at = now + 30.0
        except Exception:
            pass
        return "N/A"

    @staticmethod
    def _get_ram_info() -> str:
        ram = psutil.virtual_memory()
        return f"{ram.used / BYTES_PER_GB:.1f}/{ram.total / BYTES_PER_GB:.0f}GB"


class SettingsWindow(QWidget):
    def __init__(self, parent_widget: HardwareWidget):
        super().__init__()
        self.parent_widget = parent_widget

        self.setWindowTitle("Widget Settings")
        self.setWindowFlags(Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setStyleSheet(
            "background-color: #1e1e1e; color: #dddddd; "
            "font-family: 'Segoe UI'; font-size: 10pt;"
        )
        self.setFixedWidth(280)

        layout = QGridLayout(self)
        layout.setSpacing(8)
        layout.setContentsMargins(14, 12, 14, 12)

        header1 = QLabel("Sections & Text Colors")
        header1.setStyleSheet("font-weight: bold; color: #ffffff;")
        layout.addWidget(header1, 0, 0, 1, 2)

        self.section_checks: dict[str, QCheckBox] = {}
        self.section_btns: dict[str, QPushButton] = {}

        row = 1
        for key, name in [("cpu", "CPU"), ("gpu", "GPU"), ("ram", "RAM")]:
            cb = QCheckBox(name)
            cb.toggled.connect(lambda checked, k=key: self.on_toggle_section(k, checked))
            layout.addWidget(cb, row, 0)
            self.section_checks[key] = cb

            btn = QPushButton()
            btn.setFixedSize(40, 20)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _, k=key: self.pick_section_color(k))
            layout.addWidget(btn, row, 1, alignment=Qt.AlignmentFlag.AlignRight)
            self.section_btns[key] = btn
            row += 1

        header2 = QLabel("Background & Transparency")
        header2.setStyleSheet("font-weight: bold; color: #ffffff; margin-top: 8px;")
        layout.addWidget(header2, row, 0, 1, 2)
        row += 1

        layout.addWidget(QLabel("BG Color:"), row, 0)
        self.bg_btn = QPushButton()
        self.bg_btn.setFixedSize(40, 20)
        self.bg_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.bg_btn.clicked.connect(self.pick_bg_color)
        layout.addWidget(self.bg_btn, row, 1, alignment=Qt.AlignmentFlag.AlignRight)
        row += 1

        layout.addWidget(QLabel("BG Opacity:"), row, 0)
        self.bg_slider = QSlider(Qt.Orientation.Horizontal)
        self.bg_slider.setRange(0, 100)
        self.bg_slider.valueChanged.connect(self.on_bg_alpha)
        layout.addWidget(self.bg_slider, row, 1)
        row += 1

        layout.addWidget(QLabel("Text Opacity:"), row, 0)
        self.txt_slider = QSlider(Qt.Orientation.Horizontal)
        self.txt_slider.setRange(20, 100)
        self.txt_slider.valueChanged.connect(self.on_text_alpha)
        layout.addWidget(self.txt_slider, row, 1)
        row += 1

        header3 = QLabel("Behavior")
        header3.setStyleSheet("font-weight: bold; color: #ffffff; margin-top: 8px;")
        layout.addWidget(header3, row, 0, 1, 2)
        row += 1

        self.top_cb = QCheckBox("Always on Top")
        self.top_cb.toggled.connect(self.on_toggle_always_on_top)
        layout.addWidget(self.top_cb, row, 0, 1, 2)
        row += 1

        reset_btn = QPushButton("Reset to Default")
        reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        reset_btn.setStyleSheet(
            "background-color: #333333; color: #ffffff; padding: 6px; "
            "border: none; border-radius: 4px; margin-top: 8px;"
        )
        reset_btn.clicked.connect(self.reset_defaults)
        layout.addWidget(reset_btn, row, 0, 1, 2)

        self.sync_controls()

    def sync_controls(self) -> None:
        cfg = self.parent_widget.cfg

        for key, cb in self.section_checks.items():
            with QSignalBlocker(cb):
                cb.setChecked(cfg["sections"][key]["show"])
            color = cfg["sections"][key]["color"]
            self.section_btns[key].setStyleSheet(
                f"background-color: {color}; border: none; border-radius: 3px;"
            )

        self.bg_btn.setStyleSheet(
            f"background-color: {cfg['bg_color']}; border: 1px solid #444; border-radius: 3px;"
        )

        with QSignalBlocker(self.bg_slider):
            self.bg_slider.setValue(int(cfg["bg_alpha"] * 100))

        with QSignalBlocker(self.txt_slider):
            self.txt_slider.setValue(int(cfg["text_alpha"] * 100))

        with QSignalBlocker(self.top_cb):
            self.top_cb.setChecked(cfg.get("always_on_top", True))

    def on_toggle_section(self, key: str, checked: bool) -> None:
        self.parent_widget.cfg["sections"][key]["show"] = checked
        self.parent_widget.apply_styles()
        self.parent_widget.schedule_save()
        if checked:
            self.parent_widget.request_refresh()

    def pick_section_color(self, key: str) -> None:
        cfg = self.parent_widget.cfg
        col = QColorDialog.getColor(QColor(cfg["sections"][key]["color"]), self)
        if col.isValid():
            cfg["sections"][key]["color"] = col.name()
            self.section_btns[key].setStyleSheet(
                f"background-color: {col.name()}; border: none; border-radius: 3px;"
            )
            self.parent_widget.apply_styles()
            self.parent_widget.schedule_save()

    def pick_bg_color(self) -> None:
        cfg = self.parent_widget.cfg
        col = QColorDialog.getColor(QColor(cfg["bg_color"]), self)
        if col.isValid():
            cfg["bg_color"] = col.name()
            self.bg_btn.setStyleSheet(
                f"background-color: {col.name()}; border: 1px solid #444; border-radius: 3px;"
            )
            self.parent_widget.update()
            self.parent_widget.schedule_save()

    def on_bg_alpha(self, val: int) -> None:
        self.parent_widget.cfg["bg_alpha"] = val / 100.0
        self.parent_widget.update()
        self.parent_widget.schedule_save()

    def on_text_alpha(self, val: int) -> None:
        self.parent_widget.cfg["text_alpha"] = val / 100.0
        self.parent_widget.apply_styles()
        self.parent_widget.schedule_save()

    def on_toggle_always_on_top(self, checked: bool) -> None:
        self.parent_widget.cfg["always_on_top"] = checked
        self.parent_widget.apply_window_flags()
        self.parent_widget.schedule_save()

    def reset_defaults(self) -> None:
        self.parent_widget.reset_defaults()
        self.sync_controls()


class HardwareWidget(QWidget):
    SECTION_TITLES = {"cpu": "CPU", "gpu": "GPU", "ram": "RAM"}

    def __init__(self):
        super().__init__()
        self.cfg = load_config()
        self._drag_pos = None
        self.settings_win: SettingsWindow | None = None

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(250)
        self._save_timer.timeout.connect(self._flush_save)

        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if self.cfg.get("always_on_top", True):
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.move(self.cfg.get("pos_x", 50), self.cfg.get("pos_y", 50))

        outer = QHBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 8)
        outer.setSpacing(10)

        labels_col = QVBoxLayout()
        labels_col.setContentsMargins(0, 0, 0, 0)
        labels_col.setSpacing(3)

        self.labels: dict[str, QLabel] = {}
        for key, title in self.SECTION_TITLES.items():
            lbl = QLabel(f"{title}: ...")
            labels_col.addWidget(lbl)
            self.labels[key] = lbl

        outer.addLayout(labels_col)

        btn_col = QVBoxLayout()
        btn_col.setContentsMargins(0, 0, 0, 0)
        btn_box = QHBoxLayout()
        btn_box.setContentsMargins(0, 0, 0, 0)
        btn_box.setSpacing(6)

        settings_btn = QPushButton("⚙")
        settings_btn.setFixedSize(16, 16)
        settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        settings_btn.setStyleSheet(
            "QPushButton { color: #aaaaaa; background: transparent; border: none; font-size: 11px; }"
            "QPushButton:hover { color: #ffffff; }"
        )
        settings_btn.clicked.connect(self.open_settings)

        close_btn = QPushButton("✕")
        close_btn.setFixedSize(16, 16)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(
            "QPushButton { color: #ff5555; background: transparent; border: none; font-size: 11px; font-weight: bold; }"
            "QPushButton:hover { color: #ff8888; }"
        )
        close_btn.clicked.connect(QApplication.quit)

        btn_box.addWidget(settings_btn)
        btn_box.addWidget(close_btn)
        btn_col.addLayout(btn_box)
        btn_col.addStretch()
        outer.addLayout(btn_col)

        self.apply_styles()

        self.monitor = HardwareMonitor()
        self.monitor.stats_updated.connect(self.on_stats_updated)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.request_refresh)
        self.timer.start(self.cfg["refresh_ms"])
        self.request_refresh()

        self._topmost_timer = QTimer(self)
        self._topmost_timer.setInterval(750)
        self._topmost_timer.timeout.connect(self._enforce_topmost)
        self._topmost_timer.start()

    def _enabled_sections(self) -> frozenset[str]:
        return frozenset(
            key for key, sec in self.cfg["sections"].items() if sec.get("show", True)
        )

    def _sample_max_text(self, key: str) -> str:
        if key == "cpu":
            return "CPU: 100%"
        if key == "gpu":
            return "GPU: 99°C (100%)"
        if key == "ram":
            total_gb = psutil.virtual_memory().total / BYTES_PER_GB
            return f"RAM: {total_gb:.1f}/{total_gb:.0f}GB"
        return f"{self.SECTION_TITLES[key]}: ..."

    def apply_styles(self) -> None:
        font = QFont(self.cfg["font_family"], self.cfg["font_size"], QFont.Weight.Bold)
        fm = QFontMetrics(font)
        alpha_int = int(self.cfg["text_alpha"] * 255)

        for key, lbl in self.labels.items():
            sec = self.cfg["sections"][key]
            lbl.setVisible(sec["show"])
            lbl.setFont(font)
            lbl.setMinimumWidth(
                fm.horizontalAdvance(self._sample_max_text(key)) if sec["show"] else 0
            )
            c = QColor(sec["color"])
            lbl.setStyleSheet(
                f"color: rgba({c.red()}, {c.green()}, {c.blue()}, {alpha_int}); "
                "background: transparent;"
            )

        self.adjustSize()
        self.update()

    def apply_window_flags(self) -> None:
        want_top = bool(self.cfg.get("always_on_top", True))
        has_top = bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        if want_top != has_top:
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, want_top)
            self.show()
        win32_apply_topmost(int(self.winId()), want_top)

    def _enforce_topmost(self) -> None:
        if not self.isVisible() or not self.cfg.get("always_on_top", True):
            return
        if QApplication.activeModalWidget() or QApplication.activePopupWidget():
            return
        win32_ensure_topmost(int(self.winId()))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self.cfg.get("always_on_top", True):
            win32_apply_topmost(int(self.winId()), True)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QColor(self.cfg["bg_color"])
        # Keep alpha >= 1 so Qt does not pass mouse clicks through on Windows at 0% opacity.
        c.setAlpha(max(1, int(self.cfg["bg_alpha"] * 255)))
        painter.setBrush(c)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(self.rect(), 6, 6)

    def schedule_save(self) -> None:
        self._save_timer.start()

    def _flush_save(self) -> None:
        if self._save_timer.isActive():
            self._save_timer.stop()
        save_config(self.cfg)

    def reset_defaults(self) -> None:
        self.cfg = copy.deepcopy(DEFAULT_CONFIG)
        self.move(self.cfg["pos_x"], self.cfg["pos_y"])
        self.apply_window_flags()
        self.apply_styles()
        self._flush_save()
        self.request_refresh()

    def open_settings(self) -> None:
        if self.settings_win is None:
            self.settings_win = SettingsWindow(self)
        else:
            self.settings_win.sync_controls()
        self.settings_win.show()
        self.settings_win.raise_()
        self.settings_win.activateWindow()

    def request_refresh(self) -> None:
        self.monitor.request_update(self._enabled_sections())

    def on_stats_updated(self, results: dict) -> None:
        for key, value in results.items():
            lbl = self.labels.get(key)
            if lbl is not None and lbl.isVisible():
                lbl.setText(f"{self.SECTION_TITLES[key]}: {value}")
        hint = self.sizeHint()
        if hint.width() > self.width() or hint.height() > self.height():
            self.resize(max(self.width(), hint.width()), max(self.height(), hint.height()))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        elif event.button() == Qt.MouseButton.RightButton:
            QApplication.quit()

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton and self._drag_pos is not None:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag_pos is not None:
            self._drag_pos = None
            self.cfg["pos_x"] = self.x()
            self.cfg["pos_y"] = self.y()
            self._flush_save()

    def cleanup(self) -> None:
        self.timer.stop()
        self._topmost_timer.stop()
        self._flush_save()
        self.monitor.stop()


if __name__ == "__main__":
    set_app_user_model_id("BasicHWI.HardwareMonitor")
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    icon_file = resource_path(ICON_NAME)
    if os.path.exists(icon_file):
        app.setWindowIcon(QIcon(icon_file))

    widget = HardwareWidget()
    app.aboutToQuit.connect(widget.cleanup)
    widget.show()
    sys.exit(app.exec())