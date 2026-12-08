"""Guard every synthetic keyboard and mouse action on the Windows desktop."""

from collections.abc import Mapping
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from threading import Event, Thread
from time import monotonic
import unicodedata


ROI_KEYS = ("left", "top", "width", "height")
POLL_SECONDS = 0.02


class SafetyViolationError(RuntimeError):
    pass


class ActionStopped(Exception):
    pass


def enable_dpi_awareness():
    try:
        if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:
            return
    except (AttributeError, OSError):
        pass
    ctypes.windll.user32.SetProcessDPIAware()


@contextmanager
def listen_for_escape(stop=None):
    """Yield an event that is set when the physical Escape key is held down."""
    if stop is None:
        stop = Event()
    shutdown = Event()
    get_key_state = ctypes.windll.user32.GetAsyncKeyState
    get_key_state.argtypes = (ctypes.c_int,)
    get_key_state.restype = ctypes.c_short

    def poll():
        while not shutdown.is_set() and not stop.is_set():
            if get_key_state(0x1B) & 0x8000:
                stop.set()
                return
            shutdown.wait(POLL_SECONDS)

    thread = Thread(target=poll, name="escape-listener", daemon=True)
    thread.start()
    try:
        yield stop
    finally:
        shutdown.set()
        thread.join()


def valid_roi(roi):
    return (
        isinstance(roi, Mapping)
        and all(type(roi.get(key)) is int for key in ROI_KEYS)
        and roi["width"] > 0
        and roi["height"] > 0
    )


def roi_center(roi):
    if not valid_roi(roi):
        raise SafetyViolationError("content_roi 内容区缺失或无效，请先运行 --calibrate")
    return roi["left"] + roi["width"] // 2, roi["top"] + roi["height"] // 2


def contains_point(roi, x, y, *, inclusive=False):
    if not valid_roi(roi):
        return False
    left, top, width, height = (roi[key] for key in ROI_KEYS)
    edge = 0 if inclusive else 1
    return left <= x <= left + width - edge and top <= y <= top + height - edge


def validate_text(text):
    if not isinstance(text, str) or not text.strip() or any(
        unicodedata.category(char) in {"Cc", "Cs", "Zl", "Zp"} for char in text
    ):
        raise SafetyViolationError("目标名称必须为非空单行文本")


