"""磁芯挖槽：TopOverlay 选中闭合线 → 全板相似图形 → board cutout 增删。

流程：
1. 用户在 Altium 里选中一条 TopOverlay 闭合线（Track/Arc）；
2. scan() 读出该样例的尺寸，扫描全板 TopOverlay 上**无器件的自由线段**，
   按端点连通性聚成环，挑出尺寸/长宽比与样例相似的；
3. 逐环检查 MultiLayer 上是否已有同位置、同尺寸的 board_cutout；
4. create() 只给“未建立”的加，delete() 只删“已建立”的。

坐标：eda-agent 用 mil，本模块对外返回 mm。
"""

from __future__ import annotations

import math
import time

from . import bridge_service

OVERLAY = "TopOverlay"
TOL_MIL = 2.0            # 端点相连容差
SIZE_TOL_MM = 0.6        # 尺寸相似容差
CENTER_TOL_MM = 0.6      # cutout 位置匹配容差
MM = 0.0254

_LAST: dict = {"rows": [], "points": {}, "edges": {}, "sample": None}


# ------------------------------------------------------------------ 基础
def _mm(v: float) -> float:
    return float(v) * MM


def _mil(v: float) -> float:
    return float(v) / MM


def _dist(a, b) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _arc_points(cx, cy, r, a1, a2, n=16):
    # Altium 圆弧始终从 StartAngle(a1) 逆时针(CCW)扫到 EndAngle(a2)
    sweep = (a2 - a1) % 360.0
    if sweep <= 1e-6:
        sweep = 360.0
    return [
        (cx + r * math.cos(math.radians(a1 + sweep * i / n)),
         cy + r * math.sin(math.radians(a1 + sweep * i / n)))
        for i in range(n + 1)
    ]


def _arc_end(cx, cy, r, ang):
    return (cx + r * math.cos(math.radians(ang)),
            cy + r * math.sin(math.radians(ang)))


def _edge_from(item: dict, per: float):
    v = item.get("v") or []
    if item.get("k") == "track" and len(v) >= 4:
        x1, y1, x2, y2 = v[0] / per, v[1] / per, v[2] / per, v[3] / per
        return {
            "kind": "track",
            "x1": x1, "y1": y1, "x2": x2, "y2": y2,
            "e0": (x1, y1),
            "e1": (x2, y2),
            "pts": [(x1, y1), (x2, y2)],
        }
    if item.get("k") == "arc" and len(v) >= 5:
        cx, cy, r = v[0] / per, v[1] / per, v[2] / per
        a1, a2 = float(v[3]), float(v[4])
        return {
            "kind": "arc",
            "cx": cx, "cy": cy, "r": r, "a1": a1, "a2": a2,
            "e0": _arc_end(cx, cy, r, a1),
            "e1": _arc_end(cx, cy, r, a2),
            "pts": _arc_points(cx, cy, r, a1, a2),
        }
    return None


def _read_copper(br, selected: bool = False) -> list[dict]:
    items, per = br.read_copper_all(
        "track,arc",
        layer="" if selected else OVERLAY,
        selected=selected,
        page_size=10000,
    )
    edges: list[dict] = []
    for item in items:
        if item.get("comp"):
            continue  # 器件自带丝印，不参与
        if str(item.get("layer")) != OVERLAY:
            continue
        edge = _edge_from(item, per)
        if edge:
            edges.append(edge)
    return edges


def _cluster(edges: list[dict]) -> list[list[dict]]:
    parent = list(range(len(edges)))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    # 空间网格桶加速近邻搜索，避免顶点数多时 O(N^2) 退化
    cell = max(TOL_MIL * 2.0, 4.0)
    buckets: dict[tuple[int, int], list[int]] = {}
    for idx, e in enumerate(edges):
        seen_cells = set()
        for pt in (e["e0"], e["e1"]):
            gx, gy = int(math.floor(pt[0] / cell)), int(math.floor(pt[1] / cell))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    key = (gx + dx, gy + dy)
                    if key in seen_cells:
                        continue
                    seen_cells.add(key)
                    for j in buckets.get(key, ()):
                        if min(_dist(e["e0"], edges[j]["e0"]),
                               _dist(e["e0"], edges[j]["e1"]),
                               _dist(e["e1"], edges[j]["e0"]),
                               _dist(e["e1"], edges[j]["e1"])) <= TOL_MIL:
                            union(idx, j)
        for pt in (e["e0"], e["e1"]):
            key = (int(math.floor(pt[0] / cell)), int(math.floor(pt[1] / cell)))
            buckets.setdefault(key, []).append(idx)

    groups: dict[int, list[dict]] = {}
    for i, edge in enumerate(edges):
        groups.setdefault(find(i), []).append(edge)
    return list(groups.values())


