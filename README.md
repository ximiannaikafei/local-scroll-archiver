# local-scroll-archiver

**纯本地离线 Windows 桌面长页面自动滚屏截屏归档工具** — 专为“把长页面/长对话按时间切片后交给多模态 AI 整理”而设计。

> **免安装开箱即用（推荐普通用户）**：无需安装 Python，直接前往 **[Releases 最新版本](https://github.com/ximiannaikafei/local-scroll-archiver/releases/latest)** 下载 `local-scroll-archiver-v1.0.0-win64.zip`，解压到任意单独文件夹，双击 `本地滚屏截屏归档.exe` 即可使用（内含简明《使用说明.txt》）。

- **适用场景**：适用于任何支持滚轮或翻页键的 Windows 桌面窗口（如长文档、本地笔记、桌面即时通讯记录、客服工单、长网页等）。
- **核心特点**：
  - **纯本地离线**：仅调用标准桌面截屏（`mss`）与键鼠翻页，**不联网、不读内存、不注入进程、不访问任何第三方数据库**；
  - **输入区硬禁区防误触**：代码级校验 `forbidden_input_roi`（含边界），任何自动鼠标操作落入禁区或窗口焦点变化立即中止；
  - **按日期正序编号**：无论向上回溯还是向下采集，结束后统一按时间从早到晚编号为 `0001_YYYY-MM-DD.png`、`0002_YYYY-MM-DD.png`……（中途按 `Esc` 急停同样保留已截图片）；
  - **无缝衔接多模态 AI**：内置 AI 整理提示词生成与一键复制，配合 [prompts/ai_format.md](./prompts/ai_format.md) 组成完整归档工作流。

---

## 区域校准示意图

校准只需拖动框选两个区域，对应常见的“左列表 + 右正文 + 底输入”桌面布局：

![区域校准示意图](./docs/roi_wireframe.svg)

- **绿框 `content_roi`（第 1 次校准）**：可滚动的主内容截屏区，决定每次保存的画面范围；
- **红框 `forbidden_input_roi`（第 2 次校准）**：底部输入与提交整块区域，设为代码级绝对禁区，严防误触误发。

---

## 4 步极简上手（复制即跑）

> **环境要求**：Windows 64 位，Python 3.11 / 3.12（标准安装包自带 Tkinter）。

### 第 1 步：安装依赖并初始化配置

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item config.example.yaml config.yaml
```

> 也可以直接启动桌面图形界面：`.venv\Scripts\python.exe gui.py`（若当前目录没有 `config.yaml`，会自动从 `config.example.yaml` 复制生成）。如需桌面无黑框快捷方式，运行 `.venv\Scripts\python.exe create_shortcut.py`。

### 第 2 步：框选截屏区与输入禁区

- **命令行菜单**：双击 `launcher.bat` 选 **`[3] 框选/校准截屏区与输入禁区`**；
- **图形界面**：打开 `gui.py` 点击 **`框选 / 校准双区`**。

按提示依次拖拽框出绿框（正文截屏区）与红框（底部输入禁区），坐标会自动校验并写回 `config.yaml`（保留注释）。建议开始前将目标应用字体调为「标准」。

### 第 3 步：演练验证（`--dry-run`，不操作键鼠）

- 在 `launcher.bat` 中选 **`[4] 演练模式`**（或在图形界面点击 **`演练模式 (--dry-run)`**）；
- 确认日志输出的计划归档路径、`content_roi` 与 `forbidden_input_roi` 安全校验全部通过。

### 第 4 步：正式归档

- **新手推荐 `[2] 手动切窗纯截屏`**：提前手动打开目标窗口，输入归档名称与最大页数，3 秒倒计时后自动翻页截屏，结束后按 `0001_YYYY-MM-DD.png` 从早到晚正序重命名；
- **快捷定位 `[1] 按目标名称自动定位并截屏`**：适用于支持 `Ctrl+F` 搜索并回车切换条目的桌面应用（通过剪贴板粘贴防止中文乱码）；
- **随时急停**：运行中按 **`Esc`** 或将鼠标迅速移至**屏幕左上角**立即中止，已截图片同样会按正序保留；
- **翻页方式**：可在 `config.yaml` 或图形界面切换 `page_key`（`PageUp` / `PageDown`）与 `scroll`（鼠标滚轮），并自定义归档保存目录。

---

## 配套用法：把截图交给多模态 AI 整理

截屏完成后，图片保存在 `archives/<目标名>_<YYYYMMDD_HHMMSS>/` 下，文件名自带抓图基准日期（如 `0001_2026-12-07.png`），方便 AI 将画面中的“昨天 / 星期X”等相对时间自动换算为精确日期。

- 图形界面用户可直接点击 **「复制给 AI 的提示词」**（自动填入图片目录路径、页数范围与基准日期）；
- 完整整理指南见 [prompts/ai_format.md](./prompts/ai_format.md)，或直接展开复制下方通用提示词：

<details>
<summary>点击展开：通用 AI 整理提示词模板（可分批拖图使用）</summary>

```markdown
请按文件名序号从早到晚阅读我上传的按时间正序编号的 PNG 截图，并整理为结构化 Markdown 文档：

- **目标名称**：`<替换为目标/文档名称>`
- **抓图基准日期**：`<替换为文件名中的 YYYY-MM-DD>`

### 整理要求
1. 严格按序号从早到晚阅读，去除相邻截图约 20% 重叠区的重复内容；若页尾内容被截断而在下一页顶部完整出现，只保留完整版本。
2. 遇到居中时间分隔条时起三级标题 `### YYYY-MM-DD HH:MM（原始时间）`，结合抓图基准日期换算相对时间为具体日期。
3. 若页面为双栏布局，统一用 `- **[Me]**`（右侧）、`- **[<目标名称>]**`（左侧）、`- **[System]**`（居中提示）标注；若为普通长文档则按原段落层级整理。
4. 引用回复写作 `- **[角色]**（引用：<原文>）<正文>`；图片、链接卡片、附件等用 `[图片: 简述]`、`[链接/卡片: 标题]`、`[附件: 文件名]` 标注。
5. 忠实原文不脑补，无法辨认处标为 `[模糊]`，顶部附简明 YAML 元数据。
```

</details>

---

## 进阶：命令行、独立 `.exe` 打包与测试

```powershell
# 命令行直接调用
.\.venv\Scripts\python.exe auto_archive.py --calibrate
.\.venv\Scripts\python.exe auto_archive.py --dry-run --target "示例文档"
.\.venv\Scripts\python.exe auto_archive.py --mode manual --target "示例文档" --max-pages 50

# 打包为无 Python 依赖的独立 .exe（内置不含个人坐标的干净默认模板）
.\.venv\Scripts\python.exe -m pip install pyinstaller
powershell -ExecutionPolicy Bypass -File .\build_exe.ps1

# 运行离线自动化测试（模拟画面与键鼠，不操作真实桌面）
.\.venv\Scripts\python.exe -m pytest -v
```

---

## 免责声明与开源协议

1. **仅限个人本地归档与备份使用**：严禁用于未经授权的数据采集、隐私侵犯或违反法律法规及目标软件服务条款的用途。
2. **按“现状（AS-IS）”提供**：本项目采用 [MIT License](./LICENSE) 开源，不提供任何明示或暗示的担保；使用者须自行承担因坐标配置错误或焦点切换导致的误操作风险。
3. **首次使用请先演练**：强烈建议先运行 `--dry-run` 确认坐标与输入禁区保护生效后再正式采集。
