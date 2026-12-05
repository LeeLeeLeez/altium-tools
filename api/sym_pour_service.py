"""Make a selected polygon pour symmetric about a selected vertical line.

The base side is either the left or the right contour. The boundary is cut
at the two axis crossings, the chosen arc is kept, and its mirror closes the
polygon. Nothing is mirrored across the pour's own bbox; the selected line is
the only axis.
"""

from __future__ import annotations

from . import bridge_service

AXIS_TOL = 1e-6
MATCH_TOL = 0.5


def _f(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _selection(br):
    sel = br.tool("pcb_get_selected_objects", {
        "properties": "Layer,Name,Net,X1,Y1,X2,Y2,"
                      "BoundsLeft,BoundsBottom,BoundsRight,BoundsTop,Descriptor",
    }) or {}
    objs = sel.get("objects") or []
    lines = []
    pours = []
    for o in objs:
        layer = str(o.get("Layer") or "")
        if layer == "TopOverlay":
            try:
                x1, y1 = _f(o["X1"]), _f(o["Y1"])
                x2, y2 = _f(o["X2"]), _f(o["Y2"])
            except KeyError:
                continue
            if abs(x2 - x1) <= 0.5 and abs(y2 - y1) > 1.0:
                lines.append((x1, y1, x2, y2))
            continue
        if layer in ("TopLayer", "BottomLayer") or layer.startswith("MidLayer"):
            if o.get("Name") and o.get("BoundsLeft") is not None:
                pours.append(o)
    if len(lines) != 1:
        raise ValueError("请只选中一条竖直的 TopOverlay 对称线")
    if len(pours) != 1:
        raise ValueError("请只选中一块目标铺铜")
    line = lines[0]
    return (line[0] + line[2]) / 2, pours[0]


def _outline(br, pour):
    layer = str(pour["Layer"])
    name = str(pour["Name"])
    bounds = (_f(pour["BoundsLeft"]), _f(pour["BoundsBottom"]),
              _f(pour["BoundsRight"]), _f(pour["BoundsTop"]))
    cu_items, per = br.read_copper_all("polygon", layer=layer, page_size=5000)
    hits = []
    for it in cu_items:
        if str(it.get("name") or "") != name:
            continue
        raw = it.get("pts") or []
        if any(len(p) > 2 for p in raw):
            raise ValueError("选中铺铜含圆弧边，当前只支持全直线轮廓")
        pts = [(p[0] / per, p[1] / per) for p in raw if len(p) >= 2]
        if len(pts) < 3:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        bb = (min(xs), min(ys), max(xs), max(ys))
        if all(abs(a - b) <= MATCH_TOL for a, b in zip(bounds, bb)):
            hits.append((it, pts, bounds))
    if len(hits) != 1:
        raise ValueError(f"同名铺铜匹配到 {len(hits)} 块，请重新选中目标铺铜")
    return hits[0]


def _clean(points):
    out = []
    for p in points:
        if not out or abs(out[-1][0] - p[0]) > 1e-6 or abs(out[-1][1] - p[1]) > 1e-6:
            out.append(p)
    if len(out) > 1 and abs(out[0][0] - out[-1][0]) < 1e-6 and abs(out[0][1] - out[-1][1]) < 1e-6:
        out.pop()
    return out


def _axis_arc(pts, x0, base):
    pts = _clean(pts)
    n = len(pts)
    aug = []
    for i, p in enumerate(pts):
        aug.append(p)
        q = pts[(i + 1) % n]
        if abs(q[0] - p[0]) < 1e-9:
            continue
        t = (x0 - p[0]) / (q[0] - p[0])
        if t <= 1e-9 or t >= 1 - 1e-9:
            continue
        aug.append((x0, p[1] + t * (q[1] - p[1])))

    axis_idx = [i for i, p in enumerate(aug) if abs(p[0] - x0) <= AXIS_TOL]
    uniq = []
    for i in axis_idx:
        if not uniq or abs(aug[uniq[-1]][1] - aug[i][1]) > 1e-5:
            uniq.append(i)
    if len(uniq) >= 2 and abs(aug[uniq[0]][1] - aug[uniq[-1]][1]) <= 1e-5:
        uniq.pop()
    if len(uniq) < 2:
        raise ValueError("对称线与目标铺铜轮廓没有两个交点")

    side = -1 if base == "left" else 1
    candidates = []
    m = len(aug)
    for ii in range(len(uniq)):
        for jj in range(len(uniq)):
            if ii == jj:
                continue
            a, b = uniq[ii], uniq[jj]
            arc = []
            k = a
            while True:
                arc.append(aug[k])
                if k == b:
                    break
                k = (k + 1) % m
            inner = arc[1:-1]
            if not inner:
                continue
            if any((p[0] - x0) * side > AXIS_TOL for p in inner):
                if any((p[0] - x0) * side <= -AXIS_TOL for p in inner):
                    continue
                candidates.append(arc)
    if not candidates:
        raise ValueError(f"没有找到完整的{'左' if side < 0 else '右'}侧轮廓")
    best = max(candidates, key=lambda arc: (
        sum(1 for p in arc[1:-1] if (p[0] - x0) * side > AXIS_TOL),
        sum(abs(p[0] - x0) for p in arc),
    ))
    mirrored = [(2 * x0 - p[0], p[1]) for p in best]
    poly = _clean(best + list(reversed(mirrored))[1:-1])
    if len(poly) < 3:
        raise ValueError("镜像后轮廓顶点不足")
    return best, poly


def adjust(base: str = "left") -> dict:
    base = str(base or "left").lower()
    if base not in ("left", "right"):
        raise ValueError("base 只能是 left 或 right")
    br = bridge_service.get_bridge()
    doc = br.ensure_active_claimed()
    path = str(doc.get("file_path") or "")
    if not path:
        raise ValueError("当前没有活动 PCB")

    x0, pour = _selection(br)
    item, pts, bounds = _outline(br, pour)
    _base_arc, poly = _axis_arc(pts, x0, base)
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    new_bounds = (min(xs), min(ys), max(xs), max(ys))
    layer = str(pour["Layer"])
    name = str(pour["Name"])
    net = str(pour.get("Net") or item.get("net") or "")

    f = (f"Layer={layer}|Name={name}|BoundsLeft={bounds[0]:.4f}"
         f"|BoundsBottom={bounds[1]:.4f}|BoundsRight={bounds[2]:.4f}"
         f"|BoundsTop={bounds[3]:.4f}")
    deleted = br.tool("obj_delete", {"items": [{
        "object_type": "ePolyObject", "scope": "active_doc", "filter": f,
    }]}) or {}
    if int(deleted.get("total_deleted") or 0) != 1:
        raise ValueError(f"目标铺铜删除数量异常：{deleted.get('total_deleted')}，未放置新轮廓")

    placed = br.tool("pcb_place_polygon", {
        "points": [[round(x, 4), round(y, 4)] for x, y in poly],
        "net": net, "layer": layer, "name": name,
        "pour_over": True, "remove_dead": False, "pour": False,
    }) or {}
    if not placed.get("placed"):
        raise ValueError("新轮廓放置失败")
    rep = br.tool("pcb_repour_polygons", {
        "names": [name], "clean_first": True, "timeout": 300,
    }) or {}

    chk_items, per = br.read_copper_all("polygon", layer=layer, page_size=5000)
    got = None
    best_score = 1e30
    for it in chk_items:
        if str(it.get("name") or "") != name:
            continue
        p = [(q[0] / per, q[1] / per) for q in (it.get("pts") or [])
             if len(q) >= 2]
        if len(p) < 3:
            continue
        xs2 = [q[0] for q in p]
        ys2 = [q[1] for q in p]
        bb2 = (min(xs2), min(ys2), max(xs2), max(ys2))
        score = sum(abs(a - b) for a, b in zip(new_bounds, bb2))
        if score < best_score:
            best_score = score
            got = p
    if not got:
        raise ValueError("调整后找不到目标铺铜")
    err = max(min((2 * x0 - x - qx) ** 2 + (y - qy) ** 2
                  for qx, qy in got) ** 0.5 for x, y in got)

    lines = [
        f"铺铜：{name}（{layer}）",
        f"对称轴：X={round(x0, 4)} mil；基准：{'左' if base == 'left' else '右'}轮廓",
        f"顶点：{len(got)}；对称误差：{round(err, 6)} mil",
        f"边界 mm：{round(new_bounds[0] * 0.0254, 2)} ~ {round(new_bounds[2] * 0.0254, 2)}",
        f"Repour：{'成功' if rep.get('repoured') else '未返回成功'}",
    ]
    return {
        "ok": True,
        "board_path": path,
        "name": name,
        "layer": layer,
        "base": base,
        "axis_mil": round(x0, 4),
        "vertices": len(got),
        "symmetry_error_mil": round(err, 6),
        "bounds_mil": [round(v, 4) for v in new_bounds],
        "repour": rep,
        "lines": lines,
    }
