# -*- coding: utf-8 -*-
"""iso_apply.py —— 通过 eda-agent 桥接，把 TopOverlay 的组芯窗改成与组1 同构。

规则（与 HTML 预览一致）：
  * 组2~组6：芯窗 = 组1 的「4 段半圆弧 + 4 条切线」；可选再带组1 的中轴横线（--no-centerline 关掉）
  * 组7/组8：只换芯窗（4 弧 + 4 切线），保留自己的框线

流程：app_checkpoint 快照 -> 精确列出要删的图元 -> 删 -> 放 -> 重新读回逐组比对。
默认只打印计划；加 --apply 才真正修改。

用法：
    python iso_apply.py                       # 打印计划（只读）
    python iso_apply.py --apply               # 快照 + 执行 + 校验
    python iso_apply.py --apply --no-centerline
"""
import argparse
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LAYOUT_JSON = (r"E:\project\800-6\PCB_prj\A4_prj\json"
               r"\altium-layout-20261211-210451.json")
MIL = 0.0254          # mm per mil
S = MIL

import altium_bridge as ab            # noqa: E402

TOP = "TopOverlay"


def mm(v):
    return round(float(v) * S, 4)


def mil(v):
    return round(float(v) / S, 4)


def bbox_arc(o):
    cx, cy, r = float(o["X"]), float(o["Y"]), float(o["Radius"])
    return (cx - r) * S, (cy - r) * S, (cx + r) * S, (cy + r) * S


def bbox_track(o):
    x1, y1 = float(o["X1"]) * S, float(o["Y1"]) * S
    x2, y2 = float(o["X2"]) * S, float(o["Y2"]) * S
    return min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)


def read_overlay(br):
    arcs = br.tool("obj_query", {"object_type": "eArcObject",
                                 "properties": "X,Y,Radius,StartAngle,EndAngle,Width,Layer",
                                 "filter": "Layer=%s" % TOP,
                                 "scope": "active_doc", "limit": 5000}) or {}
    trs = br.tool("obj_query", {"object_type": "eTrackObject",
                                "properties": "X1,Y1,X2,Y2,Width,Layer",
                                "filter": "Layer=%s" % TOP,
                                "scope": "active_doc", "limit": 5000}) or {}
    return arcs.get("objects") or [], trs.get("objects") or []


def group_windows():
    """用扫描 JSON 的组标签，算出每组的绝对 X 窗口（mm）。"""
    with open(LAYOUT_JSON, "r", encoding="utf-8") as f:
        D = json.load(f)["data"]
    out = {}
    for o in D["overlay"]:
        g = o.get("group")
        if not g:
            continue
        if o.get("points"):
            xs = [p[0] for p in o["points"]]
        else:
            xs = [o["x1"], o["x2"]]
        b = out.setdefault(g, [1e9, -1e9])
        b[0] = min(b[0], min(xs))
        b[1] = max(b[1], max(xs))
    return D, out


def origin_of(br):
    out = br.tool("pcb_get_board_outline", {}) or {}
    v = [(float(p["x"]), float(p["y"])) for p in (out.get("vertices") or [])
         if p.get("x") is not None]
    if not v:
        raise SystemExit("读不到板框顶点，无法定位")
    return min(x for x, _ in v) * S, min(y for _, y in v) * S   # 左/下 边界的 mm


