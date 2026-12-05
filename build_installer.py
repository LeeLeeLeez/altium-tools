# -*- coding: utf-8 -*-
"""build_installer.py —— 打 NSIS 安装包（清理 + 构建 + 逐字节自检）。

为什么需要它：Tauri 把 `bundle.resources` 平铺到 `web/src-tauri/target/release/` 时
**不覆盖已存在的同名文件**。后果是：新加的文件（如 doctor_eda_agent.py）能进包，
但**改过的 server.py / api/*.py / altium_bridge.py 一直是上次构建的旧版**，
安装出来就是「前端新、后端旧」——2026-12-05 就是这样：界面里没有「指定 eda-agent」按钮。

本脚本做三件事：
  1. 构建前把源文件逐个覆盖到上次平铺的 target/<profile>/（Tauri 只在文件缺失时才复制）；
  2. 跑 `npx tauri build --bundles nsis`；
  3. 构建后把平铺副本与源文件**逐字节比对**，不一致就报错（不让旧代码混进安装包）。

用法：
    python build_installer.py                # 清理 + 构建 + 自检
    python build_installer.py --check        # 只自检（不构建）
    python build_installer.py --sync         # 只同步
"""
import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")
TAURI = os.path.join(WEB, "src-tauri")
CONF = os.path.join(TAURI, "tauri.conf.json")


def log(msg=""):
    print(msg, flush=True)


def _resources():
    """读 bundle.resources：返回 [(源绝对路径, 平铺后的相对路径)]。"""
    with open(CONF, "r", encoding="utf-8") as f:
        conf = json.load(f)
    res = (conf.get("bundle") or {}).get("resources") or {}
    pairs = []
    base = os.path.dirname(CONF)
    if isinstance(res, dict):
        items = res.items()
    else:
        items = [(p, os.path.basename(p)) for p in res]
    for src_rel, dst_rel in items:
        src = os.path.normpath(os.path.join(base, src_rel))
        pairs.append((src, str(dst_rel).replace("\\", "/")))
    return pairs


def staged_root(profile="release"):
    return os.path.join(TAURI, "target", profile)


def sync(profile="release"):
    """用源文件**逐个覆盖**上次平铺到 target/<profile>/ 的副本。

    不用 rmtree：目录里动辄 70+ 个文件，会被安全策略拦掉；逐个覆盖同样能保证
    下次 bundle 打进去的是新代码（Tauri 只有在文件缺失时才复制）。
    """
    root = staged_root(profile)
    if not os.path.isdir(root):
        log("没有 %s，跳过同步" % root)
        return 0
    copied, skipped = 0, 0
    for src, dst in _resources():
        for rel, full in _iter_files(src):
            target = os.path.join(root, dst, rel) if rel else os.path.join(root, dst)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            data = open(full, "rb").read()
            if os.path.isfile(target) and open(target, "rb").read() == data:
                skipped += 1
                continue
            with open(target, "wb") as f:
                f.write(data)
            copied += 1
    log("同步平铺资源：覆盖 %d 个、已是最新 %d 个" % (copied, skipped))
    return copied


def _iter_files(src):
    if os.path.isdir(src):
        for dirpath, dirnames, filenames in os.walk(src):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for fn in filenames:
                full = os.path.join(dirpath, fn)
                yield os.path.relpath(full, src).replace("\\", "/"), full
    else:
        yield "", src


def verify(profile="release"):
    """平铺副本必须与源文件逐字节一致，否则抛错（返回不一致清单）。"""
    root = staged_root(profile)
    bad, checked = [], 0
    for src, dst in _resources():
        for rel, full in _iter_files(src):
            target = os.path.join(root, dst, rel) if rel else os.path.join(root, dst)
            if not os.path.isfile(target):
                bad.append("%s  <- 缺失（源 %s）" % (target, full))
                continue
            a = open(full, "rb").read()
            b = open(target, "rb").read()
            checked += 1
            if a != b:
                bad.append("%s  <- 与源文件不一致（源 %d B / 包内 %d B）"
                           % (os.path.relpath(target, root), len(a), len(b)))
    if bad:
        log("!! 平铺资源自检失败（%d 项）：" % len(bad))
        for line in bad[:10]:
            log("   " + line)
        raise RuntimeError("安装包会带旧代码，已中止。先跑 python build_installer.py --clean 再构建。")
    log("平铺资源自检通过：%d 个文件与源文件逐字节一致" % checked)
    return checked


def build(profile="release"):
    argv = ["cmd", "/c", "npx", "tauri", "build", "--bundles", "nsis"]
    log("$ cd web && npx tauri build --bundles nsis")
    env = dict(os.environ)
    for k in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"):
        env.pop(k, None)
    pr = subprocess.Popen(argv, cwd=WEB, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors="replace",
                          bufsize=1)
    tail = []
    for line in pr.stdout:
        line = line.rstrip()
        if line:
            log("   " + line)
            tail.append(line)
            if len(tail) > 30:
                tail.pop(0)
    pr.wait()
    bundle = os.path.join(TAURI, "target", profile, "bundle", "nsis")
    cands = [os.path.join(bundle, fn) for fn in (os.listdir(bundle) if os.path.isdir(bundle) else [])
             if fn.lower().endswith("-setup.exe")]
    if pr.returncode != 0 or not cands:
        raise RuntimeError("Tauri 打包失败（退出码 %s）\n%s"
                           % (pr.returncode, "\n".join(tail[-8:])))
    cands.sort(key=os.path.getmtime)
    exe = cands[-1]
    log("桌面版安装包: %s (%.1f MB)"
        % (os.path.basename(exe), os.path.getsize(exe) / 1048576.0))
    return exe


def main():
    ap = argparse.ArgumentParser(description="打 NSIS 安装包（同步 + 构建 + 自检）")
    ap.add_argument("--check", action="store_true", help="只做逐字节自检")
    ap.add_argument("--sync", action="store_true", help="只把源文件覆盖到平铺目录")
    ap.add_argument("--profile", default="release")
    args = ap.parse_args()

    if args.check:
        verify(args.profile)
        return 0
    if args.sync:
        sync(args.profile)
        return 0
    sync(args.profile)
    exe = build(args.profile)
    verify(args.profile)
    log("OK  %s" % exe)
    return 0


if __name__ == "__main__":
    sys.exit(main())
