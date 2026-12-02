# -*- coding: utf-8 -*-
import clr
import math

clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System.Collections.Generic import List
from System.Windows import (
    GridLength,
    GridUnitType,
    HorizontalAlignment,
    MessageBox,
    Thickness,
    VerticalAlignment,
)
from System.Windows.Controls import (
    CheckBox,
    ColumnDefinition,
    ComboBox,
    Grid,
    StackPanel,
    TextBlock,
    TextBox,
)
from System.Windows.Markup import XamlReader

from Autodesk.Revit.DB import (
    Architecture,
    BuiltInCategory,
    BuiltInParameter,
    Ceiling,
    CeilingType,
    CurveLoop,
    ElementId,
    FilteredElementCollector,
    Floor,
    FloorType,
    Line,
    LocationCurve,
    LocationPoint,
    Options,
    PlanarFace,
    Solid,
    ViewDetailLevel,
    SpatialElementBoundaryLocation,
    SpatialElementBoundaryOptions,
    SubTransaction,
    Transaction,
    Transform,
    UnitTypeId,
    UnitUtils,
    Wall,
    WallFunction,
    XYZ,
)
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType
from pyrevit import revit, script

doc = revit.doc
uidoc = revit.uidoc
output = script.get_output()

# Bật True để in log chọn biên ra cửa sổ Output của pyRevit
DEBUG_LOOPS = False
# Bỏ qua đoạn biên thuộc tường Exterior (tường tô đỏ), nối thẳng hai đầu đoạn kề nhau
SKIP_EXTERIOR_WALLS = True
_DEBUG_LINES = []

# Type KHÔNG đưa vào danh sách chọn (so khớp không phân biệt hoa/thường).
# Script này chỉ LIỆT KÊ type đang có trong file, không tự tạo type mới.
EXCLUDED_CEILING_TYPE_NAMES = set(["300mm"])
EXCLUDED_FLOOR_TYPE_NAMES = set(["S300"])


def _dbg(msg):
    if DEBUG_LOOPS:
        _DEBUG_LINES.append(msg)

XAML_STRING = """
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Tạo Trần / Sàn Theo Từng Room"
        Width="840" Height="540"
        WindowStartupLocation="CenterScreen">
    <Grid Margin="12">
        <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>

        <Border Grid.Row="0" BorderBrush="#CCCCCC" BorderThickness="1" CornerRadius="4" Padding="10" Margin="0,0,0,10" Background="#F9F9F9">
            <StackPanel Orientation="Horizontal">
                <CheckBox x:Name="chkCeiling" Content="Vẽ Trần" FontWeight="Bold" FontSize="13" Margin="0,0,24,0" IsChecked="True"/>
                <CheckBox x:Name="chkFloor" Content="Vẽ Sàn" FontWeight="Bold" FontSize="13" Margin="0,0,24,0" IsChecked="True"/>
                <TextBlock x:Name="txtRoomCount" VerticalAlignment="Center" FontWeight="SemiBold" Foreground="#222222"/>
            </StackPanel>
        </Border>

        <ScrollViewer Grid.Row="1" VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Auto">
            <StackPanel x:Name="pnlRoomRows"/>
        </ScrollViewer>

        <StackPanel Grid.Row="2" Orientation="Horizontal" HorizontalAlignment="Right" Margin="0,12,0,0">
            <Button x:Name="btnCreate" Content="Tạo" Width="100" Height="30" Margin="0,0,8,0" IsDefault="True"/>
            <Button x:Name="btnCancel" Content="Hủy" Width="85" Height="30" IsCancel="True"/>
        </StackPanel>
    </Grid>
</Window>
"""


def _extract_room_from_element(elem):
    try:
        if elem is None or elem.Category is None:
            return None
        cat_id_val = elem.Category.Id.IntegerValue
        if cat_id_val == int(BuiltInCategory.OST_Rooms):
            return elem
        if cat_id_val == int(BuiltInCategory.OST_RoomTags):
            try:
                if isinstance(elem, Architecture.RoomTag) and elem.Room is not None:
                    return elem.Room
            except Exception:
                pass
            try:
                rm_id = getattr(elem, "TaggedRoomId", None)
                if rm_id and rm_id != ElementId.InvalidElementId:
                    return doc.GetElement(rm_id)
            except Exception:
                pass
    except Exception:
        return None
    return None


class RoomSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        try:
            if elem is None or elem.Category is None:
                return False
            cat_id_val = elem.Category.Id.IntegerValue
            return cat_id_val == int(BuiltInCategory.OST_Rooms)
        except Exception:
            return False

    def AllowReference(self, ref, pt):
        return False


def _get_type_name(elem_type, fallback):
    p = elem_type.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
    if p and p.AsString():
        return p.AsString()
    try:
        if elem_type.Name:
            return elem_type.Name
    except Exception:
        pass
    return fallback