def build_plan(br, with_centerline=True):
    left_mm, bottom_mm = origin_of(br)
    arcs, trs = read_overlay(br)
    D, windows = group_windows()
    # JSON 里的组窗口是「相对板框」的 mm，这里换成绝对 mm
    wins = {g: (b[0] + left_mm, b[1] + left_mm) for g, b in windows.items()}

    def which(o, is_arc):
        b = bbox_arc(o) if is_arc else bbox_track(o)
        cx = (b[0] + b[2]) / 2.0
        best = None
        for g, (x0, x1) in wins.items():
            if x0 - 1.0 <= cx <= x1 + 1.0:
                d = 0.0 if x0 <= cx <= x1 else min(abs(cx - x0), abs(cx - x1))
                if best is None or d < best[0]:
                    best = (d, g)
        return best[1] if best else None

    per = {}
    for o in arcs:
        g = which(o, True)
        per.setdefault(g, {"arcs": [], "tracks": []})["arcs"].append(o)
    for o in trs:
        g = which(o, False)
        per.setdefault(g, {"arcs": [], "tracks": []})["tracks"].append(o)

    g1 = per.get("组1")
    if not g1 or not g1["arcs"]:
        raise SystemExit("组1 没读到弧，无法做基准")

    # 组1 芯窗范围（绝对 mm）
    ab_ = [bbox_arc(o) for o in g1["arcs"]]
    core_x0 = min(b[0] for b in ab_)
    core_x1 = max(b[2] for b in ab_)
    g1_arcs = g1["arcs"]
    g1_tangents = [o for o in g1["tracks"]
                   if bbox_track(o)[0] >= core_x0 - 0.05
                   and bbox_track(o)[2] <= core_x1 + 0.05]
    g1_center = []
    if with_centerline:
        for o in g1["tracks"]:
            b = bbox_track(o)
            rel_y = (b[1] + b[3]) / 2 - bottom_mm
            if abs(b[1] - b[3]) < 0.2 and 13.5 <= rel_y <= 15.2:
                g1_center.append(o)
        print("组1 中轴横线：%d 条" % len(g1_center))

    plan = {"checkpoint": None, "deletes": [], "arcs": [], "tracks": [],
            "groups": {}}
    for g in ("组2", "组3", "组4", "组5", "组6", "组7", "组8"):
        gp = per.get(g)
        if not gp:
            print("!! %s 没读到图元，跳过" % g)
            continue
        gb = [bbox_arc(o) for o in gp["arcs"]]
        if not gb:
            print("!! %s 没有弧，跳过" % g)
            continue
        sx0, sx1 = min(b[0] for b in gb), max(b[2] for b in gb)
        dx = (sx0 + sx1) / 2.0 - (core_x0 + core_x1) / 2.0

        inner_tracks = [o for o in gp["tracks"]
                        if bbox_track(o)[0] >= sx0 - 0.05
                        and bbox_track(o)[2] <= sx1 + 0.05]
        for o in gp["arcs"]:
            plan["deletes"].append({"object_type": "eArcObject",
                                    "filter": "Layer=%s|X=%s|Y=%s|Radius=%s|StartAngle=%s|EndAngle=%s"
                                    % (TOP, o["X"], o["Y"], o["Radius"],
                                       o["StartAngle"], o["EndAngle"]),
                                    "group": g})
        for o in inner_tracks:
            plan["deletes"].append({"object_type": "eTrackObject",
                                    "filter": "Layer=%s|X1=%s|Y1=%s|X2=%s|Y2=%s|Width=%s"
                                    % (TOP, o["X1"], o["Y1"], o["X2"], o["Y2"], o["Width"]),
                                    "group": g})

        add_arcs = len(g1_arcs)
        for o in g1_arcs:
            plan["arcs"].append({"x_center": float(o["X"]) + mil(dx),
                                 "y_center": float(o["Y"]),
                                 "radius": float(o["Radius"]),
                                 "start_angle": float(o["StartAngle"]),
                                 "end_angle": float(o["EndAngle"]),
                                 "width": float(o["Width"]),
                                 "layer": TOP, "group": g})
        add_tr = 0
        for o in g1_tangents:
            plan["tracks"].append({"x1": float(o["X1"]) + mil(dx), "y1": float(o["Y1"]),
                                   "x2": float(o["X2"]) + mil(dx), "y2": float(o["Y2"]),
                                   "width": float(o["Width"]), "layer": TOP, "group": g})
            add_tr += 1
        if g in ("组2", "组3", "组4", "组5", "组6") and with_centerline:
            for o in g1_center:
                plan["tracks"].append({"x1": float(o["X1"]) + mil(dx), "y1": float(o["Y1"]),
                                       "x2": float(o["X2"]) + mil(dx), "y2": float(o["Y2"]),
                                       "width": float(o["Width"]), "layer": TOP, "group": g})
                add_tr += 1

        plan["groups"][g] = {
            "delete_arcs": len(gp["arcs"]), "delete_tracks": len(inner_tracks),
            "add_arcs": add_arcs, "add_tracks": add_tr,
            "dx_mm": round(dx, 3),
            "after": len(gp["tracks"]) - len(inner_tracks) + add_tr + add_arcs,
            "before": len(gp["tracks"]) + len(gp["arcs"]),
        }
    return plan, (left_mm, bottom_mm)


def print_plan(plan):
    print("%-6s %-8s %-8s %-8s %-8s %-9s %s" % ("组", "现有", "删弧", "删线", "加弧", "加线", "改后"))
    for g, s in plan["groups"].items():
        print("%-6s %-8d %-8d %-8d %-8d %-9d %d -> %d" % (
            g, s["before"], s["delete_arcs"], s["delete_tracks"],
            s["add_arcs"], s["add_tracks"], s["before"], s["after"]))
    print("\n合计：删 %d 个（弧 %d / 线 %d），新增 弧 %d / 线 %d" % (
        len(plan["deletes"]),
        sum(1 for d in plan["deletes"] if d["object_type"] == "eArcObject"),
        sum(1 for d in plan["deletes"] if d["object_type"] == "eTrackObject"),
        len(plan["arcs"]), len(plan["tracks"])))


