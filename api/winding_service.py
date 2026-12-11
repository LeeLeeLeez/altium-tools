"""绕组矩阵绘制：上绕线柱单元。

用户在 Altium 中选中磁芯单元最左、最右两颗 MOS，服务：
1. 读取两颗 MOS 的位号与包围盒，确定绕组范围；
2. 在范围内找出 Top / L1-B / L2-A 上的铺铜与 fill；
3. 给出层映射（Top→Bot、L1-B→L7/L9/L15-B、L2-A→L8/L10/L16-A）
   与待复制元素清单；
4. 用户确认后按清单执行复制（同坐标）。

限制：只处理 TopLayer / MidLayer1(L1-B) / MidLayer2(L2-A) 三种源层。
"""

from __future__ import annotations

import json
import time
import uuid

from . import bridge_service

TOP = "TopLayer"
L1B = "MidLayer1"   # L1-B
L2A = "MidLayer2"   # L2-A

COPPER_LAYERS = [
    TOP, L1B, L2A,
    "MidLayer3", "MidLayer4", "MidLayer5", "MidLayer6",
    "MidLayer7", "MidLayer8", "MidLayer9", "MidLayer10",
    "MidLayer11", "MidLayer12", "MidLayer13", "MidLayer14",
    "MidLayer15", "MidLayer16", "BottomLayer",
]
COPPER_SET = set(COPPER_LAYERS)

MAP = {
    TOP: [("BottomLayer", "BOT")],
    L1B: [("MidLayer7", "L7B"), ("MidLayer9", "L9B"), ("MidLayer15", "L15B")],
    L2A: [("MidLayer8", "L8A"), ("MidLayer10", "L10A"), ("MidLayer16", "L16A")],
}

_LAST = None
_GC_TARGET_LAST = None
_GC_PROGRESS = {
    "running": False, "percent": 0, "stage": "", "done": 0,
    "total": 0, "error": "",
}
_AXIS_Y = None
_SHIFT_MIL = None

LAYER_LABEL = {
    TOP: "Top", L1B: "L1-B", L2A: "L2-A",
    "MidLayer3": "L3-P", "MidLayer4": "L4-P", "MidLayer5": "L5-P",
    "MidLayer6": "L6-P", "MidLayer7": "L7-B", "MidLayer8": "L8-A",
    "MidLayer9": "L9-B", "MidLayer10": "L10-A", "MidLayer11": "L11-P",
    "MidLayer12": "L12-P", "MidLayer13": "L13-P", "MidLayer14": "L14-P",
    "MidLayer15": "L15-B", "MidLayer16": "L16-A", "BottomLayer": "Bot",
    "MultiLayer": "过孔",
}


def _is_p_layer(layer: str) -> bool:
    s = str(layer or "")
    return "-P" in str(LAYER_LABEL.get(s, s)) or "-P" in s


def _f(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _components(br):
    return {"components": _component_index(br)}


def _selected_all(br):
    sel = br.tool("pcb_get_selected_objects", {
        "properties": "ObjectId,Layer,Name,Component,Descriptor,X,Y,"
                      "X1,Y1,X2,Y2,"
                      "BoundsLeft,BoundsBottom,BoundsRight,BoundsTop"
    }) or {}
    return sel.get("objects") or []


def _selected_designators_from_objs(objs, comps):
    comp_names = {c.get("designator") for c in comps}
    found = set()
    pts = []
    for o in objs:
        if str(o.get("Layer")) == "TopOverlay":
            continue
        name = str(o.get("Component") or o.get("Name") or "")
        if name and name in comp_names:
            found.add(name)
        try:
            x = float(o.get("X") or 0)
            y = float(o.get("Y") or 0)
        except (TypeError, ValueError):
            x = y = 0.0
        if not x and o.get("BoundsLeft") is not None:
            x = (_f(o["BoundsLeft"]) + _f(o["BoundsRight"])) / 2
            y = (_f(o["BoundsBottom"]) + _f(o["BoundsTop"])) / 2
        if x or y:
            pts.append((x, y))
    if len(found) < 2 and pts:
        for (x, y) in pts:
            for c in comps:
                b = c.get("bbox") or {}
                if (_f(b.get("x1")) <= x <= _f(b.get("x2"))
                        and _f(b.get("y1")) <= y <= _f(b.get("y2"))):
                    found.add(str(c.get("designator") or ""))
    return [x for x in found if x]


def _selected_designators(br, comps):
    return _selected_designators_from_objs(_selected_all(br), comps)


def _selected_lines_from_objs(objs):
    out = []
    for o in objs:
        if str(o.get("Layer")) != "TopOverlay" or not o.get("X1"):
            continue
        try:
            x1, y1 = float(o["X1"]), float(o["Y1"])
            x2, y2 = float(o["X2"]), float(o["Y2"])
        except (TypeError, ValueError, KeyError):
            continue
        if abs(y1 - y2) <= 0.5 and abs(x1 - x2) > 1.0:
            out.append({"y": (y1 + y2) / 2,
                        "x1": min(x1, x2), "x2": max(x1, x2)})
    return out


def _selected_lines(br):
    return _selected_lines_from_objs(_selected_all(br))


def _range_of(left, right):
    bl = left.get("bbox") or {}
    br_ = right.get("bbox") or {}
    return {
        "x1": min(_f(bl.get("x1")), _f(br_.get("x1"))),
        "y1": min(_f(bl.get("y1")), _f(br_.get("y1"))),
        "x2": max(_f(bl.get("x2")), _f(br_.get("x2"))),
        "y2": max(_f(bl.get("y2")), _f(br_.get("y2"))),
    }


def _inside_center(bbox, rng, tol=0.0):
    cx = (bbox[0] + bbox[2]) / 2
    cy = (bbox[1] + bbox[3]) / 2
    return (rng["x1"] - tol <= cx <= rng["x2"] + tol
            and rng["y1"] - tol <= cy <= rng["y2"] + tol)


def _intersects(bbox, rng, tol=0.0):
    a, b, c, d = bbox
    return not (c < rng["x1"] - tol or a > rng["x2"] + tol
                or d < rng["y1"] - tol or b > rng["y2"] + tol)


def _expand_rng(rng, margin=0.0):
    return {"x1": rng["x1"] - margin, "y1": rng["y1"] - margin,
            "x2": rng["x2"] + margin, "y2": rng["y2"] + margin}


def _all_polygons_fast(br) -> list[dict]:
    """单次大页 `pcb_get_copper(kinds='polygon')` 读取全板所有铺铜及其轮廓顶点，
    替代慢速 `pcb_get_polygons`（灌铜面积重算 4~38s）+ 逐个 `pcb_get_pour_outline`（200+ 次 IPC）。
    """
    cu_items, per = br.read_copper_all("polygon", page_size=10000)
    out = []
    for it in cu_items:
        layer = str(it.get("layer") or "")
        raw = it.get("pts") or []
        pts = [(p[0] / per, p[1] / per) for p in raw if len(p) >= 2]
        if len(pts) < 3:
            continue
        xs = [q[0] for q in pts]
        ys = [q[1] for q in pts]
        bbox = (min(xs), min(ys), max(xs), max(ys))
        out.append({
            "type": "polygon",
            "index": -1,
            "name": str(it.get("name") or ""),
            "net": it.get("net"),
            "layer": layer,
            "bbox": bbox,
            "pts": pts,
        })
    return out


def _scan_elements_in_range(br, rng, exclude_p_layers: bool = False):
    """一次性批量采集指定范围内的 (polys, fills, regions, cutouts, vias)：
    将原本 40+ 次串行 IPC 压缩为 2~3 次批量 IPC。
    """
    rng = _expand_rng(rng)
    allowed_layers = (
        [l for l in COPPER_LAYERS if not _is_p_layer(l)]
        if exclude_p_layers else COPPER_LAYERS
    )
    allowed_set = set(allowed_layers)
    polys = []
    vias = []

    cu_items, per = br.read_copper_all("polygon,via", page_size=20000)
    for it in cu_items:
        k = it.get("k")
        if k == "polygon":
            layer = str(it.get("layer") or "")
            if layer not in allowed_set:
                continue
            raw = it.get("pts") or []
            pts = [(p[0] / per, p[1] / per) for p in raw if len(p) >= 2]
            if len(pts) < 3:
                continue
            xs = [q[0] for q in pts]
            ys = [q[1] for q in pts]
            bbox = (min(xs), min(ys), max(xs), max(ys))
            if not _inside_center(bbox, rng):
                continue
            polys.append({
                "type": "polygon", "index": -1,
                "name": it.get("name"), "net": it.get("net"),
                "layer": layer, "bbox": bbox, "pts": pts,
            })
        elif k == "via":
            vv = it.get("v") or []
            if len(vv) < 2:
                continue
            x, y = vv[0] / per, vv[1] / per
            size = vv[2] / per if len(vv) > 2 else 0.0
            hole = vv[3] / per if len(vv) > 3 else 0.0
            if not _intersects((x, y, x, y), rng):
                continue
            vias.append({
                "type": "via", "name": "Via", "net": it.get("net"),
                "layer": "MultiLayer", "bbox": (x, y, x, y),
                "x": x, "y": y, "size": size, "hole": hole, "pts": [],
            })

    queries = [{
        "object_type": "eFillObject",
        "properties": "Layer,Net,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
        "scope": "active_doc", "limit": 2000,
    }]
    for layer in allowed_layers:
        queries.append({
            "object_type": "eRegionObject",
            "properties": "Name,Layer,Net,Kind,BoundsLeft,BoundsBottom,"
                          "BoundsRight,BoundsTop",
            "filter": f"Layer={layer}",
            "scope": "active_doc", "limit": 1500,
        })
    q_replies = br.tool_items("obj_query", queries)

    fills = []
    fill_res = q_replies[0] if q_replies else {}
    for f in (fill_res.get("objects") or []):
        layer = str(f.get("Layer"))
        if layer not in allowed_set:
            continue
        bbox = (_f(f.get("BoundsLeft")), _f(f.get("BoundsBottom")),
                _f(f.get("BoundsRight")), _f(f.get("BoundsTop")))
        if not _inside_center(bbox, rng):
            continue
        fills.append({
            "type": "fill", "name": "", "net": f.get("Net"),
            "layer": layer, "bbox": bbox, "pts": [],
        })

    reg_hits = []
    cut_hits = []
    needed_layers = []
    for r in q_replies[1:]:
        for x in ((r or {}).get("objects") or []):
            layer = str(x.get("Layer") or "")
            if layer not in allowed_set:
                continue
            name = str(x.get("Name") or "")
            kind = str(x.get("Kind") or "")
            is_named_reg = name.endswith("_REGION")
            is_cutout = (kind == "cutout")
            if not is_named_reg and not is_cutout:
                continue
            bbox = (_f(x.get("BoundsLeft")), _f(x.get("BoundsBottom")),
                    _f(x.get("BoundsRight")), _f(x.get("BoundsTop")))
            if not _inside_center(bbox, rng):
                continue
            if layer not in needed_layers:
                needed_layers.append(layer)
            if is_named_reg:
                reg_hits.append((x, layer, name, bbox))
            if is_cutout:
                cut_hits.append((x, layer, name, bbox))

    copper_regs_by_layer: dict[str, list[tuple]] = {}
    all_regs_by_layer: dict[str, list[tuple]] = {}
    if needed_layers:
        rc_replies = br.tool_items("pcb_get_copper", [
            {"kinds": "region", "layer": l, "limit": 5000}
            for l in needed_layers
        ])
        for l, rc in zip(needed_layers, rc_replies):
            per_l = float((rc or {}).get("coord_per_mil") or 10000.0)
            c_list = []
            a_list = []
            for it in ((rc or {}).get("copper") or []):
                pts = it.get("pts") or []
                if len(pts) < 3:
                    continue
                pp = [(p[0] / per_l, p[1] / per_l) for p in pts if len(p) >= 2]
                if len(pp) < 3:
                    continue
                xs = [p[0] for p in pp]
                ys = [p[1] for p in pp]
                rb = (min(xs), min(ys), max(xs), max(ys))
                a_list.append((rb, pp))
                if not it.get("pour"):
                    c_list.append((rb, pp))
            copper_regs_by_layer[l] = c_list
            all_regs_by_layer[l] = a_list

    regions = []
    for x, layer, name, bbox in reg_hits:
        pts = next((pp for rb, pp in copper_regs_by_layer.get(layer, ())
                    if all(abs(a - b) <= 0.1 for a, b in zip(bbox, rb))), [])
        regions.append({
            "type": "region", "name": name,
            "net": x.get("Net"), "layer": layer,
            "bbox": bbox, "pts": pts,
        })

    cutouts = []
    for x, layer, name, bbox in cut_hits:
        pts = next((pp for rb, pp in all_regs_by_layer.get(layer, ())
                    if all(abs(a - b) <= 0.1 for a, b in zip(bbox, rb))), None)
        if not pts:
            continue
        cutouts.append({
            "type": "cutout", "name": name,
            "net": x.get("Net"), "layer": layer,
            "bbox": bbox, "pts": pts,
        })

    return polys, fills, regions, cutouts, vias


def _polygons_in(br, rng):
    rng = _expand_rng(rng)
    return [p for p in _all_polygons_fast(br)
            if p["layer"] in COPPER_SET and _inside_center(p["bbox"], rng)]


def _fills_in(br, rng):
    rng = _expand_rng(rng)
    out = []
    r = br.tool("obj_query", {
        "object_type": "eFillObject",
        "properties": "Layer,Net,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
        "scope": "active_doc", "limit": 2000,
    }) or {}
    for f in (r.get("objects") or []):
        layer = str(f.get("Layer"))
        if layer not in COPPER_SET:
            continue
        bbox = (_f(f.get("BoundsLeft")), _f(f.get("BoundsBottom")),
                _f(f.get("BoundsRight")), _f(f.get("BoundsTop")))
        if not _inside_center(bbox, rng):
            continue
        out.append({"type": "fill", "name": "", "net": f.get("Net"),
                    "layer": layer, "bbox": bbox, "pts": []})
    return out


def _vias_in(br, rng):
    rng = _expand_rng(rng)
    out = []
    cu_items, per = br.read_copper_all("via", page_size=20000)
    for it in cu_items:
        vv = it.get("v") or []
        if len(vv) < 2:
            continue
        x, y = vv[0] / per, vv[1] / per
        size = vv[2] / per if len(vv) > 2 else 0.0
        hole = vv[3] / per if len(vv) > 3 else 0.0
        if not _intersects((x, y, x, y), rng):
            continue
        out.append({"type": "via", "name": "Via", "net": it.get("net"),
                    "layer": "MultiLayer", "bbox": (x, y, x, y),
                    "x": x, "y": y, "size": size, "hole": hole, "pts": []})
    return out


def _regions_in(br, rng):
    return _scan_elements_in_range(br, rng)[2]


def _cutouts_in(br, rng):
    return _scan_elements_in_range(br, rng)[3]


def _cutout_keys(br):
    q = br.tool("obj_query", {
        "object_type": "eRegionObject",
        "properties": "Layer,Kind,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
        "filter": "Kind=cutout",
        "scope": "active_doc", "limit": 5000,
    }) or {}
    keys = set()
    for x in (q.get("objects") or []):
        keys.add((str(x.get("Layer") or ""),
                  round(_f(x.get("BoundsLeft")), 2),
                  round(_f(x.get("BoundsBottom")), 2),
                  round(_f(x.get("BoundsRight")), 2),
                  round(_f(x.get("BoundsTop")), 2)))
    return keys


def _vias_have_set(br) -> set[tuple[float, float]]:
    cu_items, per = br.read_copper_all("via", page_size=20000)
    vias_have = set()
    for it in cu_items:
        vv = it.get("v") or []
        if len(vv) >= 2:
            vias_have.add((round(vv[0] / per, 2), round(vv[1] / per, 2)))
    return vias_have


def _tent_vias(br, vias):
    """Tent placed vias in one bridge call, never one obj_modify per via."""
    pts = [{"x": float(v["x"]), "y": float(v["y"])} for v in vias
           if v.get("x") is not None and v.get("y") is not None]
    if not pts:
        return {}
    try:
        return br.tool("pcb_set_via_tenting", {
            "points": pts, "top": True, "bottom": True,
        }) or {}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc), "matched": 0, "changed": 0, "failed": len(pts)}