def get_ceiling_types(document):
    result = {}
    for idx, ct in enumerate(FilteredElementCollector(document).OfClass(CeilingType)):
        name = _get_type_name(ct, "CeilingType_{}".format(idx))
        if name.strip().lower() in [n.lower() for n in EXCLUDED_CEILING_TYPE_NAMES]:
            continue
        result[name] = ct
    return dict(sorted(result.items(), key=lambda x: x[0].lower()))


def get_floor_types(document):
    result = {}
    for idx, ft in enumerate(FilteredElementCollector(document).OfClass(FloorType)):
        name = _get_type_name(ft, "FloorType_{}".format(idx))
        if name.strip().lower() in [n.lower() for n in EXCLUDED_FLOOR_TYPE_NAMES]:
            continue
        result[name] = ft
    return dict(sorted(result.items(), key=lambda x: x[0].lower()))


def get_room_label(room):
    num = ""
    name = ""
    try:
        p_num = room.get_Parameter(BuiltInParameter.ROOM_NUMBER)
        if p_num and p_num.AsString():
            num = p_num.AsString()
    except Exception:
        pass
    try:
        p_name = room.get_Parameter(BuiltInParameter.ROOM_NAME)
        if p_name and p_name.AsString():
            name = p_name.AsString()
    except Exception:
        pass

    if num and name:
        return "{} - {}".format(num, name)
    if name:
        return name
    if num:
        return "Room {}".format(num)
    return "Room ID {}".format(room.Id.IntegerValue)


def _is_usable_room(room):
    """Chỉ nhận Room đã đặt trong view và có diện tích (bỏ Room Not Placed / Not Enclosed)."""
    try:
        if room is None or room.Location is None:
            return False
        return room.Area > 1e-6
    except Exception:
        return False


def pick_rooms():
    try:
        refs = uidoc.Selection.PickObjects(
            ObjectType.Element,
            RoomSelectionFilter(),
            "Chọn các Room (Ctrl thêm, Shift bớt), sau đó bấm Finish"
        )
    except OperationCanceledException:
        return []
    except Exception:
        return []

    rooms = []
    seen_ids = set()
    seen_labels = set()
    for r in refs:
        elem = doc.GetElement(r.ElementId)
        rm = _extract_room_from_element(elem)
        if DEBUG_LOOPS:
            try:
                output.print_md("- Đã chọn: `{}` (Id {}) -> Room: {}".format(
                    elem.Category.Name if elem is not None and elem.Category else "?",
                    r.ElementId.IntegerValue,
                    get_room_label(rm) if rm is not None else "không lấy được Room",
                ))
            except Exception:
                pass
        if rm is None or not _is_usable_room(rm):
            continue
        rid = rm.Id.IntegerValue
        if rid in seen_ids:
            continue
        label = get_room_label(rm)
        if label in seen_labels:
            continue
        seen_ids.add(rid)
        seen_labels.add(label)
        rooms.append(rm)

    # Đồng bộ vùng chọn của Revit với đúng danh sách Room sẽ hiện trong bảng
    try:
        ids = List[ElementId]()
        for rm in rooms:
            ids.Add(rm.Id)
        uidoc.Selection.SetElementIds(ids)
    except Exception:
        pass
    return rooms


def _get_room_center_xy(room, curves):
    try:
        loc = getattr(room, "Location", None)
        if isinstance(loc, LocationPoint) and loc.Point is not None:
            return XYZ(loc.Point.X, loc.Point.Y, loc.Point.Z)
    except Exception:
        pass

    pts = []
    for c in curves:
        pts.append(c.GetEndPoint(0))
        pts.append(c.GetEndPoint(1))
    if not pts:
        return None
    return XYZ(
        sum(p.X for p in pts) / float(len(pts)),
        sum(p.Y for p in pts) / float(len(pts)),
        pts[0].Z,
    )


def _inward_normal_xy(curve, center_xy, tol):
    p0 = curve.GetEndPoint(0)
    p1 = curve.GetEndPoint(1)
    dx = p1.X - p0.X
    dy = p1.Y - p0.Y
    length = (dx * dx + dy * dy) ** 0.5
    if length <= tol:
        return XYZ(0.0, 0.0, 0.0)

    n_left = XYZ(-dy / length, dx / length, 0.0)
    n_right = XYZ(dy / length, -dx / length, 0.0)
    if center_xy is None:
        return n_left

    mid = curve.Evaluate(0.5, True)
    to_center = XYZ(center_xy.X - mid.X, center_xy.Y - mid.Y, 0.0)
    dot_l = n_left.X * to_center.X + n_left.Y * to_center.Y
    dot_r = n_right.X * to_center.X + n_right.Y * to_center.Y
    return n_left if dot_l >= dot_r else n_right


