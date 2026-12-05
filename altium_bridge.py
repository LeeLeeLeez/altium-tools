#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Altium (eda-agent) 桥接访问层 —— 供 GUI 与命令行脚本共用。

设计
----
eda-agent 是一个 stdio MCP server（`eda-agent.exe --no-dashboard serve`）。
本模块以子进程 + JSON-RPC 方式驱动它，**不依赖宿主的工具调用通道**，
因此 GUI / 脚本 / 定时任务都能独立运行。

接口
----
    cli = AltiumBridge()                  # 连接（懒启动子进程）
    cli.selected_tracks()                 # 读当前选中的 track 列表
    cli.query_tracks(layer=..., x1=...)   # 按过滤条件查 track
    cli.place_tracks([...])               # 批量放置 track
    cli.delete_track(x, y, layer)         # 删最近的一条 track
    cli.close()                           # 收尾

🔴 本机实测的铁律（写死在代码里，别再踩）
------------------------------------------
1. **坐标量化 = 截断（floor），不是四舍五入**
     提交 13994.8288 -> 落盘 13994（不是 13995）
     提交 14060.3199 -> 落盘 14060
     提交 13720.8199 -> 落盘 13720
   => 验证时两种候选都要查，否则会把成功误报为失败。见 `quantize_mil()`。

2. **`placed` 回执不可信**，只是「提交成功」。必须另起一次读回验证。

3. **`pcb_place_tracks` 是纯追加、无幂等** => 重跑必产生重合线。
   落笔前先查目标位置是否已有同规格线（`find_duplicate()`）。

4. **删除回执里的 `distance_mils` 只是"命中距离"**，不代表删对了对象。
   删完必须按坐标过滤回读复核。

5. **AD 弹模态时脚本引擎会被堵死** => 桥接超时/无响应。
   用 Win32 侧工具（app_list_open_dialogs / app_press_dialog_button）清理，
   但**关掉模态会连带终止 StartMCPServer 脚本**，需用户重开轮询。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

# ------------------------------------------------------------------ 配置
# 0.8.1 才提供 pcb_get_copper（整板/选中几何）和多边形 pcb_place_region，
# 磁芯挖槽依赖这两个能力。
#
# 🔴 eda-agent 是**独立安装**的 Python 包（自带 .venv 或全局 pip），不在本产品
#    安装包里，换一台机器路径必然不同。所以这里**不写死路径**，改成按顺序找：
#    环境变量 → 上次解析缓存 → 配置文件 → 当前解释器 → 程序目录附近 → PATH。
#    找不到就抛出带安装指引的 BridgeError（2026-12-05 另一台设备踩过这个坑）。
EDA_AGENT_ARGS = ["-m", "eda_agent", "--headless"]
_AGENT_EXE_ARGS = ["--no-dashboard", "serve"]   # 直接跑 eda-agent.exe 时的参数
_PROBE_CODE = ("import eda_agent, sys; sys.stdout.write(getattr(eda_agent, "
               "'__version__', 'ok') or 'ok')")
_PROBE_TTL = 600.0
_PROBE_CACHE: dict = {}
_AGENT_CACHE: tuple = (0.0, None)      # (ts, (exe, args, source))
_AGENT_FAIL: tuple = (0.0, "")         # (ts, error) —— 失败也短暂缓存，别每 10s 重扫

_INSTALL_HINT = (
    "还没指定 eda-agent 的目录。它是**独立安装**的 MCP 服务端，不在本产品安装包里，\n"
    "也不会自动搜索（不同机器的安装位置不一样，猜错了会连到别人/旧版本的 Altium 上）。\n"
    "请任选一种，然后重开本程序或点「连接 Altium」：\n"
    "  A) 点标题栏右侧「指定 eda-agent」按钮，选中 eda-agent 仓库根目录\n"
    "     （目录里应有 .venv\\Scripts\\python.exe；没有就先 python -m venv .venv\n"
    "       再 .venv\\Scripts\\pip install -e . ）\n"
    "  B) 命令行：python doctor_eda_agent.py --set \"D:\\...\\eda-agent\"\n"
    "  C) 环境变量：setx EDA_AGENT_PYTHON \"D:\\...\\eda-agent\\.venv\\Scripts\\python.exe\"\n"
    "  D) altium_tools_config.json 里加 \"eda_agent_python\": \"...\\python.exe\"\n"
    "指定结果会记到 %LOCALAPPDATA%\\AltiumTools\\eda_agent_path.json，下次直接复用。"
)

# Windows: 不让子进程弹控制台窗口。eda-agent.exe 是控制台程序，从 pythonw.exe
# （无控制台）启动它时系统会自动新建控制台窗口。CREATE_NO_WINDOW 抑制该行为。
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_ALTIUM_EXE_NAMES = {"X2.EXE", "ALTIUMMS.EXE", "DXP.EXE"}
_PROC_CACHE_LOCK = threading.Lock()
_PROC_CACHE: tuple[float, dict] = (0.0, {})


def eda_workspace_dir() -> str:
    """解析 eda-agent 当前使用的 workspace 目录（与 eda_agent.config 一致）。"""
    env_ws = os.environ.get("EDA_AGENT_WORKSPACE", "").strip()
    if env_ws:
        return env_ws
    ptr_file = os.environ.get(
        "EDA_AGENT_POINTER_FILE",
        r"C:\ProgramData\eda-agent\workspace-path.txt",
    )
    try:
        if ptr_file and os.path.isfile(ptr_file):
            txt = open(ptr_file, "r", encoding="utf-8", errors="ignore").read().strip()
            if txt:
                return txt
    except OSError:
        pass
    userprofile = os.environ.get("USERPROFILE", "").strip()
    if userprofile:
        return os.path.join(userprofile, "EDA Agent", "workspace")
    return os.path.join(os.path.expanduser("~"), "EDA Agent", "workspace")


def _agent_cache_path() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "AltiumTools", "eda_agent_path.json")


def save_agent_cache(exe: str, source: str, folder: str = "") -> str:
    """记录用户指定/解析结果，下次直接复用（%LOCALAPPDATA%\\AltiumTools\\）。"""
    path = _agent_cache_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"exe": exe, "source": source, "folder": folder,
                       "ts": time.time()}, f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return path