def _place_cutout(br, pts, layer, name):
    return _place_cutouts_batch(br, [(pts, layer, name)])[0]


def _place_cutouts_batch(br, tasks: list[tuple]) -> list[bool]:
    """两步批量创建铺铜挖空：批量 pcb_place_region + 批量 obj_modify(Kind=cutout)。"""
    if not tasks:
        return []
    reg_payloads = [{
        "points": [[round(x, 4), round(y, 4)] for x, y in pts],
        "layer": layer, "net": "", "name": name,
    } for pts, layer, name in tasks]
    placed_replies = br.tool_items("pcb_place_region", reg_payloads)

    outcomes = [False] * len(tasks)
    ok_indices = []
    mod_ops = []
    for i, ((_pts, layer, name), r) in enumerate(zip(tasks, placed_replies)):
        if isinstance(r, dict) and (r.get("placed") or r.get("success")):
            ok_indices.append(i)
            mod_ops.append({
                "object_type": "eRegionObject",
                "filter": f"Layer={layer}|Name={name}",
                "set": "Kind=cutout",
                "scope": "active_doc",
            })
    if mod_ops:
        mod_replies = br.batch_modify(mod_ops)
        for i, m in zip(ok_indices, mod_replies):
            if isinstance(m, dict) and (
                int(m.get("matched") or 0) >= 1 or m.get("success") is True
            ):
                outcomes[i] = True
    return outcomes


def _component_index(br):
    r = br.tool("obj_query", {
        "object_type": "eComponentObject",
        "properties": "X,Y,Layer,Name",
        "scope": "active_doc", "limit": 3000,
    }) or {}
    out = []
    for o in (r.get("objects") or []):
        name = str(o.get("Name") or "")
        if not name:
            continue
        x = _f(o.get("X")); y = _f(o.get("Y"))
        out.append({"designator": name, "x": x, "y": y,
                    "layer": str(o.get("Layer") or ""),
                    "bbox": {"x1": x, "y1": y, "x2": x, "y2": y}})
    return out


def _component_bboxes(br, designators: list[str]) -> dict[str, dict | None]:
    if not designators:
        return {}
    replies = br.tool_items(
        "pcb_get_component_pads",
        [{"designator": d} for d in designators],
    )
    out: dict[str, dict | None] = {}
    for d, pads in zip(designators, replies):
        xs = []
        ys = []
        for p in ((pads or {}).get("pads") or []):
            try:
                xs.append(float(p["x"]))
                ys.append(float(p["y"]))
            except (KeyError, TypeError, ValueError):
                continue
        out[d] = ({"x1": min(xs), "y1": min(ys), "x2": max(xs), "y2": max(ys)}
                  if xs else None)
    return out


def _component_bbox(br, designator):
    return _component_bboxes(br, [designator]).get(designator)


def _plan(br, include_vias: bool = False, exclude_p_layers: bool = False):
    comps = _component_index(br)
    sel_objs = _selected_all(br)
    desigs = _selected_designators_from_objs(sel_objs, comps)
    if len(desigs) < 2:
        shown = "; ".join(
            str(o.get("Descriptor") or o.get("Name") or o.get("Layer") or "?")
            for o in sel_objs
        ) or "无"
        raise ValueError(
            "请在 Altium 里同时选中 4 个对象：最左 MOS、最右 MOS、"
            "上水平 TopOverlay 线、下水平 TopOverlay 线。"
            f"当前识别到 {len(desigs)} 颗：{desigs}。"
            f"后端实际读到 {len(sel_objs)} 个选中对象：{shown}"
        )
    picked = [c for c in comps if str(c.get("designator")) in desigs]
    bboxes = _component_bboxes(br, [str(c.get("designator")) for c in picked])
    for c in picked:
        b = bboxes.get(str(c.get("designator")))
        if b:
            c["bbox"] = b
    picked.sort(key=lambda c: _f((c.get("bbox") or {}).get("x1")))
    left, right = picked[0], picked[-1]
    if left is right:
        raise ValueError("最左和最右识别为同一颗，请重新选择两颗 MOS。")
    lines = _selected_lines_from_objs(sel_objs)
    if len(lines) < 2:
        raise ValueError(
            "请同时选中上、下两根水平 TopOverlay 线（与左右两颗 MOS 共 4 个对象）。"
            f"当前识别到 {len(lines)} 根水平线。"
        )
    lines.sort(key=lambda x: x["y"])
    bottom, top = lines[0], lines[-1]
    if abs(top["y"] - bottom["y"]) < 1.0:
        raise ValueError("上、下两根水平线几乎重合，无法确定绕组高度。")
    rng = {
        "x1": _f((left.get("bbox") or {}).get("x1")),
        "y1": bottom["y"],
        "x2": _f((right.get("bbox") or {}).get("x2")),
        "y2": top["y"],
    }

    polys, fills, regions, cutouts, vias = _scan_elements_in_range(
        br, rng, exclude_p_layers=exclude_p_layers)
    elements = polys + fills + regions + cutouts
    if include_vias:
        elements = elements + vias
    if not elements:
        raise ValueError("两颗 MOS 之间没有找到铺铜 / fill / Region / 过孔。")

    layers = []
    for src in (TOP, L1B, L2A):
        if any(e["layer"] == src for e in elements):
            layers.append({
                "source": src,
                "source_label": LAYER_LABEL.get(src, src),
                "destinations": [
                    {"layer": d, "label": LAYER_LABEL.get(d, d), "tag": tag}
                    for d, tag in MAP[src]
                ],
            })

    return {
        "left": {"designator": left.get("designator"),
                 "layer": left.get("layer"), "bbox": left.get("bbox")},
        "right": {"designator": right.get("designator"),
                  "layer": right.get("layer"), "bbox": right.get("bbox")},
        "range": rng,
        "range_mm": [round(rng["x1"] * 0.0254, 2), round(rng["y1"] * 0.0254, 2),
                     round(rng["x2"] * 0.0254, 2), round(rng["y2"] * 0.0254, 2)],
        "bottom_line_y": round(bottom["y"], 4),
        "top_line_y": round(top["y"], 4),
        "mapping": layers,
        "copy_count": sum(1 for e in elements if e["layer"] in MAP),
        "layers": [
            {"layer": l, "layer_label": LAYER_LABEL.get(l, l), "count": n}
            for l, n in sorted(
                __import__("collections").Counter(e["layer"] for e in elements).items(),
                key=lambda kv: COPPER_LAYERS.index(kv[0])
                if kv[0] in COPPER_LAYERS else 99,
            )
        ],
        "elements": [
            {"type": e["type"],
             "name": e["name"] or f"Fill {i + 1}",
             "layer": e["layer"], "layer_label": LAYER_LABEL.get(e["layer"], e["layer"]),
             "net": e["net"],
             "bbox_mm": [round(e["bbox"][0] * 0.0254, 2), round(e["bbox"][1] * 0.0254, 2),
                         round(e["bbox"][2] * 0.0254, 2), round(e["bbox"][3] * 0.0254, 2)]}
            for i, e in enumerate(elements)
        ],
        "_elements": elements,
        "_vias": vias,
    }


def scan(include_vias: bool = False, exclude_p_layers: bool = False,
         boundary_only: bool = False) -> dict:
    global _LAST
    br = bridge_service.get_bridge()
    if boundary_only:
        rng = _selected_boundary_rect(br)
        plan = _plan_range(br, rng, include_vias,
                           exclude_p_layers=exclude_p_layers)
        plan["left"] = {}
        plan["right"] = {}
        plan["bottom_line_y"] = round(rng["y1"], 4)
        plan["top_line_y"] = round(rng["y2"], 4)
        plan["mapping"] = []
        # _plan_range admits an object when its bbox CENTRE is inside. That
        # lets a previously mirrored pour whose lower half hangs outside the
        # selected upper boundary through. A boundary scan must contain the
        # whole object (vias are still just a centre test).
        keep = []
        for i, e in enumerate(plan["_elements"]):
            b = e.get("bbox") or (0, 0, 0, 0)
            if e.get("type") == "via":
                cx = (b[0] + b[2]) / 2
                cy = (b[1] + b[3]) / 2
                inside = (rng["x1"] - 0.5 <= cx <= rng["x2"] + 0.5
                          and rng["y1"] - 0.5 <= cy <= rng["y2"] + 0.5)
            else:
                inside = (b[0] >= rng["x1"] - 0.5
                          and b[1] >= rng["y1"] - 0.5
                          and b[2] <= rng["x2"] + 0.5
                          and b[3] <= rng["y2"] + 0.5)
            if inside:
                keep.append(i)
        plan["_elements"] = [plan["_elements"][i] for i in keep]
        plan["elements"] = [plan["elements"][i] for i in keep]
        if plan.get("_vias"):
            plan["_vias"] = [
                v for v in plan["_vias"]
                if rng["x1"] - 0.5 <= (v["bbox"][0] + v["bbox"][2]) / 2 <= rng["x2"] + 0.5
                and rng["y1"] - 0.5 <= (v["bbox"][1] + v["bbox"][3]) / 2 <= rng["y2"] + 0.5
            ]
        counts = {}
        for e in plan["_elements"]:
            counts[e["layer"]] = counts.get(e["layer"], 0) + 1
        plan["layers"] = [
            {"layer": l, "layer_label": LAYER_LABEL.get(l, l), "count": n}
            for l, n in sorted(
                counts.items(),
                key=lambda kv: COPPER_LAYERS.index(kv[0])
                if kv[0] in COPPER_LAYERS else 99,
            )
        ]
        plan["copy_count"] = sum(
            1 for e in plan["_elements"] if e["layer"] in MAP)
        plan["mapping"] = [
            {
                "source": src,
                "source_label": LAYER_LABEL.get(src, src),
                "destinations": [
                    {"layer": d, "label": LAYER_LABEL.get(d, d), "tag": tag}
                    for d, tag in MAP[src]
                ],
            }
            for src in (TOP, L1B, L2A)
            if any(e["layer"] == src for e in plan["_elements"])
        ]
    else:
        plan = _plan(br, include_vias, exclude_p_layers=exclude_p_layers)
    if exclude_p_layers:
        keep = [i for i, e in enumerate(plan["_elements"])
                if not _is_p_layer(e["layer"])]
        plan["_elements"] = [plan["_elements"][i] for i in keep]
        plan["elements"] = [plan["elements"][i] for i in keep]
        plan["copy_count"] = sum(
            1 for e in plan["_elements"] if e["layer"] in MAP)
        counts = {}
        for e in plan["_elements"]:
            counts[e["layer"]] = counts.get(e["layer"], 0) + 1
        plan["layers"] = [
            {"layer": l, "layer_label": LAYER_LABEL.get(l, l), "count": n}
            for l, n in sorted(
                counts.items(),
                key=lambda kv: COPPER_LAYERS.index(kv[0])
                if kv[0] in COPPER_LAYERS else 99,
            )
        ]
    token = uuid.uuid4().hex
    plan["token"] = token
    _LAST = plan
    return {
        "ok": True,
        "token": token,
        "left": plan["left"],
        "right": plan["right"],
        "range_mm": plan["range_mm"],
        "bottom_line_y": plan["bottom_line_y"],
        "top_line_y": plan["top_line_y"],
        "mapping": plan["mapping"],
        "copy_count": plan["copy_count"],
        "layers": plan["layers"],
        "elements": plan["elements"],
        "lines": (
            [
                f"最左：{plan['left']['designator']}（{plan['left']['layer']}）",
                f"最右：{plan['right']['designator']}（{plan['right']['layer']}）",
            ] if plan["left"].get("designator") else []
        ) + [
            f"绕组范围 mm：{plan['range_mm']}",
            f"范围内元素：{len(plan['elements'])} 个，其中待复制 {plan['copy_count']} 个",
        ],
    }


def _plan_range(br, rng, include_vias=True, created_only=False,
                exclude_p_layers=False):
    polys, fills, regions, cutouts, vias = _scan_elements_in_range(
        br, rng, exclude_p_layers=exclude_p_layers)
    if created_only:
        polys = [e for e in polys
                 if "_MIR" in str(e.get("name") or "")
                 or "_TR" in str(e.get("name") or "")]
        regions = [e for e in regions
                   if "_MIR" in str(e.get("name") or "")
                   or "_TR" in str(e.get("name") or "")
                   or "_REGION" in str(e.get("name") or "")]
        cutouts = [e for e in cutouts
                   if str(e.get("name") or "").startswith("CUT_")]
    elements = polys + fills + regions + cutouts
    if include_vias:
        elements = elements + vias
    layers = [
        {"layer": l, "layer_label": LAYER_LABEL.get(l, l), "count": n}
        for l, n in sorted(
            __import__("collections").Counter(e["layer"] for e in elements).items(),
            key=lambda kv: COPPER_LAYERS.index(kv[0]) if kv[0] in COPPER_LAYERS else 99,
        )
    ]
    return {
        "range": rng,
        "range_mm": [round(rng["x1"] * 0.0254, 2), round(rng["y1"] * 0.0254, 2),
                     round(rng["x2"] * 0.0254, 2), round(rng["y2"] * 0.0254, 2)],
        "copy_count": 0,
        "mapping": [],
        "layers": layers,
        "elements": [
            {"type": e["type"], "name": e["name"] or f"Fill {i + 1}",
             "layer": e["layer"], "layer_label": LAYER_LABEL.get(e["layer"], e["layer"]),
             "net": e["net"],
             "bbox_mm": [round(e["bbox"][0] * 0.0254, 2), round(e["bbox"][1] * 0.0254, 2),
                         round(e["bbox"][2] * 0.0254, 2), round(e["bbox"][3] * 0.0254, 2)]}
            for i, e in enumerate(elements)
        ],
        "_elements": elements,
        "_vias": vias,
    }


def _existing(br):
    names = set()
    fills = set()
    boxes = set()
    box_names = {}
    for x in _all_polygons_fast(br):
        nm = str(x.get("name") or "")
        names.add(nm)
        bb = x["bbox"]
        key = (str(x.get("layer") or ""),
               round(bb[0], 2), round(bb[1], 2),
               round(bb[2], 2), round(bb[3], 2))
        boxes.add(key)
        box_names[key] = nm
    r = br.tool("obj_query", {
        "object_type": "eFillObject",
        "properties": "Layer,Net,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
        "scope": "active_doc", "limit": 3000,
    }) or {}
    for f in (r.get("objects") or []):
        fills.add((str(f.get("Layer")),
                   round(_f(f.get("BoundsLeft")), 2), round(_f(f.get("BoundsBottom")), 2),
                   round(_f(f.get("BoundsRight")), 2), round(_f(f.get("BoundsTop")), 2)))
    return names, fills, boxes, box_names


def _require(token: str) -> None:
    if _LAST is None or not token or token != _LAST.get("token"):
        raise ValueError("识别计划已失效，请重新点「识别范围与复制计划」。")


