from contextlib import contextmanager
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, current_thread
import tkinter as tk
from unittest.mock import Mock

import pytest
import yaml

import auto_archive
import gui
from safe_action import ActionStopped


CONTENT = {"left": -300, "top": 20, "width": 200, "height": 100}
FORBIDDEN = {"left": -300, "top": 140, "width": 200, "height": 30}
MONITOR = {"left": -400, "top": 0, "width": 400, "height": 300}


@pytest.fixture
def config_file(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "# 用于归档\nmax_pages: 20  # 页数\ncountdown_sec: 0\n"
        "archive_root: archives\nroi: legacy\n"
        f"content_roi: {CONTENT}\nforbidden_input_roi: {FORBIDDEN}\n",
        encoding="utf-8",
    )
    return path


def form_values(path):
    config = auto_archive.load_config(path)
    return {key: str(config[key]) for key, _, _ in gui.FIELDS}


def test_settings_round_trip_keeps_comments_rois_and_unknown_fields(config_file):
    entries = form_values(config_file) | {"max_pages": "6", "scroll_method": "page_key",
                                         "archive_root": "本地归档 # 1", "scroll_delay_sec": "0.25",
                                         "window_title_keyword": "报告: 当前窗口"}
    saved = gui.save_settings(config_file, entries, False)
    assert auto_archive.load_config(config_file) == saved
    assert gui.archive_root(config_file, saved) == config_file.parent / "本地归档 # 1"
    assert (saved["max_pages"], saved["scroll_delay_sec"], saved["auto_open_folder"]) == (6, .25, False)
    assert saved["content_roi"] == CONTENT and saved["forbidden_input_roi"] == FORBIDDEN
    assert saved["roi"] == "legacy"
    resulting_text = config_file.read_text(encoding="utf-8")
    assert resulting_text.startswith("# 用于归档\n")
    assert "max_pages: 6  # 页数\ncountdown_sec: 0\n" in resulting_text
    assert set(config_file.parent.iterdir()) == {config_file}


@pytest.mark.parametrize(("key", "value"), [("max_pages", "0"), ("scroll_clicks", "1.5"),
                                             ("frame_mad_threshold", "nan"), ("scroll_method", "other")])
def test_bad_settings_leave_yaml_byte_for_byte_unchanged(config_file, key, value):
    before = config_file.read_bytes()
    with pytest.raises(ValueError, match=key):
        gui.save_settings(config_file, form_values(config_file) | {key: value}, True)
    assert config_file.read_bytes() == before


def test_settings_replace_failure_leaves_previous_config_and_removes_temp(config_file, monkeypatch):
    before = config_file.read_bytes()
    replace = Mock(side_effect=PermissionError("文件被占用"))
    monkeypatch.setattr(Path, "replace", replace)
    with pytest.raises(PermissionError, match="文件被占用"):
        gui.save_settings(config_file, form_values(config_file) | {"max_pages": "3"}, True)
    assert config_file.read_bytes() == before
    assert set(config_file.parent.iterdir()) == {config_file}
    replace.assert_called_once_with(config_file)


def test_settings_can_replace_a_yaml_block_scalar(config_file):
    with config_file.open("a", encoding="utf-8") as output:
        output.write("window_title_keyword: >-\n  之前的标题\ncustom: 保留\n")
    entries = form_values(config_file) | {"window_title_keyword": "新的标题"}
    saved = gui.save_settings(config_file, entries, True)
    assert saved["window_title_keyword"] == "新的标题"
    assert auto_archive.load_config(config_file)["custom"] == "保留"


@pytest.mark.skipif(os.name != "nt", reason="Windows 本地路径校验")
def test_archive_path_refuses_redirect_before_descending(config_file, monkeypatch):
    directory = config_file.parent / "redirect"
    attrs = Mock(side_effect=lambda value: 1024 if Path(value) == directory else 16)
    kernel = Mock(GetFileAttributesW=attrs, GetDriveTypeW=Mock(return_value=3))
    monkeypatch.setattr(auto_archive.ctypes, "windll", Mock(kernel32=kernel))
    with pytest.raises(ValueError, match="重定向"):
        gui.archive_root(config_file, {"archive_root": "redirect/subfolder"})
    assert attrs.call_args.args == (str(directory),)


def test_archive_list_counts_png_only_and_sorts_by_date_then_name(tmp_path):
    root = tmp_path / "archives"
    assert gui.list_archives(root) == []
    root.mkdir()
    for index, name in enumerate(("b", "a", "c")):
        folder = root / name
        folder.mkdir()
        for filename in ("0002_2026-12-07.PNG", "0001_2026-12-07.png", ".tmp_0003.png", "notes.txt"):
            (folder / filename).touch()
        (folder / "nested.png").mkdir()
        modified = 1_800_000_000 + (1 if index < 2 else 0)
        os.utime(folder, (modified, modified))
    (root / "extra.png").touch()
    rows = gui.list_archives(root)
    assert [row.folder.name for row in rows] == ["b", "a", "c"]
    assert all(row.files == ("0001_2026-12-07.png", "0002_2026-12-07.PNG") for row in rows)


