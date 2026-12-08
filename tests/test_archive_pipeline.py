from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
from types import SimpleNamespace

from PIL import Image
import pytest
import yaml

import auto_archive
from auto_archive import DEFAULT_SETTINGS, capture_pages, sanitize_target_name
from locator import locate_target
from safe_action import ActionStopped, SafeActionGuard, SafetyViolationError


PROJECT = Path(auto_archive.__file__).parent
CONTENT = {"left": -400, "top": 20, "width": 300, "height": 200}
FORBIDDEN = {"left": -220, "top": 180, "width": 60, "height": 20}
CENTER = (-250, 120)
DATE = "2026-12-07"
STARTED = datetime(2026, 12, 7, 23, 59, 59)


class FakeGUI:
    FAILSAFE = False

    class FailSafeException(Exception):
        pass

    def __init__(self):
        self.calls = []
        self.cursor = None
        self.on_scroll = lambda: None

    def failSafeCheck(self):
        pass

    def position(self):
        return self.cursor

    def moveTo(self, x, y):
        self.cursor = (x, y)
        self.calls.append(("move", x, y))

    def click(self, x, y):
        self.calls.append(("click", x, y))

    def scroll(self, amount):
        self.calls.append(("scroll", amount))
        self.on_scroll()

    def hotkey(self, *keys):
        self.calls.append(("hotkey", *keys))

    def press(self, key):
        self.calls.append(("press", key))


class FakeScreen:
    def __init__(self, colors):
        self.colors = iter(colors)
        self.reads = 0

    def grab(self, roi):
        assert roi == CONTENT
        red, green, blue = next(self.colors)
        self.reads += 1
        return SimpleNamespace(size=(8, 6), bgra=bytes((blue, green, red, 255)) * 48)


@pytest.fixture
def config():
    return DEFAULT_SETTINGS | {
        "content_roi": CONTENT,
        "forbidden_input_roi": FORBIDDEN,
        "max_pages": 3,
        "scroll_delay_sec": 0,
        "search_paste_delay_sec": 0,
        "post_switch_delay_sec": 0,
        "auto_open_folder": False,
    }


def png_colors(folder):
    colors = []
    for path in sorted(folder.glob("*.png")):
        with Image.open(path) as frame:
            colors.append(frame.getpixel((0, 0)))
    return colors


@pytest.mark.parametrize("point", [(-220, 180), (-160, 200), (-190, 200), (-401, 120)])
def test_forbidden_boundaries_and_content_limits_block_all_mouse_actions(point):
    gui = FakeGUI()
    guard = SafeActionGuard(gui, Event(), CONTENT, FORBIDDEN)
    with pytest.raises(SafetyViolationError):
        guard.move_to(*point)
    with pytest.raises(SafetyViolationError):
        guard.click(*point)
    with pytest.raises(SafetyViolationError):
        guard.scroll_at(*point, 120)
    assert gui.FAILSAFE is True
    assert gui.calls == []


@pytest.mark.parametrize("forbidden", [None, {}, FORBIDDEN | {"width": 0}])
def test_invalid_forbidden_roi_fails_closed(forbidden):
    gui = FakeGUI()
    guard = SafeActionGuard(gui, Event(), CONTENT, forbidden)
    for action in (lambda: guard.assert_safe_point(*CENTER), guard.trigger_search_hotkey):
        with pytest.raises(SafetyViolationError, match="forbidden_input_roi"):
            action()
    assert gui.calls == []


def test_named_roi_is_explicit_and_forbidden_area_still_wins():
    extra = {"left": -220, "top": 160, "width": 200, "height": 60}
    guard = SafeActionGuard(None, Event(), CONTENT, FORBIDDEN, allowed_rois={"extra": extra},
                            dry_run=True)
    with pytest.raises(SafetyViolationError, match="允许操作区"):
        guard.assert_safe_point(-50, 170)
    guard.assert_safe_point(-50, 170, allowed_names=("extra",))
    with pytest.raises(SafetyViolationError, match="输入禁区"):
        guard.assert_safe_point(-180, 180, allowed_names=("extra",))


def test_mouse_guard_catches_cursor_shift_before_scroll():
    gui = FakeGUI()
    gui.position = lambda: (-190, 200)
    guard = SafeActionGuard(gui, Event(), CONTENT, FORBIDDEN)
    with pytest.raises(SafetyViolationError, match="输入禁区"):
        guard.scroll_at(*CENTER, 120)
    assert gui.calls == [("move", *CENTER)]