def apply(token: str = "") -> dict:
    global _LAST
    br = bridge_service.get_bridge()
    _require(token)
    plan = _LAST
    br.ensure_active_claimed()

    names, fills, boxes, _box_names = _existing(br)
    cutout_keys = _cutout_keys(br)
    lines = []
    created_p = created_f = created_c = skipped = failed = 0
    new_polys = []

    cutout_tasks = []
    cutout_meta = []
    bot_reg_del_ops = []
    poly_tasks = []
    poly_meta = []
    fill_tasks = []
    fill_meta = []

    for e in plan["_elements"]:
        if not _inside_center(e["bbox"], plan["range"]):
            skipped += 1
            continue
        if e["type"] == "cutout":
            for dest, tag in MAP.get(e["layer"], []):
                key = (dest, round(e["bbox"][0], 2), round(e["bbox"][1], 2),
                       round(e["bbox"][2], 2), round(e["bbox"][3], 2))
                if key in cutout_keys:
                    skipped += 1
                    continue
                cutout_keys.add(key)
                name = f"CUT_{tag}_{len(cutout_tasks) + 1}_{str(uuid.uuid4())[:6]}"
                cutout_tasks.append((e["pts"], dest, name))
                cutout_meta.append((name, dest))
            continue
        if e["type"] in ("via", "region"):
            continue
        for dest, tag in MAP.get(e["layer"], []):
            if e["type"] == "polygon":
                box = (dest, round(e["bbox"][0], 2), round(e["bbox"][1], 2),
                       round(e["bbox"][2], 2), round(e["bbox"][3], 2))
                if box in boxes:
                    skipped += 1
                    continue
                base = f"{e['name']}_{tag}"
                if dest == "BottomLayer":
                    for rn in (f"{base}_REGION", f"{base}2_REGION"):
                        bot_reg_del_ops.append({
                            "object_type": "eRegionObject", "scope": "active_doc",
                            "filter": f"Layer={dest}|Name={rn}",
                        })
                name = base
                k = 2
                while name in names:
                    name = f"{base}_{k}"
                    k += 1
                names.add(name)
                boxes.add(box)
                poly_tasks.append({
                    "points": [[round(a, 4), round(b, 4)] for a, b in e["pts"]],
                    "net": str(e["net"] or ""), "layer": dest, "name": name,
                    "pour_over": True, "remove_dead": False, "pour": False,
                })
                poly_meta.append((name, dest))
            else:
                key = (dest, round(e["bbox"][0], 2), round(e["bbox"][1], 2),
                       round(e["bbox"][2], 2), round(e["bbox"][3], 2))
                if key in fills:
                    skipped += 1
                    continue
                fills.add(key)
                fill_tasks.append({
                    "x1": e["bbox"][0], "y1": e["bbox"][1],
                    "x2": e["bbox"][2], "y2": e["bbox"][3],
                    "layer": dest, "net_name": str(e["net"] or ""),
                })
                fill_meta.append(dest)

    if bot_reg_del_ops:
        br.batch_delete(bot_reg_del_ops)

    if cutout_tasks:
        c_ok = _place_cutouts_batch(br, cutout_tasks)
        for (name, dest), ok in zip(cutout_meta, c_ok):
            if ok:
                created_c += 1
                lines.append(f"挖空 {name} → {LAYER_LABEL.get(dest, dest)}")
            else:
                failed += 1
                lines.append(f"❌ 挖空 {name} 失败")

    if fill_tasks:
        f_replies = br.tool_items("pcb_place_fill", fill_tasks)
        for dest, r in zip(fill_meta, f_replies):
            if isinstance(r, dict) and (r.get("placed") or r.get("success")):
                created_f += 1
                lines.append(f"fill {LAYER_LABEL.get(dest, dest)}")
            else:
                failed += 1

    if poly_tasks:
        p_replies = br.tool_items("pcb_place_polygon", poly_tasks)
        for (name, dest), r in zip(poly_meta, p_replies):
            if isinstance(r, dict) and r.get("placed"):
                created_p += 1
                lines.append(f"铺铜 {name} → {LAYER_LABEL.get(dest, dest)}")
                new_polys.append(name)
            else:
                failed += 1
                lines.append(f"❌ 铺铜 {name} 失败")

    if new_polys:
        br.tool("pcb_repour_polygons", {"names": new_polys, "timeout": 180})
        chk = br.tool("pcb_get_polygons", {}) or {}
        by_name = {x.get("name"): x for x in (chk.get("polygons") or [])}
        for nm in new_polys:
            got = by_name.get(nm)
            pieces = (got or {}).get("copper_pieces") or 0
            if pieces == 0:
                failed += 1
                lines.append(f"⚠ {nm} 重铺后仍为 0 铜，请检查网络连接/Clearance")
            else:
                lines.append(f"✓ {nm} 重铺后铜块 {pieces}")

    _LAST = None
    return {
        "ok": True,
        "created_polygons": created_p,
        "created_fills": created_f,
        "created_cutouts": created_c,
        "skipped": skipped,
        "failed": failed,
        "lines": lines + [
            f"完成：铺铜 {created_p}，fill {created_f}，cutout {created_c}，"
            f"跳过 {skipped}，失败 {failed}"
        ],
    }


def delete(layers: list[str], token: str = "") -> dict:
    """按层删除绕组范围内的元素，并同步删除对应目标层副本。"""
    global _LAST
    br = bridge_service.get_bridge()
    _require(token)
    plan = _LAST

    br.ensure_active_claimed()

    present = {e["layer"] for e in plan["_elements"]}
    if not layers or "all" in layers:
        selected = present
    else:
        selected = {l for l in layers if l in present}
    if not selected:
        raise ValueError("没有选中要删除的层。")
    ops = []
    meta = []
    counts = {}
    skipped_source = 0
    via_selected = "MultiLayer" in selected
    if via_selected:
        try:
            vr = br.tool("pcb_delete_vias_in_area", {
                "x1": plan["range"]["x1"], "y1": plan["range"]["y1"],
                "x2": plan["range"]["x2"], "y2": plan["range"]["y2"],
            }) or {}
            if vr.get("error") or vr.get("_raw"):
                raise ValueError(str(vr.get("error") or vr.get("_raw")))
            counts.setdefault("MultiLayer", {
                "polygons": 0, "fills": 0, "vias": 0, "regions": 0,
            })["vias"] += int(vr.get("deleted") or 0)
        except Exception:  # noqa: BLE001
            via_selected = False

    def add(obj_type, filt, src, kind):
        ops.append({"object_type": obj_type, "scope": "active_doc", "filter": filt})
        meta.append((src, kind))
        counts.setdefault(src, {"polygons": 0, "fills": 0, "vias": 0, "regions": 0})

    sorted_sel = sorted(selected)
    reg_queries = [{
        "object_type": "eRegionObject",
        "properties": "Name,Layer,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
        "filter": f"Layer={src}",
        "scope": "active_doc", "limit": 1000,
    } for src in sorted_sel]
    reg_replies = br.tool_items("obj_query", reg_queries) if reg_queries else []

    for src, reg_res in zip(sorted_sel, reg_replies):
        for e in plan["_elements"]:
            if e["layer"] != src:
                continue
            if e["type"] == "via":
                if not via_selected:
                    add("eViaObject", f"X={e['x']:.4f}|Y={e['y']:.4f}",
                        src, "vias")
                continue
            if e["type"] == "region":
                add("eRegionObject", f"Layer={src}|Name={e['name']}", src, "regions")
                continue
            if e["type"] == "polygon":
                nm = str(e.get("name") or "")
                markers = ("_MIR", "_TR", "_BOT", "_L7B", "_L8A", "_L9B",
                           "_L10A", "_L15B", "_L16A", "_REGION")
                if not any(m in nm for m in markers):
                    skipped_source += 1
                    continue
                add("ePolyObject", f"Layer={src}|Name={e['name']}", src, "polygons")
                for dest, tag in MAP.get(src, []):
                    for name in (f"{e['name']}_{tag}", f"{e['name']}_{tag}_REGION"):
                        add("ePolyObject", f"Layer={dest}|Name={name}", src, "polygons")
                        add("eRegionObject", f"Layer={dest}|Name={name}", src, "regions")
            else:
                x1, y1, x2, y2 = e["bbox"]
                f = (f"Layer={src}|BoundsLeft={x1}|BoundsBottom={y1}"
                     f"|BoundsRight={x2}|BoundsTop={y2}")
                add("eFillObject", f, src, "fills")
                for dest, _tag in MAP.get(src, []):
                    f2 = (f"Layer={dest}|BoundsLeft={x1}|BoundsBottom={y1}"
                          f"|BoundsRight={x2}|BoundsTop={y2}")
                    add("eFillObject", f2, src, "fills")

        for reg in ((reg_res or {}).get("objects") or []):
            nm = str(reg.get("Name") or "")
            if not nm.endswith("_REGION"):
                continue
            bbox = (_f(reg.get("BoundsLeft")), _f(reg.get("BoundsBottom")),
                    _f(reg.get("BoundsRight")), _f(reg.get("BoundsTop")))
            if not _intersects(bbox, plan["range"]):
                continue
            add("eRegionObject", f"Layer={src}|Name={nm}", src, "regions")

    if ops:
        results = br.batch_delete(ops)
        for (src, kind), res in zip(meta, results):
            counts.setdefault(src, {"polygons": 0, "fills": 0, "vias": 0, "regions": 0})
            counts[src][kind] += int((res or {}).get("deleted") or 0)

    summary = []
    lines = []
    if skipped_source:
        lines.append(f"已跳过 {skipped_source} 个源对象（只允许删除复制后缀对象）")
    for src in sorted(selected):
        c = counts.get(src, {"polygons": 0, "fills": 0, "vias": 0, "regions": 0})
        summary.append({"layer": src, "layer_label": LAYER_LABEL.get(src, src),
                        "polygons": c["polygons"], "fills": c["fills"],
                        "vias": c["vias"], "regions": c["regions"]})
        lines.append(f"{LAYER_LABEL.get(src, src)}：铺铜 {c['polygons']}，"
                     f"fill {c['fills']}，过孔 {c['vias']}，Region {c['regions']}")

    _LAST = None
    return {"ok": True, "deleted": summary, "lines": lines}


def _mirror_axis(br):
    sel = br.tool("pcb_get_selected_objects", {
        "properties": "Layer,X1,Y1,X2,Y2"
    }) or {}
    for o in (sel.get("objects") or []):
        if str(o.get("Layer")) != "TopOverlay" or not o.get("X1"):
            continue
        try:
            x1, y1 = float(o["X1"]), float(o["Y1"])
            x2, y2 = float(o["X2"]), float(o["Y2"])
        except (TypeError, ValueError, KeyError):
            continue
        if abs(y1 - y2) <= 0.5 and abs(x1 - x2) > 1.0:
            return "y", (y1 + y2) / 2
        if abs(x1 - x2) <= 0.5 and abs(y1 - y2) > 1.0:
            return "x", (x1 + x2) / 2
    raise ValueError("请选中一根水平或垂直的 TopOverlay 线作为镜像线。")


def _mirror_pts(pts, axis, v):
    if axis == "y":
        return [(x, 2 * v - y) for x, y in pts]
    return [(2 * v - x, y) for x, y in pts]


def _mirror_bbox(bbox, axis, v):
    x1, y1, x2, y2 = bbox
    if axis == "y":
        return (x1, 2 * v - y2, x2, 2 * v - y1)
    return (2 * v - x2, y1, 2 * v - x1, y2)


_UNITS_CACHE = {"key": None, "t": 0.0, "v": []}

_PAD_NETS_CACHE = {"t": 0.0, "v": {}}


def _pad_nets(br, designators: list[str] | None = None):
    """按 SR MOSFET 位号列表批量读取引脚 5..8 网络（120s 缓存），
    替代原本扫描全板 10,000 个焊盘的无索引 obj_query(ePadObject)。
    """
    now = time.time()
    cached = _PAD_NETS_CACHE["v"]
    if cached and now - _PAD_NETS_CACHE["t"] < 120:
        if not designators or all(d in cached for d in designators):
            return cached

    if designators is None:
        comps = _component_index(br)
        designators = [c["designator"] for c in comps
                       if c["designator"].startswith("Q") and "_SR_" in c["designator"]]
    missing = [d for d in designators
               if not (cached and now - _PAD_NETS_CACHE["t"] < 120 and d in cached)]
    by_comp = dict(cached) if (cached and now - _PAD_NETS_CACHE["t"] < 120) else {}
    if missing:
        replies = br.tool_items(
            "pcb_get_component_pads",
            [{"designator": d} for d in missing],
        )
        for d, r in zip(missing, replies):
            pin_map = {}
            for pad in ((r or {}).get("pads") or []):
                pin = str(pad.get("name") or "")
                net = str(pad.get("net") or "")
                if pin in ("5", "6", "7", "8") and net:
                    pin_map[int(pin)] = net
            by_comp[d] = pin_map
    _PAD_NETS_CACHE["v"] = by_comp
    _PAD_NETS_CACHE["t"] = now
    return by_comp


def _sr_units(br, xr=None):
    key = (round(float(xr[0]), 1), round(float(xr[1]), 1)) if xr else None
    now = time.time()
    if _UNITS_CACHE["v"] and _UNITS_CACHE["key"] == key             and now - _UNITS_CACHE["t"] < 120:
        return _UNITS_CACHE["v"]
    r = br.tool("obj_query", {
        "object_type": "eComponentObject",
        "properties": "X,Y,Layer,Name",
        "scope": "active_doc", "limit": 3000,
    }) or {}
    cand_objs = []
    for o in (r.get("objects") or []):
        name = str(o.get("Name") or "")
        if not name.startswith("Q") or "_SR_" not in name:
            continue
        try:
            ox = float(o.get("X"))
            oy = float(o.get("Y"))
        except (TypeError, ValueError):
            continue
        if xr and not (float(xr[0]) - 200 <= ox <= float(xr[1]) + 200):
            continue
        cand_objs.append((name, ox, oy, str(o.get("Layer") or "")))

    pad_nets = _pad_nets(br, [x[0] for x in cand_objs]) if cand_objs else {}
    out = []
    for designator, ox, oy, layer in cand_objs:
        nets = pad_nets.get(designator, {})
        if not nets or not any("_SR_" in v for v in nets.values()):
            continue
        out.append({
            "designator": designator,
            "source": designator.split("_")[0],
            "center": (ox, oy),
            "layer": layer,
            "nets": nets,
        })
    _UNITS_CACHE["key"] = key
    _UNITS_CACHE["t"] = time.time()
    _UNITS_CACHE["v"] = out
    return out


def _side(center, axis, v):
    if axis == "y":
        return "above" if center[1] > v else "below"
    return "right" if center[0] > v else "left"


def _mirror_center(center, axis, v):
    x, y = center
    return (x, 2 * v - y) if axis == "y" else (2 * v - x, y)


def _build_net_map(br, axis, v, plan):
    rng = plan["range"]
    units = _sr_units(br, (rng["x1"], rng["x2"]))
    if not units:
        return {}
    rng = plan["range"]
    cx = (rng["x1"] + rng["x2"]) / 2
    cy = (rng["y1"] + rng["y2"]) / 2
    src_side = _side((cx, cy), axis, v)
    src = [u for u in units if _side(u["center"], axis, v) == src_side]
    dst = [u for u in units if _side(u["center"], axis, v) != src_side]
    mapping = {}
    for a in src:
        mc = _mirror_center(a["center"], axis, v)
        if not dst:
            break
        b = min(dst, key=lambda u: (u["center"][0] - mc[0]) ** 2
                + (u["center"][1] - mc[1]) ** 2)
        for pin, net in a["nets"].items():
            tgt = b["nets"].get(pin)
            if tgt and tgt != net:
                mapping[net] = tgt
    return mapping


