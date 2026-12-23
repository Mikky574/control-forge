"""Read-only WeChat adapter shared with the optional Freecall ZCode plugin."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

from control_forge.paths import RESOURCE_ROOT

MARKET = RESOURCE_ROOT / "zcode-extension" / "freecall"
PLUGIN = "wechat-study@wechat-study-local"
PLUGIN_FILES = (
    ".claude-plugin/marketplace.json",
    "wechat-study/.zcode-plugin/plugin.json",
    "wechat-study/package.json",
    "wechat-study/extension.js",
    "wechat-study/engine.mjs",
    "wechat-study/dashboard.html",
    "wechat-study/dashboard.mjs",
    "wechat-study/mcp.mjs",
    "wechat-study/skills/wechat-study/SKILL.md",
)
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def compile_observer(destination: Path, source=MARKET / "wechat-study" / "Observer.cs"):
    """Compile only the trusted bundled source, outside the checkout."""
    fx = Path(os.environ["SystemRoot"]) / "Microsoft.NET" / "Framework64" / "v4.0.30319"
    compiler = fx / "csc.exe"
    if not compiler.is_file():
        raise ValueError("未找到 Windows x64 的 .NET Framework 编译器。")
    refs = ("UIAutomationClient", "UIAutomationTypes", "WindowsBase")
    command = [str(compiler), "/nologo", "/codepage:65001", "/target:exe",
               "/out:" + str(destination), "/r:System.Web.Extensions.dll",
               *("/r:" + str(fx / "WPF" / (name + ".dll")) for name in refs), str(source)]
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=40, creationflags=HIDDEN)
    if result.returncode or not destination.is_file():
        raise ValueError("微信读取器构建失败，请检查 .NET Framework 和插件文件。")


def prepare_observer(directory):
    bundled = RESOURCE_ROOT / "freecall-bin" / "Observer.exe"
    if bundled.is_file() and getattr(sys, "frozen", False):
        return bundled
    binary = Path(directory) / "Observer.exe"
    compile_observer(binary)
    return binary


def stage_market(parent, binary, source=MARKET):
    """Publish an immutable local marketplace. Never replace user edits."""
    parent = Path(parent)
    parent.mkdir(parents=True, exist_ok=True)
    files = {name: (source / name).read_bytes() for name in PLUGIN_FILES}
    files["wechat-study/Observer.exe"] = Path(binary).read_bytes()
    digest = hashlib.sha256()
    for name, data in files.items():
        digest.update(name.encode())
        digest.update(hashlib.sha256(data).digest())
    target = parent / digest.hexdigest()[:20]
    if target.exists():
        if any((target / name).read_bytes() != data for name, data in files.items()):
            raise ValueError("本地插件文件已修改，未覆盖。")
        return target
    with tempfile.TemporaryDirectory(dir=parent) as tmp:
        stage = Path(tmp) / "market"
        for name, data in files.items():
            path = stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        stage.rename(target)
    return target


def installed_plugin(command):
    from control_forge.zcode.zcode_runner import command_environment
    result = subprocess.run(command + ["plugins", "list", "--json"], env=command_environment(command),
                            creationflags=HIDDEN, stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=30, encoding="utf-8-sig", errors="replace")
    try:
        rows = json.loads(result.stdout) if not result.returncode else None
    except ValueError:
        rows = None
    if not isinstance(rows, list):
        raise ValueError("无法读取 ZCode 插件列表，请在设置中检查 CLI。")
    return next((item for item in rows if item.get("id") == PLUGIN), None)


def install_plugin(cli_path):
    from control_forge.zcode.bridge_setup import install_staged_plugin
    from control_forge.zcode.zcode_runner import resolve_command
    if not shutil.which("node"):
        raise ValueError("ZCode 工具需要 Node.js，请先安装 Node.js 22 或更高版本。")
    command = resolve_command(cli_path or None)
    current = installed_plugin(command)
    version = json.loads((MARKET / "wechat-study/package.json").read_text(encoding="utf8"))["version"]
    if current and current["version"] == version and current.get("enabled"):
        if all((Path(current["rootPath"]) / name).is_file() for name in ("Observer.exe", "dashboard.html")):
            return
    parent = Path(os.environ["LOCALAPPDATA"]) / "ControlForge" / "Freecall"
    with tempfile.TemporaryDirectory() as tmp:
        market = stage_market(parent, prepare_observer(tmp))
    install_staged_plugin(command, market, market, PLUGIN, update=current is not None)
    registered = installed_plugin(command)
    if not (registered and registered["version"] == version and registered["enabled"]
            and registered.get("mcpServerNames") and registered.get("skillCount")):
        raise ValueError("插件版本或工具注册未确认，请检查 ZCode 插件管理。")


def observe(seconds, cancel, publish):
    """Worker thread. No Tk calls, no keyboard input, no chat content in callbacks."""
    if seconds not in (0, 90):
        raise ValueError("观察时长无效。")
    with tempfile.TemporaryDirectory() as tmp:
        binary = prepare_observer(tmp)
        if cancel.is_set():
            return
        with subprocess.Popen([str(binary), str(seconds)], stdout=subprocess.PIPE,
                              stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              encoding="utf-8-sig", creationflags=HIDDEN) as process:
            done = threading.Event()

            def guard():
                for _ in range((seconds + 10) * 10):
                    if done.wait(.1):
                        return
                    if cancel.is_set():
                        break
                if process.poll() is None:
                    process.kill()

            threading.Thread(target=guard, daemon=True).start()
            received = False
            try:
                for line in process.stdout:
                    if cancel.is_set():
                        return
                    item = json.loads(line)
                    if item["kind"] in ("baseline", "change", "end"):
                        publish(item)
                        received = True
                if (process.wait() or not received) and not cancel.is_set():
                    raise ValueError("请显示一个微信主窗口，打开对话后重试。")
            finally:
                done.set()
                if process.poll() is None:
                    process.kill()


def summarize(frame):
    view, controls, diff = frame["view"], frame["controls"], frame["diff"]
    fields = (
        str(view["sessionRows"]), str(view["readable"]),
        "已找到" if controls["input"] == "Edit" else "未找到",
        {0: "未找到", 1: "唯一匹配"}.get(controls["sendMatches"], "多个匹配"),
    )
    if frame["kind"] == "baseline":
        event = "已读取当前会话"
    elif diff["chatChanged"]:
        event = "已切换对话"
    elif diff["appendCandidates"]:
        event = f"列表末尾新增候选 {diff['appendCandidates']} 条"
    elif diff["messageListChanged"]:
        event = "消息列表有变化"
    elif diff["enteredView"]:
        event = f"{diff['enteredView']} 个会话进入可见区域"
    elif diff["sessionLabelChanges"]:
        event = f"{diff['sessionLabelChanges']} 个会话摘要有变化"
    else:
        event = "控件状态有变化"
    return fields, event