def test_whitelisted_keys_search_paste_and_one_use_enter(monkeypatch):
    gui = FakeGUI()
    stop = Event()
    guard = SafeActionGuard(gui, stop, CONTENT, FORBIDDEN)
    clipboard = []
    monkeypatch.setitem(sys.modules, "pyperclip", SimpleNamespace(copy=clipboard.append))

    for key in ("enter", "tab", "a", "space"):
        with pytest.raises(SafetyViolationError):
            guard.press(key)
    for keys in (("ctrl", "a"), ("alt", "f4"), ("ctrl", "v")):
        with pytest.raises(SafetyViolationError):
            guard.hotkey(*keys)
    with pytest.raises(SafetyViolationError):
        guard.press_search_confirm_enter()

    guard.trigger_search_hotkey()
    for invalid in ("", " \t", "两行\n目标", "两行\u2028目标", "空\0键"):
        with pytest.raises(SafetyViolationError):
            guard.paste_text_in_search(invalid)
    guard.paste_text_in_search("测试对象")
    guard.press_search_confirm_enter()
    with pytest.raises(SafetyViolationError):
        guard.press_search_confirm_enter()
    guard.hotkey("ctrl", "f")
    guard.move_to(*CENTER)
    with pytest.raises(SafetyViolationError):
        guard.press_search_confirm_enter()
    for key in ("pageup", "pagedown", "esc"):
        guard.press(key)

    stop.set()
    with pytest.raises(ActionStopped):
        guard.scroll_at(*CENTER, 120)
    assert clipboard == ["测试对象"]
    assert gui.calls == [
        ("hotkey", "ctrl", "f"), ("hotkey", "ctrl", "v"), ("press", "enter"),
        ("hotkey", "ctrl", "f"), ("move", *CENTER),
        ("press", "pageup"), ("press", "pagedown"), ("press", "esc"),
    ]


def test_real_locator_uses_keyboard_before_immediate_mouse_move(config, monkeypatch):
    gui = FakeGUI()
    guard = SafeActionGuard(gui, Event(), CONTENT, FORBIDDEN)
    monkeypatch.setitem(sys.modules, "pyperclip",
                        SimpleNamespace(copy=lambda word: gui.calls.append(("paste", word))))
    monkeypatch.setattr(guard, "pin_foreground_window", lambda: None)
    monkeypatch.setattr(guard, "wait", lambda delay: gui.calls.append(("wait", delay)))
    activated = []
    monkeypatch.setattr("locator.activate_window", lambda keyword: activated.append(keyword) or True)
    locate_target("目标", config | {"window_title_keyword": "应用", "search_paste_delay_sec": 0.5,
                                 "post_switch_delay_sec": 0.5}, guard)
    assert activated == ["应用"]
    assert gui.calls == [
        ("wait", 0), ("hotkey", "ctrl", "f"), ("paste", "目标"), ("hotkey", "ctrl", "v"),
        ("wait", 0.5), ("press", "enter"), ("move", *CENTER), ("wait", 0.5),
    ]


@pytest.mark.parametrize(("name", "expected"), [
    (' 测试\\/:*?"<>|\x01. ', "测试__________"),
    ("CON", "_CON"),
    ("cOm¹.txt", "_cOm¹.txt"),
    ("LPT9. archive", "_LPT9. archive"),
    ("CONIN$.log", "_CONIN$.log"),
    ("..", "unnamed"),
    ("普通中文名称...", "普通中文名称"),
    pytest.param("测" * 100, "测" * 80, id="long-name"),
])
def test_windows_archive_name_sanitizing(name, expected):
    assert sanitize_target_name(name) == expected


def test_reverse_png_names_use_one_date_and_no_metadata(config, tmp_path):
    gui = FakeGUI()
    guard = SafeActionGuard(gui, Event(), CONTENT, FORBIDDEN)
    frames = [(255, 0, 0), (0, 255, 0), (0, 0, 255)]
    folder = auto_archive.reserve_archive_folder(tmp_path, auto_archive.archive_stem("目标", STARTED))
    result = capture_pages(config, FakeScreen(frames), guard, CENTER, folder, DATE,
                           fail_safe_error=gui.FailSafeException)
    assert result.count == 3 and result.reason == "达到最大页数"
    assert folder.name == "目标_20261207_235959"
    assert sorted(path.name for path in folder.iterdir()) == [
        f"0001_{DATE}.png", f"0002_{DATE}.png", f"0003_{DATE}.png",
    ]
    assert png_colors(folder) == frames[::-1]
    assert len([action for action in gui.calls if action[0] == "scroll"]) == 2
    assert auto_archive.reserve_archive_folder(tmp_path, folder.name).name == folder.name + "_0001"