def _translate_net_map(br, rng=None):
    units = _sr_units(br, (rng["x1"], rng["x2"]) if rng else None)
    upper = [u for u in units if u["center"][1] > 8843]
    lower = [u for u in units if u["center"][1] < 8843]
    out = {}
    for u in upper:
        cand = [c for c in lower
                if c.get("layer") == u.get("layer")
                and c.get("source") == u.get("source")]
        if not cand:
            continue
        l = min(cand, key=lambda c: abs(c["center"][0] - u["center"][0]))
        for pin, net in u["nets"].items():
            tgt = l["nets"].get(pin)
            if tgt:
                out[net] = tgt
    return out


def translate_copy(token: str = "", shift_override=None,
                   plan=None, clear: bool = True,
                   copy_vias: bool = False,
                   via_exclude_net: str = "",
                   poly_exclude_nets: str = "",
                   via_include_net: str = "",
                   via_include_exact: bool = False,
                   _prefetched=None) -> dict:
    global _LAST
    br = bridge_service.get_bridge()
    if plan is None:
        _require(token)
        plan = _LAST

    if shift_override is None:
        sel = br.tool("pcb_get_selected_objects", {
            "properties": "ObjectId,Layer,Name,Descriptor,X,Y",
        }) or {}
        caps = [o for o in (sel.get("objects") or [])
                if o.get("Name") and o.get("Y")]
        if len(caps) != 2:
            raise ValueError("请选中任意两颗 Y 不同的器件，用它们的 Y 差作为平移量。")
        dy = float(caps[1]["Y"]) - float(caps[0]["Y"])
    else:
        dy = float(shift_override)
    if abs(dy) < 1:
        raise ValueError("两颗 0805 的 Y 差小于 1 mil，无法确定平移量。")

    br.ensure_active_claimed()

    net_map = _translate_net_map(br, plan["range"])
    poly_excluded = [x.strip().casefold() for x in poly_exclude_nets.split(",")
                     if x.strip()]
    if _prefetched is not None:
        names, _fills, boxes, cutout_keys, vias_have = _prefetched
    else:
        names, _fills, boxes, _ = _existing(br)
        cutout_keys = _cutout_keys(br)
        vias_have = None

    lines = []
    layer_counts = {}
    created_names = []
    created_p = created_c = skipped = failed = 0

    poly_tasks = []
    poly_meta = []
    for e in plan["_elements"]:
        if e["type"] != "polygon" or e["layer"] not in ("TopLayer", "BottomLayer"):
            continue
        net_key = str(e.get("net") or "").casefold()
        if any(net_key.startswith(x) for x in poly_excluded):
            continue
        box = (e["layer"], round(e["bbox"][0], 2), round(e["bbox"][1] + dy, 2),
               round(e["bbox"][2], 2), round(e["bbox"][3] + dy, 2))
        if box in boxes:
            skipped += 1
            continue
        base = f"{e['name']}_TR"
        name = base
        k = 2
        while name in names:
            name = f"{base}_{k}"
            k += 1
        names.add(name)
        boxes.add(box)
        nv = net_map.get(str(e["net"] or ""), str(e["net"] or ""))
        poly_tasks.append({
            "points": [[a, b + dy] for a, b in e["pts"]],
            "net": nv, "layer": e["layer"], "name": name,
            "pour_over": True, "remove_dead": False, "pour": False,
        })
        poly_meta.append((name, e["layer"], nv))

    if poly_tasks:
        p_replies = br.tool_items("pcb_place_polygon", poly_tasks)
        for (name, layer, nv), r in zip(poly_meta, p_replies):
            if isinstance(r, dict) and r.get("placed"):
                created_p += 1
                _count_inc(layer_counts, layer, "polygons")
                created_names.append(name)
                lines.append(f"平移铺铜 {name} → {LAYER_LABEL.get(layer, layer)}（{nv}）")
            else:
                failed += 1

    cutout_tasks = []
    cutout_meta = []
    for e in plan["_elements"]:
        if e["type"] != "cutout" or e["layer"] not in (TOP, "BottomLayer"):
            continue
        key = (e["layer"], round(e["bbox"][0], 2), round(e["bbox"][1] + dy, 2),
               round(e["bbox"][2], 2), round(e["bbox"][3] + dy, 2))
        if key in cutout_keys:
            skipped += 1
            continue
        cutout_keys.add(key)
        name = f"CUT_TR_{len(cutout_tasks) + 1}_{str(uuid.uuid4())[:6]}"
        pts = [(x, y + dy) for x, y in e["pts"]]
        cutout_tasks.append((pts, e["layer"], name))
        cutout_meta.append((name, e["layer"]))

    if cutout_tasks:
        c_ok = _place_cutouts_batch(br, cutout_tasks)
        for (name, layer), ok in zip(cutout_meta, c_ok):
            if ok:
                created_c += 1
                _count_inc(layer_counts, layer, "cutouts")
                lines.append(f"平移挖空 {name} → {LAYER_LABEL.get(layer, layer)}")
            else:
                failed += 1
                lines.append(f"❌ 平移挖空 {name} 失败")

    if created_names:
        br.tool("pcb_repour_polygons", {
            "names": created_names, "timeout": 300,
        })

    created_v = 0
    via_candidates = 0
    via_error = ""
    if copy_vias:
        if vias_have is None:
            vias_have = _vias_have_set(br)

        via_sources = [e for e in plan.get("_elements") or []
                       if e.get("type") == "via"]
        if not via_sources:
            via_sources = list(plan.get("_vias") or [])
        excluded = [x.strip().casefold() for x in via_exclude_net.split(",")
                    if x.strip()]
        if excluded:
            via_sources = [e for e in via_sources
                           if not any(str(e.get("net") or "").strip().casefold()
                                      .startswith(x) for x in excluded)]
        included = [x.strip().casefold() for x in via_include_net.split(",")
                    if x.strip()]
        if via_include_net.strip():
            if via_include_exact:
                via_sources = [e for e in via_sources
                               if str(e.get("net") or "").strip().casefold()
                               in included]
            else:
                via_sources = [e for e in via_sources
                               if any(str(e.get("net") or "").strip().casefold()
                                      .startswith(x) for x in included)]
        via_candidates = len(via_sources)
        new_vias = []
        seen_new = set()
        for e in via_sources:
            x = float(e.get("x") or (e.get("bbox") or (0, 0))[0])
            y = float(e.get("y") or (e.get("bbox") or (0, 0))[1])
            ny = y + dy
            key = (round(x, 2), round(ny, 2))
            if key in vias_have or key in seen_new:
                skipped += 1
                continue
            seen_new.add(key)
            vias_have.add(key)
            nv = net_map.get(str(e.get("net") or ""), str(e.get("net") or ""))
            new_vias.append({
                "x": round(x, 4), "y": round(ny, 4), "net": nv,
                "size": float(e.get("size") or 17.7165),
                "hole_size": float(e.get("hole") or 11.811),
            })
        if new_vias:
            vr = br.tool("pcb_place_vias", {"vias": new_vias}) or {}
            created_v = int(vr.get("placed") or 0)
            if created_v:
                d = layer_counts.setdefault("MultiLayer", {"polygons": 0, "fills": 0, "vias": 0})
                d["vias"] = d.get("vias", 0) + created_v
                tent = _tent_vias(br, new_vias)
                if tent.get("error"):
                    lines.append(f"⚠ 过孔盖油批量设置失败：{tent['error']}")
                else:
                    lines.append(f"平移过孔 {created_v} 个，批量盖油 "
                                 f"{int(tent.get('changed') or 0)} 个")
            if vr.get("unknown_nets"):
                via_error = str(vr.get("unknown_nets"))

    if clear:
        _LAST = None
    summary = f"Top/Bot 铺铜平移 {dy:.4f} mil（{dy * 0.0254:.4f} mm）"
    if copy_vias:
        summary += f"；过孔平移候选 {via_candidates}，新增 {created_v}"
    summary += f"；cutout 平移 {created_c}"
    return {
        "ok": True, "shift_mil": round(dy, 4),
        "shift_mm": round(dy * 0.0254, 4),
        "created_polygons": created_p, "created_fills": 0,
        "layer_counts": layer_counts,
        "created_vias": created_v, "via_candidates": via_candidates,
        "created_cutouts": created_c,
        "via_error": via_error, "skipped": skipped, "failed": failed,
        "lines": lines + [summary],
    }


def _count_inc(counts, layer, kind):
    d = counts.setdefault(layer, {"polygons": 0, "fills": 0, "vias": 0})
    d[kind] = d.get(kind, 0) + 1


def read_axis() -> dict:
    global _AXIS_Y
    br = bridge_service.get_bridge()
    axis, val = _mirror_axis(br)
    if axis != "y":
        raise ValueError("请选中一根水平 TopOverlay 线作为镜像线。")
    _AXIS_Y = float(val)
    return {"ok": True, "axis": "y", "axis_value": round(_AXIS_Y, 4)}


def _selected_boundary_rect(br):
    sel = br.tool("pcb_get_selected_objects", {
        "properties": "Layer,X1,Y1,X2,Y2,Descriptor",
    }) or {}
    lines = []
    horizontals = []
    verticals = []
    for o in (sel.get("objects") or []):
        if str(o.get("Layer")) != "TopOverlay":
            continue
        try:
            x1, y1 = float(o["X1"]), float(o["Y1"])
            x2, y2 = float(o["X2"]), float(o["Y2"])
        except (TypeError, ValueError, KeyError):
            continue
        if abs(x2 - x1) + abs(y2 - y1) < 1.0:
            continue
        lines.append((x1, y1, x2, y2))
        if abs(y2 - y1) <= 0.5:
            horizontals.append((x1, y1, x2, y2))
        elif abs(x2 - x1) <= 0.5:
            verticals.append((x1, y1, x2, y2))
    if len(lines) < 4:
        raise ValueError(
            "请选中 4 条 TopOverlay 边界线（围成需要扫描的矩形区域）。"
            f"当前读到 {len(lines)} 条。"
        )
    if len(horizontals) >= 2 and len(verticals) >= 2:
        # X comes from the two vertical boundaries; a long top/bottom line
        # must not widen the source range into the next G pack.
        xs = [v for x1, y1, x2, y2 in verticals for v in (x1, x2)]
        ys = [v for x1, y1, x2, y2 in horizontals for v in (y1, y2)]
    else:
        xs = [v for x1, y1, x2, y2 in lines for v in (x1, x2)]
        ys = [v for x1, y1, x2, y2 in lines for v in (y1, y2)]
    return {"x1": min(xs), "y1": min(ys), "x2": max(xs), "y2": max(ys)}


def gc_scan() -> dict:
    global _LAST
    br = bridge_service.get_bridge()
    rng = _selected_boundary_rect(br)
    plan = _plan_range(br, rng, include_vias=True, created_only=False,
                       exclude_p_layers=True)
    token = uuid.uuid4().hex
    plan["token"] = token
    _LAST = plan
    return {
        "ok": True, "token": token,
        "left": {}, "right": {},
        "range_mm": plan["range_mm"],
        "bottom_line_y": round(rng["y1"], 4),
        "top_line_y": round(rng["y2"], 4),
        "mapping": [], "copy_count": len(plan["elements"]),
        "layers": plan["layers"], "elements": plan["elements"],
        "lines": [
            f"G-C 扫描范围 mm：{plan['range_mm']}",
            f"范围内元素：{len(plan['elements'])} 个",
        ],
    }


def read_shift_x() -> dict:
    global _SHIFT_MIL
    br = bridge_service.get_bridge()
    sel = br.tool("pcb_get_selected_objects", {
        "properties": "ObjectId,Layer,Name,Descriptor,X,Y",
    }) or {}
    caps = [o for o in (sel.get("objects") or [])
            if o.get("Name") and o.get("X")]
    if len(caps) != 2:
        raise ValueError("请选中两颗电阻，用它们的 X 差作为平移量。")
    dx = float(caps[1]["X"]) - float(caps[0]["X"])
    if abs(dx) < 1:
        raise ValueError("两颗电阻的 X 差小于 1 mil，无法确定平移量。")
    _SHIFT_MIL = dx
    return {"ok": True, "axis": "x",
            "shift_mil": round(dx, 4),
            "shift_mm": round(dx * 0.0254, 4)}


def _translate_net_map_x(br, rng, dx):
    units = _sr_units(br, None)
    out = {}
    for u in units:
        cx, cy = u["center"]
        if not (rng["x1"] - 200 <= cx <= rng["x2"] + 200):
            continue
        target = (cx + dx, cy)
        cand = [c for c in units
                if c is not u
                and c.get("layer") == u.get("layer")
                and c.get("source") == u.get("source")]
        if not cand:
            continue
        n = min(cand, key=lambda c: (c["center"][0] - target[0]) ** 2
                + (c["center"][1] - target[1]) ** 2)
        dist = ((n["center"][0] - target[0]) ** 2
                + (n["center"][1] - target[1]) ** 2) ** 0.5
        if dist > 500:
            continue
        for pin, net in u["nets"].items():
            tgt = n["nets"].get(pin)
            if tgt:
                out[net] = tgt
    return out


def gc_progress() -> dict:
    return {"ok": True, **dict(_GC_PROGRESS)}


def _gc_set_progress(stage, done, total, running=True, error="", percent=None):
    global _GC_PROGRESS
    pct = (percent if percent is not None else
           (int(round(done * 100.0 / total)) if total else 0))
    _GC_PROGRESS = {
        "running": running, "percent": max(0, min(100, int(pct))),
        "stage": stage, "done": int(done), "total": int(total),
        "error": error,
    }


def gc_operate(token: str = "", include_types=None, via_nets=None) -> dict:
    try:
        return _gc_operate_impl(token, include_types, via_nets)
    except Exception as exc:  # noqa: BLE001
        old = dict(_GC_PROGRESS)
        _gc_set_progress("失败", old.get("done", 0), old.get("total", 0),
                         running=False, error=str(exc))
        raise


