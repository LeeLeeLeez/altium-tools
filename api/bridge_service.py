"""AD 桥接单例 —— 整个后端进程共享一条 MCP 连接。

语义升级（防误报 + 自动拉起 EDA Agent）：
1. `status()` 不再仅看本地 `eda-agent` 子进程存活，而是结合 Altium 进程检测、
   `wake.ready` / `keepalive.stamp` / `activity.log` 标记与真实 `app_ping` 探针，
   只有 Altium 内的 EDA Agent 轮询循环真实在线响应时才返回 `connected: True`。
2. `connect()` 在点击顶栏「连接 Altium」时，若检测到 Altium 已运行但 EDA Agent
   尚未启动，会自动通过 `X2.EXE -RScriptingSystem:RunScript(...StartMCPServer)`
   拉起 EDA Agent，等待真实 `pong` 响应并调用 `app_attach` 启动 30s keepalive
   心跳后才返回连接成功；若 Altium 未运行或被模态弹窗阻塞，则明确报错。
"""

from __future__ import annotations

import threading
import time

import altium_bridge as ab

_lock = threading.RLock()
_bridge: "ab.AltiumBridge | None" = None
_error: "str | None" = None
_stackup_cache: tuple[float, dict | None] = (0.0, None)

_verified_connected: bool = False
_last_pong_ts: float = 0.0
_last_ping_info: dict = {}
_last_neg_probe: tuple[float, float] = (0.0, 0.0)   # (ts, wake_mtime)
_connecting: bool = False


def _ensure_mcp() -> "ab.AltiumBridge":
    """确保本地 eda-agent MCP stdio 子进程存活（不做 Altium 端拉起）。"""
    global _bridge, _error
    with _lock:
        if _bridge is not None and not _bridge.is_alive():
            try:
                _bridge.close()
            except Exception:  # noqa: BLE001
                pass
            _bridge = None
        if _bridge is None:
            try:
                _bridge = ab.AltiumBridge(timeout=600.0)
                _error = None
            except Exception as e:  # noqa: BLE001
                _error = f"{type(e).__name__}: {e}"
                raise
        return _bridge


def _build_status(connected: bool, altium_running: bool,
                  agent_running: bool, **extra) -> dict:
    agent = ab.eda_agent_info()
    info = {
        "connected": bool(connected),
        "altium_running": bool(altium_running),
        "agent_running": bool(agent_running),
        # eda-agent 是否已由用户指定好（没指定时前端会显示「指定 eda-agent」按钮）
        "mcp_ready": bool(agent.get("ok")),
        "exe": agent.get("exe", ""),
        "exe_source": agent.get("source", ""),
        "agent_version": agent.get("version", ""),
        "agent_too_old": bool(agent.get("too_old")),
        "hint": agent.get("error", "") if not agent.get("ok") else "",
        "error": _error,
    }
    if connected and _last_ping_info:
        if _last_ping_info.get("altium_script_version"):
            info["script_version"] = _last_ping_info["altium_script_version"]
        if _last_ping_info.get("altium_version"):
            info["altium_version"] = _last_ping_info["altium_version"]
    info.update(extra)
    return info


def get_bridge(auto_launch: bool = True) -> "ab.AltiumBridge":
    """拿到桥接实例（懒连接 + 断线自愈 + 按需自动拉起 EDA Agent）。"""
    global _verified_connected, _last_pong_ts, _last_ping_info, _error
    br = _ensure_mcp()
    if auto_launch and not _verified_connected:
        proc = ab.altium_process_info(max_age=0.5)
        if proc["running"]:
            ws = ab.workspace_agent_state(proc["latest_start"])
            if not ws["wake_fresh_for_altium"] or ws["last_session_event"] == "end":
                launch_res = ab.launch_eda_agent(timeout=20.0)
                if launch_res.get("ok"):
                    ping = br.ping()
                    if ping is not None:
                        br.attach()
                        with _lock:
                            _verified_connected = True
                            _last_pong_ts = time.time()
                            _last_ping_info = ping
                            _error = None
    return br