def _adjust_thick_wall_segment(seg, center_xy, document, tol):
    curve = seg.GetCurve()
    if curve is None or curve.Length <= tol * 2.0:
        return None

    host = None
    try:
        if seg.ElementId and seg.ElementId != ElementId.InvalidElementId:
            host = document.GetElement(seg.ElementId)
    except Exception:
        host = None

    if not isinstance(host, Wall):
        return curve

    try:
        w = float(host.Width)
    except Exception:
        w = 0.0

    min_thick_ft = UnitUtils.ConvertToInternalUnits(120.0, UnitTypeId.Millimeters)
    if w < min_thick_ft:
        return curve

    inward = _inward_normal_xy(curve, center_xy, tol)
    if inward.GetLength() <= tol:
        return curve

    wall_curve = getattr(host.Location, "Curve", None)
    if wall_curve is None:
        return curve

    # Chỉ dịch đoạn song song tường. Đoạn vuông góc (mép ô cửa, đầu tường) giữ nguyên
    try:
        wd = wall_curve.GetEndPoint(1) - wall_curve.GetEndPoint(0)
        sd = curve.GetEndPoint(1) - curve.GetEndPoint(0)
        wl = wd.GetLength()
        sl = sd.GetLength()
        if wl <= tol or sl <= tol:
            return curve
        sin_angle = abs(wd.X * sd.Y - wd.Y * sd.X) / (wl * sl)
        if sin_angle > 0.05:
            return curve
    except Exception:
        return curve

    try:
        mid = curve.Evaluate(0.5, True)
        proj = wall_curve.Project(mid)
        if proj is None:
            return curve

        target_pt = XYZ(
            proj.XYZPoint.X + inward.X * (w * 0.5),
            proj.XYZPoint.Y + inward.Y * (w * 0.5),
            mid.Z,
        )
        delta = XYZ(target_pt.X - mid.X, target_pt.Y - mid.Y, 0.0)
        if tol * 2.0 < delta.GetLength() < w * 2.5:
            return curve.CreateTransformed(Transform.CreateTranslation(delta))
    except Exception:
        pass

    return curve


def _intersect_lines_xy(c1, c2):
    a0, a1 = c1.GetEndPoint(0), c1.GetEndPoint(1)
    b0, b1 = c2.GetEndPoint(0), c2.GetEndPoint(1)
    dx1, dy1 = a1.X - a0.X, a1.Y - a0.Y
    dx2, dy2 = b1.X - b0.X, b1.Y - b0.Y
    denom = dx1 * dy2 - dy1 * dx2
    if abs(denom) <= 1e-9:
        return None
    t = ((b0.X - a0.X) * dy2 - (b0.Y - a0.Y) * dx2) / denom
    return XYZ(a0.X + t * dx1, a0.Y + t * dy1, a0.Z)


def _order_curves(curves):
    if len(curves) < 3:
        return []

    ordered = [curves[0]]
    remaining = curves[1:]

    while remaining:
        last_pt = ordered[-1].GetEndPoint(1)
        matched_idx = None
        reverse_needed = False
        best_dist = 1.0

        for idx, cand in enumerate(remaining):
            p0 = cand.GetEndPoint(0)
            p1 = cand.GetEndPoint(1)
            d0 = last_pt.DistanceTo(p0)
            d1 = last_pt.DistanceTo(p1)
            if d0 <= best_dist and (matched_idx is None or d0 < best_dist):
                matched_idx = idx
                reverse_needed = False
                best_dist = d0
            if d1 <= best_dist and (matched_idx is None or d1 < best_dist):
                matched_idx = idx
                reverse_needed = True
                best_dist = d1

        if matched_idx is None:
            break

        chosen = remaining.pop(matched_idx)
        if reverse_needed:
            chosen = chosen.CreateReversed()
        ordered.append(chosen)

    return ordered


def _is_valid_curve_loop(curves, tol):
    if len(curves) < 3:
        return None
    try:
        loop = CurveLoop()
        for c in curves:
            if c is None or c.Length <= tol * 2.0:
                return None
            loop.Append(c)
        if loop.NumberOfCurves() >= 3 and not loop.IsOpen():
            return loop
    except Exception:
        return None
    return None


