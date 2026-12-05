"""铺铜缝宽：把一条细长挖空（缝）的缝宽统一到指定值。

一条缝有两种来路，这个模块两种都认：

1. **轮廓里的缝**：``合并挖空`` 把闭合 cutout 并进铺铜轮廓时，会在轮廓里
   开一条很细的通道（``pourcut_service.SLIT_WIDTH_MIL``）。这条通道就是
   轮廓上的一条窄缝，看起来是铺铜边界向里凹的细槽。
2. **cutout 缝**：板上独立的 Polygon Cutout / 不导电区域。

给定 x 坐标（mm）与目标缝宽（mm），找到跨过（或最靠近）这个 x 的那条缝，
把它整条的宽度改成目标值，中心、长度、走向都不动：

- cutout 缝：删除原区域，按同中心、同长轴、同长度放宽/收窄后的矩形重放，
  再把 ``Kind`` 设回 ``cutout``；
- 轮廓缝：把整块铺铜按新缝宽重建（Altium 的 Polygon 顶点不能改属性）。

``scan()`` 只读：读选中的铺铜，列出这两类缝的中心、长度、当前缝宽。
"""

from __future__ import annotations

import json
import math

# shapely 只有「铺铜挖空 / 切缝」这几条路径用到。缺它时**不能让整个后端起不来**
# （2026-12-05 另一台设备就是这样：装完界面打得开，但状态接口全 502 → 看不到「指定 eda-agent」）。
try:
    from shapely.geometry import Polygon as SPolygon, box as sbox
except Exception:  # noqa: BLE001
    class _MissingShapely:
        """占位：一旦被构造/调用就抛出带安装指引的错误。"""

        _HINT = "缺少 shapely，无法做铺铜/切缝几何运算。安装：python -m pip install shapely （其它功能不受影响）"

        def __init__(self, *args, **kwargs):
            raise RuntimeError(self._HINT)

        def __call__(self, *args, **kwargs):
            raise RuntimeError(self._HINT)

    SPolygon = sbox = _MissingShapely

from . import bridge_service
from .pourcut_service import _bbox, _box_close, _is_pour, _object_filter

MIL = 0.0254        # 1 mil = 0.0254 mm
MIN_RATIO = 3.0     # 长宽比小于这个不算细长
MIN_FILL = 0.85     # 面积 / 最小外接矩形，低于这个不算直缝
MIN_WIDTH_MM = 0.01
MAX_WIDTH_MM = 10.0
NEAR_TOL_MM = 1.0   # x 差这么点就算「附近」
SEAM_MAX_MIL = 40.0  # 轮廓缝的识别上限：窄于 1 mm 的凹槽当缝


def _mm(v_mil: float) -> float:
    return round(float(v_mil) * MIL, 4)


def _mil(v_mm: float) -> float:
    return float(v_mm) / MIL


def _components(geom) -> list:
    if geom.is_empty:
        return []
    if geom.geom_type == "Polygon":
        return [geom]
    return [g for g in getattr(geom, "geoms", []) if not g.is_empty]


def _selected_pour(br) -> dict:
    r = br.tool("pcb_get_selected_objects", {
        "properties": "ObjectId,Layer,Net,Name,Descriptor,"
                      "BoundsLeft,BoundsBottom,BoundsRight,BoundsTop",
    }) or {}
    objs = r.get("objects") or []
    pours = [o for o in objs if _is_pour(o)]
    if not pours:
        shown = "; ".join(str(o.get("Descriptor") or "?") for o in objs) or "无"
        raise ValueError(
            "没有读到选中的 Polygon 铺铜：先在 AD 里选中要处理的那块铺铜。"
            f"当前后端看到 {len(objs)} 个选中对象：{shown}"
        )
    return pours[0]


def _pour_box(pour) -> tuple:
    return (float(pour.get("BoundsLeft") or 0),
            float(pour.get("BoundsBottom") or 0),
            float(pour.get("BoundsRight") or 0),
            float(pour.get("BoundsTop") or 0))