@pytest.mark.parametrize("interruption", ["escape", "failsafe", "ctrl-c"])
def test_interruption_keeps_and_renumbers_captured_frames(config, tmp_path, interruption):
    stop = Event()
    gui = FakeGUI()
    guard = SafeActionGuard(gui, stop, CONTENT, FORBIDDEN)
    frames = [(0, 0, 0), (255, 255, 255)]

    def interrupt():
        if gui.calls.count(("scroll", config["scroll_clicks"] * auto_archive.WHEEL_DELTA)) == 2:
            if interruption == "escape":
                stop.set()
            elif interruption == "failsafe":
                raise gui.FailSafeException()
            else:
                raise KeyboardInterrupt

    gui.on_scroll = interrupt
    result = capture_pages(config, FakeScreen(frames), guard, CENTER, tmp_path, DATE,
                           fail_safe_error=gui.FailSafeException)
    assert result.stopped and result.count == 2
    assert sorted(path.name for path in tmp_path.iterdir()) == [f"0001_{DATE}.png", f"0002_{DATE}.png"]
    assert png_colors(tmp_path) == frames[::-1]


def test_unchanged_frame_waits_then_scrolls_and_new_content_resets_streak(config, tmp_path):
    gui = FakeGUI()
    guard = SafeActionGuard(gui, Event(), CONTENT, FORBIDDEN)
    wait = guard.wait

    def track_wait(delay):
        if delay:
            gui.calls.append(("wait", delay))
        else:
            wait(delay)

    guard.wait = track_wait
    black, white = (0, 0, 0), (255, 255, 255)
    screen = FakeScreen([black, black, white, white, white, white])
    result = capture_pages(config, screen, guard, CENTER, tmp_path, DATE,
                           fail_safe_error=gui.FailSafeException)
    assert result.reason == "连续 3 次画面无变化"
    assert result.count == 2 and screen.reads == 6
    scroll = ("scroll", config["scroll_clicks"] * auto_archive.WHEEL_DELTA)
    assert [action for action in gui.calls if action[0] != "move"] == [
        scroll, ("wait", 1.0), scroll, scroll, ("wait", 1.0), scroll, scroll,
    ]
    assert png_colors(tmp_path) == [white, black]


def test_first_unchanged_frame_is_retried_even_with_minimum_limit(config, tmp_path):
    gui = FakeGUI()
    guard = SafeActionGuard(gui, Event(), CONTENT, FORBIDDEN)
    screen = FakeScreen([(0, 0, 0)] * 3)
    result = capture_pages(config | {"max_unchanged_retries": 1, "unchanged_retry_delay_sec": 0},
                           screen, guard, CENTER, tmp_path, DATE, fail_safe_error=gui.FailSafeException)
    assert result.count == 1 and screen.reads == 3
    assert [action[0] for action in gui.calls].count("scroll") == 2


def test_page_key_and_optional_open_folder(config, tmp_path, monkeypatch):
    gui = FakeGUI()
    frames = [(0, 0, 0), (100, 100, 100)]
    screen = FakeScreen(frames)
    monitor = {"left": -500, "top": 0, "width": 500, "height": 300}
    screen.monitors = [monitor, monitor]
    opened = []
    monkeypatch.setattr(SafeActionGuard, "pin_foreground_window", lambda self: None)
    monkeypatch.setattr(auto_archive, "open_folder", opened.append)
    config |= {"max_pages": 2, "scroll_method": "page_key", "auto_open_folder": True, "countdown_sec": 0}
    result = auto_archive.archive(config, "手动归档", tmp_path, STARTED, "manual", screen, gui, Event())
    assert gui.calls == [("move", *CENTER), ("click", *CENTER), ("press", "pageup")]
    assert opened == [result.folder]
    assert png_colors(result.folder) == frames[::-1]
    assert sorted(path.name for path in result.folder.iterdir()) == [
        f"0001_{DATE}.png", f"0002_{DATE}.png",
    ]


def test_dry_run_cli_checks_coordinates_and_does_not_touch_archive(config, tmp_path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(PROJECT / "auto_archive.py"),
         "--config", str(config_path), "--dry-run", "--target", "测试对象", "--max-pages", "2"],
        cwd=tmp_path, check=True, capture_output=True, encoding="utf-8",
    )
    for text in ("测试对象_", "中心点 (-250, 120)", "Ctrl+F", "Ctrl+V", "Enter", "最多 2 页"):
        assert text in result.stdout
    assert not (tmp_path / "archives").exists()


def test_dry_run_refuses_center_in_forbidden_boundary(config, tmp_path, capsys):
    config["forbidden_input_roi"] = {"left": -260, "top": 110, "width": 10, "height": 10}
    assert auto_archive.run_dry_run(config, "目标", tmp_path, STARTED) == 2
    output = capsys.readouterr().out
    assert "落入 forbidden_input_roi" in output
    assert "Ctrl+F" not in output
    assert not list(tmp_path.iterdir())