def _close_ordered_loop(ordered, tol, trim_corners=True):
    if len(ordered) < 3:
        return None

    segs = list(ordered)
    n = len(segs)

    if trim_corners:
        corner_pts = []
        for i in range(n):
            c_prev = segs[(i - 1) % n]
            c_curr = segs[i]
            pt = None
            if isinstance(c_prev, Line) and isinstance(c_curr, Line):
                inter = _intersect_lines_xy(c_prev, c_curr)
                if inter is not None:
                    e_prev = c_prev.GetEndPoint(1)
                    s_curr = c_curr.GetEndPoint(0)
                    # Chỉ cắt góc khi giao điểm gần đầu mút gốc (<= 0.5 ft ~ 150mm) để tránh đường chéo
                    if inter.DistanceTo(e_prev) <= 0.5 and inter.DistanceTo(s_curr) <= 0.5:
                        pt = inter
            if pt is None:
                e_prev = c_prev.GetEndPoint(1)
                s_curr = c_curr.GetEndPoint(0)
                pt = XYZ(0.5 * (e_prev.X + s_curr.X), 0.5 * (e_prev.Y + s_curr.Y), e_prev.Z)
            corner_pts.append(pt)

        rebuilt = []
        for i in range(n):
            p0 = corner_pts[i]
            p1 = corner_pts[(i + 1) % n]
            if p0.DistanceTo(p1) <= tol * 2.0:
                return None
            try:
                rebuilt.append(Line.CreateBound(p0, p1))
            except Exception:
                return None
        return _is_valid_curve_loop(rebuilt, tol)

    fixed = []
    for i, c in enumerate(segs):
        if i == 0:
            fixed.append(c)
            continue
        prev_end = fixed[-1].GetEndPoint(1)
        cur_start = c.GetEndPoint(0)
        cur_end = c.GetEndPoint(1)
        if not prev_end.IsAlmostEqualTo(cur_start, 1e-6) and isinstance(c, Line):
            try:
                if prev_end.DistanceTo(cur_end) > tol * 2.0:
                    c = Line.CreateBound(prev_end, cur_end)
            except Exception:
                pass
        if c is not None and c.Length > tol * 2.0:
            fixed.append(c)

    if len(fixed) >= 3:
        s_pt = fixed[0].GetEndPoint(0)
        e_pt = fixed[-1].GetEndPoint(1)
        if not e_pt.IsAlmostEqualTo(s_pt, 1e-6):
            try:
                closing = Line.CreateBound(e_pt, s_pt)
                if closing.Length > tol * 2.0:
                    fixed.append(closing)
            except Exception:
                pass

    return _is_valid_curve_loop(fixed, tol)


# ---- BEGIN PURE GEOMETRY ----
_SNAP = 1e5
_EPS_SIDE = 1e-4


def _cross(ax, ay, bx, by):
    return ax * by - ay * bx


def _point_in_poly(pt, poly):
    x, y = pt
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y):
            xc = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < xc:
                inside = not inside
        j = i
    return inside


def _in_any(pt, polys):
    for p in polys:
        if _point_in_poly(pt, p):
            return True
    return False


def _cycle_area(pts):
    a = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        a += x1 * y2 - x2 * y1
    return 0.5 * a


def _drop_collinear(pts):
    n = len(pts)
    out = []
    for i in range(n):
        x0, y0 = pts[i - 1]
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        if abs(_cross(x1 - x0, y1 - y0, x2 - x1, y2 - y1)) > 1e-9:
            out.append((x1, y1))
    return out


def _split_segments(segs):
    # Cắt mọi đoạn tại các điểm giao với đoạn khác (kể cả đầu mút nằm trên đoạn khác)
    out = []
    n = len(segs)
    for i in range(n):
        (px, py), (qx, qy) = segs[i]
        dx = qx - px
        dy = qy - py
        L2 = dx * dx + dy * dy
        if L2 <= 1e-18:
            continue
        L = L2 ** 0.5
        ts = [0.0, 1.0]
        for j in range(n):
            if j == i:
                continue
            (rx, ry), (sx, sy) = segs[j]
            ex = sx - rx
            ey = sy - ry
            E = (ex * ex + ey * ey) ** 0.5
            if E <= 1e-18:
                continue
            den = _cross(dx, dy, ex, ey)
            wx = rx - px
            wy = ry - py
            if abs(den) > 1e-12 * L * E:
                t = _cross(wx, wy, ex, ey) / den
                u = _cross(wx, wy, dx, dy) / den
                if -1e-9 <= t <= 1.0 + 1e-9 and -1e-9 <= u <= 1.0 + 1e-9:
                    ts.append(min(1.0, max(0.0, t)))
            elif abs(_cross(wx, wy, dx, dy)) <= 1e-9 * L:
                for vx, vy in ((rx, ry), (sx, sy)):
                    tv = ((vx - px) * dx + (vy - py) * dy) / L2
                    if 0.0 <= tv <= 1.0:
                        ts.append(tv)
        ts = sorted(set(round(t, 12) for t in ts))
        pts = [(px + t * dx, py + t * dy) for t in ts]
        for k in range(len(pts) - 1):
            out.append((pts[k], pts[k + 1]))
    return out


def _build_graph(pieces):
    node_of = {}
    coords = []

    def nid(pt):
        k = (int(round(pt[0] * _SNAP)), int(round(pt[1] * _SNAP)))
        v = node_of.get(k)
        if v is None:
            v = len(coords)
            node_of[k] = v
            coords.append(pt)
        return v

    edges = set()
    for a, b in pieces:
        u = nid(a)
        v = nid(b)
        if u != v:
            edges.add((u, v) if u < v else (v, u))
    adj = [[] for _ in coords]
    for u, v in edges:
        adj[u].append(v)
        adj[v].append(u)
    for v in range(len(coords)):
        cx, cy = coords[v]
        adj[v].sort(key=lambda w: math.atan2(coords[w][1] - cy, coords[w][0] - cx))
    return coords, adj