def _overlaps(a, b) -> bool:
    """Two boxes share area (touching counts)."""
    return (a[0] <= b[2] and b[0] <= a[2]
            and a[1] <= b[3] and b[1] <= a[3])


def _layer_pour_and_regions(br, pour) -> tuple[list[tuple] | None, list[dict]]:
    """单次 `pcb_get_copper(kinds='polygon,region', layer=...)` 同时读取目标铺铜轮廓
    与该层不导电区域（省去两次拆分的层扫描）。
    """
    name = str(pour.get("Name") or "")
    layer = str(pour.get("Layer") or "")
    net = str(pour.get("Net") or "")
    want = _pour_box(pour)

    cu_items, per = br.read_copper_all("polygon,region", layer=layer, page_size=5000)
    best_outline = None
    regions: list[dict] = []
    for it in cu_items:
        k = it.get("k")
        if k == "polygon" and best_outline is None:
            if str(it.get("name") or "") != name:
                continue
            item_net = str(it.get("net") or "")
            if net and item_net and item_net != net:
                continue
            pts = [(float(q[0]) / per, float(q[1]) / per)
                   for q in (it.get("pts") or []) if len(q) >= 2]
            if len(pts) < 3:
                continue
            if _box_close(_bbox(pts), want, 20.0):
                best_outline = pts
        elif k == "region":
            if it.get("copper") is not False:
                continue
            pts = [(float(q[0]) / per, float(q[1]) / per)
                   for q in (it.get("pts") or []) if len(q) >= 2]
            if len(pts) < 3:
                continue
            regions.append({
                "points": pts,
                "bbox": _bbox(pts),
                "kind": it.get("kind"),
                "cutout": bool(it.get("cutout")),
            })
    return best_outline, regions


def _layer_regions(br, layer: str) -> list[dict]:
    """Same layer, regions that conduct nothing: pour cutouts, named regions."""
    cu_items, per = br.read_copper_all("region", layer=layer, page_size=5000)
    out = []
    for it in cu_items:
        if it.get("copper") is not False:
            continue
        pts = [(float(q[0]) / per, float(q[1]) / per)
               for q in (it.get("pts") or []) if len(q) >= 2]
        if len(pts) < 3:
            continue
        out.append({
            "points": pts,
            "bbox": _bbox(pts),
            "kind": it.get("kind"),
            "cutout": bool(it.get("cutout")),
        })
    return out


def _pour_outline(br, pour) -> list[tuple] | None:
    """The pour's own boundary, in mils: the polygon's vertex list."""
    name = str(pour.get("Name") or "")
    layer = str(pour.get("Layer") or "")
    net = str(pour.get("Net") or "")
    want = _pour_box(pour)
    cu_items, per = br.read_copper_all("polygon", layer=layer, page_size=5000)
    for it in cu_items:
        if str(it.get("name") or "") != name:
            continue
        item_net = str(it.get("net") or "")
        if net and item_net and item_net != net:
            continue
        pts = [(float(q[0]) / per, float(q[1]) / per)
               for q in (it.get("pts") or []) if len(q) >= 2]
        if len(pts) < 3:
            continue
        if _box_close(_bbox(pts), want, 20.0):
            return pts
    return None


def _slit_shape(pts):
    """Centre, long axis, length, width and straightness of a region."""
    poly = SPolygon(pts).buffer(0)
    if poly.is_empty or poly.geom_type != "Polygon":
        return None
    rect = poly.minimum_rotated_rectangle
    corners = list(rect.exterior.coords)[:-1]
    if len(corners) < 4:
        return None
    edges = []
    for i, c in enumerate(corners):
        n = corners[(i + 1) % len(corners)]
        edges.append((math.dist(c, n), c, n))
    length, a, b = max(edges, key=lambda e: e[0])
    width = min(e[0] for e in edges)
    if width <= 0 or length <= 0:
        return None
    centre = rect.centroid
    ux = (b[0] - a[0]) / length
    uy = (b[1] - a[1]) / length
    return {
        "center": (centre.x, centre.y),
        "u": (ux, uy),
        "length": length,
        "width": width,
        "fill": (poly.area / rect.area) if rect.area else 0.0,
    }