def _gc_operate_impl(token: str = "", include_types=None,
                     via_nets=None) -> dict:
    global _LAST
    br = bridge_service.get_bridge()
    _require(token)
    if _SHIFT_MIL is None:
        raise ValueError("还没有读取复制位移量。")
    plan = _LAST
    allowed = set(include_types or
                  ["polygon", "fill", "cutout", "region", "via"])
    via_wanted = None if via_nets is None else {
        str(n).strip().casefold() for n in via_nets if str(n).strip()
    }
    dx = float(_SHIFT_MIL)
    br.ensure_active_claimed()

    net_map = _translate_net_map_x(br, plan["range"], dx)
    names, fills, boxes, _ = _existing(br)
    cutout_keys = _cutout_keys(br)
    vias_have = _vias_have_set(br) if "via" in allowed else set()

    lines = []
    layer_counts = {}
    new_polys = []
    new_vias = []
    created_p = created_f = created_c = created_v = created_r = skipped = failed = 0
    total = sum(
        1 for e in plan["_elements"] if e["type"] in allowed
        and not (e["type"] == "via" and via_wanted is not None
                 and str(e.get("net") or "").strip().casefold() not in via_wanted)
    )
    _gc_set_progress("扫描完成，准备批量复制", 0, total, percent=10)

    poly_tasks = []
    poly_meta = []
    fill_tasks = []
    fill_meta = []
    cutout_tasks = []
    cutout_meta = []
    region_tasks = []
    region_meta = []

    for e in plan["_elements"]:
        if e["type"] not in allowed:
            continue
        if (e["type"] == "via" and via_wanted is not None
                and str(e.get("net") or "").strip().casefold() not in via_wanted):
            continue
        if e["type"] == "via":
            x = float(e.get("x") or 0) + dx
            y = float(e.get("y") or 0)
            key = (round(x, 2), round(y, 2))
            if key in vias_have:
                skipped += 1
                continue
            nv = net_map.get(str(e.get("net") or ""), str(e.get("net") or ""))
            new_vias.append({
                "x": round(x, 4), "y": round(y, 4), "net": nv,
                "size": float(e.get("size") or 17.7165),
                "hole_size": float(e.get("hole") or 11.811),
            })
            vias_have.add(key)
            continue

        mb = (e["bbox"][0] + dx, e["bbox"][1],
              e["bbox"][2] + dx, e["bbox"][3])
        nv = net_map.get(str(e.get("net") or ""), str(e.get("net") or ""))

        if e["type"] == "polygon":
            box = (e["layer"], round(mb[0], 2), round(mb[1], 2),
                   round(mb[2], 2), round(mb[3], 2))
            if box in boxes:
                skipped += 1
                continue
            base = f"{e['name']}_TRX"
            name = base
            k = 2
            while name in names:
                name = f"{base}_{k}"
                k += 1
            names.add(name)
            boxes.add(box)
            pts = [(x + dx, y) for x, y in e["pts"]]
            poly_tasks.append({
                "points": [[round(x, 4), round(y, 4)] for x, y in pts],
                "net": nv, "layer": e["layer"], "name": name,
                "pour_over": True, "remove_dead": False, "pour": False,
            })
            poly_meta.append((name, e["layer"], nv))

        elif e["type"] == "fill":
            key = (e["layer"], round(mb[0], 2), round(mb[1], 2),
                   round(mb[2], 2), round(mb[3], 2))
            if key in fills:
                skipped += 1
                continue
            fills.add(key)
            fill_tasks.append({
                "x1": mb[0], "y1": mb[1], "x2": mb[2], "y2": mb[3],
                "layer": e["layer"], "net_name": nv,
            })
            fill_meta.append((e["layer"], nv))

        elif e["type"] == "cutout":
            key = (e["layer"], round(mb[0], 2), round(mb[1], 2),
                   round(mb[2], 2), round(mb[3], 2))
            if key in cutout_keys:
                skipped += 1
                continue
            cutout_keys.add(key)
            name = f"CUT_GC_TRX_{len(cutout_tasks) + 1}_{str(uuid.uuid4())[:6]}"
            pts = [(x + dx, y) for x, y in e["pts"]]
            cutout_tasks.append((pts, e["layer"], name))
            cutout_meta.append((name, e["layer"]))

        elif e["type"] == "region":
            pts = e.get("pts") or []
            if len(pts) < 3:
                skipped += 1
                continue
            key = (e["layer"], round(mb[0], 2), round(mb[1], 2),
                   round(mb[2], 2), round(mb[3], 2))
            if key in boxes:
                skipped += 1
                continue
            base = f"{e.get('name') or 'REGION'}_TRX"
            name = base
            k = 2
            while name in names:
                name = f"{base}_{k}"
                k += 1
            names.add(name)
            boxes.add(key)
            moved = [(x + dx, y) for x, y in pts]
            region_tasks.append({
                "points": [[round(x, 4), round(y, 4)] for x, y in moved],
                "layer": e["layer"], "net": nv, "name": name,
            })
            region_meta.append((name, e["layer"]))

    done = skipped
    if cutout_tasks:
        _gc_set_progress("批量放置挖空", done, total, percent=25)
        c_ok = _place_cutouts_batch(br, cutout_tasks)
        for (name, layer), ok in zip(cutout_meta, c_ok):
            if ok:
                created_c += 1
                _count_inc(layer_counts, layer, "cutouts")
                lines.append(f"X向平移挖空 {name} → {LAYER_LABEL.get(layer, layer)}")
            else:
                failed += 1
        done += len(cutout_tasks)

    if fill_tasks:
        _gc_set_progress("批量放置 Fill", done, total, percent=45)
        f_replies = br.tool_items("pcb_place_fill", fill_tasks)
        for (layer, nv), r in zip(fill_meta, f_replies):
            if isinstance(r, dict) and (r.get("placed") or r.get("success")):
                created_f += 1
                _count_inc(layer_counts, layer, "fills")
                lines.append(f"X向平移 fill → {LAYER_LABEL.get(layer, layer)}（{nv}）")
            else:
                failed += 1
        done += len(fill_tasks)

    if region_tasks:
        _gc_set_progress("批量放置 Region", done, total, percent=60)
        r_replies = br.tool_items("pcb_place_region", region_tasks)
        for (name, layer), r in zip(region_meta, r_replies):
            if isinstance(r, dict) and (r.get("placed") or r.get("success")):
                created_r += 1
                _count_inc(layer_counts, layer, "regions")
                lines.append(f"X向平移 Region {name} → {LAYER_LABEL.get(layer, layer)}")
            else:
                failed += 1
        done += len(region_tasks)

    if poly_tasks:
        _gc_set_progress("批量放置铺铜", done, total, percent=75)
        p_replies = br.tool_items("pcb_place_polygon", poly_tasks)
        for (name, layer, nv), r in zip(poly_meta, p_replies):
            if isinstance(r, dict) and r.get("placed"):
                created_p += 1
                new_polys.append(name)
                _count_inc(layer_counts, layer, "polygons")
                lines.append(f"X向平移铺铜 {name} → {LAYER_LABEL.get(layer, layer)}（{nv}）")
            else:
                failed += 1
        done += len(poly_tasks)

    _gc_set_progress("重新铺铜", total, total, percent=90)
    if new_polys:
        br.tool("pcb_repour_polygons", {"names": new_polys, "timeout": 600})

    if new_vias:
        _gc_set_progress("批量放置过孔与盖油", total, total, percent=96)
        vr = br.tool("pcb_place_vias", {"vias": new_vias}) or {}
        created_v = int(vr.get("placed") or 0)
        if created_v:
            d = layer_counts.setdefault("MultiLayer", {"polygons": 0, "fills": 0, "vias": 0})
            d["vias"] = d.get("vias", 0) + created_v
            tent = _tent_vias(br, new_vias)
            if tent.get("error"):
                lines.append(f"⚠ 过孔盖油批量设置失败：{tent['error']}")
            else:
                lines.append(f"X向平移过孔 {created_v} 个，批量盖油 "
                             f"{int(tent.get('changed') or 0)} 个")

    _gc_set_progress("完成", total, total, running=False, percent=100)
    _LAST = None
    return {
        "ok": True,
        "shift_mil": round(dx, 4), "shift_mm": round(dx * 0.0254, 4),
        "created_polygons": created_p, "created_fills": created_f,
        "created_cutouts": created_c, "created_vias": created_v,
        "layer_counts": layer_counts,
        "net_pairs": len(net_map),
        "skipped": skipped, "failed": failed,
        "lines": lines + [
            f"完成：铺铜 {created_p}，fill {created_f}，cutout {created_c}，"
            f"过孔 {created_v}，网络映射 {len(net_map)}，跳过 {skipped}，失败 {failed}"
        ],
    }


def gc_target_scan() -> dict:
    global _GC_TARGET_LAST
    br = bridge_service.get_bridge()
    rng = _selected_boundary_rect(br)
    plan = _plan_range(br, rng, include_vias=True, created_only=False,
                       exclude_p_layers=True)
    token = uuid.uuid4().hex
    plan["token"] = token
    _GC_TARGET_LAST = plan
    return {
        "ok": True, "token": token,
        "range_mm": plan["range_mm"],
        "copy_count": len(plan["elements"]),
        "layers": plan["layers"],
        "lines": [
            f"G-C/D 目标范围 mm：{plan['range_mm']}",
            f"目标范围内元素：{len(plan['elements'])} 个",
        ],
    }


def gc_target_delete(layers: list[str], token: str = "") -> dict:
    global _GC_TARGET_LAST
    br = bridge_service.get_bridge()
    if (_GC_TARGET_LAST is None or not token
            or token != _GC_TARGET_LAST.get("token")):
        raise ValueError("目标扫描已过期，请重新选中目标边界并读取。")
    plan = _GC_TARGET_LAST
    present = {e["layer"] for e in plan["_elements"]}
    selected = present if (not layers or "all" in layers) else {
        l for l in layers if l in present
    }
    if not selected:
        raise ValueError("没有选中要删除的层。")

    br.ensure_active_claimed()

    ops = []
    meta = []
    counts = {}
    via_selected = "MultiLayer" in selected
    if via_selected:
        try:
            vr = br.tool("pcb_delete_vias_in_area", {
                "x1": plan["range"]["x1"], "y1": plan["range"]["y1"],
                "x2": plan["range"]["x2"], "y2": plan["range"]["y2"],
            }) or {}
            if vr.get("error") or vr.get("_raw"):
                raise ValueError(str(vr.get("error") or vr.get("_raw")))
            counts.setdefault("MultiLayer", {
                "polygons": 0, "fills": 0, "vias": 0, "regions": 0,
                "cutouts": 0,
            })["vias"] += int(vr.get("deleted") or 0)
        except Exception:  # noqa: BLE001
            via_selected = False

    for e in plan["_elements"]:
        layer = e["layer"]
        if layer not in selected:
            continue
        if e["type"] == "via":
            if not via_selected:
                ops.append({"object_type": "eViaObject", "scope": "active_doc",
                            "filter": f"X={e['x']:.4f}|Y={e['y']:.4f}"})
        elif e["type"] == "polygon":
            x1, y1, x2, y2 = e["bbox"]
            ops.append({"object_type": "ePolyObject", "scope": "active_doc",
                        "filter": (f"Layer={layer}|Name={e['name']}|BoundsLeft={x1:.4f}"
                                   f"|BoundsBottom={y1:.4f}|BoundsRight={x2:.4f}"
                                   f"|BoundsTop={y2:.4f}")})
        elif e["type"] == "fill":
            x1, y1, x2, y2 = e["bbox"]
            ops.append({"object_type": "eFillObject", "scope": "active_doc",
                        "filter": (f"Layer={layer}|BoundsLeft={x1:.4f}"
                                   f"|BoundsBottom={y1:.4f}|BoundsRight={x2:.4f}"
                                   f"|BoundsTop={y2:.4f}")})
        elif e["type"] == "cutout":
            x1, y1, x2, y2 = e["bbox"]
            ops.append({"object_type": "eRegionObject", "scope": "active_doc",
                        "filter": (f"Layer={layer}|Kind=cutout|BoundsLeft={x1:.4f}"
                                   f"|BoundsBottom={y1:.4f}|BoundsRight={x2:.4f}"
                                   f"|BoundsTop={y2:.4f}")})
        elif e["type"] == "region":
            nm = str(e.get("name") or "")
            if nm:
                filt = f"Layer={layer}|Name={nm}"
            else:
                x1, y1, x2, y2 = e["bbox"]
                filt = (f"Layer={layer}|BoundsLeft={x1:.4f}|BoundsBottom={y1:.4f}"
                        f"|BoundsRight={x2:.4f}|BoundsTop={y2:.4f}")
            ops.append({"object_type": "eRegionObject", "scope": "active_doc",
                        "filter": filt})
        if e["type"] != "via" or not via_selected:
            meta.append((layer, e["type"]))

    if ops:
        results = br.batch_delete(ops)
        for (layer, typ), r in zip(meta, results):
            d = counts.setdefault(layer, {"polygons": 0, "fills": 0,
                                          "vias": 0, "regions": 0, "cutouts": 0})
            key = {"polygon": "polygons", "fill": "fills", "via": "vias",
                   "region": "regions", "cutout": "cutouts"}.get(typ)
            if key:
                d[key] += int((r or {}).get("deleted") or 0)

    summary = []
    lines = []
    for layer in sorted(counts):
        c = counts[layer]
        summary.append({"layer": layer, "layer_label": LAYER_LABEL.get(layer, layer),
                        **c})
        lines.append(
            f"{LAYER_LABEL.get(layer, layer)}：铺铜 {c['polygons']}，"
            f"fill {c['fills']}，过孔 {c['vias']}，Region {c['regions']}，"
            f"cutout {c['cutouts']}"
        )
    _GC_TARGET_LAST = None
    return {"ok": True, "deleted": summary, "lines": lines or ["没有对象被删除"]}


def read_shift() -> dict:
    global _SHIFT_MIL
    br = bridge_service.get_bridge()
    sel = br.tool("pcb_get_selected_objects", {
        "properties": "ObjectId,Layer,Name,Descriptor,X,Y",
    }) or {}
    caps = [o for o in (sel.get("objects") or [])
            if o.get("Name") and o.get("Y")]
    if len(caps) != 2:
        raise ValueError("请选中任意两颗 Y 不同的器件。")
    dy = float(caps[1]["Y"]) - float(caps[0]["Y"])
    if abs(dy) < 1:
        raise ValueError("两颗 0805 的 Y 差小于 1 mil。")
    _SHIFT_MIL = dy
    return {"ok": True, "shift_mil": round(dy, 4),
            "shift_mm": round(dy * 0.0254, 4)}