def _trace_cycles(coords, adj):
    # Mỗi nửa cạnh (a->b) có miền bên trái; đi vòng theo quy tắc đỉnh kế tiếp
    visited = set()
    cycles = []
    for u in range(len(coords)):
        for v in adj[u]:
            if (u, v) in visited:
                continue
            cyc = []
            a, b = u, v
            while (a, b) not in visited:
                visited.add((a, b))
                cyc.append(a)
                nb = adj[b]
                idx = nb.index(a)
                c = nb[(idx - 1) % len(nb)]
                a, b = b, c
            if len(cyc) >= 3:
                cycles.append(cyc)
    return cycles


def _left_point(coords, a, b):
    ax, ay = coords[a]
    bx, by = coords[b]
    dx = bx - ax
    dy = by - ay
    L = (dx * dx + dy * dy) ** 0.5
    mx = 0.5 * (ax + bx)
    my = 0.5 * (ay + by)
    return (mx - dy / L * _EPS_SIDE, my + dx / L * _EPS_SIDE)


def _free_region_loops(polys, center):
    """
    polys: các đa giác tường đang hiển thị (XY). center: tâm Room (XY).
    Trả về (biên_ngoài, [các_lỗ]) hoặc None nếu vùng chứa tâm không khép kín.
    Biên ngoài: vòng dương nhỏ nhất bao tâm và không nằm trong tường.
    Lỗ: vòng âm không nằm trong tường, nằm trong biên ngoài (vách/cột tự do).
    """
    if not polys:
        return None
    if _in_any(center, polys):
        return None
    segs = []
    for p in polys:
        n = len(p)
        for i in range(n):
            segs.append((p[i], p[(i + 1) % n]))
    pieces = _split_segments(segs)
    coords, adj = _build_graph(pieces)
    cycles = _trace_cycles(coords, adj)
    info = []
    for cyc in cycles:
        pts = [coords[i] for i in cyc]
        area = _cycle_area(pts)
        if abs(area) < 1e-12:
            continue
        free = not _in_any(_left_point(coords, cyc[0], cyc[1]), polys)
        info.append((pts, area, free))
    cands = [(abs(a), pts) for pts, a, f in info if f and a > 0 and _point_in_poly(center, pts)]
    if not cands:
        return None
    cands.sort(key=lambda c: c[0])
    outer_area, outer = cands[0]
    holes = []
    for pts, a, f in info:
        if f and a < 0 and abs(a) < outer_area and _point_in_poly(pts[0], outer):
            holes.append(pts)
    return outer, holes
# ---- END PURE GEOMETRY ----


def _curveloop_to_xy(loop):
    pts = []
    for c in loop:
        try:
            seq = list(c.Tessellate())
        except Exception:
            seq = [c.GetEndPoint(0), c.GetEndPoint(1)]
        for p in seq:
            q = (p.X, p.Y)
            if not pts or abs(pts[-1][0] - q[0]) > 1e-9 or abs(pts[-1][1] - q[1]) > 1e-9:
                pts.append(q)
    if len(pts) > 1 and abs(pts[0][0] - pts[-1][0]) <= 1e-9 and abs(pts[0][1] - pts[-1][1]) <= 1e-9:
        pts.pop()
    return pts


def _location_footprint(wall):
    # Dự phòng khi không lấy được mặt đỉnh: dùng đường định vị + bề dày (chỉ đúng khi đường định vị ở giữa)
    polys = []
    loc = wall.Location
    if not isinstance(loc, LocationCurve):
        return polys
    h = 0.5 * float(wall.Width)
    pts = list(loc.Curve.Tessellate())
    for i in range(len(pts) - 1):
        p = pts[i]
        q = pts[i + 1]
        dx = q.X - p.X
        dy = q.Y - p.Y
        L = (dx * dx + dy * dy) ** 0.5
        if L <= 1e-9:
            continue
        nx = -dy / L * h
        ny = dx / L * h
        polys.append([(p.X + nx, p.Y + ny), (q.X + nx, q.Y + ny),
                      (q.X - nx, q.Y - ny), (p.X - nx, p.Y - ny)])
    return polys


def _wall_footprint_polys(wall):
    # Lấy vết tường thật (XY) từ mặt đỉnh nằm ngang của khối đặc tường.
    # Cách này đúng cả khi đường định vị không nằm giữa tường.
    polys = []
    try:
        opt = Options()
        opt.DetailLevel = ViewDetailLevel.Fine
        opt.ComputeReferences = False
        opt.IncludeNonVisibleObjects = False
        geom = wall.get_Geometry(opt)
    except Exception:
        geom = None
    if geom is not None:
        for g in geom:
            if not isinstance(g, Solid) or g.Volume <= 0:
                continue
            for f in g.Faces:
                if not isinstance(f, PlanarFace):
                    continue
                if f.FaceNormal.Z < 0.999:
                    continue
                best = None
                for lp in f.GetEdgesAsCurveLoops():
                    pts = _curveloop_to_xy(lp)
                    if len(pts) >= 3:
                        a = abs(_cycle_area(pts))
                        if best is None or a > best[0]:
                            best = (a, pts)
                if best is not None:
                    polys.append(best[1])
    if polys:
        return polys, True
    return _location_footprint(wall), False