def _rect_points(center, u, length: float, width: float):
    """The four corners of a rectangle on the given centre and long axis."""
    ux, uy = u
    hl = length / 2.0
    hw = width / 2.0
    cx, cy = center
    return [
        (cx - ux * hl - uy * hw, cy - uy * hl + ux * hw),
        (cx + ux * hl - uy * hw, cy + uy * hl + ux * hw),
        (cx + ux * hl + uy * hw, cy + uy * hl - ux * hw),
        (cx - ux * hl + uy * hw, cy - uy * hl - ux * hw),
    ]


def _wall_band(poly, sliver, d: float):
    """A band ``d`` wide hugging the seam's walls, on both sides."""
    walls = poly.boundary.intersection(sliver.boundary)
    if walls.is_empty or walls.length <= 0:
        return None
    return walls.buffer(abs(d), cap_style=2, join_style=2, mitre_limit=5)


def _corridor_width(piece, tol: float = 0.0005) -> float:
    """The widest circle that fits inside a thin sliver: the drawn width."""
    lo, hi = 0.0, SEAM_MAX_MIL / 2.0
    if not piece.buffer(-hi, join_style=2).is_empty:
        return 2.0 * hi
    while hi - lo > tol:
        mid = (lo + hi) / 2.0
        if piece.buffer(-mid, join_style=2).is_empty:
            hi = mid
        else:
            lo = mid
    return 2.0 * lo


def _outline_seams(poly):
    """Thin notches in the pour outline that reach the outside."""
    d = SEAM_MAX_MIL / 2.0
    closed = poly.buffer(d, join_style=2, mitre_limit=5).buffer(
        -d, join_style=2)
    if closed.is_empty:
        return []
    filled = closed.difference(poly)
    if filled.is_empty:
        return []
    minx, miny, maxx, maxy = poly.bounds
    pad = SEAM_MAX_MIL
    outside = sbox(minx - pad, miny - pad, maxx + pad, maxy + pad).difference(poly)
    seams = []
    for piece in _components(filled):
        if piece.geom_type != "Polygon" or piece.area <= 0:
            continue
        if piece.intersection(outside).area <= 0.0:
            continue
        width = _corridor_width(piece)
        if width <= 0 or width > SEAM_MAX_MIL:
            continue
        rect = piece.minimum_rotated_rectangle
        corners = list(rect.exterior.coords)[:-1]
        if len(corners) < 4:
            continue
        edges = [(math.dist(corners[i], corners[(i + 1) % 4]), i)
                 for i in range(4)]
        length = max(edges)[0]
        seams.append({
            "poly": piece,
            "width": width,
            "length": length,
            "rect": rect,
            "bbox": _bbox(list(piece.exterior.coords)),
        })
    return seams


def _describe_cutout(region, shape) -> dict:
    ratio = shape["length"] / (shape["width"] or 1.0)
    return {
        "source": "cutout",
        "bbox_mm": [_mm(v) for v in region["bbox"]],
        "center_mm": [_mm(shape["center"][0]), _mm(shape["center"][1])],
        "width_mm": _mm(shape["width"]),
        "length_mm": _mm(shape["length"]),
        "angle_deg": round(
            math.degrees(math.atan2(shape["u"][1], shape["u"][0])) % 180.0, 1),
        "straight": ratio >= MIN_RATIO and shape["fill"] >= MIN_FILL,
    }


def _describe_seam(seam) -> dict:
    rect = seam["rect"]
    c = rect.centroid
    corners = list(rect.exterior.coords)[:-1]
    edges = [(math.dist(corners[i], corners[(i + 1) % 4]), corners[i],
              corners[(i + 1) % 4]) for i in range(4)]
    length, a, b = max(edges, key=lambda e: e[0])
    ang = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180.0
    return {
        "source": "outline",
        "bbox_mm": [_mm(v) for v in seam["bbox"]],
        "center_mm": [_mm(c.x), _mm(c.y)],
        "width_mm": _mm(seam["width"]),
        "length_mm": _mm(length),
        "angle_deg": round(ang, 1),
        "straight": True,
    }


