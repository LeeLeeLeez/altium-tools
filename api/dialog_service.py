"""Windows 原生文件 / 目录对话框（服务端弹出）。

浏览器拿不到真实文件路径，但本工具的后端跑在本机 —— 所以「浏览…」交给服务端用
tkinter 调系统对话框（资源管理器风格）：前端点按钮 → 后端弹窗 → 拿到绝对路径。

⚠️ tkinter 要求**所有调用都在同一个线程**，而 HTTP 请求是各自线程的。
所以这里起一条**专用 Tk 线程**（`start()` 在服务启动时调一次）：
请求把「要弹什么」投进队列，Tk 线程弹窗、把结果放回，请求线程等结果。
"""

from __future__ import annotations

import os
import queue
import threading
from typing import Any

_QUEUE: "queue.Queue[Any]" = queue.Queue()
_READY = threading.Event()
_FAILED: list[str] = []
_started = False


# ---------------------------------------------------------------- Tk 线程
def _tk_loop() -> None:
    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception as exc:  # noqa: BLE001
        _FAILED.append(f"这台机器的 Python 没有 tkinter：{exc}")
        _READY.set()
        return

    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except Exception:  # noqa: BLE001
        pass
    _READY.set()

    while True:
        job = _QUEUE.get()
        if job is None:
            break
        builder, box = job
        try:
            box["value"] = builder(root, filedialog)
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc
        finally:
            box["done"].set()
    try:
        root.destroy()
    except Exception:  # noqa: BLE001
        pass


def start() -> None:
    """服务启动时调一次：拉起 Tk 线程并等它就绪（失败也不阻塞启动）。"""
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_tk_loop, daemon=True, name="tk-dialogs").start()
    _READY.wait(timeout=8)


def available() -> bool:
    return _READY.is_set() and not _FAILED


# ---------------------------------------------------------------- 内部
def _filetypes(patterns: list[tuple[str, str]] | None) -> list[tuple[str, str]]:
    out = list(patterns or [])
    out.append(("所有文件", "*.*"))
    return out


def _dispatch(builder: Any, kind: str) -> dict[str, Any]:
    if not available():
        raise RuntimeError(
            "系统文件对话框不可用（" + ("；".join(_FAILED) or "tkinter 未就绪") + "）"
        )
    box: dict[str, Any] = {"done": threading.Event(), "value": "", "error": None}
    _QUEUE.put((builder, box))
    box["done"].wait()  # 等用户选完（前端此时显示 loading）
    if box["error"] is not None:
        raise RuntimeError(f"文件对话框出错：{box['error']}")

    path = str(box.get("value") or "")
    if path:
        path = os.path.normpath(path)
    return {"ok": True, "path": path, "canceled": not path, "kind": kind}


# ---------------------------------------------------------------- 对外
def ask_folder(title: str = "选择文件夹", initialdir: str = "") -> dict[str, Any]:
    start_dir = initialdir if initialdir and os.path.isdir(initialdir) else ""

    def build(root: Any, fd: Any) -> str:
        return fd.askdirectory(
            parent=root,
            title=title,
            initialdir=start_dir,
            mustexist=True,
        )

    return _dispatch(build, "folder")


def ask_open(
    title: str = "选择文件",
    initialdir: str = "",
    patterns: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    start_dir = initialdir if initialdir and os.path.isdir(initialdir) else ""

    def build(root: Any, fd: Any) -> str:
        return fd.askopenfilename(
            parent=root,
            title=title,
            initialdir=start_dir,
            filetypes=_filetypes(patterns),
        )

    return _dispatch(build, "file")