def clear_agent_cache() -> None:
    global _AGENT_CACHE, _AGENT_FAIL
    _AGENT_CACHE = (0.0, None)
    _AGENT_FAIL = (0.0, "")
    try:
        os.remove(_agent_cache_path())
    except OSError:
        pass


def _is_agent_exe(path: str) -> bool:
    return os.path.basename(path).lower() in ("eda-agent.exe", "eda_agent.exe")


def _normalize_target(raw: str) -> tuple:
    """eda-agent.exe → 同目录 python.exe（统一用 -m eda_agent，参数更稳）。"""
    exe = (raw or "").strip().strip('"')
    if _is_agent_exe(exe):
        py = os.path.join(os.path.dirname(exe), "python.exe")
        if os.path.isfile(py):
            return py, list(EDA_AGENT_ARGS)
        return exe, list(_AGENT_EXE_ARGS)
    return exe, list(EDA_AGENT_ARGS)


def _probe_python(py: str) -> tuple:
    """(可用?, 版本号)。结果缓存 10 分钟。"""
    key = os.path.normcase(os.path.abspath(py))
    hit = _PROBE_CACHE.get(key)
    if hit and time.time() - hit[0] < _PROBE_TTL:
        return hit[1]
    ok, ver = False, ""
    try:
        r = subprocess.run([py, "-c", _PROBE_CODE], capture_output=True,
                           timeout=25.0, creationflags=_NO_WINDOW)
        if r.returncode == 0:
            ok = True
            ver = (r.stdout or b"").decode("utf-8", "ignore").strip()
    except Exception:  # noqa: BLE001
        ok = False
    _PROBE_CACHE[key] = (time.time(), (ok, ver))
    return ok, ver


def _version_tuple(ver: str) -> tuple:
    nums = []
    for part in (ver or "").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        nums.append(int(digits) if digits else 0)
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums[:3])


def _version_text(ver: str) -> str:
    return ".".join(str(x) for x in _version_tuple(ver)) if ver else "未知"


def _venv_pythons(root: str) -> list:
    """在指定目录里找 .venv / venv / Scripts 的 python.exe（不递归、不猜别的目录）。"""
    out = []
    for sub in (".venv", "venv", "env", ".env"):
        for name in ("python.exe", "pythonw.exe"):
            p = os.path.join(root, sub, "Scripts", name)
            if os.path.isfile(p):
                out.append(p)
    for name in ("python.exe", "pythonw.exe"):
        p = os.path.join(root, "Scripts", name)
        if os.path.isfile(p):
            out.append(p)
        p = os.path.join(root, name)
        if os.path.isfile(p):
            out.append(p)
    return out


def agent_target_from_folder(folder: str) -> tuple:
    """把用户指定的目录（或直接给的 python.exe / eda-agent.exe）解析成 (exe, args)。"""
    raw = (folder or "").strip().strip('"')
    if not raw:
        raise BridgeError("没有指定 eda-agent 目录。")
    if os.path.isfile(raw):
        return _normalize_target(raw)
    if not os.path.isdir(raw):
        raise BridgeError("指定的 eda-agent 目录不存在：%s" % raw)
    cands = _venv_pythons(raw)
    for name in ("eda-agent.exe", "eda_agent.exe"):
        p = os.path.join(raw, name)
        if os.path.isfile(p):
            cands.append(p)
    if not cands:
        raise BridgeError(
            "这个目录里没找到 eda-agent 的 Python：\n  %s\n"
            "请选中 eda-agent 仓库根目录（里面应有 .venv\\Scripts\\python.exe），"
            "或直接选 .venv\\Scripts\\python.exe / eda-agent.exe。" % raw)
    return _normalize_target(cands[0])


def set_agent_folder(folder: str) -> dict:
    """用户指定目录 → 校验能 import eda_agent → 写缓存 → 返回状态。"""
    global _AGENT_CACHE, _AGENT_FAIL
    exe, args = agent_target_from_folder(folder)
    if not _is_agent_exe(exe):
        ok, _ver = _probe_python(exe)
        if not ok:
            raise BridgeError(
                "这个 Python 里 import eda_agent 失败，不是 eda-agent 的环境：\n  %s\n"
                "请选中 eda-agent 仓库的 .venv\\Scripts\\python.exe"
                "（先在仓库里 .venv\\Scripts\\pip install -e .）。" % exe)
    src = "用户指定 %s" % (folder or exe)
    _AGENT_CACHE = (time.time(), (exe, args, src))
    _AGENT_FAIL = (0.0, "")
    save_agent_cache(exe, src, folder)
    return eda_agent_info()


def _candidate_targets():
    """只认**用户明确给出**的路径：环境变量 → 配置文件 → 上次指定的目录。

    刻意不做自动搜索（2026-12-05 定）：一台机器上可能同时有多份 eda-agent
    （本机就有 0.6.1 与 0.8.3），自动挑错了会连错版本。
    """
    for var in ("EDA_AGENT_PYTHON", "EDA_AGENT_EXE"):
        v = (os.environ.get(var) or "").strip()
        if v:
            yield v, "环境变量 %s" % var
    try:
        cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "altium_tools_config.json")
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        for k in ("eda_agent_python", "eda_agent_exe"):
            v = str(cfg.get(k) or "").strip()
            if v:
                yield v, "altium_tools_config.json:%s" % k
    except Exception:  # noqa: BLE001
        pass
    try:
        with open(_agent_cache_path(), "r", encoding="utf-8") as f:
            d = json.load(f)
        v = (d.get("exe") or "").strip()
        if v:
            yield v, str(d.get("source") or "上次指定的目录")
    except Exception:  # noqa: BLE001
        pass


def eda_agent_target(refresh: bool = False) -> tuple:
    """返回 (可执行文件, 参数, 来源)。没有用户指定的目录就抛 BridgeError（带指引）。"""
    global _AGENT_CACHE, _AGENT_FAIL
    ts, cached = _AGENT_CACHE
    if not refresh and cached and time.time() - ts < 5.0 and os.path.isfile(cached[0]):
        return cached
    if not refresh and _AGENT_FAIL[1] and time.time() - _AGENT_FAIL[0] < 5.0:
        raise BridgeError(_AGENT_FAIL[1])
    for raw, src in _candidate_targets():
        exe, args = _normalize_target(raw)
        if not os.path.isfile(exe):
            continue
        if _is_agent_exe(exe) or _probe_python(exe)[0]:
            _AGENT_CACHE = (time.time(), (exe, args, src))
            _AGENT_FAIL = (0.0, "")
            return exe, args, src
    _AGENT_FAIL = (time.time(), _INSTALL_HINT)
    raise BridgeError(_INSTALL_HINT)


