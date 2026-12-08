"""Capture a local Windows viewport and save its frames as a PNG archive."""

import argparse
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
import math
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile
from threading import Event, TIMEOUT_MAX
from time import monotonic
import unicodedata

from PIL import Image, ImageChops, ImageStat
import yaml

from locator import countdown, locate_target
from safe_action import (
    ActionStopped,
    ROI_KEYS,
    SafeActionGuard,
    SafetyViolationError,
    contains_point,
    enable_dpi_awareness,
    listen_for_escape,
    roi_center,
    valid_roi,
    validate_text,
)


def app_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def ensure_config_file(path):
    path = Path(path)
    if path.exists():
        return path
    bundled = getattr(sys, "_MEIPASS", None)
    if bundled:
        template = Path(bundled) / "config.yaml"
        if template.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(template, path)
            return path
    example = app_dir() / "config.example.yaml"
    if example.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(example, path)
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(DEFAULT_SETTINGS, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return path


DEFAULT_CONFIG = app_dir() / "config.yaml"
DEFAULT_SETTINGS = {
    "content_roi": None,
    "forbidden_input_roi": None,
    "window_title_keyword": "",
    "archive_root": "archives",
    "max_pages": 300,
    "scroll_method": "scroll",
    "scroll_direction": "up",
    "scroll_clicks": 5,
    "scroll_delay_sec": 0.4,
    "frame_mad_threshold": 1.0,
    "unchanged_retry_delay_sec": 1.0,
    "max_unchanged_retries": 3,
    "countdown_sec": 3,
    "search_paste_delay_sec": 0.5,
    "post_switch_delay_sec": 0.5,
    "auto_open_folder": True,
}
ROI_LABELS = {
    "content_roi": "【第 1 次校准 · 截屏区】可滚动正文内容区（决定截屏范围）",
    "forbidden_input_roi": "【第 2 次校准 · 输入禁区】底部输入与提交整块区域（绝对禁区，防误触误发）",
}
WHEEL_DELTA = 120


@dataclass(frozen=True)
class ArchiveResult:
    folder: Path
    count: int
    reason: str
    stopped: bool


def local_path(path):
    """Check a configured path before opening it or following a redirect."""
    path = Path(os.path.abspath(Path(path).expanduser()))
    if os.name != "nt":
        return path.resolve()
    kernel = ctypes.windll.kernel32
    get_type = kernel.GetDriveTypeW
    get_type.argtypes = (wintypes.LPCWSTR,)
    get_type.restype = wintypes.UINT
    if path.drive.startswith("\\\\") or get_type(path.anchor) not in (2, 3, 5, 6):
        raise ValueError("配置与归档目录须使用本地路径")
    attributes = kernel.GetFileAttributesW
    attributes.argtypes = (wintypes.LPCWSTR,)
    attributes.restype = wintypes.DWORD
    for part in reversed((path, *path.parents)):
        flags = attributes(str(part))
        if flags == 0xFFFFFFFF:
            error = ctypes.WinError()
            if error.winerror in (2, 3):
                break
            raise error
        if flags & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"配置与归档目录须使用本地路径，请避免重定向：{part}")
    return path


def load_config(path):
    return parse_config(path.read_text(encoding="utf-8-sig"))


def parse_config(source):
    config = yaml.safe_load(source)
    if not isinstance(config, dict):
        raise ValueError("配置文件须为 YAML 映射")
    return DEFAULT_SETTINGS | config


