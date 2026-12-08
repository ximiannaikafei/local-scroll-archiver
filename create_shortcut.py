"""Create a native Windows shortcut to the archive tool."""

import argparse
from base64 import b64encode
import os
from pathlib import Path, PureWindowsPath
import subprocess
import unicodedata


PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_NAME = "本地滚屏截屏归档"
SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$destination = $env:LOCAL_SCROLL_SHORTCUT_DEST
if ([string]::IsNullOrEmpty($destination)) {
    $destination = [Environment]::GetFolderPath('DesktopDirectory')
}
if ([string]::IsNullOrEmpty($destination)) { throw 'The Desktop folder could not be found.' }
[void][IO.Directory]::CreateDirectory($destination)
$linkPath = [IO.Path]::Combine($destination, $env:LOCAL_SCROLL_SHORTCUT_NAME)
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($linkPath)
$link.TargetPath = $env:LOCAL_SCROLL_SHORTCUT_TARGET
$link.Arguments = [string]$env:LOCAL_SCROLL_SHORTCUT_ARGS
$link.WorkingDirectory = $env:LOCAL_SCROLL_SHORTCUT_WORKDIR
$link.Save()
[Console]::WriteLine($linkPath)
"""


def create_shortcut(dest=None, name=DEFAULT_NAME, *, cli=False):
    if os.name != "nt":
        raise OSError("创建 .lnk 快捷方式需要 Windows")
    name = name.strip()
    if name.lower().endswith(".lnk"):
        name = name[:-4]
    if (
        not name or name.endswith((" ", ".")) or PureWindowsPath(name).is_reserved()
        or any(char in '\\/:*?"<>|' or unicodedata.category(char) in {"Cc", "Cs"} for char in name)
    ):
        raise ValueError("快捷方式名须为有效的 Windows 文件名")
    launcher = PROJECT_ROOT / ("launcher.bat" if cli else "launch_gui.vbs")
    if not launcher.is_file():
        raise FileNotFoundError(launcher)
    system32 = Path(os.environ["SystemRoot"]) / "System32"
    environment = os.environ | {
        "LOCAL_SCROLL_SHORTCUT_DEST": "" if dest is None else str(Path(dest).expanduser().absolute()),
        "LOCAL_SCROLL_SHORTCUT_NAME": name + ".lnk",
        "LOCAL_SCROLL_SHORTCUT_TARGET": str(launcher if cli else system32 / "wscript.exe"),
        "LOCAL_SCROLL_SHORTCUT_ARGS": "" if cli else f'//B //Nologo "{launcher}"',
        "LOCAL_SCROLL_SHORTCUT_WORKDIR": str(PROJECT_ROOT),
    }
    encoded = b64encode(SCRIPT.encode("utf-16-le")).decode("ascii")
    powershell = system32 / "WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        env=environment, capture_output=True, encoding="utf-8", errors="replace",
    )
    if result.returncode:
        raise OSError(result.stderr.strip() or "WScript.Shell 创建快捷方式失败")
    link = Path(result.stdout.strip())
    if link.suffix.lower() != ".lnk" or not link.is_file():
        raise OSError("未找到生成的快捷方式")
    return link


def main(argv=None):
    parser = argparse.ArgumentParser(description="创建本地滚屏截屏归档启动器的 Windows 快捷方式")
    parser.add_argument("--dest", type=Path, help="保存目录，默认当前用户桌面")
    parser.add_argument("--name", default=DEFAULT_NAME, help=f"快捷方式名称，默认 {DEFAULT_NAME}")
    parser.add_argument("--cli", action="store_true", help="为 launcher.bat 创建快捷方式")
    args = parser.parse_args(argv)
    try:
        link = create_shortcut(args.dest, args.name, cli=args.cli)
    except (OSError, ValueError) as error:
        parser.exit(2, f"创建快捷方式失败：{error}\n")
    print(f"已创建快捷方式：{link}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