def eda_agent_exe(refresh: bool = False) -> str:
    return eda_agent_target(refresh)[0]


def eda_agent_info() -> dict:
    """给 /api/bridge/status 用：不抛异常，只报告能不能用。"""
    try:
        exe, args, src = eda_agent_target()
        ver = ""
        if not _is_agent_exe(exe):
            _ok, ver = _probe_python(exe)
        return {"ok": True, "exe": exe, "args": list(args), "source": src,
                "version": _version_text(ver),
                "too_old": bool(ver) and _version_tuple(ver) < (0, 8, 1),
                "error": ""}
    except BridgeError as e:
        return {"ok": False, "exe": "", "args": [], "source": "", "version": "",
                "too_old": False, "error": str(e)}


def _win_process_create_time(pid: int) -> float:
    """读取指定 PID 的创建时间（Unix 秒），失败返回 0.0。"""
    if os.name != "nt" or pid <= 0:
        return 0.0
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        hproc = k32.OpenProcess(0x1000, False, int(pid))
        if not hproc:
            return 0.0
        try:
            class _FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", wintypes.DWORD),
                            ("dwHighDateTime", wintypes.DWORD)]
            ct, et, kt, ut = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
            if not k32.GetProcessTimes(
                hproc,
                ctypes.byref(ct), ctypes.byref(et),
                ctypes.byref(kt), ctypes.byref(ut),
            ):
                return 0.0
            ft = (ct.dwHighDateTime << 32) | ct.dwLowDateTime
            return (ft - 116444736000000000) / 1e7
        finally:
            k32.CloseHandle(hproc)
    except Exception:  # noqa: BLE001
        return 0.0


def altium_process_info(max_age: float = 1.0) -> dict:
    """用 Win32 Toolhelp 快照检测 Altium Designer 进程（< 1ms，零外部依赖）。"""
    global _PROC_CACHE
    now = time.time()
    if max_age > 0:
        with _PROC_CACHE_LOCK:
            ts, cached = _PROC_CACHE
            if cached and (now - ts) <= max_age:
                return dict(cached)

    pids: list[int] = []
    starts: list[float] = []
    if os.name == "nt":
        try:
            class _PROCESSENTRY32W(ctypes.Structure):
                _fields_ = [
                    ("dwSize", wintypes.DWORD),
                    ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                    ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260),
                ]
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
            k32.Process32FirstW.restype = wintypes.BOOL
            k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
            k32.Process32NextW.restype = wintypes.BOOL
            k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)
            if snap and snap != wintypes.HANDLE(-1).value:
                try:
                    pe = _PROCESSENTRY32W()
                    pe.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
                    ok = k32.Process32FirstW(snap, ctypes.byref(pe))
                    while ok:
                        if str(pe.szExeFile).upper() in _ALTIUM_EXE_NAMES:
                            pid = int(pe.th32ProcessID)
                            pids.append(pid)
                            st = _win_process_create_time(pid)
                            if st > 0:
                                starts.append(st)
                        ok = k32.Process32NextW(snap, ctypes.byref(pe))
                finally:
                    k32.CloseHandle(snap)
        except Exception:  # noqa: BLE001
            pass

    info = {
        "running": bool(pids),
        "pids": pids,
        "earliest_start": min(starts) if starts else 0.0,
        "latest_start": max(starts) if starts else 0.0,
    }
    with _PROC_CACHE_LOCK:
        _PROC_CACHE = (time.time(), dict(info))
    return info


def workspace_agent_state(altium_latest_start: float = 0.0) -> dict:
    """读取 workspace 下的 wake.ready / keepalive.stamp / activity.log 状态（< 1ms）。"""
    ws = eda_workspace_dir()
    wake_path = os.path.join(ws, "wake.ready")
    ka_path = os.path.join(ws, "keepalive.stamp")
    log_path = os.path.join(ws, "activity.log")

    wake_ready = False
    wake_mtime = 0.0
    try:
        if os.path.isfile(wake_path):
            wake_ready = True
            wake_mtime = os.path.getmtime(wake_path)
    except OSError:
        pass

    ka_mtime = 0.0
    try:
        if os.path.isfile(ka_path):
            ka_mtime = os.path.getmtime(ka_path)
    except OSError:
        pass

    last_event = ""
    try:
        if os.path.isfile(log_path):
            size = os.path.getsize(log_path)
            with open(log_path, "rb") as f:
                if size > 8192:
                    f.seek(size - 8192)
                tail = f.read().decode("utf-8", errors="ignore")
            pos_start = tail.rfind("_session_start")
            pos_end = tail.rfind("_session_end")
            if pos_start > pos_end:
                last_event = "start"
            elif pos_end > pos_start:
                last_event = "end"
    except OSError:
        pass

    wake_fresh = bool(
        wake_ready and (altium_latest_start <= 0.0 or wake_mtime >= altium_latest_start - 5.0)
    )
    return {
        "workspace": ws,
        "wake_ready": wake_ready,
        "wake_mtime": wake_mtime,
        "wake_fresh_for_altium": wake_fresh,
        "keepalive_mtime": ka_mtime,
        "last_session_event": last_event,
    }


