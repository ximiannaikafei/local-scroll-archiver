$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw "未找到 .venv\Scripts\python.exe，请先创建虚拟环境并安装依赖。"
}

# 生成一份无本机坐标的干净默认配置模板供打包内置（不修改项目根目录的 config.yaml）
$templateDir = Join-Path $PSScriptRoot 'build\template'
New-Item -ItemType Directory -Path $templateDir -Force | Out-Null
$cleanConfig = Join-Path $templateDir 'config.yaml'
$cleanConfigContent = @'
# 物理屏幕坐标 {left, top, width, height}，副屏坐标可为负数。
# 首次使用请点击界面「框选 / 校准双区」，依次框选正文截屏区与输入禁区。
content_roi: null
# 框选完整的输入框和发送按钮。禁区边界也禁止自动鼠标操作。
forbidden_input_roi: null

# 自动模式匹配可见窗口标题的子串，忽略大小写。留空时手动切窗。
window_title_keyword: ""
# 归档根目录，相对路径以本配置文件所在目录为基准。
archive_root: archives
# 最多保存的页数，含首张截屏。命令行可覆盖，范围 1–9999。
max_pages: 300

# 翻页方式：page_key 使用 PageUp/PageDown，scroll 使用鼠标滚轮。
scroll_method: page_key
# 翻页方向：up 向上回溯（PageUp，结束后倒序编号）；down 向下翻页（PageDown，结束后正序编号）。
scroll_direction: up
# 每次滚动的格数。按应用的实际步幅调节，让相邻画面保留重叠。
scroll_clicks: 5
# 每次滚动后等待画面稳定的秒数。
scroll_delay_sec: 0.4
# 相邻帧的 RGB 缩略图平均绝对差小于等于此值时视为无变化，范围 0–255。
frame_mad_threshold: 1.0
# 首次发现无变化时，补滚前额外等待的秒数。
unchanged_retry_delay_sec: 1.0
# 首次补滚后，连续无变化达到此次数即停止。
max_unchanged_retries: 3

# 手动切窗和校准的倒计时秒数。
countdown_sec: 3
# 粘贴搜索词后、按一次 Enter 前等待的秒数。
search_paste_delay_sec: 0.5
# 确认并移到内容区中心后，等待目标画面渲染的秒数。
post_switch_delay_sec: 0.5
# 有截图时在结束后自动打开本次目录，急停保留的截图也适用。
auto_open_folder: true
'@
[System.IO.File]::WriteAllText($cleanConfig, $cleanConfigContent, [System.Text.UTF8Encoding]::new($false))

& $python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name "本地滚屏截屏归档" `
    --add-data "$cleanConfig;." `
    --hidden-import "PIL._tkinter_finder" `
    gui.py

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller 打包失败，退出码：$LASTEXITCODE"
}

$distDir = Join-Path $PSScriptRoot 'dist'
$exePath = Join-Path $distDir '本地滚屏截屏归档.exe'
$distConfig = Join-Path $distDir 'config.yaml'
if (-not (Test-Path -LiteralPath $distConfig)) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'config.yaml') -Destination $distConfig
}

# 生成可直接发送给朋友的干净分享包（.exe + 使用说明.txt，不含本机坐标）
$shareStage = Join-Path $PSScriptRoot 'build\share_stage'
if (Test-Path -LiteralPath $shareStage) {
    Remove-Item -LiteralPath $shareStage -Recurse -Force
}
New-Item -ItemType Directory -Path $shareStage -Force | Out-Null
Copy-Item -LiteralPath $exePath -Destination $shareStage

$guidePath = Join-Path $shareStage '使用说明.txt'
$guideContent = @'
本地滚屏截屏归档工具 — 快速使用说明
====================================

一、安装与启动
1. 请将压缩包解压到一个单独的本地文件夹（例如 D:\截屏归档\），不要直接在压缩包内运行。
2. 双击「本地滚屏截屏归档.exe」即可启动（纯本地离线运行，无需安装 Python，无任何联网行为）。
3. 首次运行如遇 Windows SmartScreen 提示「Windows 已保护你的电脑」，点击「更多信息」->「仍要运行」即可。

二、使用前必看注意事项
1. 目标应用字体建议调为「标准」：
   开始前建议将目标桌面应用的显示字体调为「标准」，避免过大字体导致内容裁切或翻页步幅异常。
2. 首次必须执行「框选 / 校准双区」（需连续框选两次）：
   - 第 1 次校准（截屏区）：拖动框选「可滚动正文内容区」，决定截屏保存范围；
   - 第 2 次校准（输入禁区）：拖动框选底部「输入与提交整块区域」，程序会将其设为绝对禁区，严防误触误发。
3. 目标名称填写规则：
   「目标 / 归档名称」请填写目标应用内可搜索的标题、条目或会话名称，用于 Ctrl+F 自动搜索定位与归档文件夹命名。

三、日常使用步骤
1. 打开目标桌面应用窗口，建议将字体保持「标准」。
2. 在本工具工作台输入「目标 / 归档名称」和「最大页数」。
3. 首次使用建议先点击「演练模式 (--dry-run)」核对坐标与禁区，再选择模式与翻页方式点击「开始截屏」。
4. 截屏过程中随时按 Esc 或将鼠标甩至屏幕左上角即可急停（已截图片自动保留并按时间正序编号）。
5. 结束后点击「复制给 AI 的提示词」，直接粘贴发送给任意支持看图的 AI 即可整理成结构化记录。
'@
[System.IO.File]::WriteAllText($guidePath, $guideContent, [System.Text.UTF8Encoding]::new($false))

$zipPath = Join-Path $distDir '本地滚屏截屏归档_分享版.zip'
if (Test-Path -LiteralPath $zipPath) {
    Remove-Item -LiteralPath $zipPath -Force
}
Compress-Archive -Path (Join-Path $shareStage '*') -DestinationPath $zipPath -CompressionLevel Optimal

Write-Output "EXE=$exePath"
Write-Output "ZIP=$zipPath"
