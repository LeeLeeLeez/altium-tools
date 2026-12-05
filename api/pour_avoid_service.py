"""Read a selected polygon pour, detect auto-clearance notches along an edge,
calculate a clean regular geometric outline (45-deg chamfered, rectangular, or
flattened) for user preview, and apply it to the PCB via the Altium bridge.
"""

from __future__ import annotations

import math
import threading
import uuid
from collections import deque
from typing import Any

from . import bridge_service

MATCH_TOL = 0.5
EDGE_TOL = 1.0  # mil tolerance to consider a copper vertex lying on an outer edge
MIL2_PER_MM2 = (1000.0 / 25.4) ** 2  # ~1550.0031 mil^2 per mm^2

_SESSIONS_LOCK = threading.Lock()
_SESSIONS: dict[str, dict[str, Any]] = {}
_MAX_SESSIONS = 16

_POLY_PROPS = (
    "ObjectId,Name,Layer,Net,PourIndex,Poured,"
    "BoundsLeft,BoundsBottom,BoundsRight,BoundsTop,"
    "PolyHatchStyle,PourOver,RemoveDead,RemoveNarrowNecks,RemoveIslandsByArea,"
    "NeckWidthThreshold,IslandAreaThreshold,ArcApproximation,MinTrack,TrackSize,Grid"
)

_SYNC_PROP_KEYS = (
    "PourOver",
    "RemoveDead",
    "RemoveNarrowNecks",
    "RemoveIslandsByArea",
    "NeckWidthThreshold",
    "IslandAreaThreshold",
    "ArcApproximation",
    "MinTrack",
    "TrackSize",
    "Grid",
)