_LAUNCH_HELPER_SCRIPT = r"""
import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path

timeout = float(sys.argv[1]) if len(sys.argv) > 1 else 25.0
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

def out(payload):
    print(json.dumps(payload, ensure_ascii=False))
    sys.exit(0)

try:
    from eda_agent.bridge import get_bridge
    from eda_agent.bridge.process_manager import AltiumProcessManager
    from eda_agent.bridge.script_crash import clear_error_boxes
    from eda_agent.cli import (
        cmd_install_scripts,
        get_default_scripts_dest,
        registered_script_projects,
        relaunch_command,
    )
    from eda_agent.config import get_config, write_workspace_pointer
    from eda_agent.ui import dialog_report, windows
except Exception as e:
    out({"ok": False, "code": "import_error", "error": f"无法加载 eda_agent 模块: {e}"})

def quick_ping(wait_s=1.2):
    try:
        res = get_bridge().send_command("application.ping", timeout=wait_s)
        if isinstance(res, dict):
            return res
        if res == "pong":
            return {"pong": True, "script_version": ""}
    except Exception:
        return None
    return None

selection = AltiumProcessManager().select_altium_process()
if selection.process is None:
    if selection.candidates:
        out({
            "ok": False,
            "code": "altium_ambiguous",
            "error": "检测到多个 Altium Designer 实例，无法确定目标窗口；请关闭多余实例或在目标 Altium 中手动运行 StartMCPServer。",
        })
    out({
        "ok": False,
        "code": "altium_not_running",
        "error": "未检测到运行中的 Altium Designer，请先启动 Altium Designer 后再点击连接。",
    })

pid = selection.process.pid
exe = selection.process.exe_path
if not exe or not Path(exe).is_file():
    out({"ok": False, "code": "no_exe", "error": f"无法获取 Altium 可执行文件路径（PID {pid}）。"})

ping = quick_ping(1.5)
if ping is not None:
    out({"ok": True, "launched": False, "pid": pid, "ping": ping})

project = None
try:
    for reg in registered_script_projects() or []:
        p = Path(str(reg.get("path") or ""))
        if p.is_file():
            project = p
            break
except Exception:
    pass
if project is None:
    project = get_default_scripts_dest() / "Altium_API.PrjScr"
if not project.is_file():
    try:
        cmd_install_scripts(force=True)
    except Exception:
        pass
if not project.is_file():
    out({"ok": False, "code": "no_script", "error": f"未找到 EDA Agent 脚本工程：{project}，请先执行 eda-agent install-scripts。"})

workspace = Path(get_config().workspace_dir)
workspace.mkdir(parents=True, exist_ok=True)
try:
    write_workspace_pointer(workspace)
except Exception:
    pass

try:
    clear_error_boxes(pid)
except Exception:
    pass

try:
    if windows.available():
        rep = dialog_report.report(pid)
        if rep.get("blocked"):
            summary = rep.get("summary") or "未知弹窗"
            out({
                "ok": False,
                "code": "modal_blocked",
                "error": f"Altium 当前有模态弹窗阻塞（{summary}），请先在 Altium 中关闭弹窗后再点击连接。",
            })
except Exception:
    pass

stop_file = workspace / "stop"
try:
    if stop_file.exists():
        stop_file.unlink()
except OSError:
    pass

try:
    subprocess.Popen(
        [exe, "-REditScript:Stop"],
        close_fds=True,
        creationflags=NO_WINDOW,
    ).wait(timeout=8)
except Exception:
    pass

cmd = relaunch_command(exe, str(project))
frames = []
try:
    if windows.available():
        frames = windows.visible_main_frames(pid)
except Exception:
    frames = []

launcher = None
try:
    launcher = subprocess.Popen(cmd, close_fds=True)
except OSError as e:
    if getattr(e, "winerror", None) == 740 and os.name == "nt":
        arg = cmd[1] if len(cmd) > 1 else ""
        rc = ctypes.windll.shell32.ShellExecuteW(None, "open", exe, arg, None, 1)
        if rc <= 32:
            out({"ok": False, "code": "elevation_failed", "error": f"拉起 Altium 脚本失败（ShellExecuteW={rc}），请以与 Altium 相同的权限运行本工具。"})
    else:
        out({"ok": False, "code": "spawn_failed", "error": f"执行 Altium 脚本命令失败：{e}"})

deadline = time.monotonic() + max(5.0, timeout)
blocked_since = None
while time.monotonic() < deadline:
    if frames:
        try:
            windows.show_if_hidden(frames)
        except Exception:
            pass
    ping = quick_ping(1.2)
    if ping is not None:
        if launcher is not None:
            try:
                launcher.wait(timeout=1.0)
            except Exception:
                pass
        if frames:
            try:
                windows.show_if_hidden(frames)
            except Exception:
                pass
        out({"ok": True, "launched": True, "pid": pid, "ping": ping})
    try:
        found = clear_error_boxes(pid)
        blocking = found.get("blocking") or ""
        if not blocking:
            blocked_since = None
        elif blocked_since is None:
            blocked_since = time.monotonic()
        elif time.monotonic() - blocked_since > 4.0:
            out({
                "ok": False,
                "code": "modal_blocked",
                "error": f"拉起 EDA Agent 时被 Altium 弹窗阻塞（{blocking}），请先处理弹窗后再重试。",
            })
    except Exception:
        pass
    time.sleep(0.3)

out({
    "ok": False,
    "code": "launch_timeout",
    "error": f"已向 Altium 发送拉起指令，但在 {timeout:.0f}s 内未收到 EDA Agent 响应。请检查 Altium 是否有弹窗，或手动运行 Altium_API > Dispatcher.pas > StartMCPServer。",
})
"""