class SafeActionGuard:
    EXTENDED_KEYS = {"pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28}
    KEYS = frozenset({"esc", *EXTENDED_KEYS})
    SEARCH_HOTKEYS = frozenset({("ctrl", "f"), ("ctrl", "k"), ("alt", "f")})
    HOTKEYS = SEARCH_HOTKEYS | {("ctrl", "v")}

    def __init__(self, gui, stop, content_roi, forbidden_input_roi, allowed_rois=None,
                 dry_run=False, log_fn=None):
        self._gui = gui
        self._stop = stop
        self._allowed_rois = {
            name: dict(roi) for name, roi in (allowed_rois or {}).items() if valid_roi(roi)
        }
        self._allowed_rois.pop("content_roi", None)
        if valid_roi(content_roi):
            self._allowed_rois["content_roi"] = dict(content_roi)
        self._forbidden = dict(forbidden_input_roi) if valid_roi(forbidden_input_roi) else None
        self.dry_run = dry_run
        self._log = print if log_fn is None else log_fn
        self._search_focused = False
        self._foreground = None
        if gui is not None:
            gui.FAILSAFE = True

    def _check_stop(self):
        if self._stop.is_set():
            self._search_focused = False
            raise ActionStopped

    def _check_forbidden_roi(self):
        if self._forbidden is None:
            raise SafetyViolationError("forbidden_input_roi 输入禁区缺失或无效，请先运行 --calibrate")

    def assert_safe_point(self, x, y, allowed_names=None):
        self._check_forbidden_roi()
        if type(x) is not int or type(y) is not int:
            raise SafetyViolationError("操作坐标必须为整数像素")
        if contains_point(self._forbidden, x, y, inclusive=True):
            raise SafetyViolationError(f"坐标 ({x}, {y}) 落入 forbidden_input_roi 输入禁区")
        if allowed_names is None:
            allowed_names = ("content_roi",)
        elif isinstance(allowed_names, str):
            allowed_names = (allowed_names,)
        if not any(contains_point(self._allowed_rois.get(name), x, y) for name in allowed_names):
            raise SafetyViolationError(f"坐标 ({x}, {y}) 超出允许操作区")

    def pin_foreground_window(self):
        """Keep subsequent actions and captures on the window chosen at startup."""
        self.wait(0)
        if not self.dry_run:
            get_foreground = ctypes.windll.user32.GetForegroundWindow
            get_foreground.restype = wintypes.HWND
            handle = get_foreground()
            if not handle:
                raise SafetyViolationError("无法确定前台窗口")
            self._foreground = (get_foreground, handle)

    def _check_desktop(self):
        self._check_stop()
        if self.dry_run:
            return
        if self._gui is None:
            raise SafetyViolationError("桌面输入不可用")
        self._gui.failSafeCheck()
        if self._foreground is not None:
            get_foreground, handle = self._foreground
            if get_foreground() != handle:
                self._search_focused = False
                raise SafetyViolationError("前台窗口已改变，已终止操作")

    def wait(self, delay):
        if self.dry_run:
            self._check_stop()
            if delay:
                self._log(f"演练：等待 {delay:g} 秒")
            return
        deadline = monotonic() + delay
        while True:
            self._check_desktop()
            remaining = deadline - monotonic()
            if remaining <= 0:
                return
            self._stop.wait(min(remaining, POLL_SECONDS))

    def _perform(self, method, description, *args):
        self._check_desktop()
        if self.dry_run:
            self._log(f"演练：{description}")
            return
        getattr(self._gui, method)(*args)

    def move_to(self, x, y):
        self._check_stop()
        self.assert_safe_point(x, y)
        self._search_focused = False
        self._perform("moveTo", f"移动到 ({x}, {y})", x, y)

    def click(self, x, y):
        self._check_stop()
        self.assert_safe_point(x, y)
        self._search_focused = False
        self._perform("click", f"点击 ({x}, {y})", x, y)

    def scroll_at(self, x, y, wheel_delta):
        self._check_stop()
        self.assert_safe_point(x, y)
        if type(wheel_delta) is not int:
            raise SafetyViolationError("滚轮增量必须为整数")
        self.move_to(x, y)
        if not self.dry_run:
            cursor_x, cursor_y = self._gui.position()
            self.assert_safe_point(cursor_x, cursor_y)
        self._perform("scroll", f"在 ({x}, {y}) 滚动 {wheel_delta}", wheel_delta)

    def press(self, key):
        self._check_stop()
        if not isinstance(key, str) or key not in self.KEYS:
            raise SafetyViolationError(f"按键不在白名单中：{key!r}")
        self._check_forbidden_roi()
        self._search_focused = False
        if (
            not self.dry_run
            and key in self.EXTENDED_KEYS
            and getattr(self._gui, "__name__", None) == "pyautogui"
        ):
            self._check_desktop()
            vk = self.EXTENDED_KEYS[key]
            user32 = ctypes.windll.user32
            scan = user32.MapVirtualKeyW(vk, 0)
            user32.keybd_event(vk, scan, 0x0001, 0)  # KEYEVENTF_EXTENDEDKEY
            user32.keybd_event(vk, scan, 0x0003, 0)  # KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP
            return
        self._perform("press", f"按下 {key}", key)

    def hotkey(self, *keys):
        self._check_stop()
        if not all(isinstance(key, str) for key in keys) or keys not in self.HOTKEYS:
            raise SafetyViolationError(f"组合键不在白名单中：{keys!r}")
        if keys in self.SEARCH_HOTKEYS:
            self.trigger_search_hotkey("+".join(keys))
        else:
            self._check_forbidden_roi()
            self._require_search_focus()
            self._perform("hotkey", "Ctrl+V 粘贴搜索词", *keys)

    def trigger_search_hotkey(self, hotkey="ctrl+f"):
        self._check_stop()
        self._check_forbidden_roi()
        self._search_focused = False
        keys = tuple(hotkey.split("+")) if isinstance(hotkey, str) else ()
        if keys not in self.SEARCH_HOTKEYS:
            raise SafetyViolationError(f"搜索快捷键不在白名单中：{hotkey!r}")
        self._perform("hotkey", f"{keys[0].title()}+{keys[1].upper()} 打开搜索", *keys)
        self._search_focused = True

    def _require_search_focus(self):
        if not self._search_focused:
            raise SafetyViolationError("搜索未激活或已确认，禁止粘贴或按 Enter")

    def paste_text_in_search(self, text):
        self._check_stop()
        self._check_forbidden_roi()
        self._require_search_focus()
        validate_text(text)
        if self.dry_run:
            self._log(f"演练：准备搜索词 {text!r}")
        else:
            import pyperclip

            self._check_desktop()
            pyperclip.copy(text)
        self.hotkey("ctrl", "v")

    def press_search_confirm_enter(self):
        self._check_stop()
        self._check_forbidden_roi()
        self._require_search_focus()
        self._search_focused = False
        self._perform("press", "按下 Enter 确认搜索", "enter")
