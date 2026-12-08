"""Activate a visible window and locate a named target with keyboard search."""

import ctypes
from ctypes import wintypes

from safe_action import roi_center, validate_text


def find_visible_window(keyword, *, include_minimized=False):
    user32 = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.IsIconic.argtypes = (wintypes.HWND,)
    user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    needle = keyword.casefold()
    match = None

    @callback_type
    def find_window(hwnd, _):
        nonlocal match
        if user32.IsWindowVisible(hwnd) and (include_minimized or not user32.IsIconic(hwnd)):
            length = user32.GetWindowTextLengthW(hwnd)
            if length:
                title = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, title, len(title))
                if needle in title.value.casefold():
                    match = hwnd
                    return False
        return True

    user32.EnumWindows(find_window, 0)
    return match


def activate_window(keyword):
    match = find_visible_window(keyword, include_minimized=True)
    if match is None:
        return False
    user32 = ctypes.windll.user32
    user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.ShowWindow(match, 9 if user32.IsIconic(match) else 5)  # SW_RESTORE / SW_SHOW
    user32.SetForegroundWindow(match)
    return user32.GetForegroundWindow() == match


def countdown(guard, seconds, *, log_fn=print):
    while seconds > 0:
        log_fn(f"{seconds:g} 秒后开始，请将目标窗口切到前台。")
        interval = min(seconds, 1)
        guard.wait(interval)
        seconds -= interval
    guard.wait(0)


def locate_target(target, config, guard, *, log_fn=print):
    validate_text(target)
    center = roi_center(config.get("content_roi"))
    guard.assert_safe_point(*center)

    keyword = config["window_title_keyword"].strip()
    delay = config["countdown_sec"]
    if guard.dry_run:
        if keyword:
            log_fn(f"演练：匹配可见窗口标题 {keyword!r}，激活失败时等待 3 秒手动切窗")
        else:
            log_fn(f"演练：等待 {delay:g} 秒手动切窗")
    else:
        guard.wait(0)
        if keyword:
            if activate_window(keyword):
                log_fn(f"已激活标题包含 {keyword!r} 的窗口。")
            else:
                log_fn(f"无法激活标题包含 {keyword!r} 的窗口，请手动切换。")
                countdown(guard, 3, log_fn=log_fn)
        else:
            countdown(guard, delay, log_fn=log_fn)
        guard.pin_foreground_window()

    guard.trigger_search_hotkey(config.get("search_hotkey", "ctrl+f"))
    guard.paste_text_in_search(target)
    guard.wait(config["search_paste_delay_sec"])
    guard.press_search_confirm_enter()
    guard.move_to(*center)
    guard.wait(config["post_switch_delay_sec"])