def connect(auto_launch: bool = True) -> dict:
    """显式连接（顶栏「连接 Altium」）：
    校验 Altium 进程 -> 探测 EDA Agent -> 未启动则自动拉起 StartMCPServer ->
    等待真实 pong 响应并 attach keepalive 后返回连接状态。
    """
    global _verified_connected, _last_pong_ts, _last_ping_info, _last_neg_probe
    global _error, _connecting

    with _lock:
        _connecting = True
    try:
        proc = ab.altium_process_info(max_age=0.0)
        if not proc["running"]:
            close()
            msg = "未检测到运行中的 Altium Designer，请先启动 Altium Designer 后再点击连接。"
            with _lock:
                _error = msg
            raise ab.BridgeError(msg)

        close()
        br = _ensure_mcp()

        # 先做一次真实 ping：若 EDA Agent 已在 Altium 内运行，直接秒连
        ping = br.ping()
        if ping is not None:
            br.attach()
            with _lock:
                _verified_connected = True
                _last_pong_ts = time.time()
                _last_ping_info = ping
                _last_neg_probe = (0.0, 0.0)
                _error = None
            return _build_status(
                True, True, True,
                launched=False,
                message="已连接 Altium（EDA Agent 运行中）",
            )

        if not auto_launch:
            msg = "Altium 已运行，但 EDA Agent 未启动或未响应。"
            with _lock:
                _verified_connected = False
                _error = msg
            raise ab.BridgeError(msg)

        # 自动拉起 Altium 内的 EDA Agent (StartMCPServer) 并等待真实 pong
        launch_res = ab.launch_eda_agent(timeout=25.0)
        if not launch_res.get("ok"):
            msg = str(launch_res.get("error") or "自动拉起 EDA Agent 失败。")
            with _lock:
                _verified_connected = False
                _error = msg
            raise ab.BridgeError(msg)

        # 用本进程的 MCP 连接做端到端复核 + attach 启动 keepalive
        ping2 = None
        for _ in range(3):
            ping2 = br.ping()
            if ping2 is not None:
                break
            time.sleep(0.4)

        if ping2 is None:
            msg = "已向 Altium 拉起 EDA Agent，但 MCP 通道未收到 pong 响应，请检查 Altium 状态窗口后重试。"
            with _lock:
                _verified_connected = False
                _error = msg
            raise ab.BridgeError(msg)

        br.attach()
        launched = bool(launch_res.get("launched", True))
        with _lock:
            _verified_connected = True
            _last_pong_ts = time.time()
            _last_ping_info = ping2
            _last_neg_probe = (0.0, 0.0)
            _error = None
        return _build_status(
            True, True, True,
            launched=launched,
            message=(
                "已自动拉起 EDA Agent 并连接 Altium"
                if launched else "已连接 Altium（EDA Agent 运行中）"
            ),
        )
    finally:
        with _lock:
            _connecting = False