def _candidates(br, pour):
    """Every slit the pour has: outline seams first, then cutouts (1 copper read)."""
    box = _pour_box(pour)
    out = []

    outline, regions = _layer_pour_and_regions(br, pour)
    if outline:
        poly = SPolygon(outline).buffer(0)
        for seam in _outline_seams(poly):
            b = seam["bbox"]
            out.append({
                "source": "outline",
                "bbox": b,
                "width": seam["width"],
                "seam": seam,
                "poly": poly,
                "outline": outline,
                "straight": True,
            })

    for region in regions:
        if not _overlaps(box, region["bbox"]):
            continue
        shape = _slit_shape(region["points"])
        if shape is None:
            continue
        info = _describe_cutout(region, shape)
        out.append({
            "source": "cutout",
            "bbox": region["bbox"],
            "width": shape["width"],
            "region": region,
            "shape": shape,
            "straight": info["straight"],
        })
    return out


def _rank(cands, x, target_mm):
    for c in cands:
        b = c["bbox"]
        c["inside"] = b[0] - 0.5 <= x <= b[2] + 0.5
        c["gap"] = 0.0 if c["inside"] else min(abs(x - b[0]), abs(x - b[2]))
        c["differs"] = abs(_mm(c["width"]) - target_mm) > 0.002
        c["span"] = b[2] - b[0]
    cands.sort(key=lambda c: (0 if c["inside"] else 1,
                              0 if c["differs"] else 1,
                              c["gap"], c["span"]))
    return cands


def _pick(cands, x):
    inside = [c for c in cands if c["inside"]]
    if inside:
        return inside[0], None
    near = [c for c in cands if c["gap"] <= NEAR_TOL_MM / MIL]
    if near:
        return near[0], _mm(near[0]["gap"])
    return None, None


def _layers_with_cutout_at(br, x: float, skip: str, tol: float = 0.5):
    """Copper layers other than ``skip`` that have a cutout crossing ``x`` (mils)."""
    try:
        cu_items, per = br.read_copper_all("region", page_size=10000)
    except Exception:  # noqa: BLE001
        return []
    hits = []
    for it in cu_items:
        if it.get("kind") != 1:
            continue
        name = str(it.get("layer") or "")
        if not name or name == skip or name in hits:
            continue
        pts = it.get("pts") or []
        if len(pts) < 2:
            continue
        xs = [float(p[0]) / per for p in pts if len(p) >= 2]
        if xs and (min(xs) - tol <= x <= max(xs) + tol):
            hits.append(name)
    return hits


def _display_names(br, names):
    """Layer names as the stackup dialog shows them: MidLayer3 is L3_P here."""
    if not names:
        return names
    try:
        rows = bridge_service.copper_layers().get("copper") or []
    except Exception:  # noqa: BLE001
        return names
    by_order = {int(r.get("order") or 0): str(r.get("name") or "")
                for r in rows}
    out = []
    for name in names:
        shown = name
        if name.startswith("MidLayer"):
            try:
                n = int(name[len("MidLayer"):])
            except ValueError:
                n = 0
            shown = by_order.get(n + 1) or name
        out.append(shown)
    return out