def test_calibration_passes_parent_and_persists_both_regions(config_file, monkeypatch):
    parent = object()
    select = Mock(side_effect=[CONTENT | {"left": -280}, FORBIDDEN])
    monkeypatch.setattr(auto_archive, "select_roi", select)
    stop = Event()
    auto_archive.calibrate(config_file, auto_archive.load_config(config_file), [MONITOR, MONITOR],
                           stop, parent=parent)
    assert len(select.call_args_list) == 2
    assert all(call.args[:2] == (MONITOR, stop) and call.kwargs == {"parent": parent}
               for call in select.call_args_list)
    assert yaml.safe_load(config_file.read_bytes())["content_roi"]["left"] == -280


@pytest.mark.skipif(os.name != "nt", reason="框选使用 Windows 窗口 API")
def test_existing_tk_parent_waits_for_toplevel_on_escape(monkeypatch):
    parent = Mock()
    overlay = Mock()
    overlay.destroy.side_effect = lambda: overlay.winfo_exists.configure_mock(return_value=False)
    parent.wait_window.side_effect = lambda _window: overlay.after.call_args.args[1]()
    tkinter = Mock()
    tkinter.Toplevel.return_value = overlay
    monkeypatch.setitem(sys.modules, "tkinter", tkinter)
    monkeypatch.setattr(auto_archive.ctypes, "windll", Mock())
    stop = Event()
    stop.set()
    with pytest.raises(ActionStopped):
        auto_archive.select_roi(MONITOR, stop, "测试", parent=parent)
    tkinter.Toplevel.assert_called_once_with(parent)
    tkinter.Tk.assert_not_called()
    parent.wait_window.assert_called_once_with(overlay)
    overlay.destroy.assert_called_once()
    overlay.quit.assert_not_called()


@pytest.fixture
def desktop_app(config_file, monkeypatch):
    if os.name == "nt":
        gui.safe_action.enable_dpi_awareness()
    try:
        root = tk.Tk()
    except tk.TclError as error:
        pytest.skip(f"Tk 窗口不可用：{error}")
    root.withdraw()
    monkeypatch.setattr(root, "deiconify", Mock())
    app = gui.ArchiveApp(root, config_file, auto_archive.load_config(config_file))
    try:
        yield app
    finally:
        if root.winfo_exists():
            root.destroy()


def await_idle(app):
    def poll():
        if app.stop is None:
            app.root.quit()
        else:
            app.root.after(10, poll)

    timeout = app.root.after(2000, app.root.quit)
    app.root.after(0, poll)
    app.root.mainloop()
    app.root.after_cancel(timeout)
    assert app.stop is None


def test_dry_run_uses_worker_and_renders_readonly_log(desktop_app, monkeypatch):
    app = desktop_app
    worker = Mock(wraps=auto_archive.run_dry_run)
    monkeypatch.setattr(auto_archive, "run_dry_run", worker)
    real_capture = Mock()
    monkeypatch.setattr(gui, "run_capture", real_capture)
    app.target.set("测试对象")
    app.pages.set("2")
    app.mode.set("manual")
    app._start_capture(dry=True)
    assert app.badge.cget("text") == "演练中"
    await_idle(app)
    assert app.badge.cget("text") == "已完成"
    assert app.log.cget("state") == "disabled"
    messages = app.log.get("1.0", "end")
    assert "最多 2 页" in messages and "手动切窗" in messages and "Ctrl+F" not in messages
    assert messages.startswith("[")
    worker.assert_called_once()
    real_capture.assert_not_called()
    assert not (app.config_path.parent / "archives").exists()


def test_capture_stop_returns_through_queue_and_restores_window(desktop_app, monkeypatch):
    app = desktop_app
    main_thread = current_thread()
    invoked = Event()
    fake_screen = object()

    @contextmanager
    def desktop_session(stop):
        assert current_thread() is not main_thread
        yield fake_screen, stop

    def capture(config, target, folder, started, mode, screen, stop, *, log_fn):
        assert screen is fake_screen
        assert isinstance(started, datetime) and mode == "auto"
        assert target == "测试对象" and config["max_pages"] == 20
        invoked.set()
        log_fn("已截屏 1/20")
        assert stop.wait(1)
        return auto_archive.ArchiveResult(folder, 1, "已急停", True)

    def stop_when_running():
        if invoked.is_set():
            app.request_stop()
        else:
            app.root.after(10, stop_when_running)

    monkeypatch.setattr(auto_archive, "desktop_session", desktop_session)
    monkeypatch.setattr(auto_archive, "archive_on_desktop", capture)
    app.target.set("测试对象")
    app._start_capture()
    assert app.root.state() == "withdrawn"
    assert app.badge.cget("text") == "截屏中"
    app.root.after(0, stop_when_running)
    await_idle(app)
    assert app.badge.cget("text") == "已急停"
    assert app.progress.get() == "已急停 · 1 张 PNG"
    assert app.stop_button.instate(["disabled"])
    app.root.deiconify.assert_called_once()


