# -*- coding: utf-8 -*-
"""doctor_eda_agent.py —— 指定 / 体检 eda-agent（MCP 服务端），换机器用这个。

为什么要这一步：eda-agent 是**独立安装**的（git clone + venv + pip install -e .），
不在 AltiumTools 安装包里；本工具也**不会自动搜索**（一台机器可能有多份，
挑错版本会连错 Altium）。所以要么在界面点「指定 eda-agent」，要么在这里指定一次。

用法（在 altium_tools 目录下执行）：
    python doctor_eda_agent.py                        # 体检当前指定
    python doctor_eda_agent.py --set "D:\\eda-agent"    # 指定目录（含 .venv 的那一层）
    python doctor_eda_agent.py --clear                # 清除指定
    python doctor_eda_agent.py --write-mcp            # 顺带写 ~/.workbuddy/mcp.json 的 eda-agent 条目
"""
import argparse
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import altium_bridge as ab          # noqa: E402


def show(info: dict) -> None:
    print("eda-agent 状态")
    print("  ok        :", info.get("ok"))
    print("  解释器    :", info.get("exe") or "-")
    print("  版本      :", info.get("version") or "-")
    print("  参数      :", " ".join(info.get("args") or []) or "-")
    print("  来源      :", info.get("source") or "-")
    print("  缓存文件  :", ab._agent_cache_path())
    if info.get("too_old"):
        print("  !! 版本低于 0.8.1：没有 pcb_get_copper / pcb_place_region，"
              "磁芯挖槽等功能会失败，建议换 0.8.1+ 的那份。")
    if not info.get("ok"):
        print()
        print(info.get("error") or "")
        print()
        print("提示：先装一份 eda-agent 0.8.1")
        print("  git clone https://github.com/salitronic/eda-agent")
        print("  cd eda-agent && python -m venv .venv")
        print("  .venv\\Scripts\\pip install -e .")
        print("然后 python doctor_eda_agent.py --set \\\"D:\\路径\\eda-agent\\\"")


def mcp_entry(info: dict) -> dict:
    """给 WorkBuddy 的 mcp.json 用的条目（优先 eda-agent.exe）。"""
    exe = info.get("exe") or ""
    scripts = os.path.dirname(exe)
    agent_exe = os.path.join(scripts, "eda-agent.exe")
    if os.path.isfile(agent_exe):
        return {"command": agent_exe, "args": ["--no-dashboard", "serve"]}
    return {"command": exe, "args": ["-m", "eda_agent", "--no-dashboard", "serve"]}


def write_mcp(info: dict) -> None:
    path = os.path.join(os.path.expanduser("~"), ".workbuddy", "mcp.json")
    data = {}
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as exc:  # noqa: BLE001
            print("!! 现有 mcp.json 解析失败，未修改：%s" % exc)
            return
        bak = path + time.strftime(".bak_%Y%m%d_%H%M%S")
        shutil.copyfile(path, bak)
        print("  已备份:", bak)
    servers = data.setdefault("mcpServers", {})
    servers["eda-agent"] = mcp_entry(info)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print("  已写入:", path)
    print("  条目  :", json.dumps({"eda-agent": servers["eda-agent"]}, ensure_ascii=False))
    print("  → 需要重开对话（或重新信任该 MCP）才会加载。")


def main() -> int:
    ap = argparse.ArgumentParser(description="指定/体检 eda-agent（MCP 服务端）")
    ap.add_argument("--set", dest="folder", default="",
                    help="eda-agent 仓库目录（含 .venv 的那一层），或直接给 python.exe")
    ap.add_argument("--clear", action="store_true", help="清除已指定的目录")
    ap.add_argument("--write-mcp", action="store_true", help="写入 ~/.workbuddy/mcp.json")
    args = ap.parse_args()

    if args.clear:
        ab.clear_agent_cache()
        print("已清除 eda-agent 指定（%s）" % ab._agent_cache_path())

    if args.folder:
        print("指定目录:", args.folder)
        try:
            info = ab.set_agent_folder(args.folder)
        except Exception as exc:  # noqa: BLE001
            print("!! 指定失败：%s" % exc)
            return 1
        show(info)
        if args.write_mcp and info.get("ok"):
            write_mcp(info)
        return 0 if info.get("ok") and not info.get("too_old") else (0 if info.get("ok") else 1)

    info = ab.eda_agent_info()
    show(info)
    if args.write_mcp:
        if not info.get("ok"):
            print("!! 还没指定 eda-agent，先 --set，未写 mcp.json")
            return 1
        write_mcp(info)
    return 0 if info.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