def validate_settings(config):
    for key, upper in (
        ("max_pages", 9999),
        ("scroll_clicks", (2**31 - 1) // WHEEL_DELTA),
        ("max_unchanged_retries", math.inf),
    ):
        value = config[key]
        if type(value) is not int or not 1 <= value <= upper:
            raise ValueError(f"{key} 须为范围内的正整数")
    for key, upper in (
        ("scroll_delay_sec", TIMEOUT_MAX),
        ("frame_mad_threshold", 255),
        ("unchanged_retry_delay_sec", TIMEOUT_MAX),
        ("countdown_sec", TIMEOUT_MAX),
        ("search_paste_delay_sec", TIMEOUT_MAX),
        ("post_switch_delay_sec", TIMEOUT_MAX),
    ):
        value = config[key]
        if type(value) not in (int, float) or not 0 <= value <= upper:
            raise ValueError(f"{key} 超出有效范围或类型不正确")
    if config["scroll_method"] not in ("scroll", "page_key"):
        raise ValueError("scroll_method 须为 scroll 或 page_key")
    if config["scroll_direction"] not in ("up", "down"):
        raise ValueError("scroll_direction 须为 up 或 down")
    if not isinstance(config["window_title_keyword"], str):
        raise ValueError("window_title_keyword 须为字符串")
    if not isinstance(config["archive_root"], str) or not config["archive_root"].strip():
        raise ValueError("archive_root 须为非空路径")
    if type(config["auto_open_folder"]) is not bool:
        raise ValueError("auto_open_folder 须为 true 或 false")


def sanitize_target_name(name):
    cleaned = "".join(
        "_" if char in '\\/:*?"<>|' or unicodedata.category(char) in {"Cc", "Cs"} else char
        for char in name.strip()
    )
    # Keep the full timestamp and suffix within Windows filename length limits.
    cleaned = cleaned.encode("utf-16-le")[:160].decode("utf-16-le", errors="ignore")
    cleaned = cleaned.rstrip(" .")
    if PureWindowsPath(cleaned).is_reserved():
        cleaned = "_" + cleaned
    return cleaned or "unnamed"


def archive_stem(target, started):
    return f"{sanitize_target_name(target)}_{started:%Y%m%d_%H%M%S}"


def reserve_archive_folder(root, stem):
    root.mkdir(parents=True, exist_ok=True)
    suffix = 0
    while True:
        folder = root / (stem if suffix == 0 else f"{stem}_{suffix:04d}")
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            suffix += 1


def check_rois(config, guard, monitors=None):
    for key in ROI_LABELS:
        roi = config[key]
        if not valid_roi(roi):
            raise SafetyViolationError(f"{key} 缺失或无效，请先运行 --calibrate")
        if monitors is not None:
            x, y = roi["left"], roi["top"]
            if not all(contains_point(monitors[0], px, py) for px, py in (
                (x, y), (x + roi["width"] - 1, y + roi["height"] - 1),
            )):
                raise SafetyViolationError(f"{key} 超出当前桌面，请重新校准")
    center = roi_center(config["content_roi"])
    guard.assert_safe_point(*center)
    if monitors is not None and not any(contains_point(monitor, *center) for monitor in monitors[1:]):
        raise SafetyViolationError("内容区中心点不在实际显示器范围内，请重新校准")
    return center


def run_dry_run(config, target, root, started, *, mode="auto", log_fn=print):
    validate_settings(config)
    validate_text(target)
    guard = SafeActionGuard(None, Event(), config["content_roi"], config["forbidden_input_roi"],
                            dry_run=True, log_fn=log_fn)
    log_fn(f"演练模式，目标 {target!r}，最多 {config['max_pages']} 页")
    log_fn(f"计划归档路径：{root / archive_stem(target, started)}")
    for key in ROI_LABELS:
        roi = config[key]
        status = str(roi) if valid_roi(roi) else ("尚未校准" if roi is None else "无效")
        log_fn(f"{key}：{status}")
    try:
        center = check_rois(config, guard)
    except SafetyViolationError as exc:
        log_fn(f"中心点安全校验未通过：{exc}")
        if any(config[key] is not None and not valid_roi(config[key]) for key in ROI_LABELS):
            return 2
        return 0 if any(config[key] is None for key in ROI_LABELS) else 2
    log_fn(f"中心点 {center} 位于内容区并避开输入禁区。")
    if mode == "auto":
        locate_target(target, config, guard, log_fn=log_fn)
    else:
        log_fn(f"演练：等待 {config['countdown_sec']:g} 秒手动切窗")
        guard.move_to(*center)
    direction = config.get("scroll_direction", "up")
    order = "倒序" if direction == "up" else "正序"
    log_fn(f"演练：首帧截屏 → {config['scroll_method']}（{direction}）→ {order}编号归档")
    return 0


def read_frame(screen, roi):
    shot = screen.grab({key: roi[key] for key in ROI_KEYS})
    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def frame_mad(previous, current):
    return sum(ImageStat.Stat(ImageChops.difference(previous, current)).mean) / 3


def save_frame(frame, folder, index):
    writing = folder / ".writing.png"
    try:
        frame.save(writing, format="PNG", compress_level=1)
        writing.rename(folder / f".tmp_{index:04d}.png")
    finally:
        writing.unlink(missing_ok=True)


def finalize_frames(folder, date, scroll_direction="up"):
    temporary = sorted(folder.glob(".tmp_*.png"), reverse=(scroll_direction == "up"))
    for index, path in enumerate(temporary, 1):
        path.rename(folder / f"{index:04d}_{date}.png")
    return len(temporary)


def capture_pages(config, screen, guard, center, folder, date, *, fail_safe_error, log_fn=print):
    previous = None
    saved = unchanged = 0
    stopped = False
    reason = "达到最大页数"
    direction = config.get("scroll_direction", "up")
    try:
        while saved < config["max_pages"]:
            guard.wait(0)
            frame = read_frame(screen, config["content_roi"])
            thumbnail = frame.resize((96, 96), Image.Resampling.BILINEAR)
            unchanged_frame = (
                previous is not None and frame_mad(previous, thumbnail) <= config["frame_mad_threshold"]
            )
            previous = thumbnail
            if unchanged_frame:
                unchanged += 1
                if unchanged == 1:
                    log_fn("画面暂未变化，等待加载后补滚一次。")
                    guard.wait(config["unchanged_retry_delay_sec"])
                elif unchanged >= config["max_unchanged_retries"]:
                    reason = f"连续 {unchanged} 次画面无变化"
                    break
            else:
                unchanged = 0
                save_frame(frame, folder, saved + 1)
                saved += 1
                log_fn(f"已截屏 {saved}/{config['max_pages']}")
                if saved == config["max_pages"]:
                    break
            if config["scroll_method"] == "scroll":
                delta = config["scroll_clicks"] * WHEEL_DELTA * (1 if direction == "up" else -1)
                guard.scroll_at(*center, delta)
            else:
                guard.assert_safe_point(*center)
                guard.press("pageup" if direction == "up" else "pagedown")
            guard.wait(config["scroll_delay_sec"])
    except (ActionStopped, KeyboardInterrupt, fail_safe_error):
        stopped = True
        reason = "已急停"
    finally:
        saved = finalize_frames(folder, date, scroll_direction=direction)
    return ArchiveResult(folder, saved, reason, stopped)


def open_folder(folder):
    subprocess.Popen(["explorer.exe", str(folder)])


def _infer_target_and_date(folder, target=None, base_date=None, files=None):
    folder = Path(folder)
    if files is None:
        files = sorted(
            path.name for path in folder.iterdir()
            if path.is_file() and path.suffix.lower() == ".png" and not path.name.startswith(".")
        ) if folder.is_dir() else []
    else:
        files = list(files)
    if not target:
        target = re.sub(r"_\d{8}_\d{6}(?:_\d{4})?$", "", folder.name) or folder.name
    if not base_date:
        for name in files:
            match = re.match(r"^\d{4,}_(\d{4}-\d{2}-\d{2})\.png$", name, re.IGNORECASE)
            if match:
                base_date = match.group(1)
                break
    if not base_date:
        base_date = datetime.now().strftime("%Y-%m-%d")
    return target, base_date, files


def build_ai_prompt(folder, target=None, base_date=None, files=None):
    """Build a ready-to-paste AI prompt containing the local PNG directory and formatting rules."""
    folder = Path(folder)
    target_name, date_str, png_files = _infer_target_and_date(folder, target, base_date, files)
    count = len(png_files)
    range_text = (
        f"共 {count} 页（{png_files[0]} ~ {png_files[-1]}）"
        if count else "（目录中暂无 PNG 截图）"
    )
    output_file = folder / f"{sanitize_target_name(target_name)}_archive_ai_readable.md"
    batch_tip = (
        "\n6. 由于截图页数较多，建议每 4 张原图无损拼为 2×2 图板后分批读取，最后合并并核对批间衔接去重。"
        if count > 40 else ""
    )
    return (
        f"请读取以下本地截图目录中的全部按时间正序编号的 PNG 图片，并整理为适合 AI 直接阅读与检索的结构化 Markdown 文档：\n\n"
        f"- **图片目录位置**：`{folder}`\n"
        f"- **目标对象名称**：`{target_name}`\n"
        f"- **抓图基准日期**：`{date_str}`\n"
        f"- **截图范围**：{range_text}\n"
        f"- **推荐输出路径**：`{output_file}`（UTF-8 无 BOM）\n\n"
        f"### 整理与格式要求\n"
        f"1. **按时间正序与跨页去重**：严格按文件名序号从早到晚阅读；消除相邻截图重叠区的重复内容；若内容块在页尾被截断而在下一页顶部完整出现，只保留完整版本。\n"
        f"2. **统一时间分段**：遇到居中时间分隔条时起三级标题 `### YYYY-MM-DD HH:MM（原始时间）`，结合抓图基准日期 `{date_str}` 换算“昨天 / 星期X / 当天”为具体日期。\n"
        f"3. **统一左右分栏标签（若页面为双栏对话布局）**：\n"
        f"   - 右侧内容块：`- **[Me]** <正文>`\n"
        f"   - 左侧内容块：`- **[{target_name}]** <正文>`\n"
        f"   - 居中系统/状态提示：`- **[System]** <提示内容>`\n"
        f"4. **引用与非文字元素**：引用回复写作 `- **[角色]**（引用：<被引用内容>）<正文>`；图片、图标、音频、链接卡片、附件等用 `[图片: 简述]`、`[链接/卡片: 标题]`、`[附件: 文件名]` 等简洁标注。\n"
        f"5. **忠实原文**：不脑补、不删减有效语义；极少数因边缘裁切无法辨认的内容标为 `[模糊]`；文档顶部附 YAML 元数据（对象、日期范围、页数、消息与发言人统计）。"
        f"{batch_tip}\n"
    )


@contextmanager
def desktop_session(stop=None):
    from mss import mss

    with mss() as screen, listen_for_escape(stop) as stop:
        yield screen, stop


def archive_on_desktop(config, target, root, started, mode, screen, stop, *, log_fn=print):
    import pyautogui

    pyautogui.PAUSE = 0
    try:
        return archive(config, target, root, started, mode, screen, pyautogui, stop, log_fn=log_fn)
    except pyautogui.FailSafeException as error:
        raise ActionStopped from error


def archive(config, target, root, started, mode, screen, gui, stop, *, log_fn=print):
    guard = SafeActionGuard(gui, stop, config["content_roi"], config["forbidden_input_roi"],
                            log_fn=log_fn)
    center = check_rois(config, guard, screen.monitors)
    if mode == "auto":
        locate_target(target, config, guard, log_fn=log_fn)
    else:
        countdown(guard, config["countdown_sec"], log_fn=log_fn)
        guard.pin_foreground_window()
        guard.move_to(*center)
    if config["scroll_method"] == "page_key":
        guard.click(*center)
        guard.wait(0.15)
    folder = reserve_archive_folder(root, archive_stem(target, started))
    log_fn(f"本次归档目录：{folder}")
    result = capture_pages(config, screen, guard, center, folder, started.strftime("%Y-%m-%d"),
                           fail_safe_error=gui.FailSafeException, log_fn=log_fn)
    log_fn(f"{result.reason}，共保留 {result.count} 张 PNG。")
    if config["auto_open_folder"] and result.count:
        try:
            open_folder(folder)
        except OSError as exc:
            log_fn(f"无法打开归档目录：{exc}")
    return result


def write_config_values(config_path, values):
    """Atomically update the selected YAML values while keeping comments."""
    atomic_write(config_path, updated_config_bytes(config_path.read_bytes(), values))


def updated_config_bytes(original, values):
    source = original.decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in source else "\n"
    source = source.replace("\r\n", "\n")
    root = yaml.compose(source, Loader=yaml.SafeLoader)
    tokens = list(yaml.scan(source, Loader=yaml.SafeLoader))
    edits = []
    missing = dict(values)

    def inline_value(value):
        style = '"' if isinstance(value, str) else None
        dumped = yaml.safe_dump(value, default_flow_style=True, sort_keys=False,
                                default_style=style, allow_unicode=True, width=math.inf)
        return dumped.rstrip("\n").removesuffix("\n...")

    def comments_in_value(start, end):
        # Comments occur between YAML tokens. Hashes inside quoted values are part of a token.
        comments = []
        cursor = start
        for token in tokens:
            token_start, token_end = token.start_mark.index, token.end_mark.index
            if token_end <= start or token_start >= end:
                continue
            for line in source[cursor:token_start].splitlines():
                if line.lstrip().startswith("#"):
                    comments.append(line.lstrip())
            cursor = max(cursor, token_end)
        return comments

    def edit_value(value, replacement):
        if isinstance(value, yaml.MappingNode) and isinstance(replacement, dict):
            keys = [key.value for key, _ in value.value if isinstance(key, yaml.ScalarNode)]
            if len(keys) == len(value.value) == len(replacement) and set(keys) == replacement.keys():
                for key, child in value.value:
                    edit_value(child, replacement[key.value])
                return
        inline = inline_value(replacement)
        start, end = value.start_mark.index, value.end_mark.index
        if isinstance(value, (yaml.MappingNode, yaml.SequenceNode)) and not value.flow_style:
            # Block collection marks may include the comment preceding the next setting.
            end = max(token.end_mark.index for token in tokens
                      if start <= token.start_mark.index < token.end_mark.index <= end)
        elif start == end:
            inline = " " + inline
        elif isinstance(value, yaml.ScalarNode) and value.style in ("|", ">") and source[end - 1] == "\n":
            _, mark, comment = source[start:end].split("\n", 1)[0].partition("#")
            inline += (f" {mark}{comment}" if mark else "") + "\n"
        if isinstance(value, (yaml.MappingNode, yaml.SequenceNode)):
            comments = comments_in_value(start, end)
            if comments:
                indent = "\n" + " " * value.start_mark.column
                inline += indent + indent.join(comments) + indent
        edits.append((start, end, inline))

    for key, value in reversed(root.value):
        if key.value in missing:
            edit_value(value, missing.pop(key.value))
    if missing:
        pairs = [f"{key}: {inline_value(value)}" for key, value in missing.items()]
        if root.flow_style:
            index = root.end_mark.index - 1
            separator = ", " if root.value and source[:index].rstrip()[-1] != "," else ""
            edits.append((index, index, separator + ", ".join(pairs)))
        else:
            index = root.start_mark.index
            separator = "\n" + " " * root.start_mark.column
            edits.append((index, index, separator.join(pairs) + separator))
    expected = yaml.safe_load(source) | values
    for start, end, new in sorted(edits, reverse=True):
        source = source[:start] + new + source[end:]
    if yaml.safe_load(source) != expected:
        raise ValueError("写入配置失败")
    encoding = "utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"
    return source.replace("\n", newline).encode(encoding)


def atomic_write(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(data)
            output.close()
            temporary.replace(path)
        finally:
            output.close()
            temporary.unlink(missing_ok=True)


def write_rois(config_path, selections):
    write_config_values(config_path, selections)


def select_roi(monitor, stop, prompt, parent=None):
    import tkinter as tk

    user32 = ctypes.windll.user32
    user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
    user32.SetWindowPos.argtypes = (
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, wintypes.UINT,
    )
    left, top, width, height = (monitor[key] for key in ROI_KEYS)
    root = tk.Tk() if parent is None else tk.Toplevel(parent)
    selection = anchor = None
    escape_timer = None

    def close():
        nonlocal escape_timer
        if escape_timer is not None:
            root.after_cancel(escape_timer)
            escape_timer = None
        if parent is None:
            root.quit()
        else:
            root.destroy()

    def cursor_position():
        point = wintypes.POINT()
        if not user32.GetCursorPos(ctypes.byref(point)):
            raise ctypes.WinError()
        return min(max(point.x, left), left + width), min(max(point.y, top), top + height)

    def start(_):
        nonlocal anchor
        anchor = cursor_position()

    def drag(_):
        if anchor is not None:
            x, y = cursor_position()
            canvas.coords(outline, anchor[0] - left, anchor[1] - top, x - left, y - top)

    def finish(_):
        nonlocal anchor, selection
        if anchor is not None:
            x, y = cursor_position()
            ax, ay = anchor
            anchor = None
            if x != ax and y != ay:
                selection = dict(left=min(x, ax), top=min(y, ay), width=abs(x - ax), height=abs(y - ay))
                close()

    def check_escape():
        nonlocal escape_timer
        escape_timer = None
        if stop.is_set():
            close()
        else:
            escape_timer = root.after(20, check_escape)

    try:
        root.withdraw()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.attributes("-alpha", 0.35)
        root.geometry(f"{width}x{height}+0+0")
        canvas = tk.Canvas(root, bg="black", cursor="crosshair", highlightthickness=0)
        canvas.pack(fill="both", expand=True)
        canvas.create_text(min(max(-left + 24, 24), width - 24),
                           min(max(-top + 24, 24), height - 24),
                           text=prompt, fill="white", anchor="nw", font=("Microsoft YaHei UI", 16))
        outline = canvas.create_rectangle(0, 0, 0, 0, outline="#39e3ff", width=3)
        canvas.bind("<ButtonPress-1>", start)
        canvas.bind("<B1-Motion>", drag)
        canvas.bind("<ButtonRelease-1>", finish)
        root.bind("<Escape>", lambda _event: close())
        root.protocol("WM_DELETE_WINDOW", close)
        root.deiconify()
        root.update_idletasks()
        # Position the native window in physical pixels, including negative origins.
        handle = user32.GetAncestor(root.winfo_id(), 2) or root.winfo_id()
        if not user32.SetWindowPos(handle, -1, left, top, width, height, 0x0040):
            raise ctypes.WinError()
        root.focus_force()
        escape_timer = root.after(20, check_escape)
        if parent is None:
            root.mainloop()
        else:
            parent.wait_window(root)
        if selection is None or stop.is_set():
            raise ActionStopped
        return selection
    finally:
        if root.winfo_exists():
            if escape_timer is not None:
                root.after_cancel(escape_timer)
            root.destroy()


def calibrate(config_path, config, monitors, stop, *, log_fn=print, parent=None):
    delay = config["countdown_sec"]
    log_fn(f"{delay:g} 秒后开始校准，请切到目标窗口。")
    if parent is None:
        stop.wait(delay)
    elif delay and not stop.is_set():
        import tkinter as tk

        elapsed = tk.BooleanVar(parent)
        deadline = monotonic() + delay

        def tick():
            if stop.is_set() or monotonic() >= deadline:
                elapsed.set(True)
            else:
                parent.after(20, tick)

        parent.after(0, tick)
        parent.wait_variable(elapsed)
    if stop.is_set():
        raise ActionStopped
    selections = {}
    for index, (key, label) in enumerate(ROI_LABELS.items(), 1):
        prompt = f"{index}/2 拖动框选{label}，按 Esc 取消"
        log_fn(prompt)
        if parent is None:
            selections[key] = select_roi(monitors[0], stop, prompt)
        else:
            selections[key] = select_roi(monitors[0], stop, prompt, parent=parent)
    guard = SafeActionGuard(None, stop, selections["content_roi"], selections["forbidden_input_roi"],
                            dry_run=True)
    check_rois(selections, guard, monitors)
    if stop.is_set():
        raise ActionStopped
    write_rois(config_path, selections)
    log_fn(f"已保存两个区域：{config_path}")


def main(argv=None):
    started = datetime.now()
    parser = argparse.ArgumentParser(description="本地 Windows 长页面滚屏截屏归档")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="YAML 配置路径")
    parser.add_argument("--mode", choices=("auto", "manual"), default="auto", help="默认自动定位")
    parser.add_argument("--target", help="搜索及归档使用的目标名称")
    parser.add_argument("--max-pages", type=int, help="覆盖本次最大截图页数")
    parser.add_argument("--launcher-input", action="store_true", help=argparse.SUPPRESS)
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--dry-run", action="store_true", help="校验配置与预览操作")
    operation.add_argument("--calibrate", action="store_true", help="框选内容区与输入禁区")
    operation.add_argument("--open-archive-root", action="store_true", help="打开配置中的归档根目录")
    args = parser.parse_args(argv)

    def log(message):
        print(message, flush=True)

    try:
        config_path = local_path(args.config)
        config = load_config(config_path)
        if args.launcher_input:
            args.target = os.environ.get("LOCAL_SCROLL_ARCHIVER_TARGET")
            pages = os.environ.get("LOCAL_SCROLL_ARCHIVER_MAX_PAGES", "").strip()
            args.max_pages = int(pages) if pages else None
        if args.max_pages is not None:
            config["max_pages"] = args.max_pages
        validate_settings(config)
        root = local_path(config_path.parent / Path(config["archive_root"]).expanduser())
        if args.open_archive_root:
            root.mkdir(parents=True, exist_ok=True)
            open_folder(root)
            return 0

        if not args.calibrate:
            validate_text(args.target)
            if args.dry_run:
                return run_dry_run(config, args.target, root, started, mode=args.mode, log_fn=log)
            guard = SafeActionGuard(None, Event(), config["content_roi"], config["forbidden_input_roi"],
                                    dry_run=True)
            check_rois(config, guard)
        if os.name != "nt":
            raise OSError("截屏和校准需要 Windows 桌面")
        enable_dpi_awareness()

        with desktop_session() as (screen, stop):
            if args.calibrate:
                calibrate(config_path, config, screen.monitors, stop, log_fn=log)
                return 0
            result = archive_on_desktop(config, args.target, root, started, args.mode, screen, stop,
                                        log_fn=log)
            return 130 if result.stopped else 0
    except (ActionStopped, KeyboardInterrupt):
        log("已急停。")
        return 130
    except (OSError, ImportError, RuntimeError, ValueError, yaml.YAMLError) as error:
        parser.exit(2, f"操作失败：{error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