def test_close_requests_stop_before_waiting_for_task_cleanup(desktop_app, monkeypatch):
    app = desktop_app
    invoked = Event()
    received_stop = Event()

    def capture(stop):
        invoked.set()
        assert stop.wait(1)
        received_stop.set()
        return "已急停", "已急停。"

    stop_before_destroy = []
    with monkeypatch.context() as mock_window:
        destroy = Mock(side_effect=lambda: stop_before_destroy.append(received_stop.is_set()))
        mock_window.setattr(app.root, "destroy", destroy)
        app._start_task("截屏中", capture, hide=True)

        def close_after_start():
            if invoked.is_set():
                app.close()
            else:
                app.root.after(10, close_after_start)

        app.root.after(0, close_after_start)
        await_idle(app)
        assert stop_before_destroy == [True]
        destroy.assert_called_once()
        app.root.deiconify.assert_not_called()


def test_launcher_vbscript_loads_with_unicode_and_resolves_only_local_paths(tmp_path):
    if os.name != "nt":
        pytest.skip("VBScript 需要 Windows")
    launcher = Path(gui.__file__).with_name("launch_gui.vbs")
    source = launcher.read_text(encoding="utf-16")
    assert "请按 README.md" in source
    # Exercise the production path filter without starting Python or showing dialogs.
    test_script = tmp_path / "probe.vbs"
    test_script.write_text(
        source[:source.index("If WScript.Arguments.Count")] +
        'WScript.Echo CStr(LocalFile(WScript.ScriptFullName))\n'
        'WScript.Echo CStr(LocalDirectory("\\\\remote.invalid\\share"))\n'
        'WScript.Echo CStr(LocalDirectory(environment("LocalAppData") & "\\Microsoft\\WindowsApps"))\n' +
        source[source.index("Sub ShowError"):], encoding="utf-16",
    )
    cscript = Path(os.environ["SystemRoot"]) / "System32/cscript.exe"
    result = subprocess.run([str(cscript), "//Nologo", str(test_script)], check=True,
                            capture_output=True, text=True, timeout=10)
    assert result.stdout.splitlines() == ["True", "False", "False"]


def test_build_ai_prompt_includes_folder_date_range_and_batch_tip(tmp_path):
    folder = tmp_path / "sample_doc_20261207_165223"
    folder.mkdir()
    files = [f"{i:04d}_2026-12-07.png" for i in range(1, 51)]
    for name in files:
        (folder / name).write_bytes(b"png")
    prompt = auto_archive.build_ai_prompt(folder)
    assert str(folder) in prompt
    assert "`sample_doc`" in prompt
    assert "`2026-12-07`" in prompt
    assert "共 50 页（0001_2026-12-07.png ~ 0050_2026-12-07.png）" in prompt
    assert "2×2 图板" in prompt
    assert "sample_doc_archive_ai_readable.md" in prompt


def test_gui_archive_view_shows_and_copies_ai_prompt(desktop_app):
    folder = desktop_app.config_path.parent / "archives" / "测试对象_20261207_120000"
    folder.mkdir(parents=True)
    (folder / "0001_2026-12-07.png").write_bytes(b"png")
    (folder / "0002_2026-12-07.png").write_bytes(b"png")
    desktop_app.show_view("归档目录")
    preview = desktop_app.prompt_preview.get("1.0", "end")
    assert str(folder) in preview
    assert "0001_2026-12-07.png ~ 0002_2026-12-07.png" in preview
    desktop_app._copy_selected_prompt()
    assert str(folder) in desktop_app.root.clipboard_get()


def test_gui_choose_custom_archive_root_persists_and_refreshes(desktop_app, tmp_path, monkeypatch):
    custom_root = tmp_path / "我的自定义归档"
    batch = custom_root / "文档A_20261207_180000"
    batch.mkdir(parents=True)
    (batch / "0001_2026-12-07.png").write_bytes(b"png")
    monkeypatch.setattr(gui.filedialog, "askdirectory", lambda **_kwargs: str(custom_root))
    desktop_app._choose_archive_root(persist=True)
    assert desktop_app.config["archive_root"] == str(custom_root.resolve())
    assert desktop_app.archive_root_text.get() == str(custom_root.resolve())
    assert auto_archive.load_config(desktop_app.config_path)["archive_root"] == str(custom_root.resolve())
    assert [row.folder.name for row in desktop_app.listings.values()] == ["文档A_20261207_180000"]