def _f(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _save_session(data: dict[str, Any]) -> str:
    token = uuid.uuid4().hex[:12]
    with _SESSIONS_LOCK:
        _SESSIONS[token] = data
        while len(_SESSIONS) > _MAX_SESSIONS:
            oldest = next(iter(_SESSIONS))
            if oldest == token:
                break
            _SESSIONS.pop(oldest, None)
    return token


def _get_session(token: str) -> dict[str, Any]:
    with _SESSIONS_LOCK:
        s = _SESSIONS.get(str(token or ""))
    if not s:
        raise ValueError("读取记录已失效，请先重新点击「读取铺铜」")
    return s


# ====================================================================
# Coordinate transforms: map any target edge ("top"/"bottom"/"left"/"right")
# into canonical "top" frame where:
#   - target edge is at y = y_top (maximum y)
#   - x increases along the edge
# ====================================================================

def _to_canon(pt: list[float] | tuple[float, float], edge: str) -> tuple[float, float]:
    x, y = float(pt[0]), float(pt[1])
    if edge == "top":
        return (x, y)
    if edge == "bottom":
        return (x, -y)
    if edge == "right":
        return (y, x)
    if edge == "left":
        return (y, -x)
    raise ValueError(f"不支持的边方向：{edge}")


def _from_canon(pt: list[float] | tuple[float, float], edge: str) -> list[float]:
    u, v = float(pt[0]), float(pt[1])
    if edge == "top":
        return [round(u, 4), round(v, 4)]
    if edge == "bottom":
        return [round(u, 4), round(-v, 4)]
    if edge == "right":
        return [round(v, 4), round(u, 4)]
    if edge == "left":
        return [round(-v, 4), round(u, 4)]
    raise ValueError(f"不支持的边方向：{edge}")


def _clean_pts(pts: list[list[float]], tol: float = 1e-4) -> list[list[float]]:
    out: list[list[float]] = []
    for p in pts:
        if not out or abs(out[-1][0] - p[0]) > tol or abs(out[-1][1] - p[1]) > tol:
            out.append([round(float(p[0]), 4), round(float(p[1]), 4)])
    if len(out) > 1 and abs(out[0][0] - out[-1][0]) <= tol and abs(out[0][1] - out[-1][1]) <= tol:
        out.pop()
    return out


def _signed_area(pts: list[tuple[float, float]]) -> float:
    n = len(pts)
    s = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return 0.5 * s


def _ensure_ccw(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if _signed_area(pts) < 0:
        return list(reversed(pts))
    return list(pts)


def _find_top_edge_segment(outline_canon: list[tuple[float, float]]) -> tuple[int, int, float, float, float]:
    """In a CCW canonical polygon, find the top-edge boundary chain going from
    right-top (idx_start) to left-top (idx_end) along y == y_top.

    Handles both straight un-notched outer edges (a single contiguous run on
    y == y_top) and pre-notched edges where multiple top runs on y == y_top are
    separated by existing recesses/cutouts.

    Returns (idx_start, idx_end, y_top, u_left, u_right).
    """
    n = len(outline_canon)
    y_top = max(p[1] for p in outline_canon)
    y_bot = min(p[1] for p in outline_canon)
    if y_top - y_bot <= EDGE_TOL:
        raise ValueError("所选方向的外框高度过小，无法自动识别避让边")

    on_top = [i for i, p in enumerate(outline_canon) if abs(p[1] - y_top) <= EDGE_TOL]
    if len(on_top) < 2:
        raise ValueError("所选方向没有可识别的直线外边界（顶点数不足 2）")

    # Anchor CCW cyclic order at a bottom-most vertex (guaranteed outside on_top)
    # so the entire top boundary — even when split into multiple segments by
    # pre-existing notches — forms one contiguous CCW range [idx_start .. idx_end]
    # traversing right -> left.
    b_idx = min(range(n), key=lambda i: outline_canon[i][1])
    on_top_ordered = sorted(on_top, key=lambda i: (i - b_idx) % n)

    idx_start = on_top_ordered[0]
    idx_end = on_top_ordered[-1]
    u_left = min(outline_canon[i][0] for i in on_top_ordered)
    u_right = max(outline_canon[i][0] for i in on_top_ordered)
    if u_right - u_left <= EDGE_TOL:
        raise ValueError("所选方向的外框边界跨度无效，无法自动识别避让边")
    return idx_start, idx_end, y_top, u_left, u_right


def _extract_edge_notches(
    outline_pts: list[list[float]],
    copper_ring: list[list[float]],
    edge: str,
) -> dict[str, Any]:
    """Analyze poured copper notches along `edge` in canonical (top-edge) coordinates."""
    out_c = _ensure_ccw([_to_canon(p, edge) for p in outline_pts])
    ring_c = _ensure_ccw([_to_canon(p, edge) for p in copper_ring])

    idx_start, idx_end, y_top, u_left, u_right = _find_top_edge_segment(out_c)
    y_bot = min(p[1] for p in out_c)

    # Walk ring_c in CW order (so top edge goes LEFT -> RIGHT) starting from a bottom point
    ring_cw = list(reversed(ring_c))
    n = len(ring_cw)
    start_i = min(range(n), key=lambda i: ring_cw[i][1])
    ordered = [ring_cw[(start_i + k) % n] for k in range(n)]

    ring_u_left = min(p[0] for p in ordered)
    ring_u_right = max(p[0] for p in ordered)
    eff_u_left = max(u_left, ring_u_left)
    eff_u_right = min(u_right, ring_u_right)

    top_pos = [
        k for k, (u, v) in enumerate(ordered)
        if v >= y_top - EDGE_TOL and (u_left - EDGE_TOL) <= u <= (u_right + EDGE_TOL)
    ]

    if not top_pos:
        # Entire top edge is recessed below y_top; locate top chain between left & right walls
        left_wall = [k for k, (u, v) in enumerate(ordered) if u <= eff_u_left + EDGE_TOL]
        right_wall = [k for k, (u, v) in enumerate(ordered) if u >= eff_u_right - EDGE_TOL]
        k_left = max(left_wall, key=lambda k: (ordered[k][1], k)) if left_wall else 0
        right_after = [k for k in right_wall if k > k_left]
        k_right = min(right_after) if right_after else (n - 1)
        top_chain_full = ordered[k_left:k_right + 1] if k_right > k_left else []
        raw_notches = [top_chain_full] if (
            len(top_chain_full) >= 3
            and (y_top - min(p[1] for p in top_chain_full)) >= 2.0
        ) else []
        return {
            "out_c": out_c,
            "idx_start": idx_start,
            "idx_end": idx_end,
            "y_top": y_top,
            "y_bot": y_bot,
            "u_left": u_left,
            "u_right": u_right,
            "raw_notches": raw_notches,
            "left_corner": [],
            "right_corner": [],
            "top_pos_count": 0,
            "top_chain_full": top_chain_full,
            "top_chain_inner": top_chain_full,
        }

    # Extract notches between first and last top-edge contact
    raw_notches: list[list[tuple[float, float]]] = []
    in_notch = False
    seg_start = 0
    for k in range(top_pos[0], top_pos[-1] + 1):
        u, v = ordered[k]
        if v < y_top - EDGE_TOL:
            if not in_notch:
                in_notch = True
                seg_start = max(0, k - 1)
        else:
            if in_notch:
                seg = ordered[seg_start:k + 1]
                depth = y_top - min(p[1] for p in seg)
                if depth >= 2.0 and len(seg) >= 3:
                    raw_notches.append(seg)
                in_notch = False

    # Check left corner cutout (before top_pos[0], bounded by eff_u_left so inset side walls don't overrun)
    left_corner: list[tuple[float, float]] = []
    k_left_wall = top_pos[0]
    first_top_u = ordered[top_pos[0]][0]
    if first_top_u - eff_u_left > 5.0:
        left_cands = [k for k in range(top_pos[0]) if ordered[k][0] <= eff_u_left + EDGE_TOL]
        if left_cands:
            k_left_wall = left_cands[-1]
            tmp = ordered[k_left_wall:top_pos[0] + 1]
            if len(tmp) > 3:
                depth = y_top - min(p[1] for p in tmp)
                if depth >= 5.0:
                    left_corner = tmp

    # Check right corner cutout (after top_pos[-1], bounded by eff_u_right)
    right_corner: list[tuple[float, float]] = []
    k_right_wall = top_pos[-1]
    last_top_u = ordered[top_pos[-1]][0]
    if eff_u_right - last_top_u > 5.0:
        right_cands = [k for k in range(top_pos[-1] + 1, n) if ordered[k][0] >= eff_u_right - EDGE_TOL]
        if right_cands:
            k_right_wall = right_cands[0]
            tmp = ordered[top_pos[-1]:k_right_wall + 1]
            if len(tmp) > 3:
                depth = y_top - min(p[1] for p in tmp)
                if depth >= 5.0:
                    right_corner = tmp

    k_full_start = k_left_wall if left_corner else top_pos[0]
    k_full_end = k_right_wall if right_corner else top_pos[-1]

    return {
        "out_c": out_c,
        "idx_start": idx_start,
        "idx_end": idx_end,
        "y_top": y_top,
        "y_bot": y_bot,
        "u_left": u_left,
        "u_right": u_right,
        "raw_notches": raw_notches,
        "left_corner": left_corner,
        "right_corner": right_corner,
        "top_pos_count": len(top_pos),
        "first_top_pt": ordered[top_pos[0]],
        "last_top_pt": ordered[top_pos[-1]],
        "before_first_top": ordered[max(0, top_pos[0] - 1)],
        "top_chain_full": ordered[k_full_start:k_full_end + 1],
        "top_chain_inner": ordered[top_pos[0]:top_pos[-1] + 1],
    }


# ====================================================================
# Area-preserving lower-envelope & multi-level octagonal fitting
# ====================================================================

def _build_safe_envelope(
    chain: list[tuple[float, float]],
    u_start: float,
    u_end: float,
    y_top: float,
    y_bot: float,
    margin: float,
) -> tuple[list[float], list[float], float]:
    """Build an exact 2D Minkowski lower-envelope height profile h(u) along [u_start, u_end].

    Every point (u, y) with y <= h(u) is guaranteed to stay at least `margin` mil
    away from every non-top-edge segment of `chain` (no obstacle penetration).
    """
    span = max(1.0, u_end - u_start)
    du = max(0.5, span / 4000.0)
    n_pts = max(2, int(math.ceil(span / du)) + 1)
    du = span / (n_pts - 1)
    u_arr = [u_start + i * du for i in range(n_pts)]
    h_arr = [y_top] * n_pts
    m2 = margin * margin
    y_floor = y_bot + 1.0

    def _idx_lo(x: float) -> int:
        return max(0, int(math.floor((x - u_start) / du)))

    def _idx_hi(x: float) -> int:
        return min(n_pts - 1, int(math.ceil((x - u_start) / du)))

    for j in range(len(chain) - 1):
        p1 = chain[j]
        p2 = chain[j + 1]
        # Skip segments lying on the unobstructed outer top edge
        if p1[1] >= y_top - EDGE_TOL and p2[1] >= y_top - EDGE_TOL:
            continue

        x1, y1 = p1
        x2, y2 = p2

        # 1. Endpoint lower semicircles (exact Euclidean clearance around vertices)
        if margin > 0.0:
            for px, py in (p1, p2):
                if py >= y_top - EDGE_TOL:
                    continue
                i0 = _idx_lo(px - margin)
                i1 = _idx_hi(px + margin)
                for i in range(i0, i1 + 1):
                    dx = u_arr[i] - px
                    rem = m2 - dx * dx
                    if rem >= 0.0:
                        val = py - math.sqrt(rem)
                        if val < h_arr[i]:
                            h_arr[i] = val
        else:
            for px, py in (p1, p2):
                if py < y_top - EDGE_TOL:
                    idx = max(0, min(n_pts - 1, int(round((px - u_start) / du))))
                    if py < h_arr[idx]:
                        h_arr[idx] = py

        # 2. Segment interior shifted by downward unit normal * margin
        dx = x2 - x1
        dy = y2 - y1
        seg_len = math.hypot(dx, dy)
        if seg_len < 1e-6:
            continue
        if abs(dx) > 1e-6:
            # Downward unit normal (ny < 0)
            nx = dy / seg_len
            ny = -dx / seg_len
            if ny > 0.0:
                nx, ny = -nx, -ny
            qx1, qy1 = x1 + nx * margin, y1 + ny * margin
            qx2, qy2 = x2 + nx * margin, y2 + ny * margin
            if qx1 > qx2:
                qx1, qy1, qx2, qy2 = qx2, qy2, qx1, qy1
            qdx = qx2 - qx1
            if qdx > 1e-6:
                i0 = _idx_lo(qx1)
                i1 = _idx_hi(qx2)
                for i in range(i0, i1 + 1):
                    u = u_arr[i]
                    if qx1 <= u <= qx2:
                        t = (u - qx1) / qdx
                        val = qy1 + (qy2 - qy1) * t
                        if val < h_arr[i]:
                            h_arr[i] = val

    for i in range(n_pts):
        if h_arr[i] < y_floor:
            h_arr[i] = y_floor
        elif h_arr[i] > y_top:
            h_arr[i] = y_top

    return u_arr, h_arr, du


def _morph_open_1d(h_arr: list[float], du: float, merge_gap: float) -> list[float]:
    """1D morphological opening with flat structuring element of width `merge_gap`.

    Eliminates narrow upward copper fingers (width < merge_gap) by lowering ONLY
    the narrow finger to the shallower of its two neighboring depths, while
    strictly preserving wide plateaus and guaranteeing output[i] <= h_arr[i].
    """
    n = len(h_arr)
    if merge_gap <= du or n <= 2:
        return list(h_arr)

    w = min(n, max(1, int(math.ceil(merge_gap / du))))
    if w <= 1:
        return list(h_arr)

    # Pad boundaries with edge heights so boundary plateaus are not eroded as isolated fingers
    pad = w - 1
    padded = [h_arr[0]] * pad + h_arr + [h_arr[-1]] * pad
    m = len(padded)

    # Sliding-window minimum (erosion) in O(m)
    dq: deque[int] = deque()
    eroded: list[float] = []
    for i in range(m):
        v = padded[i]
        while dq and padded[dq[-1]] >= v:
            dq.pop()
        dq.append(i)
        if dq[0] <= i - w:
            dq.popleft()
        if i >= w - 1:
            eroded.append(padded[dq[0]])

    # Sliding-window maximum (dilation) in O(m)
    dq.clear()
    opened: list[float] = []
    for i in range(len(eroded)):
        v = eroded[i]
        while dq and eroded[dq[-1]] <= v:
            dq.pop()
        dq.append(i)
        if dq[0] <= i - w:
            dq.popleft()
        if i >= w - 1:
            opened.append(eroded[dq[0]])

    # Safety clamp (always <= h_arr[i])
    return [min(opened[i], h_arr[i]) for i in range(n)]


def _simplify_collinear(pts: list[tuple[float, float]], tol: float = 1e-3) -> list[tuple[float, float]]:
    """Remove consecutive duplicate and collinear points from an open polyline."""
    dedup: list[tuple[float, float]] = []
    for p in pts:
        if not dedup or abs(dedup[-1][0] - p[0]) > tol or abs(dedup[-1][1] - p[1]) > tol:
            dedup.append(p)
    if len(dedup) <= 2:
        return dedup
    out = [dedup[0]]
    for i in range(1, len(dedup) - 1):
        ax, ay = out[-1]
        bx, by = dedup[i]
        cx, cy = dedup[i + 1]
        cross = (bx - ax) * (cy - by) - (by - ay) * (cx - bx)
        seg_scale = max(1.0, math.hypot(bx - ax, by - ay) + math.hypot(cx - bx, cy - by))
        if abs(cross) <= tol * seg_scale:
            continue
        out.append(dedup[i])
    out.append(dedup[-1])
    return out


def _fit_interval_polyline(
    u_arr: list[float],
    h_arr: list[float],
    du: float,
    i0: int,
    i1: int,
    y_base: float,
    y_top: float,
    shape: str,
    c_bot_max: float,
    min_plateau_w: float,
    min_step_h: float,
    depth_level: int = 0,
    max_levels: int = 4,
    is_left_corner: bool = False,
    is_right_corner: bool = False,
) -> tuple[list[tuple[float, float]], list[dict[str, Any]]]:
    """Recursively fit a minimal-area clean rectilinear or 45-deg octagonal lower envelope."""
    u_L = u_arr[i0]
    u_R = u_arr[i1]
    width = u_R - u_L
    y_min = min(h_arr[i] for i in range(i0, i1 + 1))
    depth = y_base - y_min

    if depth < 2.0 or i1 <= i0:
        return [(u_L, y_base), (u_R, y_base)], []

    # 1. Compute tight single-pocket fit with independent left/right 45-deg chamfers
    y_cut = y_min
    c_bl = 0.0
    c_br = 0.0
    if shape == "chamfer45" and c_bot_max > 0.0:
        if not is_left_corner:
            raw_bl = min((h_arr[i] - y_cut) + (u_arr[i] - u_L) for i in range(i0, i1 + 1))
            c_bl = min(c_bot_max, depth, max(0.0, raw_bl))
        if not is_right_corner:
            raw_br = min((h_arr[i] - y_cut) + (u_R - u_arr[i]) for i in range(i0, i1 + 1))
            c_br = min(c_bot_max, depth, max(0.0, raw_br))
        # Reserve a small flat bottom so -45 deg never directly meets +45 deg at a 90-deg V-tip
        if c_bl > 0.0 and c_br > 0.0:
            max_sum = max(0.0, width - min(2.0, width * 0.2))
            if c_bl + c_br > max_sum and (c_bl + c_br) > 0.0:
                scale = max_sum / (c_bl + c_br)
                c_bl *= scale
                c_br *= scale
        elif c_bl + c_br > width and (c_bl + c_br) > 0.0:
            scale = width / (c_bl + c_br)
            c_bl *= scale
            c_br *= scale
        # Keep exact full-depth 45-deg slope when capped by depth; otherwise round DOWN to 0.5 mil
        if abs(c_bl - depth) > 1e-6:
            c_bl = math.floor(c_bl * 2.0) / 2.0
            if c_bl < 1.0:
                c_bl = 0.0
        if abs(c_br - depth) > 1e-6:
            c_br = math.floor(c_br * 2.0) / 2.0
            if c_br < 1.0:
                c_br = 0.0

    def _pocket_y(u: float) -> float:
        if c_bl > 0.0 and u < u_L + c_bl:
            return y_cut + (u_L + c_bl - u)
        if c_br > 0.0 and u > u_R - c_br:
            return y_cut + (u - (u_R - c_br))
        return y_cut

    single_excess = 0.0
    for i in range(i0, i1 + 1):
        diff = h_arr[i] - _pocket_y(u_arr[i])
        if diff > 0.0:
            single_excess += diff
    single_excess *= du

    # 2. Check whether preserving an intermediate plateau level saves significant copper area
    if (
        depth_level < max_levels
        and depth >= min_step_h * 1.5
        and width >= min_plateau_w * 1.25
        and single_excess > max(150.0, 0.06 * width * depth)
    ):
        n_cands = 20
        best_gain = 0.0
        best_y_plat = 0.0
        best_runs: list[tuple[int, int]] = []

        for step_k in range(1, n_cands):
            y_cand = y_min + min_step_h + (depth - 2.0 * min_step_h) * (step_k / n_cands)
            if y_cand <= y_min + min_step_h * 0.5 or y_cand >= y_base - min_step_h * 0.5:
                continue

            runs: list[tuple[int, int]] = []
            in_run = False
            r_start = i0
            for i in range(i0, i1 + 1):
                if h_arr[i] >= y_cand:
                    if not in_run:
                        in_run = True
                        r_start = i
                else:
                    if in_run:
                        if (u_arr[i - 1] - u_arr[r_start]) >= min_plateau_w:
                            runs.append((r_start, i - 1))
                        in_run = False
            if in_run and (u_arr[i1] - u_arr[r_start]) >= min_plateau_w:
                runs.append((r_start, i1))

            if not runs:
                continue

            # Snap candidate plateau height up to the exact minimum of h_arr on these runs
            y_snap = min(h_arr[i] for ra, rb in runs for i in range(ra, rb + 1))

            gain = 0.0
            for ra, rb in runs:
                for i in range(ra, rb + 1):
                    d = y_snap - _pocket_y(u_arr[i])
                    if d > 0.0:
                        gain += d
            gain *= du

            if gain > best_gain:
                best_gain = gain
                best_y_plat = y_snap
                best_runs = runs

        if best_gain > max(120.0, 0.25 * single_excess) and best_runs:
            # Split [i0, i1] at y_plat = best_y_plat into plateau runs + deeper sub-pockets
            pts: list[tuple[float, float]] = []
            notches: list[dict[str, Any]] = []
            if not is_left_corner:
                pts.append((u_L, y_base))
            pts.append((u_L, best_y_plat))

            cursor = i0
            for ra, rb in best_runs:
                if ra > cursor:
                    sub_pts, sub_n = _fit_interval_polyline(
                        u_arr, h_arr, du, cursor, ra, best_y_plat, y_top,
                        shape, c_bot_max, min_plateau_w, min_step_h,
                        depth_level=depth_level + 1, max_levels=max_levels,
                        is_left_corner=(is_left_corner and cursor == i0),
                        is_right_corner=False,
                    )
                    pts.extend(sub_pts)
                    notches.extend(sub_n)
                pts.append((u_arr[ra], best_y_plat))
                pts.append((u_arr[rb], best_y_plat))
                cursor = rb

            if cursor < i1:
                sub_pts, sub_n = _fit_interval_polyline(
                    u_arr, h_arr, du, cursor, i1, best_y_plat, y_top,
                    shape, c_bot_max, min_plateau_w, min_step_h,
                    depth_level=depth_level + 1, max_levels=max_levels,
                    is_left_corner=False,
                    is_right_corner=(is_right_corner and i1 == i1),
                )
                pts.extend(sub_pts)
                notches.extend(sub_n)

            pts.append((u_R, best_y_plat))
            if not is_right_corner:
                pts.append((u_R, y_base))

            if not notches:
                notches.append({
                    "kind": "角部避让" if (is_left_corner or is_right_corner) else "边缘避让",
                    "u_L": u_L,
                    "u_R": u_R,
                    "depth": y_top - best_y_plat,
                    "c_b": 0.0,
                })
            return _simplify_collinear(pts), notches

    # 3. Emit single tight pocket polyline (LEFT -> RIGHT) with exact 45-deg slopes
    pts = []
    if not is_left_corner:
        pts.append((u_L, y_base))
    if c_bl > 0.0:
        if y_cut + c_bl < y_base - 1e-4:
            pts.append((u_L, y_cut + c_bl))
        pts.append((u_L + c_bl, y_cut))
    else:
        pts.append((u_L, y_cut))

    if c_br > 0.0:
        if u_R - c_br > u_L + c_bl + 1e-4:
            pts.append((u_R - c_br, y_cut))
        if y_cut + c_br < y_base - 1e-4:
            pts.append((u_R, y_cut + c_br))
    else:
        pts.append((u_R, y_cut))

    if not is_right_corner:
        pts.append((u_R, y_base))

    kind = "角部避让" if (is_left_corner or is_right_corner) else "边缘避让"
    notch = {
        "kind": kind,
        "u_L": u_L,
        "u_R": u_R,
        "depth": y_top - y_cut,
        "c_b": max(c_bl, c_br),
    }
    return _simplify_collinear(pts), [notch]


def _chamfer_concave_corners(
    pts: list[tuple[float, float]],
    u_arr: list[float],
    h_arr: list[float],
    du: float,
    y_bot: float,
    c_bot_max: float,
    c_fallback: float,
) -> list[tuple[float, float]]:
    """Eliminate concave (inner) 90-deg corners in chamfer45 mode.

    Stage A applies safe in-notch 45-deg fillets (adding copper back up to h_arr).
    Stage B handles any remaining square-obstacle 90-deg inner corners by shifting
    an adjacent wall slightly inward into copper (strictly <= h_arr).
    """
    pts = _simplify_collinear(pts)
    if c_bot_max <= 0.0 or len(pts) < 3 or not u_arr:
        return pts

    m = len(u_arr)
    u0 = u_arr[0]

    # --- Stage A: safe in-notch 45-deg fillets against h_arr ---
    n = len(pts)
    kinds: dict[int, str] = {}
    c_add: dict[int, float] = {}
    v_height: dict[int, float] = {}

    for k in range(1, n - 1):
        ax, ay = pts[k - 1]
        bx, by = pts[k]
        cx, cy = pts[k + 1]
        dx1, dy1 = bx - ax, by - ay
        dx2, dy2 = cx - bx, cy - by

        # Concave Left: vertical down -> horizontal right
        if abs(dx1) <= 1e-3 and dy1 < -1e-3 and dx2 > 1e-3 and abs(dy2) <= 1e-3:
            H, W = -dy1, dx2
            lim = min(c_bot_max, H, W)
            i0 = max(0, min(m - 1, int(math.floor((bx - u0) / du))))
            i1 = max(0, min(m - 1, int(math.ceil((bx + lim - u0) / du))))
            raw_c = lim
            for i in range(i0, i1 + 1):
                if u_arr[i] >= bx - 1e-6:
                    val = (h_arr[i] - by) + (u_arr[i] - bx)
                    if val < raw_c:
                        raw_c = val
            kinds[k] = "CL"
            v_height[k] = H
            c_add[k] = max(0.0, min(lim, raw_c))

        # Concave Right: horizontal right -> vertical up
        elif dx1 > 1e-3 and abs(dy1) <= 1e-3 and abs(dx2) <= 1e-3 and dy2 > 1e-3:
            W, H = dx1, dy2
            lim = min(c_bot_max, H, W)
            i0 = max(0, min(m - 1, int(math.floor((bx - lim - u0) / du))))
            i1 = max(0, min(m - 1, int(math.ceil((bx - u0) / du))))
            raw_c = lim
            for i in range(i0, i1 + 1):
                if u_arr[i] <= bx + 1e-6:
                    val = (h_arr[i] - by) + (bx - u_arr[i])
                    if val < raw_c:
                        raw_c = val
            kinds[k] = "CR"
            v_height[k] = H
            c_add[k] = max(0.0, min(lim, raw_c))

    # Prevent adjacent CL + CR on the same horizontal segment from colliding into a 90-deg V-tip
    for k in range(1, n - 2):
        if kinds.get(k) == "CL" and kinds.get(k + 1) == "CR":
            W = pts[k + 1][0] - pts[k][0]
            max_sum = max(0.0, W - min(2.0, W * 0.2))
            s = c_add[k] + c_add[k + 1]
            if s > max_sum and s > 0.0:
                scale = max_sum / s
                c_add[k] *= scale
                c_add[k + 1] *= scale

    out: list[tuple[float, float]] = [pts[0]]
    for k in range(1, n - 1):
        kind = kinds.get(k)
        c = c_add.get(k, 0.0)
        if kind and c > 0.0:
            H = v_height[k]
            if abs(c - H) > 1e-6:
                c = math.floor(c * 2.0) / 2.0 if c >= 1.0 else (0.5 if c >= 0.5 else 0.0)
            if c > 0.0:
                bx, by = pts[k]
                if kind == "CL":
                    out.append((bx, by + c))
                    out.append((bx + c, by))
                else:
                    out.append((bx - c, by))
                    out.append((bx, by + c))
                continue
        out.append(pts[k])
    out.append(pts[-1])
    pts = _simplify_collinear(out)

    # --- Stage B: inward-into-copper fallback for any remaining square-obstacle concave 90-deg corners ---
    c_tgt = min(c_bot_max, c_fallback if c_fallback > 0.0 else 5.0)
    if c_tgt < 0.25:
        return pts

    for _ in range(len(pts) + 4):
        pts = _simplify_collinear(pts)
        n = len(pts)
        changed = False
        for k in range(1, n - 1):
            ax, ay = pts[k - 1]
            bx, by = pts[k]
            cx, cy = pts[k + 1]
            dx1, dy1 = bx - ax, by - ay
            dx2, dy2 = cx - bx, cy - by

            # Remaining Concave Left: vertical down -> horizontal right
            if abs(dx1) <= 1e-3 and dy1 < -1e-3 and dx2 > 1e-3 and abs(dy2) <= 1e-3:
                H, W = -dy1, dx2
                applied = False
                if k >= 2:
                    px, py = pts[k - 2]
                    pdx, pdy = ax - px, ay - py
                    if pdx > 1e-3 and abs(pdy) <= 1e-3:
                        c = min(c_tgt, pdx * 0.4, H * 0.9)
                        c = math.floor(c * 2.0) / 2.0 if c >= 1.0 else round(c, 2)
                        if c >= 0.25:
                            pts = pts[:k - 1] + [(bx - c, ay), (bx - c, by + c), (bx, by)] + pts[k + 1:]
                            applied = True
                    elif pdx > 1e-3 and pdy < -1e-3 and abs(pdx + pdy) <= 1e-2:
                        c = min(c_tgt, pdx * 0.45)
                        c = math.floor(c * 2.0) / 2.0 if c >= 1.0 else round(c, 2)
                        if c >= 0.25:
                            pts = pts[:k - 1] + [(bx - c, ay + c), (bx - c, by + c), (bx, by)] + pts[k + 1:]
                            applied = True
                if not applied and by - (y_bot + 1.0) > 0.25 and W > 0.5:
                    # Drop horizontal floor B->C down by c (strictly into copper)
                    c_lim = min(c_tgt, W * 0.45, by - (y_bot + 1.0))
                    next_is_diag = False
                    if k + 2 < n:
                        nx, ny = pts[k + 2]
                        ndx, ndy = nx - cx, ny - cy
                        if abs(ndx) <= 1e-3 and ndy < -1e-3:
                            c_lim = min(c_lim, (-ndy) * 0.45)
                        elif ndx > 1e-3 and ndy > 1e-3 and abs(ndx - ndy) <= 1e-2:
                            c_lim = min(c_lim, W * 0.4)
                            next_is_diag = True
                    c = math.floor(c_lim * 2.0) / 2.0 if c_lim >= 1.0 else round(c_lim, 2)
                    if c >= 0.25:
                        cx_new = cx - c if next_is_diag else cx
                        pts = pts[:k] + [(bx, by), (bx + c, by - c), (cx_new, by - c)] + pts[k + 2:]
                        applied = True
                if applied:
                    changed = True
                    break

            # Remaining Concave Right: horizontal right -> vertical up
            elif dx1 > 1e-3 and abs(dy1) <= 1e-3 and abs(dx2) <= 1e-3 and dy2 > 1e-3:
                W, H = dx1, dy2
                applied = False
                if k + 2 < n:
                    nx, ny = pts[k + 2]
                    ndx, ndy = nx - cx, ny - cy
                    if ndx > 1e-3 and abs(ndy) <= 1e-3:
                        c = min(c_tgt, ndx * 0.4, H * 0.9)
                        c = math.floor(c * 2.0) / 2.0 if c >= 1.0 else round(c, 2)
                        if c >= 0.25:
                            pts = pts[:k] + [(bx, by), (bx + c, by + c), (bx + c, cy)] + pts[k + 2:]
                            applied = True
                    elif ndx > 1e-3 and ndy > 1e-3 and abs(ndx - ndy) <= 1e-2:
                        c = min(c_tgt, ndx * 0.45)
                        c = math.floor(c * 2.0) / 2.0 if c >= 1.0 else round(c, 2)
                        if c >= 0.25:
                            pts = pts[:k] + [(bx, by), (bx + c, by + c), (bx + c, cy + c)] + pts[k + 2:]
                            applied = True
                if not applied and by - (y_bot + 1.0) > 0.25 and W > 0.5:
                    c_lim = min(c_tgt, W * 0.45, by - (y_bot + 1.0))
                    prev_is_diag = False
                    if k >= 2:
                        px, py = pts[k - 2]
                        pdx, pdy = ax - px, ay - py
                        if abs(pdx) <= 1e-3 and pdy > 1e-3:
                            c_lim = min(c_lim, pdy * 0.45)
                        elif pdx > 1e-3 and pdy < -1e-3 and abs(pdx + pdy) <= 1e-2:
                            c_lim = min(c_lim, W * 0.4)
                            prev_is_diag = True
                    c = math.floor(c_lim * 2.0) / 2.0 if c_lim >= 1.0 else round(c_lim, 2)
                    if c >= 0.25:
                        ax_new = ax + c if prev_is_diag else ax
                        pts = pts[:k - 1] + [(ax_new, by - c), (bx - c, by - c), (bx, by)] + pts[k + 1:]
                        applied = True
                if applied:
                    changed = True
                    break

        if not changed:
            break

    return _simplify_collinear(pts)


def _absorb_diagonal_stubs(
    pts: list[tuple[float, float]],
    max_stub: float,
) -> list[tuple[float, float]]:
    """Extend 45-deg diagonals across short vertical stubs up to the horizontal shoulder,
    eliminating tiny vertical jogs and their 90-deg corners while staying strictly inside copper.
    """
    pts = _simplify_collinear(pts)
    if max_stub <= 0.0 or len(pts) < 4:
        return pts

    for _ in range(len(pts) + 2):
        pts = _simplify_collinear(pts)
        n = len(pts)
        changed = False
        for k in range(1, n - 2):
            ax, ay = pts[k - 1]
            bx, by = pts[k]
            cx, cy = pts[k + 1]
            dx, dy = pts[k + 2]
            dx1, dy1 = bx - ax, by - ay
            dx2, dy2 = cx - bx, cy - by
            dx3, dy3 = dx - cx, dy - cy

            # Left stub: horiz right -> short vert down H -> exact -45 deg down-right
            if (
                dx1 > 1e-3 and abs(dy1) <= 1e-3
                and abs(dx2) <= 1e-3 and dy2 < -1e-3
                and dx3 > 1e-3 and dy3 < -1e-3 and abs(dx3 + dy3) <= 1e-2
            ):
                H = -dy2
                if H <= max_stub and H <= dx1 * 0.45:
                    pts = pts[:k] + [(bx - H, by)] + pts[k + 2:]
                    changed = True
                    break

            # Right stub: exact +45 deg up-right -> short vert up H -> horiz right
            if (
                dx1 > 1e-3 and dy1 > 1e-3 and abs(dx1 - dy1) <= 1e-2
                and abs(dx2) <= 1e-3 and dy2 > 1e-3
                and dx3 > 1e-3 and abs(dy3) <= 1e-3
            ):
                H = dy2
                if H <= max_stub and H <= dx3 * 0.45:
                    pts = pts[:k] + [(cx + H, cy)] + pts[k + 2:]
                    changed = True
                    break

            # Micro horizontal ledge: exact -45 deg -> tiny horiz w -> vert down H
            if (
                dx1 > 1e-3 and dy1 < -1e-3 and abs(dx1 + dy1) <= 1e-2
                and 0.0 < dx2 < 1.0 and abs(dy2) <= 1e-3
                and abs(dx3) <= 1e-3 and dy3 < -1e-3
            ):
                w = dx2
                H = -dy3
                if k + 3 < n:
                    ex, ey = pts[k + 3]
                    dx4, dy4 = ex - dx, ey - dy
                    if dx4 > 1e-3 and dy4 < -1e-3 and abs(dx4 + dy4) <= 1e-2 and H > w + 1e-3:
                        pts = pts[:k + 1] + [(bx, dy + w)] + pts[k + 3:]
                        changed = True
                        break
                    if dx4 > 1e-3 and abs(dy4) <= 1e-3:
                        pts = pts[:k + 1] + [(bx, dy)] + pts[k + 3:]
                        changed = True
                        break

            # Micro horizontal ledge: vert up H -> tiny horiz w -> exact +45 deg
            if (
                abs(dx1) <= 1e-3 and dy1 > 1e-3
                and 0.0 < dx2 < 1.0 and abs(dy2) <= 1e-3
                and dx3 > 1e-3 and dy3 > 1e-3 and abs(dx3 - dy3) <= 1e-2
            ):
                w = dx2
                H = dy1
                if k >= 2:
                    px, py = pts[k - 2]
                    dx0, dy0 = ax - px, ay - py
                    if dx0 > 1e-3 and dy0 > 1e-3 and abs(dx0 - dy0) <= 1e-2 and H > w + 1e-3:
                        pts = pts[:k - 1] + [(cx, ay + w)] + pts[k + 1:]
                        changed = True
                        break
                    if dx0 > 1e-3 and abs(dy0) <= 1e-3:
                        pts = pts[:k - 1] + [(cx, ay)] + pts[k + 1:]
                        changed = True
                        break

        if not changed:
            break

    return _simplify_collinear(pts)


def _apply_outer_chamfers(
    pts: list[tuple[float, float]],
    c_top_req: float,
) -> list[tuple[float, float]]:
    """Apply 45-deg chamfers on convex 90-deg copper shoulders (moving strictly inward into copper)."""
    pts = _simplify_collinear(pts)
    if c_top_req <= 0.0 or len(pts) < 3:
        return pts

    n = len(pts)
    out: list[tuple[float, float]] = [pts[0]]
    for k in range(1, n - 1):
        ax, ay = pts[k - 1]
        bx, by = pts[k]
        cx, cy = pts[k + 1]
        dx1, dy1 = bx - ax, by - ay
        dx2, dy2 = cx - bx, cy - by

        # Left shoulder: horizontal right (dx1 > 0, dy1 == 0) -> vertical down (dx2 == 0, dy2 < 0)
        if dx1 > 1e-3 and abs(dy1) <= 1e-3 and abs(dx2) <= 1e-3 and dy2 < -1e-3:
            H = -dy2
            c_t = min(c_top_req, dx1 * 0.45, H * 0.9)
            c_t = math.floor(c_t * 2.0) / 2.0 if c_t >= 1.0 else round(c_t, 2)
            if c_t >= 0.1:
                out.append((bx - c_t, by))
                out.append((bx, by - c_t))
                continue

        # Right shoulder: vertical up (dx1 == 0, dy1 > 0) -> horizontal right (dx2 > 0, dy2 == 0)
        if abs(dx1) <= 1e-3 and dy1 > 1e-3 and dx2 > 1e-3 and abs(dy2) <= 1e-3:
            H = dy1
            c_t = min(c_top_req, H * 0.9, dx2 * 0.45)
            c_t = math.floor(c_t * 2.0) / 2.0 if c_t >= 1.0 else round(c_t, 2)
            if c_t >= 0.1:
                out.append((bx, by - c_t))
                out.append((bx + c_t, by))
                continue

        # Sharp 90-deg convex peak: +45 deg up-right -> -45 deg down-right
        if (
            dx1 > 1e-3 and dy1 > 1e-3 and abs(dx1 - dy1) <= 1e-2
            and dx2 > 1e-3 and dy2 < -1e-3 and abs(dx2 + dy2) <= 1e-2
        ):
            c_p = min(c_top_req * 0.5, dx1 * 0.4, dx2 * 0.4)
            c_p = math.floor(c_p * 2.0) / 2.0 if c_p >= 1.0 else round(c_p, 2)
            if c_p >= 0.1:
                out.append((bx - c_p, by - c_p))
                out.append((bx + c_p, by - c_p))
                continue

        out.append((bx, by))

    out.append(pts[-1])
    return _simplify_collinear(out)


def _eval_polyline_y(pts: list[tuple[float, float]], u: float) -> float:
    """Evaluate the minimum y of an x-monotone (non-decreasing u) polyline at coordinate u."""
    if not pts:
        return 0.0
    if u <= pts[0][0]:
        return pts[0][1]
    if u >= pts[-1][0]:
        return pts[-1][1]
    best = None
    for j in range(len(pts) - 1):
        x1, y1 = pts[j]
        x2, y2 = pts[j + 1]
        if x1 <= u <= x2:
            if abs(x2 - x1) < 1e-6:
                val = min(y1, y2)
            else:
                val = y1 + (y2 - y1) * ((u - x1) / (x2 - x1))
            if best is None or val < best:
                best = val
    return best if best is not None else pts[-1][1]


# ====================================================================
# Step 1: Read currently selected polygon pour
# ====================================================================

def _select_pour_from_altium(br) -> tuple[dict[str, Any], dict[str, Any]]:
    sel = br.tool("pcb_get_selected_objects", {"properties": _POLY_PROPS}) or {}
    objs = sel.get("objects") or []
    pours = [
        o for o in objs
        if str(o.get("ObjectId") or "") in ("10", "ePolyObject")
        or (
            (str(o.get("Layer") or "") in ("TopLayer", "BottomLayer")
             or str(o.get("Layer") or "").startswith("MidLayer"))
            and o.get("Name")
            and o.get("BoundsLeft") is not None
            and o.get("PolyHatchStyle") is not None
        )
    ]
    if len(pours) != 1:
        raise ValueError(f"请在 PCB 中只选中 1 块铺铜（当前选中铺铜数量：{len(pours)}）")
    pour_obj = pours[0]
    name = str(pour_obj.get("Name") or "")
    net = str(pour_obj.get("Net") or "")
    layer = str(pour_obj.get("Layer") or "")
    bounds = (
        _f(pour_obj.get("BoundsLeft")),
        _f(pour_obj.get("BoundsBottom")),
        _f(pour_obj.get("BoundsRight")),
        _f(pour_obj.get("BoundsTop")),
    )

    polys = (br.tool("pcb_get_polygons", {}) or {}).get("polygons") or []
    cands = [
        p for p in polys
        if str(p.get("name") or "") == name
        and str(p.get("layer") or "") == layer
        and (not net or str(p.get("net") or "") == net)
    ]
    if not cands:
        raise ValueError(f"在铺铜列表中未找到 {name}（{layer} / {net}）")

    # Disambiguate by outline bbox if multiple polygons share name+layer+net
    best_poly = None
    best_outline = None
    best_score = 1e30
    for p in cands:
        ol = br.tool("pcb_get_pour_outline", {"index": p["index"], "name": p["name"]}) or {}
        raw_ol = ol.get("outline") or []
        pts = [pt["at"] for pt in raw_ol if isinstance(pt, dict) and "at" in pt]
        if len(pts) < 3:
            continue
        xs = [q[0] for q in pts]
        ys = [q[1] for q in pts]
        bb = (min(xs), min(ys), max(xs), max(ys))
        score = sum(abs(a - b) for a, b in zip(bounds, bb))
        if score < best_score:
            best_score = score
            best_poly = p
            best_outline = ol

    if best_poly is None or best_outline is None or best_score > MATCH_TOL * 8:
        raise ValueError(f"无法唯一匹配选中铺铜 {name}（bbox 偏差 {best_score:.2f} mil）")

    return pour_obj, {"poly": best_poly, "outline": best_outline, "bounds": bounds}


def read_selected() -> dict[str, Any]:
    br = bridge_service.get_bridge()
    doc = br.ensure_active_claimed()
    board_path = str(doc.get("file_path") or "")
    if not board_path:
        raise ValueError("当前没有活动 PCB 文档")

    pour_obj, matched = _select_pour_from_altium(br)
    poly = matched["poly"]
    outline_res = matched["outline"]
    bounds = matched["bounds"]

    idx = poly["index"]
    name = str(poly["name"])
    net = str(poly.get("net") or pour_obj.get("Net") or "")
    layer = str(poly.get("layer") or pour_obj.get("Layer") or "")

    outline_pts = [
        [round(float(pt["at"][0]), 4), round(float(pt["at"][1]), 4)]
        for pt in (outline_res.get("outline") or [])
        if isinstance(pt, dict) and "at" in pt
    ]
    if len(outline_pts) < 3:
        raise ValueError("选中铺铜外框顶点数不足 3")

    copper_res = br.tool("pcb_get_pour_copper", {"index": idx, "name": name}) or {}
    c_items = copper_res.get("copper") or []
    copper_rings: list[list[list[float]]] = []
    for item in c_items:
        for ring in (item.get("outlines") or []):
            pts = []
            for v in ring:
                if isinstance(v, dict) and "at" in v:
                    pts.append([round(float(v["at"][0]), 4), round(float(v["at"][1]), 4)])
                elif isinstance(v, (list, tuple)) and len(v) >= 2:
                    pts.append([round(float(v[0]), 4), round(float(v[1]), 4)])
            if len(pts) >= 3:
                copper_rings.append(pts)

    if not copper_rings:
        raise ValueError("选中铺铜当前没有已灌铜区域（请先 Repour 后再读取）")

    # Pick largest copper ring as primary outer copper contour
    primary_ring = max(copper_rings, key=lambda r: abs(_signed_area([(p[0], p[1]) for p in r])))

    # Probe all 4 edges to summarize detected notches & suggest default edge
    edge_summary: dict[str, dict[str, int]] = {}
    for e in ("top", "bottom", "left", "right"):
        try:
            info = _extract_edge_notches(outline_pts, primary_ring, e)
            edge_summary[e] = {
                "notches": len(info["raw_notches"]),
                "corners": int(bool(info["left_corner"])) + int(bool(info["right_corner"])),
            }
        except Exception:
            edge_summary[e] = {"notches": 0, "corners": 0}

    suggested_edge = max(
        ("top", "bottom", "left", "right"),
        key=lambda e: (edge_summary[e]["notches"] + edge_summary[e]["corners"], e == "top"),
    )

    orig_props = {k: str(pour_obj.get(k)) for k in _SYNC_PROP_KEYS if pour_obj.get(k) not in (None, "")}

    session = {
        "board_path": board_path,
        "name": name,
        "net": net,
        "layer": layer,
        "bounds": bounds,
        "orig_props": orig_props,
        "outline_pts": outline_pts,
        "primary_ring": primary_ring,
        "copper_pieces": int(copper_res.get("pieces") or len(copper_rings)),
        "copper_vertices": int(copper_res.get("vertices") or len(primary_ring)),
        "copper_area_mm2": round(float(poly.get("copper_area_mm2") or 0.0), 2),
        "calculated": None,
    }
    token = _save_session(session)

    edge_labels = {"top": "上边", "bottom": "下边", "left": "左边", "right": "右边"}
    summary_parts = [
        f"{edge_labels[e]} {edge_summary[e]['notches']} 处"
        + (f"+{edge_summary[e]['corners']} 角" if edge_summary[e]["corners"] else "")
        for e in ("top", "bottom", "left", "right")
        if edge_summary[e]["notches"] > 0 or edge_summary[e]["corners"] > 0
    ]
    lines = [
        f"读取铺铜：{name}（网络 {net or '无'}，层 {layer}）",
        f"原外框：{len(outline_pts)} 顶点；当前灌铜：{session['copper_vertices']} 顶点，{session['copper_pieces']} 块，面积 {session['copper_area_mm2']} mm²",
        f"外框范围 (mil)：X [{bounds[0]:.2f}, {bounds[2]:.2f}]，Y [{bounds[1]:.2f}, {bounds[3]:.2f}]",
        "检测到避让缺口：" + ("，".join(summary_parts) if summary_parts else "无明显边缘避让"),
    ]

    return {
        "ok": True,
        "token": token,
        "pour": {
            "name": name,
            "net": net,
            "layer": layer,
            "bounds_mil": [round(v, 3) for v in bounds],
            "outline_vertices": len(outline_pts),
            "copper_vertices": session["copper_vertices"],
            "copper_pieces": session["copper_pieces"],
            "copper_area_mm2": session["copper_area_mm2"],
        },
        "edge_summary": edge_summary,
        "suggested_edge": suggested_edge,
        "preview": {
            "bounds_mil": [round(v, 3) for v in bounds],
            "old_outline": outline_pts,
            "old_copper": primary_ring,
            "new_outline": None,
        },
        "lines": lines,
    }


# ====================================================================
# Step 2: Calculate regular polygon outline for user preview
# ====================================================================

def calculate(
    token: str,
    edge: str = "top",
    shape: str = "chamfer45",
    margin_mil: float = 1.0,
    c_top_mil: float = 5.0,
    c_bot_mil: float = 60.0,
    merge_gap_mil: float = 15.0,
    include_corners: bool = True,
) -> dict[str, Any]:
    s = _get_session(token)
    edge = str(edge or "top").lower()
    if edge not in ("top", "bottom", "left", "right"):
        raise ValueError("edge 必须是 top / bottom / left / right")
    shape = str(shape or "chamfer45").lower()
    if shape not in ("chamfer45", "rect", "flatten"):
        raise ValueError("shape 必须是 chamfer45 / rect / flatten")

    margin = max(0.0, float(margin_mil))
    c_top_req = max(0.0, float(c_top_mil)) if shape == "chamfer45" else 0.0
    c_bot_max = max(0.0, float(c_bot_mil)) if shape == "chamfer45" else 0.0
    merge_gap = max(0.0, float(merge_gap_mil))

    info = _extract_edge_notches(s["outline_pts"], s["primary_ring"], edge)
    out_c: list[tuple[float, float]] = info["out_c"]
    idx_start: int = info["idx_start"]
    idx_end: int = info["idx_end"]
    y_top: float = info["y_top"]
    y_bot: float = info["y_bot"]
    u_left: float = info["u_left"]
    u_right: float = info["u_right"]
    raw_notches: list[list[tuple[float, float]]] = info["raw_notches"]
    left_corner: list[tuple[float, float]] = info["left_corner"] if include_corners else []
    right_corner: list[tuple[float, float]] = info["right_corner"] if include_corners else []

    if not raw_notches and not left_corner and not right_corner:
        raise ValueError(f"在所选边（{edge}）未检测到可规整的避让缺口，请尝试切换边方向")

    chain = list(info["top_chain_full"] if include_corners else info["top_chain_inner"])
    # Extend inset corner endpoints horizontally to u_left / u_right so no thin ear remains
    if include_corners and chain:
        if left_corner and chain[0][0] > u_left + EDGE_TOL and chain[0][1] < y_top - EDGE_TOL:
            chain.insert(0, (u_left, chain[0][1]))
        if right_corner and chain[-1][0] < u_right - EDGE_TOL and chain[-1][1] < y_top - EDGE_TOL:
            chain.append((u_right, chain[-1][1]))
    u_arr, h_safe, du = _build_safe_envelope(chain, u_left, u_right, y_top, y_bot, margin)
    _, h_raw, _ = _build_safe_envelope(chain, u_left, u_right, y_top, y_bot, 0.0)

    # When corners are excluded, keep the region outside [first_top_u, last_top_u] at y_top
    if not include_corners and info.get("top_pos_count", 0) > 0:
        first_u = info["first_top_pt"][0]
        last_u = info["last_top_pt"][0]
        for i, u in enumerate(u_arr):
            if u < first_u - EDGE_TOL or u > last_u + EDGE_TOL:
                h_safe[i] = y_top
                h_raw[i] = y_top

    # Remove narrow copper fingers (< merge_gap) without dropping wide shallow plateaus
    h_open = _morph_open_1d(h_safe, du, merge_gap)

    poly_lr: list[tuple[float, float]] = []
    notch_rows: list[dict[str, Any]] = []
    corner_count = 0
    merged_notch_count = 0

    if shape == "flatten":
        y_flat = min(h_open)
        poly_lr = [(u_left, y_flat), (u_right, y_flat)]
        merged_notch_count = 1
        notch_rows.append({
            "index": 1,
            "kind": "整边拉平",
            "span_start_mil": round(u_left, 2),
            "span_end_mil": round(u_right, 2),
            "width_mil": round(u_right - u_left, 2),
            "depth_mil": round(y_top - y_flat, 2),
            "c_bot_mil": 0.0,
        })
    else:
        n_pts = len(u_arr)
        intervals: list[tuple[int, int]] = []
        in_rec = False
        r0 = 0
        for i in range(n_pts):
            if h_open[i] < y_top - 2.0:
                if not in_rec:
                    in_rec = True
                    r0 = i
            else:
                if in_rec:
                    intervals.append((r0, i - 1))
                    in_rec = False
        if in_rec:
            intervals.append((r0, n_pts - 1))

        if not intervals:
            raise ValueError(f"在所选边（{edge}）未检测到深度 >= 2 mil 的避让缺口")

        min_plateau_w = max(merge_gap, 12.0)
        min_step_h = 5.0
        raw_specs: list[dict[str, Any]] = []
        prev_end = 0

        for idx_iv, (a, b) in enumerate(intervals):
            is_lc = (a == 0 and h_open[0] < y_top - 2.0)
            is_rc = (b == n_pts - 1 and h_open[n_pts - 1] < y_top - 2.0)
            i0 = a if is_lc else max(prev_end, a - 1)
            i1 = b if is_rc else min(n_pts - 1, b + 1)
            prev_end = i1

            if idx_iv == 0 and not is_lc:
                poly_lr.append((u_left, y_top))

            seg_pts, seg_notches = _fit_interval_polyline(
                u_arr, h_open, du, i0, i1,
                y_base=y_top, y_top=y_top,
                shape=shape, c_bot_max=c_bot_max,
                min_plateau_w=min_plateau_w, min_step_h=min_step_h,
                is_left_corner=is_lc, is_right_corner=is_rc,
            )
            poly_lr.extend(seg_pts)
            raw_specs.extend(seg_notches)

            if is_lc:
                corner_count += 1
            if is_rc:
                corner_count += 1

        if not (intervals[-1][1] == n_pts - 1 and h_open[n_pts - 1] < y_top - 2.0):
            poly_lr.append((u_right, y_top))

        poly_lr = _simplify_collinear(poly_lr)
        if shape == "chamfer45":
            if c_bot_max > 0.0:
                poly_lr = _chamfer_concave_corners(
                    poly_lr, u_arr, h_open, du, y_bot, c_bot_max, c_top_req
                )
            if c_top_req > 0.0:
                poly_lr = _absorb_diagonal_stubs(poly_lr, max(c_top_req, 3.0))
                poly_lr = _apply_outer_chamfers(poly_lr, c_top_req)

        merged_notch_count = sum(1 for sp in raw_specs if sp["kind"] != "角部避让")
        for idx_sp, sp in enumerate(raw_specs, start=1):
            notch_rows.append({
                "index": idx_sp,
                "kind": sp["kind"],
                "span_start_mil": round(sp["u_L"], 2),
                "span_end_mil": round(sp["u_R"], 2),
                "width_mil": round(sp["u_R"] - sp["u_L"], 2),
                "depth_mil": round(sp["depth"], 2),
                "c_bot_mil": round(sp["c_b"], 1),
            })

    # Convert LEFT -> RIGHT polyline into CCW RIGHT -> LEFT top_chain
    top_chain = list(reversed(poly_lr))

    # Measure extra copper area trimmed beyond actual poured copper along this edge
    extra_cut_mil2 = 0.0
    for i in range(len(u_arr)):
        y_new = _eval_polyline_y(poly_lr, u_arr[i])
        diff = h_raw[i] - y_new
        if diff > 0.0:
            extra_cut_mil2 += diff
    extra_cut_mil2 *= du
    extra_cut_mm2 = round(extra_cut_mil2 / MIL2_PER_MM2, 2)
    old_area_mm2 = float(s.get("copper_area_mm2") or 0.0)
    area_retention_pct = (
        round(max(0.0, (1.0 - extra_cut_mm2 / old_area_mm2) * 100.0), 1)
        if old_area_mm2 > 0.0
        else 100.0
    )

    # Splice top_chain into out_c replacing [idx_start .. idx_end]
    n_out = len(out_c)
    rest_chain: list[tuple[float, float]] = []
    cur = (idx_end + 1) % n_out
    while cur != idx_start:
        rest_chain.append(out_c[cur])
        cur = (cur + 1) % n_out

    new_canon = top_chain + rest_chain
    new_pts = _clean_pts([_from_canon(p, edge) for p in new_canon])
    if len(new_pts) < 3:
        raise ValueError("生成的新外框顶点数不足 3")

    # Compute focused edge zoom bounding box in board coordinates
    edge_band_pts = [_from_canon(p, edge) for p in top_chain]
    ex = [p[0] for p in edge_band_pts]
    ey = [p[1] for p in edge_band_pts]
    pad_x = max(25.0, (max(ex) - min(ex)) * 0.02)
    pad_y = max(25.0, (max(ey) - min(ey)) * 0.25)
    edge_bbox = [
        round(min(ex) - pad_x, 2),
        round(min(ey) - pad_y, 2),
        round(max(ex) + pad_x, 2),
        round(max(ey) + pad_y, 2),
    ]

    s["calculated"] = {
        "edge": edge,
        "shape": shape,
        "margin_mil": margin,
        "c_top_mil": c_top_req,
        "c_bot_mil": c_bot_max,
        "merge_gap_mil": merge_gap,
        "include_corners": include_corners,
        "new_pts": new_pts,
        "raw_notch_count": len(raw_notches),
        "merged_notch_count": merged_notch_count,
        "corner_count": corner_count,
        "extra_cut_mm2": extra_cut_mm2,
        "area_retention_pct": area_retention_pct,
    }

    shape_name = {"chamfer45": "45° 倒角梯形", "rect": "纯直角矩形", "flatten": "整边削平"}[shape]
    edge_name = {"top": "上边缘", "bottom": "下边缘", "left": "左边缘", "right": "右边缘"}[edge]
    lines = [
        f"计算完成：{s['name']}（{edge_name} / {shape_name}）",
        f"原缺口 {len(raw_notches)} 处 → 规整段 {merged_notch_count} 处"
        + (f"，角部规整 {corner_count} 处" if corner_count else ""),
        f"外框顶点：{len(s['outline_pts'])} → {len(new_pts)}（安全余量 {margin} mil）；"
        f"预计额外削铜 {extra_cut_mm2} mm²（面积保留 {area_retention_pct}%）",
        "请在右侧预览图中核对外形无误后，点击「操作」写入 PCB。",
    ]

    return {
        "ok": True,
        "token": token,
        "edge": edge,
        "shape": shape,
        "raw_notch_count": len(raw_notches),
        "merged_notch_count": merged_notch_count,
        "corner_count": corner_count,
        "old_vertex_count": len(s["outline_pts"]),
        "new_vertex_count": len(new_pts),
        "extra_cut_mm2": extra_cut_mm2,
        "area_retention_pct": area_retention_pct,
        "notches": notch_rows,
        "preview": {
            "bounds_mil": [round(v, 3) for v in s["bounds"]],
            "edge_bbox_mil": edge_bbox,
            "old_outline": s["outline_pts"],
            "old_copper": s["primary_ring"],
            "new_outline": new_pts,
        },
        "lines": lines,
    }


# ====================================================================
# Step 3: Apply the calculated outline to Altium PCB
# ====================================================================

def apply(token: str) -> dict[str, Any]:
    s = _get_session(token)
    calc = s.get("calculated")
    if not calc or not calc.get("new_pts"):
        raise ValueError("尚未计算新外形，请先点击「计算」并预览核对")

    new_pts: list[list[float]] = calc["new_pts"]
    name: str = s["name"]
    net: str = s["net"]
    layer: str = s["layer"]
    bounds: tuple[float, float, float, float] = s["bounds"]
    orig_props: dict[str, str] = s["orig_props"]

    br = bridge_service.get_bridge()
    doc = br.ensure_active_claimed()
    path = str(doc.get("file_path") or "")
    if not path:
        raise ValueError("当前没有活动 PCB 文档")

    # 1. Build unambiguous filter matching ONLY this polygon
    flt_parts = [
        f"Layer={layer}",
        f"Name={name}",
        f"BoundsLeft={bounds[0]:.4f}",
        f"BoundsBottom={bounds[1]:.4f}",
        f"BoundsRight={bounds[2]:.4f}",
        f"BoundsTop={bounds[3]:.4f}",
    ]
    if net:
        flt_parts.insert(2, f"Net={net}")
    exact_filter = "|".join(flt_parts)

    q = br.tool("obj_query", {
        "object_type": "ePolyObject",
        "scope": "active_doc",
        "filter": exact_filter,
        "properties": "ObjectId,Name,Layer,Net",
        "limit": 5,
    }) or {}
    objs = q.get("objects") or []
    if len(objs) != 1:
        # Fallback without fractional Bounds if Altium formatted slightly differently
        fallback_parts = [f"Layer={layer}", f"Name={name}"]
        if net:
            fallback_parts.append(f"Net={net}")
        exact_filter = "|".join(fallback_parts)
        q2 = br.tool("obj_query", {
            "object_type": "ePolyObject",
            "scope": "active_doc",
            "filter": exact_filter,
            "properties": "ObjectId,Name,Layer,Net",
            "limit": 5,
        }) or {}
        objs = q2.get("objects") or []
        if len(objs) != 1:
            raise ValueError(f"目标铺铜匹配数量异常（{len(objs)} 块），已中止以防误删")

    # 2. Delete old polygon
    del_res = br.tool("obj_delete", {
        "object_type": "ePolyObject",
        "scope": "active_doc",
        "filter": exact_filter,
    }) or {}
    if not del_res.get("success") and int(del_res.get("matched") or 0) != 1:
        raise ValueError(f"删除旧铺铜失败：{del_res}")

    # 3. Place new polygon
    remove_dead = str(orig_props.get("RemoveDead", "false")).lower() == "true"
    pour_over = str(orig_props.get("PourOver", "2")) != "0"
    placed = br.tool("pcb_place_polygon", {
        "points": new_pts,
        "net": net,
        "layer": layer,
        "name": name,
        "pour_over": pour_over,
        "remove_dead": remove_dead,
        "pour": False,
    }) or {}
    if not placed.get("placed"):
        raise ValueError(f"新铺铜放置失败：{placed}")

    # 4. Restore exact original properties
    new_xs = [p[0] for p in new_pts]
    new_ys = [p[1] for p in new_pts]
    new_bounds = (min(new_xs), min(new_ys), max(new_xs), max(new_ys))
    new_filter_parts = [f"Layer={layer}", f"Name={name}"]
    if net:
        new_filter_parts.append(f"Net={net}")
    new_filter = "|".join(new_filter_parts)

    if orig_props:
        set_expr = "|".join(f"{k}={v}" for k, v in orig_props.items())
        br.tool("obj_modify", {
            "object_type": "ePolyObject",
            "scope": "active_doc",
            "filter": new_filter,
            "set": set_expr,
        })

    # 5. Find new polygon index and repour ONLY this polygon
    polys = (br.tool("pcb_get_polygons", {}) or {}).get("polygons") or []
    cands = [
        p for p in polys
        if str(p.get("name") or "") == name
        and str(p.get("layer") or "") == layer
        and (not net or str(p.get("net") or "") == net)
    ]
    target_idx = None
    best_score = 1e30
    for p in cands:
        if int(p.get("vertex_count") or 0) == len(new_pts):
            target_idx = p["index"]
            break
        ol = br.tool("pcb_get_pour_outline", {"index": p["index"], "name": p["name"]}) or {}
        pts = [pt["at"] for pt in (ol.get("outline") or []) if isinstance(pt, dict) and "at" in pt]
        if len(pts) >= 3:
            bb = (min(q[0] for q in pts), min(q[1] for q in pts),
                  max(q[0] for q in pts), max(q[1] for q in pts))
            sc = sum(abs(a - b) for a, b in zip(new_bounds, bb))
            if sc < best_score:
                best_score = sc
                target_idx = p["index"]

    repour_res = {}
    if target_idx is not None:
        repour_res = br.tool("pcb_repour_polygons", {"indices": [target_idx]}) or {}
    else:
        repour_res = br.tool("pcb_repour_polygons", {"names": [name]}) or {}

    # 6. Re-select & refresh Altium view
    br.tool("obj_deselect_all", {})
    br.tool("obj_select", {"object_type": "ePolyObject", "filter": new_filter})
    br.tool("obj_refresh_document", {})

    # 7. Read back poured copper stats for verification
    after_verts = 0
    after_area = 0.0
    after_pieces = 0
    polys_after = (br.tool("pcb_get_polygons", {}) or {}).get("polygons") or []
    for p in polys_after:
        if (str(p.get("name") or "") == name
                and str(p.get("layer") or "") == layer
                and (not net or str(p.get("net") or "") == net)):
            after_area = round(float(p.get("copper_area_mm2") or 0.0), 2)
            after_pieces = int(p.get("copper_pieces") or 0)
            c_after = br.tool("pcb_get_pour_copper", {"index": p["index"], "name": name}) or {}
            after_verts = int(c_after.get("vertices") or 0)
            break

    # Invalidate session after apply so user re-reads before another apply
    with _SESSIONS_LOCK:
        _SESSIONS.pop(token, None)

    lines = [
        f"✅ 已更新铺铜：{name}（网络 {net or '无'}，层 {layer}）",
        f"外框顶点：{len(s['outline_pts'])} → {len(new_pts)}",
        f"灌铜顶点：{s['copper_vertices']} → {after_verts}；铜皮块数：{after_pieces}；面积：{s['copper_area_mm2']} → {after_area} mm²",
        f"Repour：{'成功' if repour_res.get('repoured') else '完成'}，已在 Altium 中重新选中该铺铜。",
    ]

    return {
        "ok": True,
        "name": name,
        "net": net,
        "layer": layer,
        "vertices": len(new_pts),
        "copper_vertices_before": s["copper_vertices"],
        "copper_vertices_after": after_verts,
        "copper_pieces": after_pieces,
        "copper_area_mm2_before": s["copper_area_mm2"],
        "copper_area_mm2_after": after_area,
        "repoured": bool(repour_res.get("repoured")),
        "lines": lines,
    }