def _visible_walls_in_view(document, view):
    walls = []
    total = 0
    for w in FilteredElementCollector(document, view.Id).OfClass(Wall):
        total += 1
        try:
            if w.IsHidden(view):
                continue
        except Exception:
            pass
        walls.append(w)
    return walls, total


def _xy_to_curveloop(pts, z):
    pts = _drop_collinear(pts)
    if len(pts) < 3:
        return None
    loop = CurveLoop()
    n = len(pts)
    for i in range(n):
        a = pts[i]
        b = pts[(i + 1) % n]
        try:
            loop.Append(Line.CreateBound(XYZ(a[0], a[1], z), XYZ(b[0], b[1], z)))
        except Exception:
            return None
    return loop


def get_room_loop_candidates(room, document, view):
    """
    Biên trần/sàn = vùng khép kín bao quanh tâm Room, chỉ bị chặn bởi tường đang hiển thị trong view.
    Tường bị ẩn không chặn: hai phòng bị ngăn bởi tường ẩn sẽ gộp thành một vùng.
    """
    label = get_room_label(room)
    c = _get_room_center_xy(room, [])
    if c is None:
        _dbg("{}: không lấy được tâm Room".format(label))
        return []
    center = (c.X, c.Y)
    level = document.GetElement(room.LevelId)
    z = level.Elevation if level is not None else c.Z

    walls, total = _visible_walls_in_view(document, view)
    polys = []
    n_geom = 0
    for w in walls:
        ps, from_geom = _wall_footprint_polys(w)
        polys.extend(ps)
        if from_geom:
            n_geom += 1

    res = _free_region_loops(polys, center)
    if res is None:
        _dbg("{}: không khép kín từ {} tường hiển thị (tổng {} tường trong view). "
             "Kiểm tra khe hở giữa các tường hoặc tâm Room có nằm trong tường không".format(
                 label, len(walls), total))
        return []
    outer, holes = res

    lp = _xy_to_curveloop(outer, z)
    if lp is None:
        _dbg("{}: biên ngoài không hợp lệ".format(label))
        return []
    loops = List[CurveLoop]()
    loops.Add(lp)
    for h in holes:
        hl = _xy_to_curveloop(h, z)
        if hl is not None:
            loops.Add(hl)

    _dbg("{}: tường hiển thị {}/{} (dùng hình học thật: {}) | biên ngoài {:.2f} m² | lỗ: {}".format(
        label, len(walls), total, n_geom, abs(_cycle_area(outer)) * 0.09290304, len(holes)))
    return [loops]


def set_height_offset(elem, offset_ft, param_names):
    for name in param_names:
        bip = getattr(BuiltInParameter, name, None)
        if bip:
            p = elem.get_Parameter(bip)
            if p and not p.IsReadOnly:
                p.Set(offset_ft)
                return