def test_dry_run_uncalibrated_config_reports_path_without_guessing_coordinates(tmp_path, capsys):
    assert auto_archive.run_dry_run(DEFAULT_SETTINGS, "目标", tmp_path, STARTED) == 0
    output = capsys.readouterr().out
    assert "content_roi：尚未校准" in output
    assert "forbidden_input_roi：尚未校准" in output
    assert "目标_20261207_235959" in output
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("source", [
    "# 保留正文注释\ncontent_roi: null\n# 保留禁区注释\nforbidden_input_roi: null\nmax_pages: 12\n",
    "# 保留正文注释\ncontent_roi: # 单行注释\n  left: 0\n  top: 0\n  width: 1\n  height: 1\n"
    "# 保留禁区注释\nmax_pages: 12\n",
    "{max_pages: 12, content_roi: null,} # 保留行尾注释\n",
])
def test_calibration_writes_both_rois_and_keeps_surrounding_yaml(config, tmp_path, source):
    path = tmp_path / "config.yaml"
    path.write_text(source, encoding="utf-8")
    selections = {key: config[key] for key in auto_archive.ROI_LABELS}
    auto_archive.write_rois(path, selections)
    updated = path.read_text(encoding="utf-8")
    assert all(line in updated for line in source.splitlines() if line.startswith("#"))
    if "# 单行注释" in source:
        assert "# 单行注释" in updated
    if "# 保留行尾注释" in source:
        assert "# 保留行尾注释" in updated
    assert yaml.safe_load(updated) == {"max_pages": 12, **selections}


def test_launcher_utf8_without_bom_and_crlf():
    raw = (PROJECT / "launcher.bat").read_bytes()
    assert raw.startswith(b"@echo off\r\nchcp 65001 >nul\r\n")
    assert b"\n" not in raw.replace(b"\r\n", b"")
    assert "演练模式" in raw.decode("utf-8")


@pytest.mark.skipif(os.name != "nt", reason="WScript.Shell 需要 Windows")
@pytest.mark.parametrize("cli", [False, True], ids=["gui", "cli"])
def test_shortcut_written_and_resolved_in_temporary_directory(tmp_path, cli):
    destination = tmp_path / "快捷方式 & 测试"
    link = destination / "本地截屏.lnk"
    created = subprocess.run(
        [sys.executable, "-X", "utf8", str(PROJECT / "create_shortcut.py"),
         "--dest", str(destination), "--name", "本地截屏", *(["--cli"] if cli else [])],
        cwd=tmp_path, check=True, capture_output=True, encoding="utf-8",
    )
    assert str(link) in created.stdout
    assert link.read_bytes().startswith(b"\x4c\x00\x00\x00")
    script = (
        "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
        "$shell = New-Object -ComObject WScript.Shell\n"
        "$link = $shell.CreateShortcut($env:LOCAL_SCROLL_TEST_LINK)\n"
        "$link.TargetPath\n$link.WorkingDirectory\n$link.Arguments"
    )
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
        env=os.environ | {"LOCAL_SCROLL_TEST_LINK": str(link)},
        check=True, capture_output=True, encoding="utf-8",
    )
    target, working_directory, arguments = result.stdout.splitlines()
    assert Path(working_directory) == PROJECT
    if cli:
        assert Path(target) == PROJECT / "launcher.bat"
        assert arguments == ""
    else:
        assert Path(target) == Path(os.environ["SystemRoot"]) / "System32/wscript.exe"
        assert arguments == f'//B //Nologo "{PROJECT / "launch_gui.vbs"}"'


def test_pagedown_scroll_direction_keeps_forward_order(config, tmp_path):
    config = config | {"scroll_method": "page_key", "scroll_direction": "down", "max_pages": 3}
    gui = FakeGUI()
    guard = SafeActionGuard(gui, Event(), CONTENT, FORBIDDEN)
    frames = [(255, 0, 0), (0, 255, 0), (0, 0, 255)]
    result = capture_pages(config, FakeScreen(frames), guard, CENTER, tmp_path, DATE,
                           fail_safe_error=gui.FailSafeException)
    assert result.count == 3 and result.reason == "达到最大页数"
    assert [action for action in gui.calls if action[0] == "press"] == [("press", "pagedown"), ("press", "pagedown")]
    assert png_colors(tmp_path) == frames


def test_scroll_down_uses_negative_wheel_delta(config, tmp_path):
    config = config | {"scroll_method": "scroll", "scroll_direction": "down", "max_pages": 2}
    gui = FakeGUI()
    guard = SafeActionGuard(gui, Event(), CONTENT, FORBIDDEN)
    frames = [(10, 20, 30), (40, 50, 60)]
    result = capture_pages(config, FakeScreen(frames), guard, CENTER, tmp_path, DATE,
                           fail_safe_error=gui.FailSafeException)
    assert result.count == 2
    assert ("scroll", -config["scroll_clicks"] * auto_archive.WHEEL_DELTA) in gui.calls
    assert png_colors(tmp_path) == frames