def apply_plan(br, plan):
    cp = br.tool("app_checkpoint", {"label": "before iso edit 20261212"}) or {}
    print("快照:", json.dumps(cp, ensure_ascii=False)[:300])

    # 额外留一份文件级备份（checkpoint 之外的第二道回滚）
    doc = br.active_document(0.0) or {}
    path = str(doc.get("file_path") or "")
    if path and os.path.isfile(path):
        bak = path + ".bak_20261212_iso"
        if not os.path.exists(bak):
            shutil.copy2(path, bak)
        print("文件备份:", bak, "(%d KB)" % (os.path.getsize(bak) // 1024))
    else:
        print("!! 没找到文档路径，仅靠 checkpoint 回滚")

    # 这个 eda-agent 版本没有 obj_batch_delete，用 obj_delete(items=[...])；
    # 文档可能被 GUI 的会话占着，先 app_claim_document 接管（否则写入被拒）。
    doc = br.active_document(0.0) or {}
    path0 = str(doc.get("file_path") or "")
    if path0:
        try:
            cr = br.tool("app_claim_document", {"file_path": path0}) or {}
            print("接管文档:", json.dumps(cr, ensure_ascii=False)[:160])
        except Exception as e:  # noqa: BLE001
            print("接管文档失败（继续尝试删除）:", e)
    ops = [{"scope": "active_doc", "object_type": d["object_type"],
            "filter": d["filter"]} for d in plan["deletes"]]
    r = br.tool("obj_delete", {"items": ops}) or {}
    print("删除：", json.dumps(
        {k: r.get(k) for k in ("total", "total_deleted", "operations_processed",
                               "results", "_raw")}, ensure_ascii=False)[:400])

    arcs = [{k: v for k, v in a.items() if k != "group"} for a in plan["arcs"]]
    ra = br.tool("pcb_place_arcs", {"arcs": arcs, "width": 4.0157, "layer": TOP}) or {}
    print("放弧：", {k: ra.get(k) for k in ("placed", "failed", "bad_geometry")})

    trs = [{k: v for k, v in t.items() if k != "group"} for t in plan["tracks"]]
    rt = br.tool("pcb_place_tracks", {"tracks": trs}) or {}
    print("放线：", {k: rt.get(k) for k in ("placed", "failed", "zero_length")})
    return cp


def verify(br):
    """重新读 TopOverlay，逐组比对芯窗：弧的相对位置、数量、切线 y、跨度。"""
    left_mm, _ = origin_of(br)
    arcs, trs = read_overlay(br)
    with open(LAYOUT_JSON, "r", encoding="utf-8") as f:
        D = json.load(f)["data"]
    cx = {}
    for o in D["overlay"]:
        g = o.get("group")
        if not g or not o.get("points"):
            continue
        xs = [p[0] for p in o["points"]]
        cx.setdefault(g, []).append((min(xs) + max(xs)) / 2.0 + left_mm)
    centers = {g: sum(v) / len(v) for g, v in cx.items()}

    def which(o, is_arc):
        b = bbox_arc(o) if is_arc else bbox_track(o)
        c = (b[0] + b[2]) / 2.0
        best = None
        for g, gc in centers.items():
            d = abs(c - gc)
            if d <= 9.0 and (best is None or d < best[0]):
                best = (d, g)
        return best[1] if best else None

    per = {}
    for o in arcs:
        per.setdefault(which(o, True), {"a": [], "t": []})["a"].append(o)
    for o in trs:
        per.setdefault(which(o, False), {"a": [], "t": []})["t"].append(o)

    def sig(g):
        gp = per.get(g) or {"a": [], "t": []}
        if not gp["a"]:
            return None
        b = [bbox_arc(o) for o in gp["a"]]
        x0, x1 = min(v[0] for v in b), max(v[2] for v in b)
        rel = sorted((round(v[0] - x0, 2), round(v[1], 2), round(v[3] - v[1], 2)) for v in b)
        tang = sorted({round((bbox_track(o)[1] + bbox_track(o)[3]) / 2, 2)
                       for o in gp["t"]
                       if bbox_track(o)[0] >= x0 - 0.05 and bbox_track(o)[2] <= x1 + 0.05
                       and abs(bbox_track(o)[1] - bbox_track(o)[3]) < 0.2})
        return {"n": len(gp["a"]), "span": round(x1 - x0, 2),
                "rel": rel, "tang": tang, "extra_t": len(gp["t"])}

    base = sig("组1")
    if not base:
        print("!! 组1 没有弧")
        return False
    print("组1 基准：弧 %d 个，芯窗宽 %.2f mm，切线 y %s" % (base["n"], base["span"], base["tang"]))
    ok = True
    for g in ("组2", "组3", "组4", "组5", "组6", "组7", "组8"):
        c = sig(g)
        if not c:
            print("  %s: 没有弧 ✗" % g)
            ok = False
            continue
        same = (c["n"] == base["n"] and abs(c["span"] - base["span"]) <= 0.02
                and c["rel"] == base["rel"] and c["tang"] == base["tang"])
        print("  %s: 弧 %d 个、跨度 %.2f、切线 %d 条 → %s%s" % (
            g, c["n"], c["span"], len(c["tang"]),
            "与组1 一致 ✓" if same else "不一致 ✗",
            "" if same else "  (切线 %s)" % c["tang"]))
        ok = ok and same
    return ok


def reset_and_place(br, with_centerline=True):
    """幂等重置：先清空每组芯窗范围内的弧与横线，再按组1 的芯窗重放。"""
    doc = br.active_document(0.0) or {}
    path0 = str(doc.get("file_path") or "")
    if path0:
        try:
            print("接管文档:", json.dumps(br.tool("app_claim_document",
                                                {"file_path": path0}) or {},
                                        ensure_ascii=False)[:140])
        except Exception as e:  # noqa: BLE001
            print("接管失败:", e)

    left_mm, bottom_mm = origin_of(br)
    arcs, trs = read_overlay(br)

    with open(LAYOUT_JSON, "r", encoding="utf-8") as f:
        D = json.load(f)["data"]
    cx = {}
    for o in D["overlay"]:
        g = o.get("group")
        if not g or not o.get("points"):
            continue
        xs = [p[0] for p in o["points"]]
        cx.setdefault(g, []).append((min(xs) + max(xs)) / 2.0 + left_mm)
    centers = {g: sum(v) / len(v) for g, v in cx.items()}
    base_c = centers["组1"]

    def which(o, is_arc):
        b = bbox_arc(o) if is_arc else bbox_track(o)
        c = (b[0] + b[2]) / 2.0
        best = None
        for g, gc in centers.items():
            d = abs(c - gc)
            if d <= 9.0 and (best is None or d < best[0]):
                best = (d, g)
        return best[1] if best else None

    per = {}
    for o in arcs:
        per.setdefault(which(o, True), {"a": [], "t": []})["a"].append(o)
    for o in trs:
        per.setdefault(which(o, False), {"a": [], "t": []})["t"].append(o)

    g1a = per.get("组1", {}).get("a", [])
    if not g1a:
        raise SystemExit("组1 没有弧，无法做基准")
    b1 = [bbox_arc(o) for o in g1a]
    c1x0, c1x1 = min(b[0] for b in b1), max(b[2] for b in b1)
    g1t = [o for o in per.get("组1", {}).get("t", [])
           if bbox_track(o)[0] >= c1x0 - 0.05 and bbox_track(o)[2] <= c1x1 + 0.05]
    g1c = []
    if with_centerline:
        for o in per.get("组1", {}).get("t", []):
            b = bbox_track(o)
            rel_y = (b[1] + b[3]) / 2 - bottom_mm
            if abs(b[1] - b[3]) < 0.2 and 13.5 <= rel_y <= 15.2:
                g1c.append(o)

    ops = []
    for g in ("组2", "组3", "组4", "组5", "组6", "组7", "组8"):
        gp = per.get(g) or {"a": [], "t": []}
        if not gp["a"]:
            print("!! %s 没有弧，跳过" % g)
            continue
        b = [bbox_arc(o) for o in gp["a"]]
        x0, x1 = min(v[0] for v in b), max(v[2] for v in b)
        for o in gp["a"]:
            ops.append({"scope": "active_doc", "object_type": "eArcObject",
                        "filter": "Layer=%s|X=%s|Y=%s|Radius=%s|StartAngle=%s|EndAngle=%s"
                        % (TOP, o["X"], o["Y"], o["Radius"], o["StartAngle"], o["EndAngle"])})
        for o in gp["t"]:
            bb = bbox_track(o)
            if bb[0] >= x0 - 0.05 and bb[2] <= x1 + 0.05:
                ops.append({"scope": "active_doc", "object_type": "eTrackObject",
                            "filter": "Layer=%s|X1=%s|Y1=%s|X2=%s|Y2=%s|Width=%s"
                            % (TOP, o["X1"], o["Y1"], o["X2"], o["Y2"], o["Width"])})

    print("清空条目：%d 个" % len(ops))
    r = br.tool("obj_delete", {"items": ops}) or {}
    print("清空结果：", json.dumps({k: r.get(k) for k in ("total", "total_deleted", "_raw")},
                                  ensure_ascii=False)[:300])

    add_arcs, add_tr = [], []
    for g in ("组2", "组3", "组4", "组5", "组6", "组7", "组8"):
        dx = centers[g] - base_c
        for o in g1a:
            add_arcs.append({"x_center": float(o["X"]) + mil(dx), "y_center": float(o["Y"]),
                             "radius": float(o["Radius"]),
                             "start_angle": float(o["StartAngle"]),
                             "end_angle": float(o["EndAngle"]),
                             "width": float(o["Width"]), "layer": TOP})
        for o in g1t:
            add_tr.append({"x1": float(o["X1"]) + mil(dx), "y1": float(o["Y1"]),
                           "x2": float(o["X2"]) + mil(dx), "y2": float(o["Y2"]),
                           "width": float(o["Width"]), "layer": TOP})
        if g in ("组2", "组3", "组4", "组5", "组6") and with_centerline:
            for o in g1c:
                add_tr.append({"x1": float(o["X1"]) + mil(dx), "y1": float(o["Y1"]),
                               "x2": float(o["X2"]) + mil(dx), "y2": float(o["Y2"]),
                               "width": float(o["Width"]), "layer": TOP})
    print("重放：弧 %d / 线 %d" % (len(add_arcs), len(add_tr)))
    ra = br.tool("pcb_place_arcs", {"arcs": add_arcs, "width": 4.0157, "layer": TOP}) or {}
    print("放弧：", {k: ra.get(k) for k in ("placed", "failed")})
    rt = br.tool("pcb_place_tracks", {"tracks": add_tr}) or {}
    print("放线：", {k: rt.get(k) for k in ("placed", "failed")})


def main():
    ap = argparse.ArgumentParser(description="把 TopOverlay 组芯窗改成与组1 同构")
    ap.add_argument("--apply", action="store_true", help="真正执行（默认只打印计划）")
    ap.add_argument("--no-centerline", action="store_true",
                    help="组2~组6 不复制组1 的中轴横线")
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--delete-only", action="store_true",
                    help="只删除计划里的原图元（新增已放好时用）")
    ap.add_argument("--reset", action="store_true",
                    help="幂等重置：清空每组芯窗再按组1 重放")
    args = ap.parse_args()

    br = ab.AltiumBridge(timeout=600.0)
    doc = br.ensure_active_claimed()
    print("当前文档：%s" % (doc.get("file_name") or doc.get("file_path")))
    try:
        if args.verify_only:
            sys.exit(0 if verify(br) else 1)
        plan, origin = build_plan(br, with_centerline=not args.no_centerline)
        print("板框原点（mm）：left=%.3f bottom=%.3f\n" % origin)
        print_plan(plan)
        out = os.path.join(HERE, "_tmp_20261212_iso_plan.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False, indent=1)
        print("\n计划已存：%s" % out)
        if not args.apply and not (args.reset or args.delete_only):
            print("\n（只读模式。确认无误后加 --apply 执行）")
            return 0
        if args.reset:
            reset_and_place(br, with_centerline=not args.no_centerline)
            print("\n校验：")
            ok = verify(br)
            print("\n%s" % ("通过 ✓" if ok else "!! 仍有不一致"))
            return 0 if ok else 1

        if args.delete_only:
            doc = br.active_document(0.0) or {}
            path0 = str(doc.get("file_path") or "")
            if path0:
                try:
                    br.tool("app_claim_document", {"file_path": path0})
                except Exception:  # noqa: BLE001
                    pass
            ops = [{"scope": "active_doc", "object_type": d["object_type"],
                    "filter": d["filter"]} for d in plan["deletes"]]
            r = br.tool("obj_delete", {"items": ops}) or {}
            print("删除：", json.dumps({k: r.get(k) for k in ("total", "total_deleted", "_raw")},
                                     ensure_ascii=False)[:400])
            print("\n校验：")
            ok = verify(br)
            print("\n%s" % ("通过 ✓" if ok else "!! 仍有不一致"))
            return 0 if ok else 1

        cp = apply_plan(br, plan)
        print("\n校验：")
        ok = verify(br)
        print("\n%s" % ("通过 ✓" if ok else "!! 有不一致，可用 app_restore_checkpoint 回滚"))
        return 0 if ok else 1
    finally:
        br.close()


if __name__ == "__main__":
    sys.exit(main())