def scan() -> dict:
    br = bridge_service.get_bridge()
    pour = _selected_pour(br)
    layer = str(pour.get("Layer"))
    name = str(pour.get("Name") or "")
    box = _pour_box(pour)

    slits = []
    outline, regions = _layer_pour_and_regions(br, pour)
    if outline:
        poly = SPolygon(outline).buffer(0)
        for seam in _outline_seams(poly):
            slits.append(_describe_seam(seam))
    for region in regions:
        if not _overlaps(box, region["bbox"]):
            continue
        shape = _slit_shape(region["points"])
        if shape is None:
            continue
        info = _describe_cutout(region, shape)
        if info["straight"]:
            slits.append(info)
    slits.sort(key=lambda s: (s["source"] != "outline", s["center_mm"][0]))

    lines = [
        f"铺铜：{name}（{layer}，{pour.get('Net') or '—'}）",
        f"轮廓顶点 {len(outline or [])} 个；缝 {len(slits)} 条"
        f"（轮廓 {sum(1 for s in slits if s['source'] == 'outline')}、"
        f"cutout {sum(1 for s in slits if s['source'] == 'cutout')}）",
    ]
    for s in slits:
        lines.append(
            "   %s｜x %.3f–%.3f、y %.3f–%.3f mm｜缝宽 %.4f｜长 %.2f"
            % ("轮廓缝" if s["source"] == "outline" else "cutout",
               s["bbox_mm"][0], s["bbox_mm"][2], s["bbox_mm"][1],
               s["bbox_mm"][3], s["width_mm"], s["length_mm"]))
    return {
        "ok": True,
        "pour": {
            "name": name,
            "layer": layer,
            "net": pour.get("Net") or "",
            "vertices": len(outline or []),
            "bbox_mm": [_mm(v) for v in box],
        },
        "slits": slits,
        "lines": lines,
    }