def operate(token: str = "", via_profile: str = "ga_d",
            via_nets=None) -> dict:
    global _LAST
    br = bridge_service.get_bridge()
    _require(token)
    if _AXIS_Y is None:
        raise ValueError("还没有读取镜像水平线。")
    if via_profile == "gb_c" and _SHIFT_MIL is None:
        raise ValueError("还没有读取复制位移量。")
    plan = _LAST
    src_names = {e["name"] for e in plan["_elements"]
                 if e.get("type") == "polygon"
                 and e.get("layer") in (TOP, L1B, L2A)}

    # 一次性预取全板已有集合并在 mirror_copy 与 translate_copy 间共享就地更新，
    # 彻底消除双倍整板重复扫描。
    br.ensure_active_claimed()
    names, fills, boxes, _ = _existing(br)
    cutout_keys = _cutout_keys(br)
    vias_have = _vias_have_set(br)
    shared_state = (names, fills, boxes, cutout_keys, vias_have)

    if via_profile == "gb_c":
        mirror_nets = "Vout_6V,NetJP7_,NetJP10_"
        topbot_nets = "NetJP7_,NetJP10_"
        if via_nets is None:
            mirror_filter = mirror_nets
            mirror_skip = False
            translate_include = ""
            translate_copy_vias = True
        else:
            selected = sorted({str(n).strip() for n in via_nets if str(n).strip()})
            prefixes = ("vout_6v", "netjp7_", "netjp10_")
            mirror_filter = ",".join(
                n for n in selected
                if any(n.casefold().startswith(p) for p in prefixes))
            translate_include = ",".join(
                n for n in selected
                if not any(n.casefold().startswith(p) for p in prefixes))
            mirror_skip = not bool(mirror_filter)
            translate_copy_vias = bool(translate_include)
        r1 = mirror_copy("", True, _AXIS_Y, plan, False,
                         skip_vias=mirror_skip,
                         via_net_filter=mirror_filter,
                         topbot_mirror_nets=topbot_nets,
                         via_net_exact=via_nets is not None,
                         _prefetched=shared_state)
        r2 = translate_copy("", _SHIFT_MIL, plan, False,
                            copy_vias=translate_copy_vias,
                            via_exclude_net=mirror_nets,
                            poly_exclude_nets=topbot_nets,
                            via_include_net=translate_include,
                            via_include_exact=True,
                            _prefetched=shared_state)
    else:
        if via_nets is None:
            skip_vias = False
            via_filter = ""
        else:
            v_names = sorted({str(n).strip() for n in via_nets if str(n).strip()})
            skip_vias = not v_names
            via_filter = ",".join(v_names)
        r1 = mirror_copy("", False, _AXIS_Y, plan, False,
                         skip_vias=skip_vias, via_net_filter=via_filter,
                         topbot_mirror_nets="", via_net_exact=True,
                         _prefetched=shared_state)
        r2 = None
    if src_names:
        have = {str(x.get("name")) for x in _all_polygons_fast(br)}
        missing = sorted(src_names - have)
        if missing:
            raise ValueError("操作后源层对象缺失，已停止：" + ", ".join(missing[:8]))
    merged = {}
    for r in (r1, r2):
        if not r:
            continue
        for layer, c in (r.get("layer_counts") or {}).items():
            d = merged.setdefault(layer, {
                "polygons": 0, "fills": 0, "vias": 0,
                "regions": 0, "cutouts": 0,
            })
            for k in d:
                d[k] += int(c.get(k) or 0)
    layers = [{
        "layer": k, "layer_label": LAYER_LABEL.get(k, k),
        "count": v["polygons"] + v["fills"] + v["vias"] + v.get("cutouts", 0),
        "polygons": v["polygons"], "fills": v["fills"], "vias": v["vias"],
        "cutouts": v.get("cutouts", 0),
    } for k, v in merged.items()]
    rng0 = plan["range"]
    if via_profile == "gb_c":
        low_y1 = min(rng0["y1"] + _SHIFT_MIL, 2 * _AXIS_Y - rng0["y2"])
        low_y2 = max(rng0["y2"] + _SHIFT_MIL, 2 * _AXIS_Y - rng0["y1"])
    else:
        low_y1 = 2 * _AXIS_Y - rng0["y2"]
        low_y2 = 2 * _AXIS_Y - rng0["y1"]
    lower_rng = {"x1": rng0["x1"], "y1": low_y1, "x2": rng0["x2"], "y2": low_y2}
    lower_plan = _plan_range(br, lower_rng, True, created_only=True)
    token2 = uuid.uuid4().hex
    lower_plan["token"] = token2
    _LAST = lower_plan
    lower_scan = {
        "ok": True, "token": token2,
        "left": {}, "right": {},
        "range_mm": lower_plan["range_mm"],
        "bottom_line_y": round(low_y1, 4), "top_line_y": round(low_y2, 4),
        "mapping": [], "copy_count": len(lower_plan["elements"]),
        "layers": lower_plan["layers"], "elements": lower_plan["elements"],
        "lines": [f"下部范围内元素：{len(lower_plan['elements'])} 个"],
    }
    return {
        "ok": True,
        "axis_value": round(_AXIS_Y, 4),
        "shift_mil": round(_SHIFT_MIL, 4) if _SHIFT_MIL is not None else None,
        "mirror": r1,
        "translate": r2,
        "layers": layers,
        "lower": lower_scan,
        "lines": (r1.get("lines") or []) + ((r2 or {}).get("lines") or []),
    }


def mirror_copy(token: str = "", exclude_top_bot: bool = False,
                axis_override=None, plan=None, clear: bool = True,
                skip_vias: bool = False,
                via_net_filter: str = "",
                topbot_mirror_nets: str = "",
                via_net_exact: bool = False,
                _prefetched=None) -> dict:
    """按选中线镜像复制；铺铜/Fill/挖空/过孔全批量执行，并按上下 SR 器件自动映射网络。"""
    global _LAST
    br = bridge_service.get_bridge()
    if plan is None:
        _require(token)
        plan = _LAST

    if axis_override is not None:
        axis, axis_v = "y", float(axis_override)
    else:
        axis, axis_v = _mirror_axis(br)
    if exclude_top_bot and axis != "y":
        raise ValueError("Part 1 只做水平线镜像，请选中一根水平 TopOverlay 线。")
    if not exclude_top_bot and axis != "y":
        raise ValueError(
            "下绕线柱镜像请选中一根水平 TopOverlay 线（按 Y 镜像）。"
            "竖线镜像只改 X，过孔会落回原过孔附近而被去重跳过。"
        )
    br.ensure_active_claimed()

    net_map = _build_net_map(br, axis, axis_v, plan)
    if _prefetched is not None:
        names, fills, boxes, cutout_keys, vias_have = _prefetched
    else:
        names, fills, boxes, _ = _existing(br)
        cutout_keys = _cutout_keys(br)
        vias_have = _vias_have_set(br) if not skip_vias else set()

    new_poly_names = []
    lines = []
    layer_counts = {}
    via_error = ""
    created_p = created_f = created_v = created_c = skipped = failed = 0

    via_in_elements = any(e.get("type") == "via" for e in plan["_elements"])
    extra_vias = [] if via_in_elements else plan.get("_vias", [])
    wanted_via_net = [x.strip().casefold() for x in via_net_filter.split(",")
                      if x.strip()]

    def via_allowed(e):
        if skip_vias:
            return False
        net = str(e.get("net") or "").strip().casefold()
        if not wanted_via_net:
            return True
        if via_net_exact:
            return net in wanted_via_net
        return any(net.startswith(x) for x in wanted_via_net)

    via_candidates = len([e for e in plan["_elements"]
                          if e.get("type") == "via" and via_allowed(e)])
    via_candidates += len([e for e in extra_vias if via_allowed(e)])
    topbot_nets = [x.strip().casefold() for x in topbot_mirror_nets.split(",")
                   if x.strip()]
    new_vias = []
    cutout_tasks = []
    cutout_meta = []
    poly_tasks = []
    poly_meta = []
    fill_tasks = []
    fill_meta = []

    for e in plan["_elements"] + extra_vias:
        if exclude_top_bot and e.get("layer") in ("TopLayer", "BottomLayer"):
            net_key = str(e.get("net") or "").casefold()
            allowed = (e.get("type") == "polygon"
                       and any(net_key.startswith(x) for x in topbot_nets))
            if not allowed:
                continue
        mb = _mirror_bbox(e["bbox"], axis, axis_v)
        nv = net_map.get(str(e["net"] or ""), str(e["net"] or ""))

        if e["type"] == "cutout":
            key = (e["layer"], round(mb[0], 2), round(mb[1], 2),
                   round(mb[2], 2), round(mb[3], 2))
            if key in cutout_keys:
                skipped += 1
                continue
            cutout_keys.add(key)
            name = f"CUT_MIR_{len(cutout_tasks) + 1}_{str(uuid.uuid4())[:6]}"
            pts = _mirror_pts(e["pts"], axis, axis_v)
            cutout_tasks.append((pts, e["layer"], name))
            cutout_meta.append((name, e["layer"]))
            continue
        if e["type"] == "region":
            continue
        if e["type"] == "via":
            if not via_allowed(e):
                continue
            mx = (mb[0] + mb[2]) / 2
            my = (mb[1] + mb[3]) / 2
            key = (round(mx, 2), round(my, 2))
            if key in vias_have:
                skipped += 1
                continue
            vias_have.add(key)
            new_vias.append({
                "x": round(mx, 4), "y": round(my, 4), "net": nv,
                "size": 17.7165, "hole_size": 11.811,
            })
            continue

        if e["type"] == "polygon":
            box = (e["layer"], round(mb[0], 2), round(mb[1], 2),
                   round(mb[2], 2), round(mb[3], 2))
            if box in boxes:
                skipped += 1
                continue
            base = f"{e['name']}_MIR"
            name = base
            k = 2
            while name in names:
                name = f"{base}_{k}"
                k += 1
            names.add(name)
            boxes.add(box)
            pts = _mirror_pts(e["pts"], axis, axis_v)
            poly_tasks.append({
                "points": [[round(a, 4), round(b, 4)] for a, b in pts],
                "net": nv, "layer": e["layer"], "name": name,
                "pour_over": True, "remove_dead": False, "pour": False,
            })
            poly_meta.append((name, e["layer"], nv))
        else:
            key = (e["layer"], round(mb[0], 2), round(mb[1], 2),
                   round(mb[2], 2), round(mb[3], 2))
            if key in fills:
                skipped += 1
                continue
            fills.add(key)
            fill_tasks.append({
                "x1": mb[0], "y1": mb[1], "x2": mb[2], "y2": mb[3],
                "layer": e["layer"], "net_name": nv,
            })
            fill_meta.append((e["layer"], nv))

    if cutout_tasks:
        c_ok = _place_cutouts_batch(br, cutout_tasks)
        for (name, layer), ok in zip(cutout_meta, c_ok):
            if ok:
                created_c += 1
                _count_inc(layer_counts, layer, "cutouts")
                lines.append(f"镜像挖空 {name} → {LAYER_LABEL.get(layer, layer)}")
            else:
                failed += 1
                lines.append(f"❌ 镜像挖空 {name} 失败")

    if fill_tasks:
        f_replies = br.tool_items("pcb_place_fill", fill_tasks)
        for (layer, nv), r in zip(fill_meta, f_replies):
            if isinstance(r, dict) and (r.get("placed") or r.get("success")):
                created_f += 1
                _count_inc(layer_counts, layer, "fills")
                lines.append(f"镜像 fill → {LAYER_LABEL.get(layer, layer)}（{nv}）")
            else:
                failed += 1

    if poly_tasks:
        p_replies = br.tool_items("pcb_place_polygon", poly_tasks)
        for (name, layer, nv), r in zip(poly_meta, p_replies):
            if isinstance(r, dict) and r.get("placed"):
                created_p += 1
                _count_inc(layer_counts, layer, "polygons")
                new_poly_names.append(name)
                lines.append(f"镜像铺铜 {name} → {LAYER_LABEL.get(layer, layer)}（{nv}）")
            else:
                failed += 1

    synced = []
    if net_map:
        mod_poly_tasks = []
        mod_poly_names = []
        for x in _all_polygons_fast(br):
            nm = str(x.get("name") or "")
            if "_MIR" not in nm:
                continue
            cur = str(x.get("net") or "")
            tgt = net_map.get(cur)
            if tgt and tgt != cur:
                mod_poly_tasks.append({"name": nm, "net": tgt})
                mod_poly_names.append(nm)
        if mod_poly_tasks:
            m_replies = br.tool_items("pcb_modify_polygon", mod_poly_tasks)
            for nm, r in zip(mod_poly_names, m_replies):
                if isinstance(r, dict) and r.get("success"):
                    synced.append(nm)

    repour_names = list(dict.fromkeys(new_poly_names + synced))
    if repour_names:
        br.tool("pcb_repour_polygons", {"names": repour_names, "timeout": 180})

    if new_vias:
        vr = br.tool("pcb_place_vias", {"vias": new_vias}) or {}
        placed_v = int(vr.get("placed") or 0)
        created_v = placed_v
        if placed_v:
            d = layer_counts.setdefault("MultiLayer", {"polygons": 0, "fills": 0, "vias": 0})
            d["vias"] = d.get("vias", 0) + placed_v
            tent = _tent_vias(br, new_vias)
            if tent.get("error"):
                lines.append(f"⚠ 过孔盖油批量设置失败：{tent['error']}")
            else:
                lines.append(f"镜像过孔 {created_v} 个，批量盖油 "
                             f"{int(tent.get('changed') or 0)} 个")
        if vr.get("unknown_nets"):
            via_error = str(vr.get("unknown_nets"))

    if clear:
        _LAST = None
    return {
        "ok": True,
        "axis": axis,
        "axis_value": round(axis_v, 4),
        "net_pairs": len(net_map),
        "created_polygons": created_p,
        "created_fills": created_f,
        "created_vias": created_v,
        "created_cutouts": created_c,
        "layer_counts": layer_counts,
        "via_candidates": via_candidates,
        "via_error": via_error,
        "synced_nets": len(synced),
        "skipped": skipped,
        "failed": failed,
        "lines": lines + [
            f"网络映射 {len(net_map)} 组；镜像完成：铺铜 {created_p}，fill {created_f}，"
            f"cutout {created_c}，过孔候选 {via_candidates}，新增过孔 {created_v}，"
            f"同步网络 {len(synced)}，跳过 {skipped}，失败 {failed}"
        ],
    }

# ---------------------------------------------------------------- 原边绕组复制
# 源层 L3-P..L6-P 与目标层一一对应：L3_P→L11_P、L4_P→L12_P、L5_P→L13_P、
# L6_P→L14_P。识别范围由 4 条 TopOverlay 边界线围成；范围内的元素只取
# 铺铜（网络必须是 SWA/SWB）、cutout、arc、fill 四类。
PRI_SRC = ["MidLayer3", "MidLayer4", "MidLayer5", "MidLayer6"]
PRI_DST = {
    "MidLayer3": ("MidLayer11", "L11-P"),
    "MidLayer4": ("MidLayer12", "L12-P"),
    "MidLayer5": ("MidLayer13", "L13-P"),
    "MidLayer6": ("MidLayer14", "L14-P"),
}
PRI_NETS = ("SWA", "SWB")
_PRI_LAST = None
_PRI_KIND_CN = {"polygon": "铺铜", "cutout": "Cutout", "arc": "Arc", "fill": "Fill"}


def _pri_polygons(br, rng):
    """SWA/SWB pours on the primary layers, read in 1 bulk IPC call."""
    out = []
    replies = br.tool_items("pcb_get_copper", [
        {"kinds": "polygon", "layer": layer, "limit": 500}
        for layer in PRI_SRC
    ])
    for layer, r in zip(PRI_SRC, replies):
        per = float((r or {}).get("coord_per_mil") or 10000.0)
        for it in ((r or {}).get("copper") or []):
            net = str(it.get("net") or "")
            if net.upper() not in PRI_NETS:
                continue
            pts = [(p[0] / per, p[1] / per) for p in (it.get("pts") or [])
                   if len(p) >= 2]
            if len(pts) < 3:
                continue
            xs = [q[0] for q in pts]
            ys = [q[1] for q in pts]
            bbox = (min(xs), min(ys), max(xs), max(ys))
            if not _intersects(bbox, rng):
                continue
            out.append({"type": "polygon", "name": str(it.get("name") or ""),
                        "net": net, "layer": layer, "bbox": bbox, "pts": pts})
    return out


def _pri_arcs(br, rng):
    """Full-circle arcs on PRI_SRC layers, read in 1 bulk IPC call."""
    out = []
    seen = set()
    duplicate = 0
    replies = br.tool_items("obj_query", [{
        "object_type": "eArcObject",
        "filter": f"Layer={layer}",
        "properties": "Layer,Net,XCenter,YCenter,Radius,StartAngle,"
                      "EndAngle,Width,BoundsLeft,BoundsBottom,"
                      "BoundsRight,BoundsTop",
        "scope": "active_doc", "limit": 5000,
    } for layer in PRI_SRC])
    for layer, q in zip(PRI_SRC, replies):
        for a in ((q or {}).get("objects") or []):
            if str(a.get("Layer") or "") != layer:
                continue
            a1 = _f(a.get("StartAngle"))
            a2 = _f(a.get("EndAngle"))
            if abs((a2 - a1) % 360.0) > 0.01:
                continue
            bbox = (_f(a.get("BoundsLeft")), _f(a.get("BoundsBottom")),
                    _f(a.get("BoundsRight")), _f(a.get("BoundsTop")))
            if not _inside_center(bbox, rng):
                continue
            key = (layer,
                   round(_f(a.get("XCenter")), 3),
                   round(_f(a.get("YCenter")), 3),
                   round(_f(a.get("Radius")), 3),
                   round(a1 % 360.0, 2),
                   round((a2 - a1) % 360.0, 2),
                   round(_f(a.get("Width")), 3),
                   str(a.get("Net") or ""))
            if key in seen:
                duplicate += 1
                continue
            seen.add(key)
            out.append({
                "type": "arc", "name": "", "net": str(a.get("Net") or ""),
                "layer": layer, "bbox": bbox,
                "x": _f(a.get("XCenter")), "y": _f(a.get("YCenter")),
                "radius": _f(a.get("Radius")),
                "a1": a1, "a2": a2 if a2 != a1 else a1 + 360.0,
                "width": _f(a.get("Width")) or 10.0,
            })
    return out, duplicate


