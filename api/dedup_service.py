"""整板元素去重：同一层上完全重合的元素只留一个。

覆盖铺铜 / cutout / fill / arc / 过孔五类。判重靠几何键（都取整到 0.01 mil，
浮点误差不会把重复判成不同）：

- 铺铜：层 + 网络 + 轮廓点序列
- cutout：层 + 包围盒
- fill：层 + 包围盒 + 网络
- arc：层 + 圆心 + 半径 + 起止角 + 线宽 + 网络
- 过孔：x + y + 焊盘直径 + 孔径 + 网络

删除通过 `pcb_delete_object(items=[...])` 在 Altium 单事务 ProcessBulk 中顺序执行：
每次删最近的一个副本，保留首个副本；铺铜/fill/cutout 删前确认探针点无其它同类元素重叠。
"""

from __future__ import annotations

import math
import time
import uuid

from . import bridge_service

TYPES = ("polygon", "cutout", "fill", "arc", "via")
LABEL = {"polygon": "铺铜", "cutout": "Cutout", "fill": "Fill",
         "arc": "Arc", "via": "过孔"}
SCAN_TTL = 1800.0        # 识别结果有效期（秒）
_LAST = None


def _f(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _mm(v_mil: float) -> float:
    return round(float(v_mil) * 0.0254, 3)


def _collect(br):
    """高速整板采集：
    1) `pcb_get_copper(kinds='polygon,arc,via')` 一次高速遍历拿到全部铺铜、圆弧与过孔
       （替代原本数万对象的反射式 `obj_query(eArcObject)` / `obj_query(eViaObject)`）；
    2) `tool_items('obj_query', [cutout, fill])` 单次批量 IPC 拿到精确包围盒的 cutout 与 fill。
    """
    cu_items, per = br.read_copper_all("polygon,arc,via", page_size=25000)
    polygons = []
    arcs = []
    vias = []
    for it in cu_items:
        k = it.get("k")
        if k == "polygon":
            pts = [(_f(p[0]) / per, _f(p[1]) / per) for p in (it.get("pts") or [])
                   if len(p) >= 2]
            if len(pts) < 3:
                continue
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            bbox = (min(xs), min(ys), max(xs), max(ys))
            layer = str(it.get("layer") or "")
            net = str(it.get("net") or "")
            polygons.append({
                "type": "polygon",
                "layer": layer,
                "net": net,
                "name": str(it.get("name") or ""),
                "bbox": bbox,
                "cx": (bbox[0] + bbox[2]) / 2,
                "cy": (bbox[1] + bbox[3]) / 2,
                "key": ("polygon", layer, net,
                        tuple((round(p[0], 2), round(p[1], 2)) for p in pts)),
            })
        elif k == "arc":
            v = it.get("v") or []
            if len(v) < 6:
                continue
            layer = str(it.get("layer") or "")
            net = str(it.get("net") or "")
            cx = _f(v[0]) / per
            cy = _f(v[1]) / per
            r = _f(v[2]) / per
            a1 = _f(v[3])
            a2 = _f(v[4])
            width = _f(v[5]) / per
            rad = math.radians(a1)
            arcs.append({
                "type": "arc", "layer": layer, "net": net,
                "name": "", "bbox": (cx - r, cy - r, cx + r, cy + r),
                "cx": cx + r * math.cos(rad), "cy": cy + r * math.sin(rad),
                "key": ("arc", layer, net,
                        round(cx, 2), round(cy, 2), round(r, 2),
                        round(a1 % 360.0, 2), round((a2 - a1) % 360.0, 2),
                        round(width, 2)),
            })
        elif k == "via":
            v = it.get("v") or []
            if len(v) < 4:
                continue
            x = _f(v[0]) / per
            y = _f(v[1]) / per
            size = _f(v[2]) / per
            hole = _f(v[3]) / per
            net = str(it.get("net") or "")
            vias.append({
                "type": "via", "layer": "", "net": net,
                "name": "", "bbox": (x - size / 2, y - size / 2,
                                     x + size / 2, y + size / 2),
                "cx": x, "cy": y,
                "key": ("via", round(x, 2), round(y, 2), round(size, 2),
                        round(hole, 2), net),
            })

    q_replies = br.tool_items("obj_query", [
        {
            "object_type": "eRegionObject",
            "filter": "Kind=cutout",
            "properties": "Layer,Name,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
            "scope": "active_doc", "limit": 5000,
        },
        {
            "object_type": "eFillObject",
            "properties": "Layer,Net,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
            "scope": "active_doc", "limit": 5000,
        },
    ])
    q_cut = q_replies[0] if len(q_replies) > 0 else {}
    q_fill = q_replies[1] if len(q_replies) > 1 else {}

    cutouts = []
    for o in (q_cut.get("objects") or []):
        layer = str(o.get("Layer") or "")
        bbox = (_f(o.get("BoundsLeft")), _f(o.get("BoundsBottom")),
                _f(o.get("BoundsRight")), _f(o.get("BoundsTop")))
        cutouts.append({
            "type": "cutout", "layer": layer, "net": "",
            "name": str(o.get("Name") or ""), "bbox": bbox,
            "cx": (bbox[0] + bbox[2]) / 2, "cy": (bbox[1] + bbox[3]) / 2,
            "key": ("cutout", layer, round(bbox[0], 2), round(bbox[1], 2),
                    round(bbox[2], 2), round(bbox[3], 2)),
        })

    fills = []
    for o in (q_fill.get("objects") or []):
        layer = str(o.get("Layer") or "")
        net = str(o.get("Net") or "")
        bbox = (_f(o.get("BoundsLeft")), _f(o.get("BoundsBottom")),
                _f(o.get("BoundsRight")), _f(o.get("BoundsTop")))
        fills.append({
            "type": "fill", "layer": layer, "net": net,
            "name": "", "bbox": bbox,
            "cx": (bbox[0] + bbox[2]) / 2, "cy": (bbox[1] + bbox[3]) / 2,
            "key": ("fill", layer, net,
                    round(bbox[0], 2), round(bbox[1], 2),
                    round(bbox[2], 2), round(bbox[3], 2)),
        })

    return polygons + cutouts + fills + arcs + vias


def _group(items):
    """Every key that turned up more than once, first one kept."""
    order = []
    seen = {}
    for e in items:
        g = seen.get(e["key"])
        if g is None:
            g = {"key": e["key"], "type": e["type"], "layer": e["layer"],
                 "net": e["net"], "name": e["name"], "bbox": e["bbox"],
                 "items": [e]}
            seen[e["key"]] = g
            order.append(g)
        else:
            g["items"].append(e)
    return [g for g in order if len(g["items"]) > 1]


def _amb_layers(items):
    """type+layer -> boxes, to see whether a probe point is ambiguous."""
    boxes = {}
    for e in items:
        boxes.setdefault((e["type"], e["layer"]), []).append(e)
    return boxes


def _ambiguous(entry, boxes):
    """Another copy of the same type+layer sits over the probe point."""
    for other in boxes.get((entry["type"], entry["layer"]), []):
        if other["key"] == entry["key"]:
            continue
        b = other["bbox"]
        if b[0] <= entry["cx"] <= b[2] and b[1] <= entry["cy"] <= b[3]:
            return True
    return False


def _summary(items, groups):
    rows = []
    for t in TYPES:
        total = sum(1 for e in items if e["type"] == t)
        extra = sum(len(g["items"]) - 1 for g in groups if g["type"] == t)
        rows.append({"type": t, "label": LABEL[t], "total": total,
                     "unique": total - extra, "extra": extra})
    return rows


def scan() -> dict:
    global _LAST
    br = bridge_service.get_bridge()
    started = time.time()
    items = _collect(br)
    groups = _group(items)
    token = uuid.uuid4().hex
    _LAST = {"token": token, "at": time.time(), "groups": groups,
             "boxes": _amb_layers(items)}

    rows = _summary(items, groups)
    lines = [f"扫描完成：{len(items)} 个元素，耗时 {time.time() - started:.1f} s"]
    for r in rows:
        lines.append("   %s：%d 个，唯一 %d，重复 %d"
                     % (r["label"], r["total"], r["unique"], r["extra"]))
    return {
        "ok": True,
        "token": token,
        "seconds": round(time.time() - started, 1),
        "total": len(items),
        "summary": rows,
        "extra": sum(r["extra"] for r in rows),
        "groups": [{
            "type": g["type"],
            "label": LABEL[g["type"]],
            "layer": g["layer"],
            "net": g["net"],
            "name": g["name"],
            "count": len(g["items"]),
            "at_mm": [_mm(g["bbox"][0]), _mm(g["bbox"][1]),
                      _mm(g["bbox"][2]), _mm(g["bbox"][3])],
        } for g in groups],
        "lines": lines,
    }


def apply(token: str = "", types=None) -> dict:
    """把每组重复元素删到只剩第一个（通过 ProcessBulk 顺序批量删除）。"""
    global _LAST
    br = bridge_service.get_bridge()
    plan = _LAST
    if plan is None or not token or token != plan.get("token"):
        raise ValueError("识别结果已失效，请重新点「扫描整板」。")
    if time.time() - plan["at"] > SCAN_TTL:
        raise ValueError("识别结果已过期（超过 30 分钟），请重新扫描。")

    want = set(types or TYPES)
    unknown = want - set(TYPES)
    if unknown:
        raise ValueError(f"不认识的类型：{sorted(unknown)}")

    br.ensure_active_claimed()

    removed = {t: 0 for t in TYPES}
    failed = {t: 0 for t in TYPES}
    skipped = 0
    lines = []
    boxes = plan["boxes"]

    pending: list[tuple[dict, dict]] = []
    for g in plan["groups"]:
        if g["type"] not in want:
            continue
        for e in g["items"][1:]:
            if e["type"] in ("polygon", "fill", "cutout") and _ambiguous(e, boxes):
                skipped += 1
                lines.append(
                    "⚠ 跳过 %s（%s）：探针点上还有别的%s，无法唯一定位"
                    % (LABEL[e["type"]], e["layer"], LABEL[e["type"]]))
                continue
            payload = {"x": round(e["cx"], 4), "y": round(e["cy"], 4),
                       "object_type": e["type"]}
            if e["type"] != "via":
                payload["layer"] = e["layer"]
            pending.append((e, payload))

    if pending:
        replies = br.tool_items("pcb_delete_object", [p[1] for p in pending])
        for (e, _payload), r in zip(pending, replies):
            ok = isinstance(r, dict) and bool(r.get("deleted") or r.get("success"))
            if ok:
                removed[e["type"]] += 1
            else:
                failed[e["type"]] += 1
                if failed[e["type"]] <= 3:
                    lines.append("❌ 删除 %s（%s）失败：%s"
                                 % (LABEL[e["type"]], e["layer"],
                                    str(r)[:160]))

    for t in TYPES:
        if removed[t] or failed[t]:
            lines.append("%s：删除 %d，失败 %d"
                         % (LABEL[t], removed[t], failed[t]))
    if skipped:
        lines.append(f"共跳过 {skipped} 个（探针点歧义，未删除）")

    _LAST = None
    total_removed = sum(removed.values())
    total_failed = sum(failed.values())
    return {
        "ok": True,
        "removed": total_removed,
        "failed": total_failed,
        "skipped": skipped,
        "by_type": [{"type": t, "label": LABEL[t], "removed": removed[t],
                     "failed": failed[t]} for t in TYPES],
        "lines": lines + [f"完成：删除 {total_removed} 个重复元素，"
                          f"失败 {total_failed}，跳过 {skipped}"],
    }
