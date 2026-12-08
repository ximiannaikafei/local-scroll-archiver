"""Tk desktop front end for the local PNG archive pipeline."""

import argparse
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from queue import Empty, Queue
import stat
from threading import Event, Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import yaml

import auto_archive
import safe_action


CANVAS = "#F4F6F9"
CARD = "#FFFFFF"
BORDER = "#E2E8F0"
BLUE = "#2563EB"
RED = "#DC2626"
GREEN = "#16A34A"
AMBER = "#D97706"
INK = "#0F172A"
MUTED = "#475569"

FIELDS = (
    ("window_title_keyword", "窗口标题关键词", str),
    ("archive_root", "归档根目录", str),
    ("max_pages", "最大页数", int),
    ("scroll_method", "滚动方式", str),
    ("scroll_direction", "滚动方向", str),
    ("scroll_clicks", "每次滚轮格数", int),
    ("scroll_delay_sec", "滚动后等待（秒）", float),
    ("frame_mad_threshold", "画面变化阈值", float),
    ("unchanged_retry_delay_sec", "补滚前等待（秒）", float),
    ("max_unchanged_retries", "连续无变化上限", int),
    ("countdown_sec", "切窗倒计时（秒）", float),
    ("search_paste_delay_sec", "搜索粘贴后等待（秒）", float),
    ("post_switch_delay_sec", "目标切换后等待（秒）", float),
)
STATES = {
    "空闲": (MUTED, BORDER),
    "校准中": (AMBER, "#FFF7ED"),
    "截屏中": (BLUE, "#DBEAFE"),
    "演练中": (BLUE, "#DBEAFE"),
    "已急停": (RED, "#FEE2E2"),
    "已完成": (GREEN, "#DCFCE7"),
}
TASK_ERRORS = (OSError, ImportError, RuntimeError, ValueError, yaml.YAMLError)


def parse_number(value, key, convert):
    try:
        return convert(value)
    except ValueError as error:
        kind = "整数" if convert is int else "数字"
        raise ValueError(f"{key} 须为{kind}") from error


def archive_root(config_path, config):
    value = config["archive_root"]
    if not isinstance(value, str) or not value.strip():
        raise ValueError("archive_root 须为非空路径")
    return auto_archive.local_path(config_path.parent / Path(value).expanduser())


def save_settings(config_path, entries, auto_open):
    current = auto_archive.load_config(config_path)
    values = {}
    for key, _, convert in FIELDS:
        previous = current[key]
        if convert is float and type(previous) is int and entries[key] == str(previous):
            values[key] = previous
        else:
            values[key] = entries[key] if convert is str else parse_number(entries[key], key, convert)
    values["auto_open_folder"] = auto_open
    candidate = current | values
    auto_archive.validate_settings(candidate)
    archive_root(config_path, candidate)
    changed = {key: value for key, value in values.items()
               if value != current[key] or type(value) is not type(current[key])}
    if changed:
        auto_archive.write_config_values(config_path, changed)
    return candidate


def roi_text(roi):
    if not safe_action.valid_roi(roi):
        return "尚未校准" if roi is None else "坐标无效"
    x, y, width, height = (roi[key] for key in safe_action.ROI_KEYS)
    return f"已设置  ({x}, {y})  ·  {width} × {height}"


@dataclass(frozen=True)
class ArchiveListing:
    folder: Path
    modified: float
    files: tuple[str, ...]


def directory_entries(folder, matches):
    for entry in folder.iterdir():
        try:
            info = entry.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue
        if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not matches(info.st_mode)):
            continue
        yield entry, info


def list_archives(root):
    archives = []
    try:
        for folder, info in directory_entries(root, stat.S_ISDIR):
            try:
                files = tuple(sorted(path.name for path, _ in directory_entries(folder, stat.S_ISREG)
                                     if path.suffix.lower() == ".png" and not path.name.startswith(".")))
            except FileNotFoundError:
                continue
            archives.append(ArchiveListing(folder, info.st_mtime, files))
    except FileNotFoundError:
        pass
    return sorted(archives, key=lambda row: (row.modified, row.folder.name.casefold(), row.folder.name),
                  reverse=True)


def run_capture(config, target, folder, started, mode, stop, log):
    with auto_archive.desktop_session(stop) as (screen, stop):
        return auto_archive.archive_on_desktop(config, target, folder, started, mode, screen, stop,
                                               log_fn=log)