def _pri_elements(br, rng):
    """只针对原边 4 个源层批量采集铺铜 / cutout / arc / fill（共 2~3 次批量 IPC）。"""
    pri_set = set(PRI_SRC)
    cu_replies = br.tool_items("pcb_get_copper", [
        {"kinds": "polygon,region", "layer": layer, "limit": 2000}
        for layer in PRI_SRC
    ])
    polys = []
    reg_pts_by_layer: dict[str, list[tuple]] = {}
    for layer, r in zip(PRI_SRC, cu_replies):
        per = float((r or {}).get("coord_per_mil") or 10000.0)
        regs = []
        for it in ((r or {}).get("copper") or []):
            k = it.get("k")
            if k == "polygon":
                net = str(it.get("net") or "")
                if net.upper() not in PRI_NETS:
                    continue
                pts = [(p[0] / per, p[1] / per) for p in (it.get("pts") or [])
                       if len(p) >= 2]
                if len(pts) < 3:
                    continue
                xs = [q[0] for q in pts]
                ys = [q[1] for q in pts]
                bbox = (min(xs), min(ys), max(xs), max(ys))
                if _intersects(bbox, rng):
                    polys.append({"type": "polygon", "name": str(it.get("name") or ""),
                                  "net": net, "layer": layer, "bbox": bbox, "pts": pts})
            elif k == "region":
                pts = it.get("pts") or []
                if len(pts) < 3:
                    continue
                pp = [(p[0] / per, p[1] / per) for p in pts if len(p) >= 2]
                if len(pp) >= 3:
                    xs = [p[0] for p in pp]
                    ys = [p[1] for p in pp]
                    regs.append(((min(xs), min(ys), max(xs), max(ys)), pp))
        reg_pts_by_layer[layer] = regs

    queries = []
    for layer in PRI_SRC:
        queries.append({
            "object_type": "eRegionObject",
            "filter": f"Layer={layer}|Kind=cutout",
            "properties": "Name,Layer,Net,Kind,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
            "scope": "active_doc", "limit": 1000,
        })
    for layer in PRI_SRC:
        queries.append({
            "object_type": "eArcObject",
            "filter": f"Layer={layer}",
            "properties": "Layer,Net,XCenter,YCenter,Radius,StartAngle,"
                          "EndAngle,Width,BoundsLeft,BoundsBottom,"
                          "BoundsRight,BoundsTop",
            "scope": "active_doc", "limit": 5000,
        })
    queries.append({
        "object_type": "eFillObject",
        "properties": "Layer,Net,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
        "scope": "active_doc", "limit": 2000,
    })
    q_replies = br.tool_items("obj_query", queries)
    cut_replies = q_replies[:4]
    arc_replies = q_replies[4:8]
    fill_reply = q_replies[8] if len(q_replies) > 8 else {}

    cutouts = []
    for layer, q in zip(PRI_SRC, cut_replies):
        for x in ((q or {}).get("objects") or []):
            bbox = (_f(x.get("BoundsLeft")), _f(x.get("BoundsBottom")),
                    _f(x.get("BoundsRight")), _f(x.get("BoundsTop")))
            if not _inside_center(bbox, rng):
                continue
            pts = next((pp for rb, pp in reg_pts_by_layer.get(layer, ())
                        if all(abs(a - b) <= 0.1 for a, b in zip(bbox, rb))), None)
            if not pts:
                continue
            cutouts.append({
                "type": "cutout", "name": str(x.get("Name") or ""),
                "net": x.get("Net"), "layer": layer,
                "bbox": bbox, "pts": pts,
            })

    arcs = []
    seen = set()
    duplicate = 0
    for layer, q in zip(PRI_SRC, arc_replies):
        for a in ((q or {}).get("objects") or []):
            if str(a.get("Layer") or "") != layer:
                continue
            a1 = _f(a.get("StartAngle"))
            a2 = _f(a.get("EndAngle"))
            if abs((a2 - a1) % 360.0) > 0.01:
                continue
            bbox = (_f(a.get("BoundsLeft")), _f(a.get("BoundsBottom")),
                    _f(a.get("BoundsRight")), _f(a.get("BoundsTop")))
            if not _inside_center(bbox, rng):
                continue
            key = (layer,
                   round(_f(a.get("XCenter")), 3),
                   round(_f(a.get("YCenter")), 3),
                   round(_f(a.get("Radius")), 3),
                   round(a1 % 360.0, 2),
                   round((a2 - a1) % 360.0, 2),
                   round(_f(a.get("Width")), 3),
                   str(a.get("Net") or ""))
            if key in seen:
                duplicate += 1
                continue
            seen.add(key)
            arcs.append({
                "type": "arc", "name": "", "net": str(a.get("Net") or ""),
                "layer": layer, "bbox": bbox,
                "x": _f(a.get("XCenter")), "y": _f(a.get("YCenter")),
                "radius": _f(a.get("Radius")),
                "a1": a1, "a2": a2 if a2 != a1 else a1 + 360.0,
                "width": _f(a.get("Width")) or 10.0,
            })

    fills = []
    for f in ((fill_reply or {}).get("objects") or []):
        layer = str(f.get("Layer"))
        if layer not in pri_set:
            continue
        bbox = (_f(f.get("BoundsLeft")), _f(f.get("BoundsBottom")),
                _f(f.get("BoundsRight")), _f(f.get("BoundsTop")))
        if not _inside_center(bbox, rng):
            continue
        fills.append({"type": "fill", "name": "", "net": f.get("Net"),
                      "layer": layer, "bbox": bbox, "pts": []})

    return polys + cutouts + arcs + fills, duplicate


def _pri_public(e, index):
    layer = e["layer"]
    return {
        "type": e["type"],
        "name": e["name"] or _PRI_KIND_CN[e["type"]],
        "layer": layer,
        "layer_label": LAYER_LABEL.get(layer, layer),
        "dest_label": PRI_DST.get(layer, ("", ""))[1],
        "net": e["net"],
        "bbox_mm": [round(e["bbox"][0] * 0.0254, 2),
                    round(e["bbox"][1] * 0.0254, 2),
                    round(e["bbox"][2] * 0.0254, 2),
                    round(e["bbox"][3] * 0.0254, 2)],
        "index": index,
    }


def pri_scan() -> dict:
    global _PRI_LAST
    br = bridge_service.get_bridge()
    rng = _selected_boundary_rect(br)
    elements, duplicate_arcs = _pri_elements(br, rng)

    per_layer = []
    for layer in PRI_SRC:
        dest, tag = PRI_DST[layer]
        mine = [e for e in elements if e["layer"] == layer]
        per_layer.append({
            "layer": layer,
            "layer_label": LAYER_LABEL.get(layer, layer),
            "dest": dest,
            "dest_label": tag,
            "polygon": sum(1 for e in mine if e["type"] == "polygon"),
            "cutout": sum(1 for e in mine if e["type"] == "cutout"),
            "arc": sum(1 for e in mine if e["type"] == "arc"),
            "fill": sum(1 for e in mine if e["type"] == "fill"),
            "count": len(mine),
        })

    token = uuid.uuid4().hex
    _PRI_LAST = {"token": token, "range": rng, "elements": elements}
    lines = [
        "范围 mm：X %.2f ~ %.2f，Y %.2f ~ %.2f"
        % (rng["x1"] * 0.0254, rng["x2"] * 0.0254,
           rng["y1"] * 0.0254, rng["y2"] * 0.0254),
        f"识别元素：{len(elements)} 个（铺铜只取网络 SWA/SWB）",
    ]
    for row in per_layer:
        lines.append(
            "   %s → %s：铺铜 %d，cutout %d，arc %d，fill %d"
            % (row["layer_label"], row["dest_label"], row["polygon"],
               row["cutout"], row["arc"], row["fill"]))
    if duplicate_arcs:
        lines.append(
            f"arc 去重：同层同圆心/半径/角度只算一条，忽略重复 {duplicate_arcs} 条")
    return {
        "ok": True,
        "token": token,
        "range_mm": [round(rng["x1"] * 0.0254, 2), round(rng["y1"] * 0.0254, 2),
                     round(rng["x2"] * 0.0254, 2), round(rng["y2"] * 0.0254, 2)],
        "copy_count": len(elements),
        "layers": per_layer,
        "mapping": [
            {"source": layer, "source_label": LAYER_LABEL.get(layer, layer),
             "dest": PRI_DST[layer][0], "dest_label": PRI_DST[layer][1]}
            for layer in PRI_SRC
        ],
        "elements": [_pri_public(e, i) for i, e in enumerate(elements)],
        "lines": lines,
    }


def pri_apply(token: str = "") -> dict:
    """把识别到的元素批量复制到对应目标层：先 cutout/arc/fill，再批量放铺铜 + 批量设 PourOver + 统一重铺。"""
    global _PRI_LAST
    br = bridge_service.get_bridge()
    plan = _PRI_LAST
    if plan is None or not token or token != plan.get("token"):
        raise ValueError("识别计划已失效，请重新点「识别原边绕组」。")

    br.ensure_active_claimed()

    active_layers = [l for l in PRI_SRC
                     if any(e["layer"] == l for e in plan["elements"])]
    dest_layers = [PRI_DST[l][0] for l in active_layers]

    # 一次性批量预读所有目标层已有铺铜、cutout 与圆弧（消除循环内 4 次全板 _cutout_keys 等重复扫描）
    pour_replies = br.tool_items("pcb_get_copper", [
        {"kinds": "polygon", "layer": d, "limit": 500}
        for d in dest_layers
    ]) if dest_layers else []

    existing_pours_by_dest: dict[str, set] = {}
    existing_names: set[str] = set()
    for d, r0 in zip(dest_layers, pour_replies):
        per0 = float((r0 or {}).get("coord_per_mil") or 10000.0)
        pours_set = set()
        for it in ((r0 or {}).get("copper") or []):
            if it.get("name"):
                existing_names.add(str(it.get("name")))
            pts = [(p[0] / per0, p[1] / per0) for p in (it.get("pts") or [])
                   if len(p) >= 2]
            if len(pts) < 3:
                continue
            xs = [q[0] for q in pts]
            ys = [q[1] for q in pts]
            pours_set.add((str(it.get("net") or ""),
                           round(min(xs), 1), round(min(ys), 1),
                           round(max(xs), 1), round(max(ys), 1)))
        existing_pours_by_dest[d] = pours_set

    q_init = []
    for d in dest_layers:
        q_init.append({
            "object_type": "eRegionObject",
            "filter": f"Layer={d}|Kind=cutout",
            "properties": "Layer,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
            "scope": "active_doc", "limit": 2000,
        })
    for d in dest_layers:
        q_init.append({
            "object_type": "eArcObject",
            "filter": f"Layer={d}",
            "properties": "XCenter,YCenter,Radius,StartAngle,EndAngle,Width,Net",
            "scope": "active_doc", "limit": 20000,
        })
    q_init_replies = br.tool_items("obj_query", q_init) if q_init else []
    n_dest = len(dest_layers)
    cut_keys = set()
    for d, qc in zip(dest_layers, q_init_replies[:n_dest]):
        for x in ((qc or {}).get("objects") or []):
            cut_keys.add((d,
                          round(_f(x.get("BoundsLeft")), 2),
                          round(_f(x.get("BoundsBottom")), 2),
                          round(_f(x.get("BoundsRight")), 2),
                          round(_f(x.get("BoundsTop")), 2)))
    existing_arcs_by_dest: dict[str, set] = {}
    for d, qa in zip(dest_layers, q_init_replies[n_dest:]):
        aset = set()
        for a in ((qa or {}).get("objects") or []):
            aset.add((
                round(_f(a.get("XCenter")), 3), round(_f(a.get("YCenter")), 3),
                round(_f(a.get("Radius")), 3),
                round(_f(a.get("StartAngle")) % 360.0, 2),
                round((_f(a.get("EndAngle")) - _f(a.get("StartAngle"))) % 360.0, 2),
                round(_f(a.get("Width")), 3), str(a.get("Net") or ""),
            ))
        existing_arcs_by_dest[d] = aset

    created = {"polygon": 0, "cutout": 0, "arc": 0, "fill": 0}
    per_layer_counts = {
        l: {"polygon": 0, "cutout": 0, "arc": 0, "fill": 0}
        for l in active_layers
    }
    failed = 0
    set_pourover = 0
    lines = []

    cutout_tasks = []
    cutout_meta = []
    arc_batches_by_layer = []
    fill_tasks = []
    fill_meta = []
    poly_tasks = []
    poly_meta = []

    for layer in active_layers:
        dest, tag = PRI_DST[layer]
        mine = [e for e in plan["elements"] if e["layer"] == layer]
        existing_pours = existing_pours_by_dest.setdefault(dest, set())
        existing_arcs = existing_arcs_by_dest.setdefault(dest, set())

        for e in mine:
            if e["type"] == "cutout":
                key = (dest, round(e["bbox"][0], 2), round(e["bbox"][1], 2),
                       round(e["bbox"][2], 2), round(e["bbox"][3], 2))
                if key in cut_keys:
                    continue
                cut_keys.add(key)
                name = f"PRI_CUT_{tag}_{len(cutout_tasks) + 1}_{str(uuid.uuid4())[:6]}"
                cutout_tasks.append((e["pts"], dest, name))
                cutout_meta.append((layer, tag))
            elif e["type"] == "fill":
                fill_tasks.append({
                    "x1": e["bbox"][0], "y1": e["bbox"][1],
                    "x2": e["bbox"][2], "y2": e["bbox"][3],
                    "layer": dest, "net_name": str(e["net"] or ""),
                })
                fill_meta.append(layer)
            elif e["type"] == "polygon":
                key = (str(e["net"] or ""), round(e["bbox"][0], 1),
                       round(e["bbox"][1], 1), round(e["bbox"][2], 1),
                       round(e["bbox"][3], 1))
                if key in existing_pours:
                    continue
                existing_pours.add(key)
                base = str(e["name"] or "").strip() or f"PRI_{str(e['net'] or '').upper()}"
                net_tag = str(e["net"] or "").strip().upper()
                name = f"{base}_{tag}"
                if name in existing_names:
                    name = f"{base}_{net_tag}_{tag}" if net_tag else f"{base}_{tag}_2"
                k2 = 2
                while name in existing_names:
                    name = f"{base}_{tag}_{k2}"
                    k2 += 1
                existing_names.add(name)
                poly_tasks.append({
                    "points": [[round(x, 4), round(y, 4)] for x, y in e["pts"]],
                    "net": str(e["net"] or ""), "layer": dest, "name": name,
                    "pour_over": True, "remove_dead": False, "pour": False,
                })
                poly_meta.append((layer, dest, name, e["bbox"]))

        arcs_payload = []
        for a in mine:
            if a["type"] != "arc":
                continue
            k = (round(a["x"], 3), round(a["y"], 3), round(a["radius"], 3),
                 round(a["a1"] % 360.0, 2),
                 round((a["a2"] - a["a1"]) % 360.0, 2),
                 round(a["width"], 3), str(a["net"] or ""))
            if k in existing_arcs:
                continue
            existing_arcs.add(k)
            arcs_payload.append({
                "x_center": round(a["x"], 4), "y_center": round(a["y"], 4),
                "radius": round(a["radius"], 4),
                "start_angle": a["a1"], "end_angle": a["a2"],
                "width": a["width"], "layer": dest, "net": a["net"],
            })
        if arcs_payload:
            arc_batches_by_layer.append((layer, tag, arcs_payload))

    # 1) 批量放置 cutout
    if cutout_tasks:
        c_ok = _place_cutouts_batch(br, cutout_tasks)
        for (layer, tag), ok in zip(cutout_meta, c_ok):
            if ok:
                created["cutout"] += 1
                per_layer_counts[layer]["cutout"] += 1
            else:
                failed += 1
                lines.append(f"❌ cutout → {tag} 失败")

    # 2) 放置圆弧
    for layer, tag, payload in arc_batches_by_layer:
        r = br.tool("pcb_place_arcs", {"arcs": payload}) or {}
        placed = int(r.get("placed") or 0)
        bad = int(r.get("failed") or 0)
        created["arc"] += placed
        per_layer_counts[layer]["arc"] += placed
        failed += bad
        if bad or r.get("unknown_layers") or r.get("unknown_nets"):
            lines.append(
                f"⚠ arc → {tag}：放置 {placed}，失败 {bad}"
                f"（未知层 {r.get('unknown_layers') or []}，"
                f"未知网络 {r.get('unknown_nets') or []}）")

    # 3) 批量放置 Fill
    if fill_tasks:
        f_replies = br.tool_items("pcb_place_fill", fill_tasks)
        for layer, r in zip(fill_meta, f_replies):
            if isinstance(r, dict) and (r.get("placed") or r.get("success")):
                created["fill"] += 1
                per_layer_counts[layer]["fill"] += 1
            else:
                failed += 1

    # 4) 批量放置铺铜（pour=False）-> 批量设 PourOver=2 -> 一次性全量重铺
    repour_names = []
    if poly_tasks:
        p_replies = br.tool_items("pcb_place_polygon", poly_tasks)
        mod_ops = []
        mod_names = []
        for (layer, dest, name, box), r in zip(poly_meta, p_replies):
            if isinstance(r, dict) and r.get("placed"):
                created["polygon"] += 1
                per_layer_counts[layer]["polygon"] += 1
                mod_ops.append({
                    "object_type": "ePolyObject",
                    "scope": "active_doc",
                    "filter": (f"Layer={dest}"
                               f"|BoundsLeft={box[0]:.4f}"
                               f"|BoundsBottom={box[1]:.4f}"
                               f"|BoundsRight={box[2]:.4f}"
                               f"|BoundsTop={box[3]:.4f}"),
                    "set": "PourOver=2",
                })
                mod_names.append(name)
            else:
                failed += 1
                lines.append(f"❌ 铺铜 {name} 失败：{str(r)[:120]}")

        if mod_ops:
            m_replies = br.batch_modify(mod_ops)
            for name, m in zip(mod_names, m_replies):
                matched = int((m or {}).get("matched") or 0)
                if (m or {}).get("success") is False or matched != 1:
                    failed += 1
                    lines.append(f"⚠ 铺铜 {name} 已放置，但 PourOver 没设上：{str(m)[:120]}")
                else:
                    set_pourover += 1
                    repour_names.append(name)

        if repour_names:
            br.tool("pcb_repour_polygons", {"names": repour_names, "timeout": 300})

    for layer in active_layers:
        _dest, tag = PRI_DST[layer]
        c = per_layer_counts[layer]
        lines.append(
            "%s → %s：铺铜 %d，cutout %d，arc %d，fill %d"
            % (LAYER_LABEL.get(layer, layer), tag,
               c["polygon"], c["cutout"], c["arc"], c["fill"])
        )

    # 批量读回复核
    all_dests = [PRI_DST[l][0] for l in PRI_SRC]
    chk_pours = br.tool_items("pcb_get_copper", [
        {"kinds": "polygon", "layer": d, "limit": 500}
        for d in all_dests
    ])
    chk_cuts = br.tool_items("obj_query", [{
        "object_type": "eRegionObject",
        "filter": f"Layer={d}|Kind=cutout",
        "properties": "Layer",
        "scope": "active_doc",
        "limit": 2000,
    } for d in all_dests])
    for layer, rp, rc in zip(PRI_SRC, chk_pours, chk_cuts):
        _dest, tag = PRI_DST[layer]
        pours = [it for it in ((rp or {}).get("copper") or [])
                 if str(it.get("net") or "").upper() in PRI_NETS]
        lines.append(f"复核 {tag}：铺铜 {len(pours)} 块，cutout {(rc or {}).get('count')} 个")

    _PRI_LAST = None
    return {
        "ok": True,
        "created_polygons": created["polygon"],
        "created_cutouts": created["cutout"],
        "created_arcs": created["arc"],
        "created_fills": created["fill"],
        "pourover_set": set_pourover,
        "failed": failed,
        "lines": lines + [
            "完成：铺铜 %d（PourOver=Same Net Polygons Only %d），"
            "cutout %d，arc %d，fill %d，失败 %d"
            % (created["polygon"], set_pourover, created["cutout"],
               created["arc"], created["fill"], failed)],
    }