def _loop_points(edges: list[dict]):
    """把一组首尾相接的边串成闭合多边形；不闭合返回 None。"""
    if len(edges) < 3:
        return None
    unused = list(range(len(edges)))
    loop = list(edges[unused.pop(0)]["pts"])
    while unused:
        tail = loop[-1]
        hit = None
        for idx in unused:
            e = edges[idx]
            if _dist(e["pts"][0], tail) <= TOL_MIL:
                hit = (idx, e["pts"][1:])
                break
            if _dist(e["pts"][-1], tail) <= TOL_MIL:
                hit = (idx, list(reversed(e["pts"]))[1:])
                break
        if hit is None:
            return None
        idx, rest = hit
        unused.remove(idx)
        loop.extend(rest)
    if _dist(loop[0], loop[-1]) > TOL_MIL:
        return None
    return loop


def _bbox(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _read_cutouts(br) -> list[dict]:
    r = br.tool("obj_query", {
        "object_type": "eRegionObject",
        "properties": "Kind,Name,Layer,BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
        "filter": "Layer=MultiLayer",
        "scope": "active_doc",
        "limit": 0,
    })
    out = []
    for o in (r.get("objects") or []):
        if str(o.get("Kind")) != "board_cutout":
            continue
        try:
            x1 = float(o.get("BoundsLeft"))
            y1 = float(o.get("BoundsBottom"))
            x2 = float(o.get("BoundsRight"))
            y2 = float(o.get("BoundsTop"))
        except (TypeError, ValueError):
            continue
        out.append({
            "name": str(o.get("Name") or ""),
            "x1": x1, "y1": y1, "x2": x2, "y2": y2,
            "cx": (x1 + x2) / 2, "cy": (y1 + y2) / 2,
            "w": abs(x2 - x1), "h": abs(y2 - y1),
        })
    return out


def _match_cutout(box, cutouts):
    cx = (box[0] + box[2]) / 2
    cy = (box[1] + box[3]) / 2
    w = box[2] - box[0]
    h = box[3] - box[1]
    for c in cutouts:
        if (_dist((cx, cy), (c["cx"], c["cy"])) * MM <= CENTER_TOL_MM
                and abs(w - c["w"]) * MM <= SIZE_TOL_MM
                and abs(h - c["h"]) * MM <= SIZE_TOL_MM):
            return c
    return None


# ------------------------------------------------------------------ 对外
def scan() -> dict:
    br = bridge_service.get_bridge()
    doc = br.active_document(max_age=1.5)
    selected = _read_copper(br, selected=True)
    if not selected:
        raise ValueError(
            "没有读到选中对象：请先在 Altium 里选中一条 TopOverlay 闭合线"
            "（Track/Arc，首尾相接），再点「搜寻相似图形」。"
        )
    sample_groups = _cluster(selected)
    if len(sample_groups) != 1:
        raise ValueError(
            f"选中的对象分成 {len(sample_groups)} 个独立图形，请只选一条闭合线。"
        )
    sample_edges = sample_groups[0]
    sample_loop = _loop_points(sample_edges)
    if sample_loop is None:
        raise ValueError("选中的线不闭合（首尾端点未相接），请先修好或重新选择。")

    sx1, sy1, sx2, sy2 = _bbox(sample_loop)
    sw, sh = sx2 - sx1, sy2 - sy1
    sample = {
        "center": [round(_mm((sx1 + sx2) / 2), 2), round(_mm((sy1 + sy2) / 2), 2)],
        "size": [round(_mm(sw), 2), round(_mm(sh), 2)],
        "edges": len(sample_edges),
    }

    all_edges = _read_copper(br, selected=False)
    cutouts = _read_cutouts(br)
    rows = []
    points: dict[int, list] = {}
    edges_map: dict[int, list[dict]] = {}
    for group in _cluster(all_edges):
        loop = _loop_points(group)
        pts = loop or [p for e in group for p in e["pts"]]
        x1, y1, x2, y2 = _bbox(pts)
        w, h = x2 - x1, y2 - y1
        if w <= 0 or h <= 0:
            continue
        # 相似：尺寸与长宽比都在容差内
        if (abs(w - sw) > _mil(SIZE_TOL_MM) * 1.0
                or abs(h - sh) > _mil(SIZE_TOL_MM) * 1.0):
            continue
        if abs((w / h) - (sw / sh)) > 0.15:
            continue
        if len(group) < 3:
            continue
        cut = _match_cutout((x1, y1, x2, y2), cutouts) if loop else None
        n_tracks = sum(1 for e in group if e["kind"] == "track")
        n_arcs = sum(1 for e in group if e["kind"] == "arc")
        rid = len(rows) + 1
        rows.append({
            "id": rid,
            "center": [round(_mm((x1 + x2) / 2), 2), round(_mm((y1 + y2) / 2), 2)],
            "size": [round(_mm(w), 2), round(_mm(h), 2)],
            "edges": len(group),
            "track_count": n_tracks,
            "arc_count": n_arcs,
            "closed": loop is not None,
            "has_overlay": True,
            "has_cutout": cut is not None,
            "cutout_name": cut["name"] if cut else "",
        })
        points[rid] = loop or pts
        edges_map[rid] = list(group)

    rows.sort(key=lambda r: (round(r["center"][1], 1), r["center"][0]))
    remapped_pts: dict[int, list] = {}
    remapped_edges: dict[int, list[dict]] = {}
    for i, row in enumerate(rows, start=1):
        old_id = row["id"]
        remapped_pts[i] = points.get(old_id) or []
        remapped_edges[i] = edges_map.get(old_id) or []
        row["id"] = i
    points = remapped_pts
    edges_map = remapped_edges

    _LAST["rows"] = rows
    _LAST["points"] = points
    _LAST["edges"] = edges_map
    _LAST["sample"] = sample

    existing = sum(1 for r in rows if r["has_cutout"])
    overlay_existing = sum(1 for r in rows if r.get("has_overlay", True))
    lines = [
        f"样例：{sample['size'][0]} × {sample['size'][1]} mm，{sample['edges']} 段",
        f"全板相似图形：{len(rows)} 个（TopOverlay {overlay_existing}，已建 cutout {existing}，未建 {len(rows) - existing}）",
    ]
    for r in rows:
        lines.append(
            "  #%02d  (%.2f, %.2f) mm  %.2f × %.2f mm  %s"
            % (r["id"], r["center"][0], r["center"][1],
               r["size"][0], r["size"][1],
               ("已建 " + (r["cutout_name"] or "(未命名)")) if r["has_cutout"] else "未建")
        )
    return {
        "ok": True,
        "doc": doc.get("file_name") or doc.get("file_path") or "",
        "sample": sample,
        "rows": rows,
        "summary": {
            "total": len(rows),
            "existing": existing,
            "missing": len(rows) - existing,
            "overlay_existing": overlay_existing,
        },
        "lines": lines,
    }


def create(ids: list[int] | None = None) -> dict:
    """批量放置区域 + 批量设置 Kind=board_cutout（N 个槽仅需 2 次批量 IPC）。"""
    if not _LAST["rows"]:
        raise ValueError("请先点「搜寻相似图形」，再执行增加。")
    wanted = set(ids or [])
    br = bridge_service.get_bridge()
    br.ensure_active_claimed()
    stamp = time.strftime("%Y%m%d_%H%M%S")
    created = 0
    skipped = 0
    failed = 0
    lines: list[str] = []

    pending: list[tuple[dict, str, dict]] = []
    for row in _LAST["rows"]:
        if wanted and row["id"] not in wanted:
            continue
        if row["has_cutout"]:
            skipped += 1
            lines.append("  #%02d 已有 cutout，跳过" % row["id"])
            continue
        pts = _LAST["points"].get(row["id"]) or []
        if len(pts) < 3:
            failed += 1
            lines.append("  #%02d 轮廓点不足，跳过" % row["id"])
            continue
        name = f"CG_CUTOUT_{stamp}_{row['id']:02d}"
        pending.append((row, name, {
            "points": [[round(x, 4), round(y, 4)] for x, y in pts],
            "layer": "MultiLayer",
            "name": name,
        }))

    if pending:
        placed_replies = br.tool_items("pcb_place_region", [p[2] for p in pending])
        placed_ok: list[tuple[dict, str]] = []
        for (row, name, _payload), r in zip(pending, placed_replies):
            if isinstance(r, dict) and r.get("placed"):
                placed_ok.append((row, name))
            else:
                failed += 1
                lines.append("  #%02d 放置区域失败：%s" % (row["id"], r))

        if placed_ok:
            mod_ops = [{
                "object_type": "eRegionObject",
                "filter": f"Layer=MultiLayer|Name={name}",
                "set": "Kind=board_cutout",
                "scope": "active_doc",
            } for _row, name in placed_ok]
            mod_replies = br.batch_modify(mod_ops)
            for (row, name), m in zip(placed_ok, mod_replies):
                ok = isinstance(m, dict) and (
                    int(m.get("matched") or 0) >= 1 or m.get("success") is True
                )
                if not ok:
                    failed += 1
                    lines.append("  #%02d 已放置但改 Kind 失败：%s" % (row["id"], m))
                    continue
                row["has_cutout"] = True
                row["cutout_name"] = name
                created += 1
                lines.append("  #%02d 已增加 %s" % (row["id"], name))

    existing = sum(1 for r in _LAST["rows"] if r["has_cutout"])
    overlay_existing = sum(1 for r in _LAST["rows"] if r.get("has_overlay", True))
    summary = {
        "total": len(_LAST["rows"]),
        "existing": existing,
        "missing": len(_LAST["rows"]) - existing,
        "overlay_existing": overlay_existing,
    }
    return {
        "ok": True,
        "created": created,
        "skipped": skipped,
        "failed": failed,
        "rows": _LAST["rows"],
        "summary": summary,
        "lines": lines,
    }


def delete(ids: list[int] | None = None) -> dict:
    """单次批量删除所有目标 board_cutout。"""
    if not _LAST["rows"]:
        raise ValueError("请先点「搜寻相似图形」，再执行删除。")
    wanted = set(ids or [])
    br = bridge_service.get_bridge()
    br.ensure_active_claimed()
    deleted = 0
    missing = 0
    failed = 0
    lines: list[str] = []

    pending: list[tuple[dict, dict]] = []
    for row in _LAST["rows"]:
        if wanted and row["id"] not in wanted:
            continue
        if not row["has_cutout"]:
            missing += 1
            lines.append("  #%02d 没有 cutout，跳过" % row["id"])
            continue
        name = row["cutout_name"]
        if name:
            flt = f"Name={name}|Layer=MultiLayer|Kind=board_cutout"
        else:
            cx = _mil(row["center"][0])
            cy = _mil(row["center"][1])
            w = _mil(row["size"][0])
            h = _mil(row["size"][1])
            flt = (
                "Layer=MultiLayer|Kind=board_cutout"
                f"|BoundsLeft={cx - w / 2:.4f}|BoundsBottom={cy - h / 2:.4f}"
            )
        pending.append((row, {
            "object_type": "eRegionObject",
            "scope": "active_doc",
            "filter": flt,
        }))

    if pending:
        del_replies = br.batch_delete([p[1] for p in pending])
        for (row, _op), r in zip(pending, del_replies):
            ok = isinstance(r, dict) and (
                int(r.get("deleted") or 0) >= 1
                or int(r.get("matched") or 0) >= 1
                or r.get("success") is True
            )
            if not ok:
                failed += 1
                lines.append("  #%02d 删除失败：%s" % (row["id"], r))
                continue
            row["has_cutout"] = False
            row["cutout_name"] = ""
            deleted += 1
            lines.append("  #%02d 已删除 cutout" % row["id"])

    existing = sum(1 for r in _LAST["rows"] if r["has_cutout"])
    overlay_existing = sum(1 for r in _LAST["rows"] if r.get("has_overlay", True))
    summary = {
        "total": len(_LAST["rows"]),
        "existing": existing,
        "missing": len(_LAST["rows"]) - existing,
        "overlay_existing": overlay_existing,
    }
    return {
        "ok": True,
        "deleted": deleted,
        "missing": missing,
        "failed": failed,
        "rows": _LAST["rows"],
        "summary": summary,
        "lines": lines,
    }


def _edge_delete_op(e: dict) -> dict:
    if e["kind"] == "track":
        return {
            "object_type": "eTrackObject",
            "scope": "active_doc",
            "filter": (
                f"Layer={OVERLAY}|InComponent=false|InPolygon=false"
                f"|X1={e['x1']:.4f}|Y1={e['y1']:.4f}"
                f"|X2={e['x2']:.4f}|Y2={e['y2']:.4f}"
            ),
        }
    return {
        "object_type": "eArcObject",
        "scope": "active_doc",
        "filter": (
            f"Layer={OVERLAY}|InComponent=false|InPolygon=false"
            f"|XCenter={e['cx']:.4f}|YCenter={e['cy']:.4f}|Radius={e['r']:.4f}"
            f"|StartAngle={e['a1']:.4f}|EndAngle={e['a2']:.4f}"
        ),
    }


def _edge_probe_payload(e: dict) -> dict:
    if e["kind"] == "track":
        mx = (e["x1"] + e["x2"]) / 2.0
        my = (e["y1"] + e["y2"]) / 2.0
    else:
        pts = e.get("pts") or []
        mid = pts[len(pts) // 2] if pts else e["e0"]
        mx, my = mid[0], mid[1]
    return {
        "x": round(mx, 4),
        "y": round(my, 4),
        "object_type": e["kind"],
        "layer": OVERLAY,
    }


def delete_overlay(ids: list[int] | None = None) -> dict:
    """批量删除目标图形在 TopOverlay 上的闭合线（Track + Arc）。"""
    if not _LAST["rows"]:
        raise ValueError("请先点「搜寻相似图形」，再执行删除。")
    wanted = set(ids or [])
    br = bridge_service.get_bridge()
    br.ensure_active_claimed()

    deleted_loops = 0
    deleted_tracks = 0
    deleted_arcs = 0
    skipped = 0
    failed = 0
    lines: list[str] = []

    target_rows: list[dict] = []
    pending: list[tuple[dict, dict, dict]] = []  # (row, edge, op)
    for row in _LAST["rows"]:
        if wanted and row["id"] not in wanted:
            continue
        if not row.get("has_overlay", True):
            skipped += 1
            lines.append("  #%02d TopOverlay 闭合线已删除，跳过" % row["id"])
            continue
        row_edges = _LAST["edges"].get(row["id"]) or []
        if not row_edges:
            skipped += 1
            lines.append("  #%02d 没有可删除的 TopOverlay 线段，跳过" % row["id"])
            continue
        target_rows.append(row)
        for e in row_edges:
            pending.append((row, e, _edge_delete_op(e)))

    # Per-row stats
    row_ok: dict[int, dict[str, int]] = {
        r["id"]: {"track": 0, "arc": 0, "failed": 0} for r in target_rows
    }

    if pending:
        # Tier 1: exact obj_delete batch with InComponent=false|InPolygon=false
        del_replies = br.batch_delete([p[2] for p in pending])
        fallback: list[tuple[dict, dict, dict]] = []
        for (row, e, _op), r in zip(pending, del_replies):
            ok = isinstance(r, dict) and (
                int(r.get("deleted") or 0) >= 1
                or int(r.get("matched") or 0) >= 1
                or r.get("success") is True
            )
            if ok:
                row_ok[row["id"]][e["kind"]] += 1
            else:
                fallback.append((row, e, _edge_probe_payload(e)))

        # Tier 2: fallback probe-point delete for any unmatched track/arc
        if fallback:
            fb_replies = br.tool_items("pcb_delete_object", [p[2] for p in fallback])
            for (row, e, _payload), r in zip(fallback, fb_replies):
                ok = isinstance(r, dict) and bool(r.get("deleted") or r.get("success"))
                if ok:
                    row_ok[row["id"]][e["kind"]] += 1
                else:
                    row_ok[row["id"]]["failed"] += 1

        for row in target_rows:
            st = row_ok[row["id"]]
            t_del, a_del, f_cnt = st["track"], st["arc"], st["failed"]
            deleted_tracks += t_del
            deleted_arcs += a_del
            if f_cnt == 0 and (t_del + a_del) > 0:
                row["has_overlay"] = False
                deleted_loops += 1
                lines.append(
                    "  #%02d 已删除 TopOverlay 闭合线（%d Track + %d Arc）"
                    % (row["id"], t_del, a_del)
                )
            elif (t_del + a_del) > 0:
                failed += 1
                lines.append(
                    "  #%02d TopOverlay 部分删除（%d Track + %d Arc，失败 %d 段）"
                    % (row["id"], t_del, a_del, f_cnt)
                )
            else:
                failed += 1
                lines.append(
                    "  #%02d 删除 TopOverlay 闭合线失败（%d 段未匹配）"
                    % (row["id"], f_cnt)
                )

    existing = sum(1 for r in _LAST["rows"] if r["has_cutout"])
    overlay_existing = sum(1 for r in _LAST["rows"] if r.get("has_overlay", True))
    summary = {
        "total": len(_LAST["rows"]),
        "existing": existing,
        "missing": len(_LAST["rows"]) - existing,
        "overlay_existing": overlay_existing,
    }
    return {
        "ok": True,
        "deleted_loops": deleted_loops,
        "deleted_tracks": deleted_tracks,
        "deleted_arcs": deleted_arcs,
        "skipped": skipped,
        "failed": failed,
        "rows": _LAST["rows"],
        "summary": summary,
        "lines": lines,
    }