def build_room_rows_ui(pnl_rows, rooms, ceiling_names, floor_names, show_ceiling, show_floor, on_toggle):
    pnl_rows.Children.Clear()
    row_controls = []

    for room in rooms:
        grid = Grid()
        grid.Margin = Thickness(0, 0, 0, 8)

        c_chk = ColumnDefinition()
        c_chk.Width = GridLength(28)
        grid.ColumnDefinitions.Add(c_chk)

        c0 = ColumnDefinition()
        c0.Width = GridLength(150)
        grid.ColumnDefinitions.Add(c0)

        if show_ceiling:
            c1 = ColumnDefinition()
            c1.Width = GridLength(1, GridUnitType.Star)
            grid.ColumnDefinitions.Add(c1)

            c2 = ColumnDefinition()
            c2.Width = GridLength(78)
            grid.ColumnDefinitions.Add(c2)

        if show_floor:
            c3 = ColumnDefinition()
            c3.Width = GridLength(1, GridUnitType.Star)
            grid.ColumnDefinitions.Add(c3)

            c4 = ColumnDefinition()
            c4.Width = GridLength(78)
            grid.ColumnDefinitions.Add(c4)

        chk_row = CheckBox()
        chk_row.IsChecked = True
        chk_row.VerticalAlignment = VerticalAlignment.Center
        chk_row.Checked += on_toggle
        chk_row.Unchecked += on_toggle
        Grid.SetColumn(chk_row, 0)
        grid.Children.Add(chk_row)

        lbl = TextBlock()
        lbl.Text = get_room_label(room)
        lbl.FontWeight = __import__("System.Windows", fromlist=["FontWeights"]).FontWeights.SemiBold
        lbl.VerticalAlignment = VerticalAlignment.Center
        lbl.Margin = Thickness(0, 0, 8, 0)
        Grid.SetColumn(lbl, 1)
        grid.Children.Add(lbl)

        col_idx = 2
        cmb_ceil = None
        txt_ceil_off = None
        cmb_floor = None
        txt_floor_off = None

        if show_ceiling:
            cmb_ceil = ComboBox()
            cmb_ceil.Margin = Thickness(0, 0, 6, 0)
            for cname in ceiling_names:
                cmb_ceil.Items.Add(cname)
            if cmb_ceil.Items.Count > 0:
                cmb_ceil.SelectedIndex = 0
            Grid.SetColumn(cmb_ceil, col_idx)
            grid.Children.Add(cmb_ceil)
            col_idx += 1

            txt_ceil_off = TextBox()
            txt_ceil_off.Text = "2700"
            txt_ceil_off.HorizontalContentAlignment = HorizontalAlignment.Right
            txt_ceil_off.VerticalAlignment = VerticalAlignment.Center
            txt_ceil_off.Padding = Thickness(3, 2, 3, 2)
            txt_ceil_off.Margin = Thickness(0, 0, 10, 0)
            Grid.SetColumn(txt_ceil_off, col_idx)
            grid.Children.Add(txt_ceil_off)
            col_idx += 1

        if show_floor:
            cmb_floor = ComboBox()
            cmb_floor.Margin = Thickness(0, 0, 6, 0)
            for fname in floor_names:
                cmb_floor.Items.Add(fname)
            if cmb_floor.Items.Count > 0:
                cmb_floor.SelectedIndex = 0
            Grid.SetColumn(cmb_floor, col_idx)
            grid.Children.Add(cmb_floor)
            col_idx += 1

            txt_floor_off = TextBox()
            txt_floor_off.Text = "0"
            txt_floor_off.HorizontalContentAlignment = HorizontalAlignment.Right
            txt_floor_off.VerticalAlignment = VerticalAlignment.Center
            txt_floor_off.Padding = Thickness(3, 2, 3, 2)
            Grid.SetColumn(txt_floor_off, col_idx)
            grid.Children.Add(txt_floor_off)
            col_idx += 1

        pnl_rows.Children.Add(grid)
        row_controls.append({
            "chk_row": chk_row,
            "room": room,
            "cmb_ceil": cmb_ceil,
            "txt_ceil_off": txt_ceil_off,
            "cmb_floor": cmb_floor,
            "txt_floor_off": txt_floor_off,
        })

    return row_controls


def _clear_comment(elem):
    try:
        p = elem.get_Parameter(BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS)
        if p and not p.IsReadOnly and (p.AsString() or ""):
            p.Set("")
    except Exception:
        pass


def _create_ceiling_with_fallback(document, candidates, type_id, level_id, offset_ft):
    last_err = None
    for loops in candidates:
        st = SubTransaction(document)
        st.Start()
        try:
            elem = Ceiling.Create(document, loops, type_id, level_id)
            set_height_offset(
                elem,
                offset_ft,
                ["CEILING_HEIGHTABOVELEVEL_PARAM", "ALL_MODEL_INSTANCE_LEVEL_OFFSET"],
            )
            _clear_comment(elem)
            st.Commit()
            return elem
        except Exception as inner_ex:
            st.RollBack()
            last_err = inner_ex
    raise last_err if last_err else Exception("Không thể tạo Ceiling.")


def _create_floor_with_fallback(document, candidates, type_id, level_id, offset_ft):
    last_err = None
    for loops in candidates:
        st = SubTransaction(document)
        st.Start()
        try:
            elem = Floor.Create(document, loops, type_id, level_id)
            set_height_offset(
                elem,
                offset_ft,
                ["FLOOR_HEIGHTABOVELEVEL_PARAM"],
            )
            _clear_comment(elem)
            st.Commit()
            return elem
        except Exception as inner_ex:
            st.RollBack()
            last_err = inner_ex
    raise last_err if last_err else Exception("Không thể tạo Floor.")