# ------------------------------------------------- 原边绕组：目标层识别与删除
# 目标层（L11-P..L14-P）在复制前是空的，识别就是把这几层现有的铺铜 / cutout /
# arc / fill 列出来，确认副本落对了没有；删除按层整层清掉复制上去的元素。
_PRI_TARGET = None


def _layer_elements(br, layer):
    """What sits on one layer: pours, cutouts, arcs, fills (any net).

    The bounding box comes from each object's own Bounds property, never
    recomputed from outline points: a filter compares the numbers exactly,
    and points/coord_per_mil differs in the fourth decimal, which made the
    delete filter match nothing.
    """
    out = []
    q = br.tool("obj_query", {
        "object_type": "ePolyObject",
        "filter": f"Layer={layer}",
        "properties": "Layer,Name,Net,BoundsLeft,BoundsBottom,"
                      "BoundsRight,BoundsTop",
        "scope": "active_doc", "limit": 2000}) or {}
    for o in (q.get("objects") or []):
        out.append({"type": "polygon", "layer": layer,
                    "name": str(o.get("Name") or ""),
                    "net": str(o.get("Net") or ""),
                    "bbox": (_f(o.get("BoundsLeft")), _f(o.get("BoundsBottom")),
                             _f(o.get("BoundsRight")), _f(o.get("BoundsTop")))})

    q = br.tool("obj_query", {
        "object_type": "eRegionObject",
        "filter": f"Layer={layer}|Kind=cutout",
        "properties": "Layer,Name,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
        "scope": "active_doc", "limit": 2000}) or {}
    for o in (q.get("objects") or []):
        out.append({"type": "cutout", "layer": layer,
                    "name": str(o.get("Name") or ""), "net": "",
                    "bbox": (_f(o.get("BoundsLeft")), _f(o.get("BoundsBottom")),
                             _f(o.get("BoundsRight")), _f(o.get("BoundsTop")))})

    for kind, typ in (("eArcObject", "arc"), ("eFillObject", "fill")):
        q = br.tool("obj_query", {
            "object_type": kind, "filter": f"Layer={layer}",
            "properties": "Layer,Net,BoundsLeft,BoundsBottom,BoundsRight,"
                          "BoundsTop",
            "scope": "active_doc", "limit": 20000}) or {}
        for o in (q.get("objects") or []):
            out.append({"type": typ, "layer": layer, "name": "",
                        "net": str(o.get("Net") or ""),
                        "bbox": (_f(o.get("BoundsLeft")),
                                 _f(o.get("BoundsBottom")),
                                 _f(o.get("BoundsRight")),
                                 _f(o.get("BoundsTop")))})
    return out


def _del_filter(layer, bbox):
    return (f"Layer={layer}"
            f"|BoundsLeft={bbox[0]:.4f}|BoundsBottom={bbox[1]:.4f}"
            f"|BoundsRight={bbox[2]:.4f}|BoundsTop={bbox[3]:.4f}")


_PRI_OBJ_TYPE = {"polygon": "ePolyObject", "cutout": "eRegionObject",
                 "arc": "eArcObject", "fill": "eFillObject"}


def _in_range(entry, rng):
    """Same containment rule as the source scan: pours by overlap, the rest
    by centre, so one winding unit is read and not the whole layer."""
    if entry["type"] == "polygon":
        return _intersects(entry["bbox"], rng)
    return _inside_center(entry["bbox"], rng)


def pri_target_scan() -> dict:
    """单次批量发送 16 条目标层查询（替代 16 次串行 IPC），精确保留自身 Bounds 用于后续删除。"""
    global _PRI_TARGET
    br = bridge_service.get_bridge()
    rng = _selected_boundary_rect(br)

    queries = []
    q_meta = []
    for layer in PRI_SRC:
        dest, _tag = PRI_DST[layer]
        queries.append({
            "object_type": "ePolyObject",
            "filter": f"Layer={dest}",
            "properties": "Layer,Name,Net,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
            "scope": "active_doc", "limit": 2000,
        })
        q_meta.append((dest, "polygon"))
        queries.append({
            "object_type": "eRegionObject",
            "filter": f"Layer={dest}|Kind=cutout",
            "properties": "Layer,Name,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
            "scope": "active_doc", "limit": 2000,
        })
        q_meta.append((dest, "cutout"))
        for kind, typ in (("eArcObject", "arc"), ("eFillObject", "fill")):
            queries.append({
                "object_type": kind,
                "filter": f"Layer={dest}",
                "properties": "Layer,Net,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
                "scope": "active_doc", "limit": 20000,
            })
            q_meta.append((dest, typ))

    replies = br.tool_items("obj_query", queries)
    by_dest: dict[str, list[dict]] = {PRI_DST[l][0]: [] for l in PRI_SRC}
    for (dest, typ), q in zip(q_meta, replies):
        for o in ((q or {}).get("objects") or []):
            by_dest[dest].append({
                "type": typ,
                "layer": dest,
                "name": str(o.get("Name") or "") if typ in ("polygon", "cutout") else "",
                "net": "" if typ == "cutout" else str(o.get("Net") or ""),
                "bbox": (_f(o.get("BoundsLeft")), _f(o.get("BoundsBottom")),
                         _f(o.get("BoundsRight")), _f(o.get("BoundsTop"))),
            })

    elements = []
    rows = []
    for layer in PRI_SRC:
        dest, tag = PRI_DST[layer]
        mine = []
        seen = set()
        for e in by_dest.get(dest, ()):
            if not _in_range(e, rng):
                continue
            k = (e["type"], e["layer"],
                 round(e["bbox"][0], 3), round(e["bbox"][1], 3),
                 round(e["bbox"][2], 3), round(e["bbox"][3], 3))
            if k in seen:
                continue
            seen.add(k)
            mine.append(e)
        elements.extend(mine)
        rows.append({
            "layer": dest, "layer_label": tag,
            "polygon": sum(1 for e in mine if e["type"] == "polygon"),
            "cutout": sum(1 for e in mine if e["type"] == "cutout"),
            "arc": sum(1 for e in mine if e["type"] == "arc"),
            "fill": sum(1 for e in mine if e["type"] == "fill"),
            "count": len(mine),
        })

    token = uuid.uuid4().hex
    _PRI_TARGET = {"token": token, "range": rng, "elements": elements}
    lines = [
        "范围 mm：X %.2f ~ %.2f，Y %.2f ~ %.2f"
        % (rng["x1"] * 0.0254, rng["x2"] * 0.0254,
           rng["y1"] * 0.0254, rng["y2"] * 0.0254),
        f"目标层元素：{len(elements)} 个（边界内）",
    ]
    for row in rows:
        lines.append("   %s：铺铜 %d，cutout %d，arc %d，fill %d"
                     % (row["layer_label"], row["polygon"], row["cutout"],
                        row["arc"], row["fill"]))
    return {
        "ok": True,
        "token": token,
        "total": len(elements),
        "range_mm": [round(rng["x1"] * 0.0254, 2),
                     round(rng["y1"] * 0.0254, 2),
                     round(rng["x2"] * 0.0254, 2),
                     round(rng["y2"] * 0.0254, 2)],
        "layers": rows,
        "elements": [{
            "type": e["type"],
            "label": _PRI_KIND_CN[e["type"]],
            "layer": e["layer"],
            "layer_label": LAYER_LABEL.get(e["layer"], e["layer"]),
            "name": e["name"],
            "net": e["net"],
            "bbox_mm": [round(e["bbox"][0] * 0.0254, 3),
                        round(e["bbox"][1] * 0.0254, 3),
                        round(e["bbox"][2] * 0.0254, 3),
                        round(e["bbox"][3] * 0.0254, 3)],
        } for e in elements],
        "lines": lines,
    }


def pri_target_delete(layers, token: str = "") -> dict:
    """单次批量删除选中原边目标层上的全部识别元素（替代逐条 obj_delete 循环）。"""
    global _PRI_TARGET
    br = bridge_service.get_bridge()
    plan = _PRI_TARGET
    if plan is None or not token or token != plan.get("token"):
        raise ValueError("目标层识别结果已失效，请重新点「读取目标层」。")
    want = [str(x) for x in (layers or [])]
    if not want:
        raise ValueError("没有选中要删除的目标层。")
    known = {PRI_DST[l][0] for l in PRI_SRC}
    bad = [x for x in want if x not in known]
    if bad:
        raise ValueError(f"不是原边目标层：{bad}")

    br.ensure_active_claimed()

    counts = {t: 0 for t in ("polygon", "cutout", "arc", "fill")}
    failed = 0
    gone = 0
    lines = []
    done = set()
    ops = []
    meta = []

    for e in plan["elements"]:
        if e["layer"] not in want:
            continue
        filt = _del_filter(e["layer"], e["bbox"])
        key = (_PRI_OBJ_TYPE[e["type"]], filt)
        if key in done:
            continue
        done.add(key)
        ops.append({
            "object_type": _PRI_OBJ_TYPE[e["type"]],
            "scope": "active_doc",
            "filter": filt,
        })
        meta.append((e["type"], e["layer"]))

    if ops:
        replies = br.batch_delete(ops)
        for (typ, layer), r in zip(meta, replies):
            got = int((r or {}).get("deleted") or (r or {}).get("matched") or 0)
            if got >= 1:
                counts[typ] += got
            else:
                gone += 1
                if gone <= 3:
                    lines.append("· %s（%s）已不存在（可能与前一条重合）"
                                 % (_PRI_KIND_CN[typ], layer))

    lines.append("删除：铺铜 %d，cutout %d，arc %d，fill %d（失败 %d，重合已删 %d）"
                 % (counts["polygon"], counts["cutout"], counts["arc"],
                    counts["fill"], failed, gone))
    _PRI_TARGET = None
    return {
        "ok": True,
        "deleted": sum(counts.values()),
        "failed": failed,
        "already_gone": gone,
        "by_type": [{"type": t, "label": _PRI_KIND_CN[t], "deleted": counts[t]}
                    for t in ("polygon", "cutout", "arc", "fill")],
        "layers": want,
        "lines": lines,
    }