def status() -> dict:
    """桥接真实状态（前端顶栏轮询显示，不以本地子进程存活充数）。"""
    global _verified_connected, _last_pong_ts, _last_ping_info, _last_neg_probe, _error

    proc = ab.altium_process_info(max_age=1.0)
    if not proc["running"]:
        with _lock:
            _verified_connected = False
            _last_ping_info = {}
        return _build_status(False, False, False)

    with _lock:
        if _connecting:
            return _build_status(_verified_connected, True, _verified_connected, connecting=True)
        br = _bridge
        verified = _verified_connected
        last_pong = _last_pong_ts
        neg_ts, neg_wake = _last_neg_probe

    ws = ab.workspace_agent_state(proc["latest_start"])

    # 业务调用进行中：不阻塞状态轮询，仅检查 EDA Agent 是否已被关掉
    if br is not None and br.is_alive() and br.is_busy():
        if not ws["wake_ready"] and ws["last_session_event"] == "end":
            with _lock:
                _verified_connected = False
            return _build_status(False, True, False)
        return _build_status(verified, True, verified)

    # 明确已退出（点击 Detach / 关闭 StatusForm / 空闲自动退出）
    if not ws["wake_ready"] and ws["last_session_event"] == "end":
        with _lock:
            _verified_connected = False
        return _build_status(False, True, False)

    # wake.ready 不存在或早于当前 Altium 进程启动时间（上次崩溃遗留）
    if not ws["wake_fresh_for_altium"]:
        with _lock:
            _verified_connected = False
        return _build_status(False, True, False)

    # 快路径：已验证在线 + keepalive/pong 40 秒内有真实应答 + 本会话未退出
    now = time.time()
    last_answer = max(last_pong, ws["keepalive_mtime"])
    if (
        br is not None
        and br.is_alive()
        and verified
        and (now - last_answer) <= 40.0
        and last_answer >= ws["wake_mtime"] - 2.0
    ):
        return _build_status(True, True, True)

    # 负探针退避：8 秒内且 wake.ready 未更新时不重复阻塞 ping
    if (now - neg_ts) < 8.0 and neg_wake == ws["wake_mtime"]:
        return _build_status(False, True, False)

    # 真实探针：仅当 Altium 在跑且 wake.ready 有效时发一次轻量 app_ping（~20ms）
    try:
        br = _ensure_mcp()
        ping = br.ping()
    except Exception:  # noqa: BLE001
        ping = None

    if ping is not None:
        try:
            br.attach()
        except Exception:  # noqa: BLE001
            pass
        with _lock:
            _verified_connected = True
            _last_pong_ts = time.time()
            _last_ping_info = ping
            _last_neg_probe = (0.0, 0.0)
            _error = None
        return _build_status(True, True, True)

    with _lock:
        _verified_connected = False
        _last_neg_probe = (time.time(), ws["wake_mtime"])
    return _build_status(False, True, False)


def close() -> None:
    """关掉子进程并重置已验证状态。"""
    global _bridge, _stackup_cache, _verified_connected, _last_pong_ts, _last_ping_info
    with _lock:
        _stackup_cache = (0.0, None)
        _verified_connected = False
        _last_pong_ts = 0.0
        _last_ping_info = {}
        if _bridge is not None:
            try:
                _bridge.close()
            except Exception:  # noqa: BLE001
                pass
            _bridge = None


def copper_layers(max_age: float = 2.0) -> dict:
    """读【当前 PCB】的真实叠层，返回铜层（按 order 排序）。

    为什么不能只信「叠层设计」：层名是叠层设计重命名过的，名字里的数字
    **不等于**栈内位置，也不等于 AD 的 MidLayer 序号。
    """
    global _stackup_cache
    now = time.time()
    if max_age > 0:
        with _lock:
            ts, cached = _stackup_cache
            if cached is not None and (now - ts) <= max_age:
                return cached
    br = get_bridge()
    r = br.layer_stackup()
    if isinstance(r, dict) and r.get("_error"):
        raise ab.BridgeError(str(r["_error"]))
    rows = (r or {}).get("layers") or []
    board = (r or {}).get("board_name") or ""
    if not rows:
        info = {"board": board, "copper": [], "all": []}
    else:
        copper = [x for x in rows
                  if float(x.get("copper_thickness_mils") or 0) > 0]
        copper.sort(key=lambda x: int(x.get("order") or 0))
        info = {"board": board, "copper": copper, "all": rows}
    with _lock:
        _stackup_cache = (time.time(), info)
    return info


def describe_copper(info: dict) -> list[str]:
    """把铜层列表渲染成日志行（与旧版 _say 的文案一致）。"""
    lines = []
    for i, x in enumerate(info.get("copper") or []):
        lines.append("     %2d. %-10s 铜厚 %.4f mil" % (
            i + 1, x.get("name"),
            float(x.get("copper_thickness_mils") or 0)))
    return lines


def use_agent_folder(folder: str) -> dict:
    """用户指定 eda-agent 目录：校验 → 记录到 %LOCALAPPDATA% → 丢掉旧 MCP。

    校验失败（目录不对 / 该 Python 里没有 eda_agent）会抛 BridgeError，
    由 HTTP 层转成前端可见的中文报错。
    """
    info = ab.set_agent_folder(folder)
    close()                     # 换解释器：旧子进程不能继续用
    st = status()
    st["agent"] = info
    st["message"] = "eda-agent 已指定：%s（%s）" % (
        info.get("version") or "版本未知", info.get("exe") or folder)
    return st
