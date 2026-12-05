"""铺铜挖空：把选中的 Polygon Cutout 合并进铺铜外轮廓。

一个 Polygon 只有一条外环，没有孔洞的概念，所以完全闭合的挖空写不进
外轮廓。处理办法是从孔洞向最近的铺铜边开一条极细的缝
（``SLIT_WIDTH_MIL``），孔洞于是变成与外边界连通的缺口，结果仍是单一
外环；铺铜按新轮廓重建，cutout 删除，不再依赖 Altium 的 cutout 铺铜。

流程：
1. 选中一个 Polygon 铺铜和一个或多个 Polygon Pour Cutout（同层）；
2. scan() 只读校验：一次减去全部挖空，返回轮廓顶点与细缝数量；
3. apply() 删除 cutout 与原铺铜，按新轮廓重建并读回校验。
"""

from __future__ import annotations

import json
import math
import time

# shapely 只有「铺铜挖空 / 切缝」这几条路径用到。缺它时**不能让整个后端起不来**
# （2026-12-05 另一台设备就是这样：装完界面打得开，但状态接口全 502 → 看不到「指定 eda-agent」）。
try:
    from shapely.geometry import LineString, Polygon as SPolygon
    from shapely.ops import nearest_points
except Exception:  # noqa: BLE001
    class _MissingShapely:
        """占位：一旦被构造/调用就抛出带安装指引的错误。"""

        _HINT = "缺少 shapely，无法做铺铜/切缝几何运算。安装：python -m pip install shapely （其它功能不受影响）"

        def __init__(self, *args, **kwargs):
            raise RuntimeError(self._HINT)

        def __call__(self, *args, **kwargs):
            raise RuntimeError(self._HINT)

    LineString = SPolygon = nearest_points = _MissingShapely

from . import bridge_service

MIL = 0.0254
CLOSE_TOL_MIL = 0.1   # cutout 与铺铜边界的贴合容差
BOX_TOL_MIL = 1.0     # 对象边界与读回轮廓的允许偏差
SLIT_WIDTH_MIL = 0.2  # 闭合挖空引出细缝的宽度

_SCAN_CACHE: dict = {"at": 0.0, "sig": None, "data": None}