def main():
    if doc.ActiveView is None:
        MessageBox.Show("Không tìm thấy View đang mở.", "Lỗi")
        return

    rooms = pick_rooms()
    if not rooms:
        return

    ceiling_map = get_ceiling_types(doc)
    floor_map = get_floor_types(doc)
    ceiling_names = list(ceiling_map.keys())
    floor_names = list(floor_map.keys())

    win = XamlReader.Parse(XAML_STRING)
    chk_ceil = win.FindName("chkCeiling")
    chk_floor = win.FindName("chkFloor")
    txt_room_count = win.FindName("txtRoomCount")
    pnl_rows = win.FindName("pnlRoomRows")
    btn_create = win.FindName("btnCreate")
    btn_cancel = win.FindName("btnCancel")

    state = {"rows": [], "active_rows": [], "confirmed": False}

    def update_counter(sender=None, args=None):
        checked = sum(1 for r in state["rows"] if bool(r["chk_row"].IsChecked))
        txt_room_count.Text = "Sẽ chạy: {} Room".format(checked)

    def refresh_rows(sender=None, args=None):
        do_c = bool(chk_ceil.IsChecked)
        do_f = bool(chk_floor.IsChecked)
        state["rows"] = build_room_rows_ui(
            pnl_rows, rooms, ceiling_names, floor_names, do_c, do_f, update_counter
        )
        update_counter()

    def on_create(sender, args):
        do_c = bool(chk_ceil.IsChecked)
        do_f = bool(chk_floor.IsChecked)

        if not do_c and not do_f:
            MessageBox.Show("Hãy tích chọn ít nhất 1 ô: Vẽ Trần hoặc Vẽ Sàn.", "Thiếu lựa chọn")
            return

        active_rows = [r for r in state["rows"] if bool(r["chk_row"].IsChecked)]
        if not active_rows:
            MessageBox.Show("Hãy tích chọn ít nhất 1 Room.", "Thiếu Room")
            return

        if do_c and not ceiling_names:
            MessageBox.Show("Dự án chưa có Ceiling Type nào.", "Thiếu Type")
            return

        if do_f and not floor_names:
            MessageBox.Show("Dự án chưa có Floor Type nào.", "Thiếu Type")
            return

        for item in active_rows:
            if do_c:
                try:
                    float(item["txt_ceil_off"].Text.strip())
                except Exception:
                    MessageBox.Show(
                        "Cao độ Trần của '{}' phải là số (mm).".format(get_room_label(item["room"])),
                        "Lỗi nhập liệu",
                    )
                    return
            if do_f:
                try:
                    float(item["txt_floor_off"].Text.strip())
                except Exception:
                    MessageBox.Show(
                        "Cao độ Sàn của '{}' phải là số (mm).".format(get_room_label(item["room"])),
                        "Lỗi nhập liệu",
                    )
                    return

        state["active_rows"] = active_rows
        state["confirmed"] = True
        win.DialogResult = True
        win.Close()

    def on_cancel(sender, args):
        state["confirmed"] = False
        win.DialogResult = False
        win.Close()

    chk_ceil.Checked += refresh_rows
    chk_ceil.Unchecked += refresh_rows
    chk_floor.Checked += refresh_rows
    chk_floor.Unchecked += refresh_rows
    btn_create.Click += on_create
    btn_cancel.Click += on_cancel

    refresh_rows()
    win.ShowDialog()

    if not state["confirmed"]:
        return

    do_c = bool(chk_ceil.IsChecked)
    do_f = bool(chk_floor.IsChecked)

    ceil_created = 0
    floor_created = 0
    errors = []

    t = Transaction(doc, "Tạo Trần / Sàn theo từng Room")
    t.Start()
    try:
        for item in state["active_rows"]:
            room = item["room"]
            level_id = room.LevelId
            if level_id == ElementId.InvalidElementId and doc.ActiveView.GenLevel:
                level_id = doc.ActiveView.GenLevel.Id

            if level_id == ElementId.InvalidElementId:
                errors.append("{}: thiếu Level".format(get_room_label(room)))
                continue

            loop_candidates = get_room_loop_candidates(room, doc, doc.ActiveView)
            if not loop_candidates:
                errors.append("{}: biên dạng không khép kín/hợp lệ".format(get_room_label(room)))
                continue

            if do_c and item["cmb_ceil"] is not None:
                c_type = ceiling_map.get(item["cmb_ceil"].SelectedItem)
                c_off_mm = float(item["txt_ceil_off"].Text.strip())
                c_off_ft = UnitUtils.ConvertToInternalUnits(c_off_mm, UnitTypeId.Millimeters)
                if c_type is not None:
                    try:
                        _create_ceiling_with_fallback(doc, loop_candidates, c_type.Id, level_id, c_off_ft)
                        ceil_created += 1
                    except Exception as ex:
                        errors.append("Trần [{}]: {}".format(get_room_label(room), str(ex)))

            if do_f and item["cmb_floor"] is not None:
                f_type = floor_map.get(item["cmb_floor"].SelectedItem)
                f_off_mm = float(item["txt_floor_off"].Text.strip())
                f_off_ft = UnitUtils.ConvertToInternalUnits(f_off_mm, UnitTypeId.Millimeters)
                if f_type is not None:
                    try:
                        _create_floor_with_fallback(doc, loop_candidates, f_type.Id, level_id, f_off_ft)
                        floor_created += 1
                    except Exception as ex:
                        errors.append("Sàn [{}]: {}".format(get_room_label(room), str(ex)))

        t.Commit()
    except Exception as ex:
        t.RollBack()
        MessageBox.Show("Lỗi giao dịch Revit: {}".format(str(ex)), "Lỗi")
        return

    if errors:
        output.print_md("### Chi tiết lỗi / bỏ qua")
        for err in errors:
            output.print_md("- {}".format(err))
    if DEBUG_LOOPS and _DEBUG_LINES:
        output.print_md("### Debug chọn biên")
        for line in _DEBUG_LINES:
            output.print_md("- {}".format(line))

    MessageBox.Show(
        "Hoàn tất!\n- Trần đã tạo: {}\n- Sàn đã tạo: {}\n- Lỗi / bỏ qua: {}".format(
            ceil_created, floor_created, len(errors)
        ),
        "Kết quả",
    )


if __name__ == "__main__":
    main()