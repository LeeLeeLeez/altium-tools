"""Parse a board outline from the SVG path recorded in an HTML file."""

from __future__ import annotations

import math
import re
from pathlib import Path

_CMD = re.compile(r"([MLHVAZmlhvaz])|(-?\d*\.?\d+(?:[eE][-+]?\d+)?)")


def _arc_points(x0, y0, rx, ry, large_arc, sweep, x1, y1, step_deg, phi_deg=0.0):
    rx, ry = abs(rx), abs(ry)
    if rx <= 1e-9 or ry <= 1e-9:
        return [(x1, y1)]
    phi = math.radians(phi_deg)
    cp, sp = math.cos(phi), math.sin(phi)
    dx2, dy2 = (x0 - x1) / 2.0, (y0 - y1) / 2.0
    x1p = cp * dx2 + sp * dy2
    y1p = -sp * dx2 + cp * dy2
    lam = (x1p * x1p) / (rx * rx) + (y1p * y1p) / (ry * ry)
    if lam > 1.0:
        scale = math.sqrt(lam)
        rx *= scale
        ry *= scale
    num = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
    den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
    if den <= 1e-12:
        return [(x1, y1)]
    factor = math.sqrt(max(0.0, num / den))
    if large_arc == sweep:
        factor = -factor
    cxp = factor * rx * y1p / ry
    cyp = -factor * ry * x1p / rx
    cx = cp * cxp - sp * cyp + (x0 + x1) / 2.0
    cy = sp * cxp + cp * cyp + (y0 + y1) / 2.0

    def angle(ux, uy, vx, vy):
        return math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)

    ux, uy = (x1p - cxp) / rx, (y1p - cyp) / ry
    vx, vy = (-x1p - cxp) / rx, (-y1p - cyp) / ry
    theta = angle(1.0, 0.0, ux, uy)
    delta = angle(ux, uy, vx, vy)
    if not sweep and delta > 0:
        delta -= 2 * math.pi
    elif sweep and delta < 0:
        delta += 2 * math.pi
    steps = max(1, int(round(abs(math.degrees(delta)) / max(step_deg, 0.5))))
    out = []
    for i in range(1, steps + 1):
        a = theta + delta * i / steps
        out.append((cx + rx * math.cos(a) * cp - ry * math.sin(a) * sp,
                    cy + rx * math.cos(a) * sp + ry * math.sin(a) * cp))
    return out


def parse_svg_path(data: str, arc_step_deg: float = 6.0):
    tokens = [m.group(0) for m in _CMD.finditer(data)]
    points = []
    x = y = 0.0
    sx = sy = 0.0
    command = ""
    index = 0

    def take(n):
        nonlocal index
        chunk = tokens[index:index + n]
        if len(chunk) < n or any(t.isalpha() for t in chunk):
            return None
        index += n
        return [float(t) for t in chunk]

    while index < len(tokens):
        token = tokens[index]
        if token.isalpha():
            command = token
            index += 1
            if command in "Zz":
                if points and (abs(points[0][0] - x) > 1e-9 or abs(points[0][1] - y) > 1e-9):
                    points.append((sx, sy))
                    x, y = sx, sy
            continue
        upper = command.upper()
        rel = command.islower()
        if upper in ("M", "L"):
            vals = take(2)
            if vals is None:
                break
            nx, ny = vals
            if rel:
                nx, ny = x + nx, y + ny
            if upper == "M":
                sx, sy = nx, ny
                command = "l" if rel else "L"
            x, y = nx, ny
            points.append((x, y))
            continue
        if upper in ("H", "V"):
            vals = take(1)
            if vals is None:
                break
            v = vals[0]
            if upper == "H":
                x = x + v if rel else v
            else:
                y = y + v if rel else v
            points.append((x, y))
            continue
        if upper == "A":
            vals = take(7)
            if vals is None:
                break
            rx, ry, rot, large, sweep, nx, ny = vals
            if rel:
                nx, ny = x + nx, y + ny
            points.extend(_arc_points(x, y, rx, ry, bool(round(large)),
                                      bool(round(sweep)), nx, ny, arc_step_deg, rot))
            x, y = nx, ny
            continue
        index += 1
    return points


def load_outline_html(path: str | Path, arc_step_deg: float = 6.0):
    text = Path(path).read_text("utf-8", errors="replace")
    candidates = re.findall(r"<path[^>]*\sd=\"([^\"]+)\"", text)
    if not candidates:
        raise ValueError("HTML 里没有找到 <path d=\"…\"> 板框路径")
    best, best_area = [], -1.0
    for data in candidates:
        pts = parse_svg_path(data, arc_step_deg)
        if len(pts) < 3:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        area = (max(xs) - min(xs)) * (max(ys) - min(ys))
        if area > best_area:
            best, best_area = pts, area
    if len(best) < 3:
        raise ValueError("板框路径解析出的点不足 3 个")
    if best[0] == best[-1]:
        best = best[:-1]
    return [(round(x, 4), round(y, 4)) for x, y in best]