class ArchiveApp:
    def __init__(self, root, config_path, config):
        self.root = root
        self.config_path = config_path
        self.config = config
        self.events = Queue()
        self.stop = None
        self.closing = False
        self.views = {}
        self.nav = {}
        self.roi_labels = {key: [] for key in auto_archive.ROI_LABELS}
        self.settings = {}
        self.listings = {}
        self.target = tk.StringVar(root)
        self.pages = tk.StringVar(root)
        self.mode = tk.StringVar(root, "auto")
        self.scroll_method = tk.StringVar(root, config["scroll_method"])
        self.scroll_direction = tk.StringVar(root, config["scroll_direction"])
        self.auto_open = tk.BooleanVar(root)
        self.progress = tk.StringVar(root, "等待开始")
        self.archive_status = tk.StringVar(root)
        self.archive_root_text = tk.StringVar(root)
        self.last_archive_folder = None

        root.title("本地滚屏截屏归档工具")
        root.configure(bg=CANVAS)
        width, height = 980, 660
        x = max(0, (root.winfo_screenwidth() - width) // 2)
        y = max(0, (root.winfo_screenheight() - height) // 2)
        root.geometry(f"{width}x{height}+{x}+{y}")
        root.minsize(860, 580)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", lambda _event: self.request_stop())
        self._styles()
        self._layout()
        self._sync_settings()
        self._set_state("空闲")
        self.show_view("截屏工作台")
        self.target_entry.focus_set()
        root.after(50, self._process_events)

    def _styles(self):
        pixels_per_point = float(self.root.tk.call("tk", "scaling"))

        def font(size, weight="normal", family="Microsoft YaHei UI"):
            return family, -round(size * pixels_per_point), weight

        self.body_font = font(9.5)
        self.heading_font = font(10.5, "bold")
        self.title_font = font(13.5, "bold")
        self.log_font = font(9, family="Consolas")
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=self.body_font, foreground=INK, background=CARD)
        style.configure("TButton", padding=(12, 6), bordercolor=BORDER, background=CARD)
        style.map("TButton", background=[("active", CANVAS)], foreground=[("disabled", "#94A3B8")])
        for name, color, hover in (("Primary", BLUE, "#1D4ED8"), ("Stop", RED, "#B91C1C")):
            style.configure(f"{name}.TButton", background=color, foreground=CARD,
                            bordercolor=color, lightcolor=color, darkcolor=color)
            style.map(f"{name}.TButton", background=[("disabled", BORDER), ("active", hover)],
                      foreground=[("disabled", MUTED)])
        style.configure("Nav.TButton", anchor="w", background=CANVAS, bordercolor=CANVAS,
                        lightcolor=CANVAS, darkcolor=CANVAS, padding=(12, 9))
        style.configure("Selected.Nav.TButton", foreground=BLUE, background="#DBEAFE",
                        bordercolor="#DBEAFE", lightcolor="#DBEAFE", darkcolor="#DBEAFE")
        style.map("Selected.Nav.TButton", background=[("active", "#DBEAFE")])
        style.configure("TEntry", fieldbackground=CARD, bordercolor=BORDER, padding=(6, 4))
        style.configure("TCombobox", bordercolor=BORDER, padding=(6, 4))
        style.map("TCombobox", fieldbackground=[("readonly", CARD)])
        style.configure("TRadiobutton", padding=(0, 3), focuscolor=BORDER)
        style.configure("Treeview", rowheight=max(25, round(17 * pixels_per_point)), bordercolor=BORDER)
        style.configure("Treeview.Heading", font=self.heading_font, background=CANVAS, bordercolor=BORDER)
        style.map("Treeview", background=[("selected", "#DBEAFE")], foreground=[("selected", INK)])

    def _label(self, parent, text="", *, bg=CARD, fg=INK, font=None, **options):
        return tk.Label(parent, text=text, bg=bg, fg=fg, font=font or self.body_font,
                        anchor="w", **options)

    def _card(self, parent):
        return tk.Frame(parent, bg=CARD, padx=15, pady=10, highlightthickness=1,
                        highlightbackground=BORDER, highlightcolor=BORDER)

    def _layout(self):
        header = self._card(self.root)
        header.pack(fill="x", padx=20, pady=(16, 12))
        heading = tk.Frame(header, bg=CARD)
        heading.pack(side="left")
        self._label(heading, "本地滚屏截屏归档工具", font=self.title_font).pack(anchor="w")
        self._label(heading, "纯本地纯截屏 · 无 OCR · 无网络请求", fg=MUTED).pack(anchor="w", pady=(3, 0))
        open_root = ttk.Button(header, text="打开归档目录", command=self._open_root)
        open_root.pack(side="right")
        self.badge = self._label(header, padx=10, pady=4)
        self.badge.pack(side="right", padx=12)

        body = tk.Frame(self.root, bg=CANVAS)
        body.pack(fill="both", expand=True, padx=20, pady=(0, 16))
        sidebar = tk.Frame(body, bg=CANVAS)
        sidebar.pack(side="left", anchor="n", padx=(0, 14))
        self.content = tk.Frame(body, bg=CANVAS)
        self.content.pack(fill="both", expand=True)
        for title, build in (("截屏工作台", self._build_workbench),
                             ("参数设置", self._build_settings), ("归档目录", self._build_archives)):
            view = tk.Frame(self.content, bg=CANVAS)
            self.views[title] = view
            self.nav[title] = ttk.Button(sidebar, text=title, width=14, style="Nav.TButton",
                                         command=lambda title=title: self.show_view(title))
            self.nav[title].pack(fill="x", pady=(0, 6))
            build(view)
        self.task_controls.append(open_root)

    def show_view(self, name):
        for title, view in self.views.items():
            view.pack_forget()
            self.nav[title].configure(style="Selected.Nav.TButton" if title == name else "Nav.TButton")
        self.current_view = name
        self.views[name].pack(fill="both", expand=True)
        if name == "归档目录":
            self._refresh_archives()

    def _build_workbench(self, view):
        notice = tk.Frame(view, bg="#FFFBEB", padx=14, pady=8, highlightthickness=1,
                          highlightbackground="#F59E0B", highlightcolor="#F59E0B")
        notice.pack(fill="x", pady=(0, 10))
        self._label(notice, "使用前注意事项", bg="#FFFBEB", fg="#92400E",
                    font=self.heading_font).pack(anchor="w")
        self._label(
            notice,
            "1. 字体建议：建议将目标桌面应用的显示字体调整为「标准」，避免过大字体导致内容裁切或翻页步幅异常。\n"
            "2. 两次校准用途：第 1 次框选「可滚动正文内容区」（决定截屏范围）；第 2 次框选「底部输入与提交区」（绝对禁区，严防误触误发）。\n"
            "3. 急停与演练：首次使用建议先运行「演练模式」核对坐标；截屏中随时按 Esc 或鼠标甩至左上角急停（已截图片自动保留）。",
            bg="#FFFBEB", fg="#78350F", justify="left",
        ).pack(anchor="w", pady=(2, 0))

        target_card = self._card(view)
        target_card.pack(fill="x", pady=(0, 10))
        self._label(target_card, "目标与模式", font=self.heading_font).pack(anchor="w", pady=(0, 6))
        fields = tk.Frame(target_card, bg=CARD)
        fields.pack(fill="x")
        self._label(fields, "目标 / 归档名称").pack(side="left", padx=(0, 8))
        self.target_entry = ttk.Entry(fields, textvariable=self.target)
        self.target_entry.pack(side="left", fill="x", expand=True)
        self._label(fields, "最大页数").pack(side="left", padx=(16, 8))
        ttk.Entry(fields, width=8, textvariable=self.pages).pack(side="left")
        self._label(
            target_card,
            "填写目标应用内可搜索的标题、条目或会话名称（用于 Ctrl+F 自动搜索定位，并作为归档目录名称）。",
            fg=MUTED,
        ).pack(anchor="w", pady=(3, 2))

        modes = tk.Frame(target_card, bg=CARD)
        modes.pack(fill="x", pady=(6, 2))
        for value, text in (("auto", "自动定位并截屏 (Ctrl+F)"), ("manual", "手动切窗纯截屏 (倒计时)")):
            ttk.Radiobutton(modes, text=text, value=value, variable=self.mode).pack(side="left", padx=(0, 16))

        scrolling = tk.Frame(target_card, bg=CARD)
        scrolling.pack(fill="x", pady=(2, 4))
        self._label(scrolling, "翻页方式").pack(side="left", padx=(0, 8))
        for value, text in (("page_key", "翻页键 (PageUp/PageDown)"), ("scroll", "鼠标滚轮")):
            ttk.Radiobutton(scrolling, text=text, value=value, variable=self.scroll_method).pack(side="left", padx=(0, 14))
        self._label(scrolling, "方向").pack(side="left", padx=(8, 8))
        for value, text in (("up", "向上 (PageUp)"), ("down", "向下 (PageDown)")):
            ttk.Radiobutton(scrolling, text=text, value=value, variable=self.scroll_direction).pack(side="left", padx=(0, 12))

        regions = tk.Frame(target_card, bg=CARD)
        regions.pack(fill="x", pady=(0, 5))
        calibrate = ttk.Button(regions, text="框选 / 校准双区", command=self._start_calibration)
        calibrate.pack(side="right")
        self._add_roi_labels(regions)

        archive_bar = tk.Frame(target_card, bg=CARD)
        archive_bar.pack(fill="x", pady=(0, 7))
        self._label(archive_bar, "归档保存目录").pack(side="left", padx=(0, 8))
        self._label(archive_bar, fg=MUTED, textvariable=self.archive_root_text).pack(
            side="left", fill="x", expand=True
        )
        change_dir = ttk.Button(
            archive_bar, text="更改目录...", command=lambda: self._choose_archive_root(persist=True)
        )
        change_dir.pack(side="right")

        actions = tk.Frame(target_card, bg=CARD)
        actions.pack(fill="x")
        start = ttk.Button(actions, text="开始截屏", style="Primary.TButton", command=self._start_capture)
        dry = ttk.Button(actions, text="演练模式 (--dry-run)", command=lambda: self._start_capture(dry=True))
        self.stop_button = ttk.Button(actions, text="急停 (Esc)", style="Stop.TButton", command=self.request_stop)
        start.pack(side="left", padx=(0, 8))
        dry.pack(side="left")
        self.stop_button.pack(side="right")
        self.stop_button.state(["disabled"])
        self.task_controls = [calibrate, change_dir, start, dry]

        log_card = self._card(view)
        log_card.pack(fill="both", expand=True)
        row = tk.Frame(log_card, bg=CARD)
        row.pack(fill="x", pady=(0, 6))
        self._label(row, "实时日志", font=self.heading_font).pack(side="left")
        ttk.Button(row, text="清空日志", command=self._clear_log).pack(side="right")
        self.copy_latest_prompt = ttk.Button(
            row, text="复制给 AI 的提示词", command=self._copy_latest_prompt
        )
        self.copy_latest_prompt.pack(side="right", padx=(0, 8))
        self._label(log_card, fg=MUTED, textvariable=self.progress).pack(anchor="w", pady=(0, 5))
        self.log = tk.Text(log_card, height=4, state="disabled", wrap="word", font=self.log_font,
                           bg=CANVAS, fg=INK, padx=8, pady=6, relief="flat", highlightthickness=1,
                           highlightbackground=BORDER)
        self._scroll_widget(log_card, self.log)

    def _build_settings(self, view):
        card = self._card(view)
        card.pack(fill="both", expand=True)
        self._label(card, "配置参数", font=self.heading_font).pack(anchor="w", pady=(0, 4))
        buttons = tk.Frame(card, bg=CARD)
        buttons.pack(side="bottom", fill="x", pady=(7, 0))
        save = ttk.Button(buttons, text="保存配置", style="Primary.TButton", command=self._save)
        reload_button = ttk.Button(buttons, text="重新载入", command=self._reload)
        save.pack(side="left", padx=(0, 8))
        reload_button.pack(side="left")
        self.task_controls.extend((save, reload_button))

        canvas = tk.Canvas(card, bg=CARD, highlightthickness=0)
        self._scroll_widget(card, canvas)
        form = tk.Frame(canvas, bg=CARD, padx=2)
        inner = canvas.create_window(0, 0, window=form, anchor="nw")
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(inner, width=event.width))
        form.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        form.columnconfigure((0, 1), weight=1, uniform="fields")
        for index, (key, label, _) in enumerate(FIELDS):
            cell = tk.Frame(form, bg=CARD)
            cell.grid(row=index // 2, column=index % 2, sticky="ew", padx=(0, 12), pady=(0, 4))
            variable = self.settings[key] = tk.StringVar(self.root)
            self._label(cell, label).pack(fill="x")
            if key == "scroll_method":
                widget = ttk.Combobox(cell, textvariable=variable, values=("page_key", "scroll"), state="readonly")
                widget.pack(fill="x")
            elif key == "scroll_direction":
                widget = ttk.Combobox(cell, textvariable=variable, values=("up", "down"), state="readonly")
                widget.pack(fill="x")
            elif key == "archive_root":
                picker = tk.Frame(cell, bg=CARD)
                picker.pack(fill="x")
                ttk.Entry(picker, textvariable=variable).pack(side="left", fill="x", expand=True)
                browse = ttk.Button(
                    picker, text="浏览...", command=lambda: self._choose_archive_root(persist=False)
                )
                browse.pack(side="right", padx=(6, 0))
                self.task_controls.append(browse)
            else:
                widget = ttk.Entry(cell, textvariable=variable)
                widget.pack(fill="x")
        next_row = (len(FIELDS) + 1) // 2
        ttk.Checkbutton(form, text="截屏完成后自动打开归档目录", variable=self.auto_open).grid(
            row=next_row, column=0, columnspan=2, sticky="w", pady=(1, 4))
        regions = tk.Frame(form, bg=CARD)
        regions.grid(row=next_row + 1, column=0, columnspan=2, sticky="ew")
        self._add_roi_labels(regions)

        def scroll_form(event):
            if self.current_view == "参数设置" and event.delta:
                canvas.yview_scroll(-max(1, abs(event.delta) // 120) * (1 if event.delta > 0 else -1), "units")

        self.root.bind("<MouseWheel>", scroll_form, add="+")

    def _build_archives(self, view):
        card = self._card(view)
        card.pack(fill="both", expand=True)
        row = tk.Frame(card, bg=CARD)
        row.pack(fill="x", pady=(0, 6))
        self._label(row, "归档目录", font=self.heading_font).pack(side="left")
        ttk.Button(row, text="刷新", command=self._refresh_archives).pack(side="right")
        self.open_selected = ttk.Button(row, text="在资源管理器中打开", command=self._open_selected)
        self.open_selected.pack(side="right", padx=(0, 8))
        self.copy_prompt_button = ttk.Button(
            row, text="复制给 AI 的提示词", style="Primary.TButton", command=self._copy_selected_prompt
        )
        self.copy_prompt_button.pack(side="right", padx=(0, 8))
        dir_row = tk.Frame(card, bg=CARD)
        dir_row.pack(fill="x", pady=(0, 6))
        self._label(dir_row, "当前根目录：", fg=MUTED).pack(side="left")
        self._label(dir_row, fg=INK, textvariable=self.archive_root_text).pack(
            side="left", fill="x", expand=True
        )
        change_archive_dir = ttk.Button(
            dir_row, text="更改归档目录...", command=lambda: self._choose_archive_root(persist=True)
        )
        change_archive_dir.pack(side="right")
        self.task_controls.append(change_archive_dir)
        detail_tabs = ttk.Notebook(card)
        detail_tabs.pack(side="bottom", fill="x", pady=(8, 0))
        prompt_tab = tk.Frame(detail_tabs, bg=CARD, padx=4, pady=4)
        files_tab = tk.Frame(detail_tabs, bg=CARD, padx=4, pady=4)
        detail_tabs.add(prompt_tab, text="给 AI 的提示词（含图片目录）")
        detail_tabs.add(files_tab, text="PNG 文件列表")
        self.prompt_preview = tk.Text(
            prompt_tab, height=7, state="disabled", wrap="word", font=self.log_font,
            bg=CANVAS, fg=INK, padx=8, pady=6, relief="flat",
            highlightthickness=1, highlightbackground=BORDER,
        )
        self._scroll_widget(prompt_tab, self.prompt_preview)
        self.files = tk.Listbox(files_tab, height=7, font=self.log_font, bg=CANVAS, fg=INK,
                                selectbackground="#DBEAFE", selectforeground=INK, exportselection=False,
                                highlightthickness=1, highlightbackground=BORDER, relief="flat")
        self._scroll_widget(files_tab, self.files)
        self._label(card, fg=MUTED, textvariable=self.archive_status).pack(side="bottom", anchor="w", pady=(5, 0))
        self.tree = ttk.Treeview(card, columns=("name", "count", "modified"), show="headings",
                                 selectmode="browse", height=5)
        for key, label, width, anchor in (("name", "目录名", 300, "w"), ("count", "PNG 张数", 85, "center"),
                                         ("modified", "修改时间", 165, "center")):
            self.tree.heading(key, text=label)
            self.tree.column(key, width=width, minwidth=width if key != "name" else 150,
                             anchor=anchor, stretch=key == "name")
        self.tree.bind("<<TreeviewSelect>>", self._show_files)
        self.tree.bind("<Double-1>", self._open_selected)
        self._scroll_widget(card, self.tree)

    @staticmethod
    def _scroll_widget(parent, widget):
        scrollbar = ttk.Scrollbar(parent, orient="vertical", command=widget.yview)
        widget.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        widget.pack(side="left", fill="both", expand=True)

    def _add_roi_labels(self, parent):
        for key in auto_archive.ROI_LABELS:
            label = self._label(parent, fg=MUTED)
            label.pack(anchor="w")
            self.roi_labels[key].append(label)

    def _sync_rois(self):
        for key, labels in self.roi_labels.items():
            name = (
                "① 截屏区（可滚动正文内容区）"
                if key == "content_roi"
                else "② 输入禁区（输入与提交区，防误触）"
            )
            for label in labels:
                label.configure(text=f"{name}  {roi_text(self.config[key])}")

    def _sync_settings(self):
        for key, variable in self.settings.items():
            variable.set(self.config[key])
        self.auto_open.set(self.config["auto_open_folder"] is True)
        self.pages.set(self.config["max_pages"])
        self.scroll_method.set(self.config["scroll_method"])
        self.scroll_direction.set(self.config["scroll_direction"])
        try:
            self.archive_root_text.set(str(archive_root(self.config_path, self.config)))
        except TASK_ERRORS:
            self.archive_root_text.set(str(self.config.get("archive_root", "")))
        self._sync_rois()

    def _choose_archive_root(self, *, persist=True):
        if self.stop is not None:
            return
        initial = self.config_path.parent
        try:
            current = archive_root(self.config_path, self.config)
            if current.is_dir():
                initial = current
        except TASK_ERRORS:
            pass
        selected = filedialog.askdirectory(
            parent=self.root, initialdir=str(initial), title="选择自定义归档根目录"
        )
        if not selected:
            return
        try:
            resolved = auto_archive.local_path(selected)
        except TASK_ERRORS as error:
            messagebox.showerror("无效的归档目录", str(error), parent=self.root)
            return
        chosen = str(resolved)
        self.settings["archive_root"].set(chosen)
        if not persist:
            return
        try:
            candidate = self.config | {"archive_root": chosen}
            auto_archive.validate_settings(candidate)
            auto_archive.write_config_values(self.config_path, {"archive_root": chosen})
            self.config = candidate
        except TASK_ERRORS as error:
            messagebox.showerror("保存归档目录失败", str(error), parent=self.root)
            return
        self._sync_settings()
        self._refresh_archives()
        self._append_log((datetime.now(), f"已更改归档根目录：{chosen}"))

    def _save(self):
        try:
            entries = {key: variable.get() for key, variable in self.settings.items()}
            self.config = save_settings(self.config_path, entries, self.auto_open.get())
        except TASK_ERRORS as error:
            messagebox.showerror("保存配置失败", str(error), parent=self.root)
            return
        self._sync_settings()
        messagebox.showinfo("参数设置", "配置已保存。", parent=self.root)

    def _reload(self):
        try:
            self.config = auto_archive.load_config(self.config_path)
        except TASK_ERRORS as error:
            messagebox.showerror("重新载入失败", str(error), parent=self.root)
            return
        self._sync_settings()

    def _open_root(self):
        try:
            folder = archive_root(self.config_path, self.config)
            folder.mkdir(parents=True, exist_ok=True)
            auto_archive.open_folder(folder)
        except TASK_ERRORS as error:
            messagebox.showerror("无法打开归档目录", str(error), parent=self.root)

    def _refresh_archives(self):
        previous = self._selected_archive()
        self.tree.delete(*self.tree.get_children())
        self.listings.clear()
        try:
            rows = list_archives(archive_root(self.config_path, self.config))
        except TASK_ERRORS as error:
            self.archive_status.set(f"无法读取归档目录：{error}")
        else:
            self.archive_status.set(f"共 {len(rows)} 个归档目录" if rows else "暂无归档目录")
            for row in rows:
                modified = datetime.fromtimestamp(row.modified).strftime("%Y-%m-%d %H:%M:%S")
                iid = self.tree.insert("", "end", values=(row.folder.name, len(row.files), modified))
                self.listings[iid] = row
                if previous and row.folder == previous.folder:
                    self.tree.selection_set(iid)
            if rows and not self.tree.selection():
                first_iid = self.tree.get_children()[0]
                self.tree.selection_set(first_iid)
        self._show_files()

    def _selected_archive(self):
        selection = self.tree.selection()
        return self.listings.get(selection[0]) if selection else None

    def _set_prompt_preview(self, text):
        self.prompt_preview.configure(state="normal")
        self.prompt_preview.delete("1.0", "end")
        self.prompt_preview.insert("1.0", text)
        self.prompt_preview.configure(state="disabled")

    def _show_files(self, _event=None):
        row = self._selected_archive()
        self.files.delete(0, "end")
        if row:
            self.files.insert("end", *row.files)
            self._set_prompt_preview(auto_archive.build_ai_prompt(row.folder, files=row.files))
        else:
            self._set_prompt_preview("选择左侧归档目录后，将自动生成含图片路径的 AI 整理提示词。")
        state = "!disabled" if row else "disabled"
        self.open_selected.state([state])
        self.copy_prompt_button.state([state])

    def _copy_to_clipboard(self, text, notice):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update_idletasks()
        self._append_log((datetime.now(), notice))

    def _copy_selected_prompt(self):
        row = self._selected_archive()
        if not row:
            return
        prompt = auto_archive.build_ai_prompt(row.folder, files=row.files)
        self._copy_to_clipboard(prompt, f"已复制给 AI 的提示词（{row.folder.name}）")
        self.archive_status.set(f"已复制提示词到剪贴板：{row.folder}")

    def _copy_latest_prompt(self):
        folder = self.last_archive_folder
        files = None
        if folder is None or not folder.is_dir():
            try:
                rows = list_archives(archive_root(self.config_path, self.config))
            except TASK_ERRORS as error:
                messagebox.showerror("无法生成提示词", str(error), parent=self.root)
                return
            if not rows:
                messagebox.showinfo("暂无归档", "尚未找到已截屏的归档目录，请先执行一次截屏。", parent=self.root)
                return
            folder, files = rows[0].folder, rows[0].files
        prompt = auto_archive.build_ai_prompt(folder, files=files)
        self._copy_to_clipboard(prompt, f"已复制给 AI 的提示词（目录：{folder}）")

    def _open_selected(self, event=None):
        if event is not None and not self.tree.identify_row(event.y):
            return
        row = self._selected_archive()
        if row:
            try:
                auto_archive.open_folder(auto_archive.local_path(row.folder))
            except TASK_ERRORS as error:
                messagebox.showerror("无法打开归档目录", str(error), parent=self.root)

    def _set_state(self, state):
        fg, bg = STATES[state]
        self.badge.configure(text=state, fg=fg, bg=bg)

    def _append_log(self, *lines):
        self.log.configure(state="normal")
        self.log.insert("end", "".join(f"[{time:%H:%M:%S}] {message}\n" for time, message in lines))
        self.log.configure(state="disabled")
        self.log.see("end")
        self.progress.set(lines[-1][1])

    def _clear_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def _queue_log(self, message):
        self.events.put(("log", (datetime.now(), message)))

    def _process_events(self):
        lines = []
        for _ in range(100):
            try:
                kind, data = self.events.get_nowait()
            except Empty:
                break
            if kind == "log":
                lines.append(data)
            else:
                if lines:
                    self._append_log(*lines)
                    lines.clear()
                self._finish_task(*data)
                if self.closing:
                    return
        if lines:
            self._append_log(*lines)
        self.root.after(50, self._process_events)

    def _start_task(self, state, task, *, hide=False, background=True):
        self.stop = Event()
        for button in self.task_controls:
            button.state(["disabled"])
        self.stop_button.state(["!disabled"])
        self._set_state(state)
        self._queue_log(state)
        if hide:
            self.root.withdraw()

        def run():
            try:
                if self.stop.is_set():
                    raise safe_action.ActionStopped
                final_state, message = task(self.stop)
            except safe_action.ActionStopped:
                final_state, message = "已急停", "已急停。"
            except Exception as error:
                final_state, message = "空闲", f"操作失败：{error}"
            self.events.put(("done", (final_state, message)))

        def start():
            if background:
                try:
                    Thread(target=run, name="archive-worker").start()
                except RuntimeError as error:
                    self.events.put(("done", ("空闲", f"无法启动后台任务：{error}")))
            else:
                run()

        self.root.after_idle(start)

    def _start_capture(self, *, dry=False):
        try:
            target = self.target.get()
            safe_action.validate_text(target)
            config = self.config | {
                "max_pages": parse_number(self.pages.get(), "max_pages", int),
                "scroll_method": self.scroll_method.get(),
                "scroll_direction": self.scroll_direction.get(),
            }
            auto_archive.validate_settings(config)
            folder = archive_root(self.config_path, config)
            if not dry:
                guard = safe_action.SafeActionGuard(None, Event(), config["content_roi"],
                                                   config["forbidden_input_roi"], dry_run=True)
                auto_archive.check_rois(config, guard)
        except TASK_ERRORS as error:
            self._queue_log(f"无法开始：{error}")
            return
        mode = self.mode.get()
        started = datetime.now()

        def task(stop):
            if dry:
                status = auto_archive.run_dry_run(config, target, folder, started, mode=mode, log_fn=self._queue_log)
                if stop.is_set():
                    raise safe_action.ActionStopped
                return ("空闲", "演练未通过。") if status else ("已完成", "演练完成。")
            result = run_capture(config, target, folder, started, mode, stop, self._queue_log)
            if result.count > 0:
                self.last_archive_folder = result.folder
                self._queue_log(f"可点击「复制给 AI 的提示词」或切换至「归档目录」直接复制提示词。")
            state = "已急停" if result.stopped else "已完成"
            return state, f"{result.reason} · {result.count} 张 PNG"

        self._start_task("演练中" if dry else "截屏中", task, hide=not dry)

    def _start_calibration(self):
        try:
            auto_archive.validate_settings(self.config)
        except TASK_ERRORS as error:
            self._queue_log(f"无法校准：{error}")
            return

        def task(stop):
            with auto_archive.desktop_session(stop) as (screen, stop):
                auto_archive.calibrate(self.config_path, self.config, screen.monitors, stop,
                                       log_fn=self._queue_log, parent=self.root)
            fresh = auto_archive.load_config(self.config_path)
            for key in auto_archive.ROI_LABELS:
                self.config[key] = fresh[key]
            self._sync_rois()
            return "已完成", "双区校准完成。"

        self._start_task("校准中", task, hide=True, background=False)

    def _finish_task(self, state, message):
        self.stop = None
        if self.closing:
            self.root.destroy()
            return
        self._set_state(state)
        self._append_log((datetime.now(), message))
        for button in self.task_controls:
            button.state(["!disabled"])
        self.stop_button.state(["disabled"])
        if self.root.state() == "withdrawn":
            self.root.deiconify()
        if self.current_view == "归档目录":
            self._refresh_archives()

    def request_stop(self):
        if self.stop is not None:
            self.stop.set()
            self.stop_button.state(["disabled"])
            self.progress.set("正在停止…")

    def close(self):
        if self.stop is None:
            self.root.destroy()
        else:
            self.closing = True
            self.request_stop()


def main(argv=None):
    parser = argparse.ArgumentParser(description="本地滚屏截屏归档工具")
    parser.add_argument("--config", type=Path, default=auto_archive.DEFAULT_CONFIG, help="YAML 配置路径")
    args = parser.parse_args(argv)
    safe_action.enable_dpi_awareness()
    root = tk.Tk()
    root.withdraw()
    try:
        path = auto_archive.local_path(args.config)
        if path == auto_archive.DEFAULT_CONFIG:
            auto_archive.ensure_config_file(path)
        config = auto_archive.load_config(path)
    except TASK_ERRORS as error:
        messagebox.showerror("无法加载配置", str(error), parent=root)
        root.destroy()
        return 2
    ArchiveApp(root, path, config)
    root.deiconify()
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