def _place_pour(br, pour, pts, lines):
    """Replace the pour with one on ``pts`` (mils), then read it back."""
    layer = str(pour.get("Layer") or "")
    name = str(pour.get("Name") or "")
    net = str(pour.get("Net") or "")
    object_type, filt = _object_filter(pour)
    r_del = br.batch_delete([{
        "object_type": object_type,
        "scope": "active_doc",
        "filter": filt,
    }])
    deleted = int((r_del[0] if r_del else {}).get("deleted") or 0)
    lines.append(f"删除原铺铜 → {deleted}")
    if deleted != 1:
        raise ValueError(
            f"删除原铺铜命中 {deleted} 个对象，已停止（尚未新建）；"
            "同名同层有多块铺铜时请只选中一块。")

    pl = br.tool("pcb_place_polygon", {
        "points": [[round(x, 4), round(y, 4)] for x, y in pts],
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

    back = _pour_outline(br, {
        "Name": name, "Layer": layer, "Net": net,
        "BoundsLeft": _bbox(pts)[0], "BoundsBottom": _bbox(pts)[1],
        "BoundsRight": _bbox(pts)[2], "BoundsTop": _bbox(pts)[3],
    })
    if back is None:
        lines.append("⚠ 读回没有找到新铺铜，请在 AD 中确认外形")
    else:
        lines.append(f"已校验：新铺铜 {len(back)} 个顶点")
    return back


def apply(x_mm: float, width_mm: float, repour: bool = False) -> dict:
    try:
        x_mm = float(x_mm)
        width_mm = float(width_mm)
    except (TypeError, ValueError):
        raise ValueError("x 坐标和缝宽都要填数字（mm）") from None
    if not MIN_WIDTH_MM <= width_mm <= MAX_WIDTH_MM:
        raise ValueError(
            f"缝宽要在 {MIN_WIDTH_MM}–{MAX_WIDTH_MM} mm 之间，收到 {width_mm}")
    x = _mil(x_mm)
    target = _mil(width_mm)

    br = bridge_service.get_bridge()
    pour = _selected_pour(br)
    layer = str(pour.get("Layer"))
    name = str(pour.get("Name") or "")
    net = str(pour.get("Net") or "")

    cands = _candidates(br, pour)
    cands = _rank(cands, x, width_mm)
    pick, near_used = _pick(cands, x)
    if pick is None:
        detail = "；".join(
            "%s x %.3f–%.3f, y %.3f–%.3f mm"
            % ("轮廓缝" if c["source"] == "outline" else "cutout",
               _mm(c["bbox"][0]), _mm(c["bbox"][2]),
               _mm(c["bbox"][1]), _mm(c["bbox"][3]))
            for c in sorted(cands, key=lambda c: c["bbox"][1])) or "无"
        others = _display_names(br, _layers_with_cutout_at(br, x, layer))
        where = (f"；x={x_mm:.3f} 上有 cutout 的是 {'、'.join(others)}，"
                 "请先选中那一层的铺铜" if others else "")
        raise ValueError(
            f"x={x_mm:.3f} mm 附近没有缝。{layer} 现有的缝：{detail}"
            f"（当前铺铜在 {layer}）{where}")

    br.ensure_active_claimed()

    info = (_describe_seam(pick["seam"]) if pick["source"] == "outline"
            else _describe_cutout(pick["region"], pick["shape"]))
    if not pick["straight"]:
        raise ValueError(
            "这条缝不是细长直缝（长宽比或直度不够），不能统一缝宽："
            f"长宽 {info['length_mm']:.2f}×{info['width_mm']:.4f} mm")

    lines = [
        f"目标缝：{'轮廓缝' if pick['source'] == 'outline' else 'cutout 缝'}，"
        f"x {info['bbox_mm'][0]:.3f}–{info['bbox_mm'][2]:.3f}、"
        f"y {info['bbox_mm'][1]:.3f}–{info['bbox_mm'][3]:.3f} mm，"
        f"当前缝宽 {info['width_mm']:.4f} mm → {width_mm:g} mm",
    ]
    if near_used is not None:
        lines.append(
            f"x={x_mm:.3f} 没有正好跨过，取 {near_used:.3f} mm 外最近的那条")

    delta = (target - pick["width"]) / 2.0
    if abs(delta) * MIL <= 0.0005:
        return {
            "ok": True, "pour": name, "layer": layer, "net": net,
            "x_mm": x_mm, "width_mm": info["width_mm"],
            "old_width_mm": info["width_mm"], "changed": False,
            "lines": lines + [f"缝宽已经是 {info['width_mm']:.4f} mm，未改动板子"],
        }

    if pick["source"] == "outline":
        poly = pick["poly"]
        band = _wall_band(poly, pick["seam"]["poly"], delta)
        if band is None:
            raise ValueError("找不到这条缝的缝壁（轮廓与缝没有共边），已停止。")
        if delta > 0:
            new_poly = poly.difference(band.intersection(poly)).buffer(0)
            lines.append(f"轮廓缝加宽 {_mm(delta * 2):.4f} mm")
        else:
            new_poly = poly.union(
                band.intersection(pick["seam"]["poly"])).buffer(0)
            lines.append(f"轮廓缝收窄 {_mm(-delta * 2):.4f} mm")
        parts = [g for g in _components(new_poly) if g.area > 1.0]
        if not parts:
            raise ValueError("按新缝宽重建后轮廓为空，已停止。")
        if len(parts) > 1:
            raise ValueError(
                "按新缝宽重建会把铺铜切成多块，已停止，未改动板子。")
        new_poly = parts[0]
        if len(new_poly.interiors) > 0:
            raise ValueError(
                "按新缝宽重建后出现了内孔（缝被缝口封住），已停止，未改动板子。")
        check = _outline_seams(new_poly)
        widths = [_mm(c["width"]) for c in check]
        if not any(abs(w - width_mm) <= 0.01 for w in widths):
            raise ValueError(
                "按新缝宽重建后读不到这条缝（会被封住），已停止，未改动板子；"
                f"试算的缝宽是 {widths or '无'}")
        pts = list(new_poly.exterior.coords)[:-1]
        back = _place_pour(br, pour, pts, lines)
        after = [_mm(c["width"]) for c in _outline_seams(
            SPolygon(back).buffer(0))] if back else []
        if any(abs(w - width_mm) <= 0.01 for w in after):
            lines.append("已校验：缝宽 %.4f mm" % min(
                after, key=lambda w: abs(w - width_mm)))
        else:
            lines.append("⚠ 读回没有找到这条缝，请在 AD 中确认")
        if repour:
            rp = br.tool("pcb_repour_polygons", {
                "names": [name], "timeout": 300}) or {}
            lines.append("已重铺" if rp.get("repoured") else "⚠ 重铺未成功")
        return {
            "ok": True, "pour": name, "layer": layer, "net": net,
            "x_mm": x_mm, "width_mm": width_mm,
            "old_width_mm": info["width_mm"], "changed": True,
            "vertices": len(pts), "lines": lines,
        }

    region = pick["region"]
    shape = pick["shape"]
    old_filter = (f"Layer={layer}|BoundsLeft={region['bbox'][0]:.4f}"
                  f"|BoundsBottom={region['bbox'][1]:.4f}"
                  f"|BoundsRight={region['bbox'][2]:.4f}"
                  f"|BoundsTop={region['bbox'][3]:.4f}")
    r_del = br.batch_delete([{
        "object_type": "eRegionObject",
        "scope": "active_doc",
        "filter": old_filter,
    }])
    deleted = int((r_del[0] if r_del else {}).get("deleted") or 0)
    lines.append(f"删除原挖空 → {deleted}")
    if deleted != 1:
        raise ValueError(f"删除原挖空命中 {deleted} 个对象，已停止，未做修改。")

    new_pts = _rect_points(shape["center"], shape["u"], shape["length"], target)
    pl = br.tool("pcb_place_region", {
        "points": [[round(px, 4), round(py, 4)] for px, py in new_pts],
        "layer": layer,
    })
    if not (isinstance(pl, dict) and pl.get("placed")):
        raise ValueError(f"新挖空放置失败：{pl}")
    lines.append(f"放置新矩形：{pl.get('vertices')} 个顶点")

    new_box = _bbox(new_pts)
    new_filter = (f"Layer={layer}|BoundsLeft={new_box[0]:.4f}"
                  f"|BoundsBottom={new_box[1]:.4f}"
                  f"|BoundsRight={new_box[2]:.4f}"
                  f"|BoundsTop={new_box[3]:.4f}")
    mod_res = br.batch_modify([{
        "object_type": "eRegionObject",
        "scope": "active_doc",
        "filter": new_filter,
        "set": "Kind=cutout",
    }])
    mod = mod_res[0] if mod_res else {}
    matched = int(mod.get("matched") or 0)
    if mod.get("success") is False or matched != 1:
        raise ValueError(
            "新区域已放置，但没能设成铺铜挖空（Kind=cutout）："
            f"{mod.get('error') or mod}")

    # 单次 _layer_regions 同步校验 Kind=cutout（kind==1）与缝宽几何，省掉一次慢速 obj_query
    got = None
    got_region = None
    for region2 in _layer_regions(br, layer):
        if all(abs(a - c) <= 1.0 for a, c in zip(region2["bbox"], new_box)):
            got_region = region2
            got = _slit_shape(region2["points"])
            break
    if got_region is not None and got_region.get("kind") is not None and got_region.get("kind") != 1:
        raise ValueError(
            f"新区域已放置，但读回的 Kind 是 {got_region.get('kind')}，"
            "不是 cutout；请在 AD 里把它改成铺铜挖空或撤销这一步。")
    lines.append("已设为铺铜挖空（Kind=cutout）")

    if got is None:
        lines.append("⚠ 读回没有找到新挖空，请在 AD 中确认")
    else:
        lines.append("已校验：缝宽 %.4f mm（长 %.2f mm）"
                     % (_mm(got["width"]), _mm(got["length"])))

    if repour:
        rp = br.tool("pcb_repour_polygons", {
            "names": [name], "timeout": 300}) or {}
        if rp.get("repoured"):
            lines.append(f"已重铺：{int(rp.get('rebuilt') or 0)} 块")
        else:
            lines.append("⚠ 重铺未成功：" + str(rp.get("error") or rp)[:200])

    return {
        "ok": True, "pour": name, "layer": layer, "net": net,
        "x_mm": x_mm, "width_mm": width_mm,
        "old_width_mm": info["width_mm"], "changed": True,
        "lines": lines,
    }