def launch_eda_agent(timeout: float = 25.0) -> dict:
    """在运行中的 Altium Designer 中自动拉起 EDA Agent (StartMCPServer) 并等待真实 ping 响应。"""
    try:
        agent_exe = eda_agent_exe()
    except BridgeError as e:
        return {"ok": False, "code": "no_python", "error": str(e)}
    t0 = time.time()
    ts0 = time.strftime("%H:%M:%S")
    try:
        proc = subprocess.run(
            [agent_exe, "-X", "utf8", "-c", _LAUNCH_HELPER_SCRIPT, str(timeout)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(15.0, float(timeout) + 20.0),
            creationflags=_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        _log_call(f"{ts0} START launch_eda_agent\n{time.strftime('%H:%M:%S')} FAIL launch_eda_agent {time.time() - t0:.1f}s timeout\n")
        return {"ok": False, "code": "helper_timeout", "error": "拉起 EDA Agent 辅助进程超时，请检查 Altium 状态。"}
    except Exception as e:  # noqa: BLE001
        _log_call(f"{ts0} START launch_eda_agent\n{time.strftime('%H:%M:%S')} FAIL launch_eda_agent {time.time() - t0:.1f}s {e}\n")
        return {"ok": False, "code": "helper_error", "error": f"调用拉起程序失败：{e}"}

    raw = (proc.stdout or "").strip()
    data: dict = {}
    for line in reversed(raw.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
    if not data:
        err = (proc.stderr or raw or f"exit={proc.returncode}").strip()[:400]
        data = {"ok": False, "code": "invalid_output", "error": f"拉起 EDA Agent 返回异常：{err}"}

    status_tag = "DONE" if data.get("ok") else "FAIL"
    _log_call(
        f"{ts0} START launch_eda_agent\n"
        f"{time.strftime('%H:%M:%S')} {status_tag} launch_eda_agent {time.time() - t0:.1f}s "
        f"{'launched=' + str(data.get('launched')) if data.get('ok') else data.get('error', '')}\n"
    )
    return data

_LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bridge_calls.log")
_LOG_LOCK = threading.Lock()


def _log_call(line: str) -> None:
    try:
        with _LOG_LOCK, open(_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:  # noqa: BLE001
        pass


class BridgeError(RuntimeError):
    """桥接调用失败（工具报错 / 返回异常）。"""


class BridgeTimeout(RuntimeError):
    """桥接无响应 —— 通常是 AD 弹了模态，或轮询循环已停。"""

    HINT = (
        "AD 可能弹了模态对话框，或 MCP 轮询循环已停止。处理办法：\n"
        "  1) 用 app_list_open_dialogs 查看并关闭对话框；\n"
        "  2) 在 AD 里重开轮询：File > Run Script... > Altium_API >\n"
        "     Dispatcher.pas > StartMCPServer > Run"
    )


def quantize_mil(v: float) -> int:
    """把浮点 mil 量化成桥接实际会写入的整数。

    🔴 实测为**截断**而非四舍五入：13994.8288 -> 13994。
    """
    return int(v)


def quantize_candidates(v: float) -> list[int]:
    """量化候选值（截断优先，再给四舍五入值），用于读回验证时避免误判。"""
    out: list[int] = []
    for c in (int(v), int(round(v))):
        if c not in out:
            out.append(c)
    return out


# ------------------------------------------------------------------ MCP 客户端
class MCPClient:
    """极简 MCP stdio 客户端（JSON-RPC 2.0）。"""

    def __init__(self, exe: str | None = None, args: list[str] | None = None,
                 timeout: float = 60.0):
        if not exe or args is None:
            _exe, _args, _src = eda_agent_target()
            exe = exe or _exe
            if args is None:
                args = _args
        if not os.path.isfile(exe):
            raise BridgeError("找不到 MCP 可执行文件: %s\n%s" % (exe, _INSTALL_HINT))
        self.timeout = timeout
        self._id = 0
        self._lock = threading.Lock()
        self.proc = subprocess.Popen(
            [exe, *(args if args is not None else EDA_AGENT_ARGS)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
            bufsize=1,
            # 🔴 eda-agent.exe 是**控制台程序**。从无控制台的 GUI
            # （pythonw.exe）启动它时，Windows 会给子进程**新建一个控制台窗口**
            # —— 表现为"一点「读取选中对象」就弹黑框"。
            # CREATE_NO_WINDOW 让它静默运行（std 流已经全是 PIPE，不需要控制台）。
            creationflags=_NO_WINDOW,
        )
        self._handshake()

    def is_alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def is_busy(self) -> bool:
        return self._lock.locked()

    # -- 底层 ---------------------------------------------------------
    def _send(self, obj: dict) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def _read_reply(self, want_id: int) -> dict:
        assert self.proc.stdout is not None
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            line = self.proc.stdout.readline()
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == want_id:
                return msg
        raise BridgeTimeout(f"no reply for id={want_id} within {self.timeout}s")

    def call(self, method: str, params: dict | None = None):
        with self._lock:
            self._id += 1
            mid = self._id
            self._send({"jsonrpc": "2.0", "id": mid, "method": method,
                        "params": params or {}})
            reply = self._read_reply(mid)
        if "error" in reply:
            raise BridgeError(f"{method} failed: {reply['error']}")
        return reply.get("result")

    def notify(self, method: str, params: dict | None = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def _handshake(self) -> None:
        self.call("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "altium_gui", "version": "1.0"},
        })
        self.notify("notifications/initialized")

    # -- 工具调用 -----------------------------------------------------
    def tool(self, name: str, arguments: dict) -> dict:
        """调用一个 MCP 工具，并把 text content 解析成 dict 返回。"""
        t0 = time.time()
        ts0 = time.strftime("%H:%M:%S")
        items = arguments.get("items") if isinstance(arguments, dict) else None
        tag = f"{name}[x{len(items)}]" if isinstance(items, list) else name
        try:
            res = self.call("tools/call", {"name": name, "arguments": arguments})
        except Exception as exc:  # noqa: BLE001
            _log_call(
                f"{ts0} START {tag}\n"
                f"{time.strftime('%H:%M:%S')} FAIL {tag} {time.time() - t0:.1f}s {exc}\n"
            )
            raise
        _log_call(
            f"{ts0} START {tag}\n"
            f"{time.strftime('%H:%M:%S')} DONE {tag} {time.time() - t0:.1f}s\n"
        )
        parts: list[str] = []
        if isinstance(res, dict):
            for item in res.get("content", []):
                if item.get("type") == "text":
                    parts.append(item.get("text", ""))
        blob = "\n".join(parts).strip()
        if not blob:
            return {}
        try:
            return json.loads(blob)
        except json.JSONDecodeError:
            return {"_raw": blob}

    def close(self) -> None:
        try:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass


# ------------------------------------------------------------------ 数据模型
@dataclass
class Track:
    layer: str
    x1: float
    y1: float
    x2: float
    y2: float
    width: float = 0.0
    object_id: str = ""

    @property
    def is_vertical(self) -> bool:
        return abs(self.x1 - self.x2) < 1e-6

    @property
    def is_horizontal(self) -> bool:
        return abs(self.y1 - self.y2) < 1e-6

    def as_row(self) -> str:
        d = "竖直" if self.is_vertical else ("水平" if self.is_horizontal else "斜线")
        ln = ((self.x2 - self.x1) ** 2 + (self.y2 - self.y1) ** 2) ** 0.5
        return (f"{self.layer:<12} {d}  "
                f"({self.x1:g}, {self.y1:g}) -> ({self.x2:g}, {self.y2:g})  "
                f"长 {ln:.2f} mil  宽 {self.width:g}")


# ------------------------------------------------------------------ 桥接封装
class AltiumBridge:
    """面向本项目的桥接封装：把常用操作 + 批量优化 + 本机铁律打包。"""

    def __init__(self, exe: str | None = None, timeout: float = 60.0):
        self._mcp = MCPClient(exe, timeout=timeout)
        self._doc_cache: tuple[float, dict] = (0.0, {})
        self._claimed: dict[str, float] = {}
        self._cache_lock = threading.Lock()

    # -- 生命周期 -----------------------------------------------------
    def is_alive(self) -> bool:
        return self._mcp.is_alive()

    def is_busy(self) -> bool:
        return self._mcp.is_busy()

    def ping(self) -> dict | None:
        """向 Altium 内的 EDA Agent 发送真实 app_ping，确认轮询循环正在响应。"""
        try:
            res = self._mcp.tool("app_ping", {}) or {}
        except Exception:  # noqa: BLE001
            return None
        if isinstance(res, dict) and res.get("success") is True:
            return res
        return None

    def attach(self) -> dict:
        """附加到 Altium 并启动 eda-agent 内部 keepalive 心跳线程。"""
        try:
            return self._mcp.tool("app_attach", {}) or {}
        except Exception:  # noqa: BLE001
            return {}

    def close(self) -> None:
        self._mcp.close()

    def __enter__(self) -> "AltiumBridge":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- 通用透传与批量通道 -------------------------------------------
    def tool(self, name: str, arguments: dict | None = None) -> dict:
        """直接调用任意 eda-agent 工具（本文件没包成语义方法的那些）。"""
        return self._mcp.tool(name, arguments or {})

    def tool_items(self, name: str, items: list[dict],
                   shared: dict | None = None,
                   chunk_size: int = 200) -> list[dict]:
        """批量调用支持 `items=[...]` 的 eda-agent 工具（单事务 ProcessBulk）。

        - `len(items) == 0` -> `[]`
        - `len(items) == 1` -> 直接走单条调用，免去批量包装开销
        - `len(items) > 1`  -> 按 `chunk_size`（<=200）分批提交；若某批因中间某项
          报错导致后续项返回 `skipped=True`，自动从首个被跳过的索引续跑，确保
          所有合法项都被执行且结果顺序与输入一一对应。
        """
        if not items:
            return []
        base = dict(shared or {})
        if len(items) == 1:
            r = self.tool(name, {**base, **items[0]})
            return [r if isinstance(r, dict) else {"_raw": r}]

        step = max(1, min(int(chunk_size or 200), 200))
        out: list[dict] = []
        idx = 0
        n = len(items)
        while idx < n:
            sub = items[idx:idx + step]
            if len(sub) == 1:
                r = self.tool(name, {**base, **sub[0]})
                out.append(r if isinstance(r, dict) else {"_raw": r})
                idx += 1
                continue
            reply = self.tool(name, {**base, "items": sub}) or {}
            got = reply.get("items")
            if not isinstance(got, list) or not got:
                for one in sub:
                    r = self.tool(name, {**base, **one})
                    out.append(r if isinstance(r, dict) else {"_raw": r})
                idx += len(sub)
                continue
            first_skipped = None
            for k, item_res in enumerate(got):
                if isinstance(item_res, dict) and item_res.get("skipped") is True:
                    first_skipped = k
                    break
            if first_skipped is not None and first_skipped > 0:
                out.extend(
                    x if isinstance(x, dict) else {"_raw": x}
                    for x in got[:first_skipped]
                )
                idx += first_skipped
            else:
                out.extend(x if isinstance(x, dict) else {"_raw": x} for x in got)
                idx += len(got) if len(got) <= len(sub) else len(sub)
        return out

    def batch_modify(self, ops: list[dict], chunk_size: int = 200) -> list[dict]:
        """批量执行 `obj_modify(items=[...])`，返回逐项结果列表（含 `matched`）。"""
        if not ops:
            return []
        step = max(1, min(int(chunk_size or 200), 200))
        out: list[dict] = []
        for start in range(0, len(ops), step):
            sub = ops[start:start + step]
            r = self.tool("obj_modify", {"items": sub}) or {}
            results = r.get("results")
            if isinstance(results, list) and len(results) == len(sub):
                out.extend(x if isinstance(x, dict) else {} for x in results)
            elif r.get("error") or r.get("ok") is False or r.get("_raw"):
                err = str(r.get("error") or r.get("reason") or r.get("_raw") or r)
                out.extend({"success": False, "matched": 0, "error": err} for _ in sub)
            else:
                got = list(results or [])
                while len(got) < len(sub):
                    got.append({"matched": 0})
                out.extend(x if isinstance(x, dict) else {} for x in got[:len(sub)])
        return out

    def batch_delete(self, ops: list[dict], chunk_size: int = 200) -> list[dict]:
        """批量执行 `obj_delete(items=[...])`，返回逐项结果列表（含 `deleted`）。"""
        if not ops:
            return []
        step = max(1, min(int(chunk_size or 200), 200))
        out: list[dict] = []
        for start in range(0, len(ops), step):
            sub = ops[start:start + step]
            r = self.tool("obj_delete", {"items": sub}) or {}
            if r.get("_raw") or r.get("error") or r.get("ok") is False:
                raise BridgeError(
                    str(r.get("_raw") or r.get("error") or r.get("reason") or r)
                )
            results = r.get("results") or []
            for k in range(len(sub)):
                item = results[k] if k < len(results) and isinstance(results[k], dict) else {}
                out.append(item)
        return out

    def read_copper_all(self, kinds: str, layer: str = "",
                        selected: bool = False,
                        page_size: int = 10000) -> tuple[list[dict], float]:
        """按大页读取 `pcb_get_copper` 并自动翻页直到底，避免 1500 默认分页重扫整板。"""
        items: list[dict] = []
        offset = 0
        per = 10000.0
        step = max(500, int(page_size or 10000))
        while True:
            args: dict = {"kinds": kinds, "offset": offset, "limit": step}
            if layer:
                args["layer"] = layer
            if selected:
                args["selected"] = True
            r = self.tool("pcb_get_copper", args) or {}
            if not isinstance(r, dict):
                break
            per = float(r.get("coord_per_mil") or per)
            page = r.get("copper") or []
            items.extend(page)
            offset += len(page)
            if not page or not r.get("more"):
                break
        return items, per

    # -- 文档与会话占用缓存 -------------------------------------------
    def layer_stackup(self) -> dict:
        """读当前 PCB 的真实叠层：按 order 排列的各层（含层名与铜厚）。"""
        return self._mcp.tool("pcb_get_layer_stackup", {})

    def active_document(self, max_age: float = 0.0) -> dict:
        now = time.time()
        if max_age > 0:
            with self._cache_lock:
                ts, cached = self._doc_cache
                if cached and (now - ts) <= max_age:
                    return dict(cached)
        doc = self._mcp.tool("app_get_active_document", {}) or {}
        if isinstance(doc, dict) and doc.get("file_path"):
            with self._cache_lock:
                self._doc_cache = (time.time(), dict(doc))
        return doc

    def claim_document(self, file_path: str, max_claim_age: float = 20.0) -> None:
        """占用指定文档；若本桥接会话刚占用过同一路径则跳过重复 IPC。"""
        norm = os.path.normcase(os.path.abspath(file_path)) if file_path else ""
        if not norm:
            return
        now = time.time()
        with self._cache_lock:
            last = self._claimed.get(norm, 0.0)
            if (now - last) <= max_claim_age:
                return
        try:
            self._mcp.tool("app_claim_document", {"file_path": file_path})
            with self._cache_lock:
                self._claimed[norm] = time.time()
        except Exception:  # noqa: BLE001
            pass

    def ensure_active_claimed(self, max_doc_age: float = 1.5,
                              max_claim_age: float = 20.0) -> dict:
        """获取当前活动文档并确保写权限已被本会话接管（合并高频重复调用）。"""
        doc = self.active_document(max_age=max_doc_age)
        path = str((doc or {}).get("file_path") or "")
        if path:
            self.claim_document(path, max_claim_age=max_claim_age)
        return doc

    # -- 选中 ---------------------------------------------------------
    def selected_objects(self, properties: str = "ObjectId,Layer,X1,Y1,X2,Y2,Width") -> list[dict]:
        return self._mcp.tool("pcb_get_selected_objects",
                              {"properties": properties}).get("objects", [])

    def selected_tracks(self) -> list[Track]:
        return [_to_track(o) for o in self.selected_objects()]

    def deselect_all(self) -> dict:
        return self._mcp.tool("obj_deselect_all", {})

    def select_tracks(self, filter_: str) -> dict:
        """按过滤条件选中 track。⚠️ 选择是**累加**的（不会替换）。"""
        return self._mcp.tool("obj_select",
                              {"object_type": "eTrackObject", "filter": filter_})

    # -- 查询 ---------------------------------------------------------
    def query_tracks(self, layer: str | None = None, x1: float | None = None,
                     y1: float | None = None, limit: int = 0) -> list[Track]:
        conds = []
        if layer:
            conds.append(f"Layer={layer}")
        if x1 is not None:
            conds.append(f"X1={quantize_mil(x1)}")
        if y1 is not None:
            conds.append(f"Y1={quantize_mil(y1)}")
        return [_to_track(o) for o in self._mcp.tool("obj_query", {
            "object_type": "eTrackObject",
            "properties": "ObjectId,Layer,X1,Y1,X2,Y2,Width",
            "scope": "active_doc",
            "filter": "|".join(conds),
            "limit": limit,
        }).get("objects", [])]

    def layer_tracks(self, layer: str, limit: int = 10000) -> list[Track]:
        """Read all tracks on one layer in a single bulk call (fast)."""
        r = self._mcp.tool("pcb_get_copper", {
            "kinds": "track", "layer": layer, "limit": limit,
        }) or {}
        per = float(r.get("coord_per_mil") or 10000.0)
        out: list[Track] = []
        for it in (r.get("copper") or []):
            v = it.get("v") or []
            if len(v) < 4:
                continue
            out.append(Track(
                layer=str(it.get("layer") or layer),
                x1=v[0] / per, y1=v[1] / per,
                x2=v[2] / per, y2=v[3] / per,
                width=(v[4] / per) if len(v) > 4 else 0.0,
            ))
        return out

    def _fast_axis_tracks(self, layer: str, x1: float | None = None,
                          y1: float | None = None) -> list[Track] | None:
        """优先用单次 `pcb_get_copper(kinds='track', layer=...)` 过滤轴向线段。

        `obj_query(eTrackObject, X1=...)` 无索引，会反射扫描全板几万条 track（2~6s）；
        `pcb_get_copper` 走原生层索引仅需 ~0.2s。若该层超单页上限则返回 None 回退。
        """
        r = self._mcp.tool("pcb_get_copper", {
            "kinds": "track", "layer": layer, "limit": 12000,
        }) or {}
        if r.get("_raw") or r.get("error") or r.get("more"):
            return None
        per = float(r.get("coord_per_mil") or 10000.0)
        hits: list[Track] = []
        for it in (r.get("copper") or []):
            v = it.get("v") or []
            if len(v) < 4:
                continue
            tx1, ty1, tx2, ty2 = v[0] / per, v[1] / per, v[2] / per, v[3] / per
            if x1 is not None and not (abs(tx1 - x1) <= 0.002 and abs(tx2 - x1) <= 0.002):
                continue
            if y1 is not None and not (abs(ty1 - y1) <= 0.002 and abs(ty2 - y1) <= 0.002):
                continue
            hits.append(Track(
                layer=str(it.get("layer") or layer),
                x1=tx1, y1=ty1, x2=tx2, y2=ty2,
                width=(v[4] / per) if len(v) > 4 else 0.0,
            ))
        return hits

    def query_tracks_exact(self, layer: str, x1: float | None = None,
                           y1: float | None = None, limit: int = 50) -> list[Track]:
        """Query tracks by exact decimal coordinate (fast copper read first)."""
        if x1 is not None or y1 is not None:
            fast = self._fast_axis_tracks(layer, x1=x1, y1=y1)
            if fast is not None:
                return fast[:limit] if limit > 0 else fast

        def c(v: float) -> str:
            return ("%.6f" % float(v)).rstrip("0").rstrip(".")

        conds = [f"Layer={layer}"]
        if x1 is not None:
            conds.append(f"X1={c(x1)}")
        if y1 is not None:
            conds.append(f"Y1={c(y1)}")
        return [_to_track(o) for o in self._mcp.tool("obj_query", {
            "object_type": "eTrackObject",
            "properties": "ObjectId,Layer,X1,Y1,X2,Y2,Width",
            "scope": "active_doc",
            "filter": "|".join(conds),
            "limit": limit,
        }).get("objects", [])]

    # -- 写入 ---------------------------------------------------------
    def place_tracks(self, tracks: list[dict]) -> dict:
        return self._mcp.tool("pcb_place_tracks", {"tracks": tracks})

    def place_vline(self, x: float, y1: float, y2: float,
                    layer: str, width: float = 4.0) -> dict:
        return self.place_tracks([{
            "x1": x, "y1": y1, "x2": x, "y2": y2,
            "width": width, "layer": layer,
        }])

    def place_hline(self, y: float, x1: float, x2: float,
                    layer: str, width: float = 4.0) -> dict:
        """水平线：Y 固定，X 从 x1 到 x2。"""
        return self.place_tracks([{
            "x1": x1, "y1": y, "x2": x2, "y2": y,
            "width": width, "layer": layer,
        }])

    def find_duplicate_h(self, y: float, x1: float, x2: float,
                         layer: str) -> list[Track]:
        """Check an existing horizontal line at the exact decimal Y."""
        hits = []
        lo, hi = min(x1, x2), max(x1, x2)
        for t in self.query_tracks_exact(layer, y1=y):
            if (abs(min(t.x1, t.x2) - lo) <= 0.01
                    and abs(max(t.x1, t.x2) - hi) <= 0.01):
                hits.append(t)
        return hits

    def verify_hline(self, y: float, x1: float, x2: float,
                     layer: str) -> tuple[Track | None, list[Track]]:
        """Verify by the exact decimal coordinate sent to Altium."""
        found: Track | None = None
        hits: list[Track] = []
        lo, hi = min(x1, x2), max(x1, x2)
        for _attempt in range(3):
            hits = self.query_tracks_exact(layer, y1=y)
            for t in hits:
                if (abs(min(t.x1, t.x2) - lo) <= 0.01
                        and abs(max(t.x1, t.x2) - hi) <= 0.01):
                    found = t
                    break
            if found:
                break
            time.sleep(0.08)
        return found, hits

    def delete_track(self, x: float, y: float, layer: str) -> dict:
        return self._mcp.tool("pcb_delete_object", {
            "x": quantize_mil(x), "y": quantize_mil(y),
            "layer": layer, "object_type": "track",
        })

    # -- 验证（关键） -------------------------------------------------
    def find_duplicate(self, x: float, y1: float, y2: float,
                       layer: str) -> list[Track]:
        """Check an existing vertical line at the exact decimal X."""
        hits = []
        lo, hi = min(y1, y2), max(y1, y2)
        for t in self.query_tracks_exact(layer, x1=x):
            if (abs(min(t.y1, t.y2) - lo) <= 0.01
                    and abs(max(t.y1, t.y2) - hi) <= 0.01):
                hits.append(t)
        return hits

    def verify_vline(self, x: float, y1: float, y2: float,
                     layer: str) -> tuple[Track | None, list[Track]]:
        """Verify by the exact decimal coordinate sent to Altium."""
        found: Track | None = None
        hits: list[Track] = []
        lo, hi = min(y1, y2), max(y1, y2)
        for _attempt in range(3):
            hits = self.query_tracks_exact(layer, x1=x)
            for t in hits:
                if (abs(min(t.y1, t.y2) - lo) <= 0.01
                        and abs(max(t.y1, t.y2) - hi) <= 0.01):
                    found = t
                    break
            if found:
                break
            time.sleep(0.08)
        return found, hits


def _to_track(o: dict) -> Track:
    def f(k, d=0.0):
        v = o.get(k, "")
        try:
            return float(v)
        except (TypeError, ValueError):
            return d
    return Track(
        layer=str(o.get("Layer", "")),
        x1=f("X1"), y1=f("Y1"), x2=f("X2"), y2=f("Y2"),
        width=f("Width"), object_id=str(o.get("ObjectId", "")),
    )


# ------------------------------------------------------------------ 几何
def midpoint_of_two_horizontals(tracks: list[Track]) -> float:
    """两条水平线的 Y 中点；不满足条件时抛 ValueError（消息可直接显示给用户）。"""
    if len(tracks) != 2:
        raise ValueError(f"需要恰好选中 2 条线，当前选中 {len(tracks)} 个对象。")
    for t in tracks:
        if not t.is_horizontal:
            raise ValueError(
                f"选中对象不是水平线：({t.x1:g}, {t.y1:g}) -> ({t.x2:g}, {t.y2:g})")
    layers = {t.layer for t in tracks}
    if len(layers) != 1:
        raise ValueError(f"两条线不在同一层：{sorted(layers)}")
    if abs(tracks[0].y1 - tracks[1].y1) < 1e-9:
        raise ValueError(f"两条线 Y 相同（{tracks[0].y1:g}），无法取中点。")
    return (tracks[0].y1 + tracks[1].y1) / 2.0


def midpoint_of_two_verticals(tracks: list[Track]) -> float:
    """两条竖线的 X 中点；不满足条件时抛 ValueError（消息可直接显示给用户）。"""
    if len(tracks) != 2:
        raise ValueError(f"需要恰好选中 2 条线，当前选中 {len(tracks)} 个对象。")
    for t in tracks:
        if not t.is_vertical:
            raise ValueError(
                f"选中对象不是竖直线：({t.x1:g}, {t.y1:g}) -> ({t.x2:g}, {t.y2:g})")
    layers = {t.layer for t in tracks}
    if len(layers) != 1:
        raise ValueError(f"两条线不在同一层：{sorted(layers)}")
    if abs(tracks[0].x1 - tracks[1].x1) < 1e-9:
        raise ValueError(f"两条线 X 相同（{tracks[0].x1:g}），无法取中点。")
    return (tracks[0].x1 + tracks[1].x1) / 2.0