def _f(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _is_cutout(obj) -> bool:
    return "cutout" in str(obj.get("Descriptor") or "").lower()


def _is_pour(obj) -> bool:
    if _is_cutout(obj):
        return False
    if str(obj.get("Descriptor") or "").startswith("Polygon "):
        return True
    return (str(obj.get("ObjectId") or "") == "10"
            and str(obj.get("Name") or "") != "")


def _selected(br) -> tuple[dict, list[dict]]:
    r = br.tool("pcb_get_selected_objects", {
        "properties": "ObjectId,Layer,Net,Name,Descriptor,"
                      "BoundsLeft,BoundsBottom,BoundsRight,BoundsTop"
    })
    objs = (r or {}).get("objects") or []
    pours = [o for o in objs if _is_pour(o)]
    if not pours:
        shown = "; ".join(
            f"{o.get('Descriptor') or o.get('Name') or '?'}" for o in objs
        ) or "无"
        raise ValueError(
            "没有读到选中的 Polygon 铺铜。请确认：1) 选中的是 Polygon（不是 Region/实心铜）；"
            "2) 铺铜和 cutout 在同一层；3) 选中后立刻回来点检查。"
            f"当前后端看到 {len(objs)} 个选中对象：{shown}"
        )
    pour = pours[0]
    cuts = [o for o in objs if _is_cutout(o)]
    if not cuts:
        raise ValueError(
            "没有选中 Polygon Cutout：请按住 Shift 同时选中要并入铺铜的挖空。"
        )
    return pour, cuts


def _selection_sig(pour: dict, cut_objs: list[dict]) -> tuple:
    def obj_key(o: dict) -> tuple:
        return (
            str(o.get("Layer") or ""),
            str(o.get("Name") or ""),
            str(o.get("Net") or ""),
            round(_f(o.get("BoundsLeft")), 4),
            round(_f(o.get("BoundsBottom")), 4),
            round(_f(o.get("BoundsRight")), 4),
            round(_f(o.get("BoundsTop")), 4),
        )
    return (obj_key(pour), tuple(obj_key(c) for c in cut_objs))


def _slit_open(poly, width: float = SLIT_WIDTH_MIL):
    """Turn every hole in ``poly`` into a channel to the outside."""
    work = poly
    slits = 0
    while len(work.interiors) > 0:
        ring = max(work.interiors, key=lambda r: SPolygon(r).area)
        outer = work.exterior
        on_outer, on_ring = nearest_points(outer, ring)
        dx = on_outer.x - on_ring.x
        dy = on_outer.y - on_ring.y
        dist = math.hypot(dx, dy) or 1.0
        ux, uy = dx / dist, dy / dist
        reach = max(width * 2.0, 1.0)
        slit = LineString([
            (on_ring.x - ux * reach, on_ring.y - uy * reach),
            (on_outer.x + ux * reach, on_outer.y + uy * reach),
        ]).buffer(width / 2.0, cap_style=2)
        cut = work.difference(slit).buffer(0)
        if cut.geom_type == "MultiPolygon":
            raise ValueError(
                "细缝把铺铜切成了多块，无法用单一边界表示；"
                "请把闭合挖空挪离铺铜的窄颈处。"
            )
        if (cut.geom_type != "Polygon"
                or len(cut.interiors) >= len(work.interiors)):
            raise ValueError(
                "闭合挖空无法用细缝引出到外轮廓，请调整挖空的位置。"
            )
        work = cut
        slits += 1
    return work, slits


def _merge(pour_pts, cuts):
    """Return (outline, slit_count)."""
    sp = SPolygon(pour_pts).buffer(0)
    if sp.is_empty:
        raise ValueError("铺铜轮廓无效（面积为 0）")
    cut_union = None
    for c in cuts:
        cut = SPolygon(c["points"]).buffer(
            CLOSE_TOL_MIL, join_style=2, quad_segs=1)
        cut_union = cut if cut_union is None else cut_union.union(cut)
    diff = sp if cut_union is None else sp.difference(cut_union).buffer(0)
    if diff.is_empty:
        raise ValueError("挖空把铺铜全部去掉了")
    if diff.geom_type == "MultiPolygon":
        raise ValueError(
            "挖空把铺铜分成了多块，无法用单一边界表示；"
            "请调整挖空，让它在铺铜边缘开口但不切断铺铜。"
        )
    if diff.geom_type != "Polygon":
        raise ValueError(f"挖空后的形状无法处理：{diff.geom_type}")
    merged, slits = _slit_open(diff)
    return list(merged.exterior.coords)[:-1], slits


def _public(pour, cuts, outline, merged=None):
    xs = [p[0] for p in outline]
    ys = [p[1] for p in outline]
    return {
        "pour": {
            "name": pour.get("Name"),
            "layer": pour.get("Layer"),
            "net": pour.get("Net"),
            "vertices": len(outline),
            "bbox_mm": [round(min(xs) * MIL, 2), round(min(ys) * MIL, 2),
                        round(max(xs) * MIL, 2), round(max(ys) * MIL, 2)],
        },
        "cutouts": [
            {
                "points": len(c["points"]),
                "bbox_mm": [round(c["bbox"][0] * MIL, 2), round(c["bbox"][1] * MIL, 2),
                            round(c["bbox"][2] * MIL, 2), round(c["bbox"][3] * MIL, 2)],
            }
            for c in cuts
        ],
        "merged_vertices": len(merged) if merged else None,
    }


def _bbox(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _bounds_of(obj):
    return (_f(obj.get("BoundsLeft")), _f(obj.get("BoundsBottom")),
            _f(obj.get("BoundsRight")), _f(obj.get("BoundsTop")))


def _box_close(a, b, tol=BOX_TOL_MIL):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def _fmt_box(b):
    return f"{b[0]:.2f},{b[1]:.2f} ~ {b[2]:.2f},{b[3]:.2f}"


def _object_filter(obj):
    """Object type and filter that pick exactly the object that was selected."""
    layer = str(obj.get("Layer") or "")
    b = _bounds_of(obj)
    bounds = (f"BoundsLeft={b[0]:.4f}|BoundsBottom={b[1]:.4f}"
              f"|BoundsRight={b[2]:.4f}|BoundsTop={b[3]:.4f}")
    if _is_pour(obj):
        name = str(obj.get("Name") or "")
        return "ePolyObject", f"Layer={layer}|Name={name}|{bounds}"
    return "eRegionObject", f"Layer={layer}|{bounds}"


def _fast_layer_geometry(br, pour: dict, cut_objs: list[dict]):
    """高速无损路径：单次 `pcb_get_copper(kinds='polygon,region', layer=...)` 直接匹配
    直线边铺铜与全部选中 cutout，无需反复清空/重设 AD 选择集（28 次 IPC -> 1 次 IPC）。
    若含圆弧边或包围盒重叠歧义，则返回 None 回退逐对象 `pcb_object_outline` 路径。
    """
    layer = str(pour.get("Layer") or "")
    if not layer:
        return None
    if any(str(c.get("Layer") or "") != layer for c in cut_objs):
        raise ValueError("铺铜和 cutout 不在同一层")

    cu_items, per = br.read_copper_all("polygon,region", layer=layer, page_size=5000)
    pour_name = str(pour.get("Name") or "")
    pour_box = _bounds_of(pour)

    poly_hits = []
    reg_candidates = []
    for it in cu_items:
        k = it.get("k")
        raw = it.get("pts") or []
        if k == "polygon":
            if str(it.get("name") or "") != pour_name:
                continue
            if any(len(p) > 2 for p in raw):
                return None  # 含圆弧边，走 pcb_object_outline 折线离散路径
            pts = [(float(p[0]) / per, float(p[1]) / per) for p in raw if len(p) >= 2]
            if len(pts) < 3:
                continue
            bb = _bbox(pts)
            if _box_close(bb, pour_box, 0.5):
                poly_hits.append(pts)
        elif k == "region":
            if it.get("copper") is not False:
                continue
            if it.get("arcs") or any(len(p) > 2 for p in raw):
                continue
            pts = [(float(p[0]) / per, float(p[1]) / per) for p in raw if len(p) >= 2]
            if len(pts) < 3:
                continue
            reg_candidates.append((pts, _bbox(pts), it))

    if len(poly_hits) != 1:
        return None
    target = {
        "kind": "polygon",
        "layer": layer,
        "points": poly_hits[0],
        "bbox": _bbox(poly_hits[0]),
        "holes": 0,
    }

    cuts = []
    for co in cut_objs:
        want = _bounds_of(co)
        hits = [pts for pts, rb, _it in reg_candidates if _box_close(rb, want, 0.5)]
        if len(hits) != 1:
            return None
        cuts.append({
            "kind": "region",
            "layer": layer,
            "points": hits[0],
            "bbox": _bbox(hits[0]),
            "holes": 0,
        })
    return target, cuts


def _region_outline_by_box(br, layer: str, box, tol: float = 0.5):
    """Fallback region outline read when obj_select cannot isolate the cutout."""
    cu_items, per = br.read_copper_all("region", layer=layer, page_size=5000)
    found = []
    for it in cu_items:
        if it.get("copper") is not False:
            continue
        pts = [(float(p[0]) / per, float(p[1]) / per)
               for p in (it.get("pts") or []) if len(p) >= 2]
        if len(pts) < 3:
            continue
        if _box_close(_bbox(pts), box, tol):
            found.append(pts)
    if len(found) != 1:
        return None
    return found[0]


def _outline_for(br, obj):
    object_type, filt = _object_filter(obj)
    br.tool("obj_deselect_all", {})
    sel = br.tool("obj_select", {
        "object_type": object_type, "filter": filt,
    }) or {}
    matched = int(sel.get("matched") or 0)
    if matched != 1:
        if object_type == "eRegionObject":
            pts = _region_outline_by_box(
                br, str(obj.get("Layer") or ""), _bounds_of(obj))
            if pts:
                return {
                    "kind": "region",
                    "layer": str(obj.get("Layer") or ""),
                    "points": pts,
                    "bbox": _bbox(pts),
                    "holes": 0,
                }
        raise ValueError(
            f"无法单独选中对象：{obj.get('Descriptor') or obj.get('Layer')}"
            f"（筛选 {filt} 命中 {matched} 个）"
        )
    r = br.tool("pcb_object_outline", {
        "expansion": 0, "limit": 20,
    }) or {}
    objects = r.get("objects") or []
    if len(objects) != 1:
        raise ValueError(f"读不到对象轮廓：{obj.get('Descriptor')}")
    o = objects[0]
    outlines = o.get("outlines") or []
    if not outlines:
        raise ValueError(f"对象没有轮廓：{obj.get('Descriptor')}")
    pts = [(float(p[0]), float(p[1])) for p in outlines[0]
           if len(p) >= 2]
    if len(pts) < 3:
        raise ValueError(f"对象轮廓顶点不足：{obj.get('Descriptor')}")
    box = _bbox(pts)
    if object_type == "eRegionObject":
        want = _bounds_of(obj)
        if not _box_close(box, want):
            raise ValueError(
                f"读到的轮廓与选中 cutout 边界不符：{obj.get('Descriptor')}"
                f"（{_fmt_box(box)} vs {_fmt_box(want)}）"
            )
    return {
        "kind": str(o.get("kind") or ""),
        "layer": str(o.get("layer") or ""),
        "points": pts,
        "bbox": box,
        "holes": len(o.get("holes") or []),
    }


def _selected_geometry(br, pour: dict | None = None, cut_objs: list[dict] | None = None):
    """优先走单次 `pcb_get_copper` 快速路径，圆弧/重叠时自动回退逐对象轮廓读取。"""
    if pour is None or cut_objs is None:
        pour, cut_objs = _selected(br)

    fast = _fast_layer_geometry(br, pour, cut_objs)
    if fast is not None:
        target, cuts = fast
        return pour, cut_objs, target, cuts

    br.ensure_active_claimed()
    targets = [pour] + list(cut_objs)
    geos = []
    try:
        for obj in targets:
            geos.append(_outline_for(br, obj))
    finally:
        try:
            br.tool("obj_deselect_all", {})
            sel_items = []
            for obj in targets:
                object_type, filt = _object_filter(obj)
                sel_items.append({"object_type": object_type, "filter": filt})
            if sel_items:
                br.tool_items("obj_select", sel_items)
        except Exception:  # noqa: BLE001
            pass
    target = geos[0]
    cuts = geos[1:]
    layer = str(pour.get("Layer") or "")
    if any(g["layer"] != layer for g in geos):
        raise ValueError("铺铜和 cutout 不在同一层")
    return pour, cut_objs, target, cuts


def _polygon_readback(br, layer: str, name: str, net: str, pts):
    """Vertex count of the rebuilt polygon, or None when it is not there."""
    cu_items, per = br.read_copper_all("polygon", layer=layer, page_size=5000)
    want = _bbox(pts)
    for it in cu_items:
        if str(it.get("name") or "") != name:
            continue
        item_net = str(it.get("net") or "")
        if net and item_net and item_net != net:
            continue
        got = [(float(q[0]) / per, float(q[1]) / per)
               for q in (it.get("pts") or []) if len(q) >= 2]
        if len(got) < 3:
            continue
        if _box_close(_bbox(got), want) and abs(len(got) - len(pts)) <= 2:
            return len(got)
    return None


def scan() -> dict:
    br = bridge_service.get_bridge()
    pour, cut_objs = _selected(br)
    sig = _selection_sig(pour, cut_objs)
    pour, cut_objs, target, cuts = _selected_geometry(br, pour, cut_objs)
    layer = str(pour.get("Layer"))
    name = str(pour.get("Name"))
    pts = target["points"]
    merged, slits = _merge(pts, cuts)
    _SCAN_CACHE["at"] = time.time()
    _SCAN_CACHE["sig"] = sig
    _SCAN_CACHE["data"] = (target, cuts, merged, slits)

    info = _public(pour, cuts, pts, merged)
    info["ok"] = True
    info["mode"] = "merged_outline"
    info["slits"] = slits
    info["can_apply"] = True
    info["lines"] = [
        f"铺铜：{name}（{layer}，{info['pour']['net']}）",
        f"轮廓顶点：{len(pts)} → {len(merged)}",
        f"选中挖空：{len(cuts)} 个",
        (f"闭合挖空 {slits} 个：各开一条 {SLIT_WIDTH_MIL:g} mil 细缝，"
         "并入外轮廓" if slits else "边界开口：并入铺铜外轮廓"),
        "执行后会删除这些 cutout，并按新轮廓重建铺铜",
    ]
    return info


def apply() -> dict:
    br = bridge_service.get_bridge()
    pour, cut_objs = _selected(br)
    sig = _selection_sig(pour, cut_objs)
    if (_SCAN_CACHE["data"] is not None
            and _SCAN_CACHE["sig"] == sig
            and (time.time() - _SCAN_CACHE["at"]) <= 60.0):
        target, cuts, merged, slits = _SCAN_CACHE["data"]
    else:
        pour, cut_objs, target, cuts = _selected_geometry(br, pour, cut_objs)
        pts = target["points"]
        merged, slits = _merge(pts, cuts)
    _SCAN_CACHE["data"] = None

    layer = str(pour.get("Layer"))
    name = str(pour.get("Name"))
    net = str(pour.get("Net") or "")

    br.ensure_active_claimed()

    lines = []
    # 单次批量删除所有选中 cutout，并逐项校验均恰好命中 1 个对象后再删原铺铜
    cut_ops = []
    for obj in cut_objs:
        object_type, filt = _object_filter(obj)
        cut_ops.append({
            "object_type": object_type,
            "scope": "active_doc",
            "filter": filt,
        })
    del_replies = br.batch_delete(cut_ops)
    for c, r in zip(cuts, del_replies):
        deleted = int((r or {}).get("deleted") or (r or {}).get("matched") or 0)
        x1, y1 = c["bbox"][0], c["bbox"][1]
        lines.append(f"删除 cutout ({x1:.2f},{y1:.2f}) → {deleted}")
        if deleted != 1:
            raise ValueError(
                f"删除 cutout ({x1:.2f},{y1:.2f}) 命中 {deleted} 个对象，"
                "已停止：铺铜尚未重建，请检查该处是否有重叠对象。"
            )

    object_type, filt = _object_filter(pour)
    r_pour = br.batch_delete([{
        "object_type": object_type,
        "scope": "active_doc",
        "filter": filt,
    }])
    deleted = int((r_pour[0] if r_pour else {}).get("deleted") or 0)
    lines.append(f"删除原铺铜 → {deleted}")
    if deleted != 1:
        raise ValueError(
            f"删除原铺铜命中 {deleted} 个对象，已停止（尚未新建）；"
            "同名同层有多块铺铜时请只选中一块。"
        )

    pl = br.tool("pcb_place_polygon", {
        "points": [[round(x, 4), round(y, 4)] for x, y in merged],
        "net": net,
        "layer": layer,
        "name": name,
        "pour_over": True,
        "remove_dead": True,
        "pour": True,
    })
    if not (isinstance(pl, dict) and pl.get("placed")):
        raise ValueError(f"新铺铜创建失败：{json.dumps(pl, ensure_ascii=False)[:300]}")
    lines.append(f"重建铺铜：{pl.get('vertices')} 个顶点，poured={pl.get('poured')}")

    back = _polygon_readback(br, layer, name, net, merged)
    if back is None:
        lines.append("⚠ 读回没有找到新铺铜，请在 AD 中确认外形")
    else:
        lines.append(f"已校验：新铺铜 {back} 个顶点，与合并结果一致")
    if slits:
        lines.append(
            f"闭合挖空 {slits} 个：各开一条 {SLIT_WIDTH_MIL:g} mil 细缝")
    lines.append("铺铜已按新轮廓重建")
    return {"ok": True, "pour": name, "mode": "merged_outline",
            "vertices": len(merged), "slits": slits, "lines": lines}
