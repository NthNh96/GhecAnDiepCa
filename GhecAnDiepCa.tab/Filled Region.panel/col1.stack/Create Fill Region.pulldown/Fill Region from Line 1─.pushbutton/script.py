# -*- coding: utf-8 -*-
import clr
clr.AddReference("System.Windows.Forms")
clr.AddReference("System.Drawing")

from System.Windows.Forms import (
    Form, ComboBox, ComboBoxStyle, TextBox, Button, Label, Panel, CheckBox,
    DialogResult, FormStartPosition, FormBorderStyle
)
from System.Drawing import Point, Size, Font, FontStyle

from Autodesk.Revit.DB import (
    FilteredElementCollector, FilledRegionType, FilledRegion,
    DetailCurve, CurveLoop, Line, XYZ, Transaction, ElementId,
    BuiltInParameter, UnitUtils
)
from Autodesk.Revit.UI.Selection import ObjectType, ISelectionFilter
from Autodesk.Revit.Exceptions import OperationCanceledException

try:
    from Autodesk.Revit.DB import UnitTypeId
    HAS_UNIT_TYPE_ID = True
except ImportError:
    from Autodesk.Revit.DB import DisplayUnitType
    HAS_UNIT_TYPE_ID = False

uidoc = __revit__.ActiveUIDocument
doc = uidoc.Document
view = doc.ActiveView

PT_TOL = 1e-4


class DetailLineSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        if not isinstance(elem, DetailCurve):
            return False
        return isinstance(elem.GeometryCurve, Line)

    def AllowReference(self, reference, position):
        return False


class FilledRegionSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        return isinstance(elem, FilledRegion)

    def AllowReference(self, reference, position):
        return False


def mm_to_feet(mm_val):
    if HAS_UNIT_TYPE_ID:
        return UnitUtils.ConvertToInternalUnits(mm_val, UnitTypeId.Millimeters)
    return UnitUtils.ConvertToInternalUnits(mm_val, DisplayUnitType.DUT_MILLIMETERS)


def feet_to_mm(feet_val):
    if HAS_UNIT_TYPE_ID:
        return UnitUtils.ConvertFromInternalUnits(feet_val, UnitTypeId.Millimeters)
    return UnitUtils.ConvertFromInternalUnits(feet_val, DisplayUnitType.DUT_MILLIMETERS)


def get_filled_region_types(document):
    collector = FilteredElementCollector(document).OfClass(FilledRegionType)
    labels = []
    label_to_id = {}
    id_to_label = {}
    entries = []

    for frt in collector:
        try:
            p = frt.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
            type_name = p.AsString() if (p and p.AsString()) else frt.Name
            if not type_name:
                continue

            base_label = type_name
            label = base_label
            idx_dup = 2
            while label in label_to_id:
                label = "{0} ({1})".format(base_label, idx_dup)
                idx_dup += 1

            entries.append((label.lower(), label, frt.Id))
        except Exception:
            pass

    entries.sort(key=lambda x: x[0])
    for _, label, eid in entries:
        labels.append(label)
        label_to_id[label] = eid
        id_to_label[eid] = label

    return labels, label_to_id, id_to_label


def _estimate_region_thickness_feet(fr):
    """Uoc luong do day ngan nhat khac 0 cua mot FilledRegion (feet)."""
    try:
        loops = fr.GetBoundaries()
        if not loops or loops.Count == 0:
            return None
        pts = []
        for loop in loops:
            for crv in loop:
                pts.append(crv.GetEndPoint(0))
                pts.append(crv.GetEndPoint(1))
        if len(pts) < 4:
            return None

        min_d = None
        for i in range(len(pts)):
            for j in range(i + 1, len(pts)):
                d = pts[i].DistanceTo(pts[j])
                if d > 1e-4:
                    if min_d is None or d < min_d:
                        min_d = d
        return min_d
    except Exception:
        return None


class MultiLayerFillRegionForm(Form):
    def __init__(self, line_count, type_labels, label_to_id, id_to_label,
                 preset_regions=None, default_update=False, lock_update_checkbox=False):
        self.Text = "Tuy chon Nhieu Lop Fill Region"
        self.type_labels = type_labels
        self.label_to_id = label_to_id
        self.id_to_label = id_to_label
        self.preset_regions = preset_regions or []
        self.StartPosition = FormStartPosition.CenterScreen
        self.FormBorderStyle = FormBorderStyle.FixedDialog
        self.MaximizeBox = False
        self.MinimizeBox = False
        self.layer_configs = None
        self.is_update_mode = bool(default_update)
        self.layer_rows = []

        lbl_info = Label()
        if self.preset_regions and line_count > 0:
            lbl_info.Text = "Da chon {0} Line ref moi & {1} Fill Region.".format(
                line_count, len(self.preset_regions)
            )
        elif line_count > 0:
            lbl_info.Text = "Da chon {0} Line 2D.".format(line_count)
        else:
            lbl_info.Text = "Tuy chon tao moi hoac cap nhat Fill Region."
        lbl_info.Location = Point(16, 10)
        lbl_info.Size = Size(430, 20)
        lbl_info.Font = Font(lbl_info.Font, FontStyle.Bold)
        self.Controls.Add(lbl_info)

        self.chk_update = CheckBox()
        self.chk_update.Text = "Cap nhat Fill Region theo Line ref moi"
        self.chk_update.Location = Point(16, 32)
        self.chk_update.Size = Size(320, 22)
        self.chk_update.Font = Font(self.chk_update.Font, FontStyle.Bold)
        self.chk_update.Checked = self.is_update_mode
        self.chk_update.Enabled = not lock_update_checkbox
        self.chk_update.CheckedChanged += self._on_mode_changed
        self.Controls.Add(self.chk_update)

        y_ctrl = 60
        lbl_cnt = Label()
        lbl_cnt.Text = "So lop Fill Region"
        lbl_cnt.Location = Point(16, y_ctrl + 2)
        lbl_cnt.Size = Size(160, 24)
        lbl_cnt.Font = Font(lbl_cnt.Font, FontStyle.Bold)
        self.Controls.Add(lbl_cnt)

        default_count = len(self.preset_regions) if self.preset_regions else 2
        self.txt_count = TextBox()
        self.txt_count.Text = str(default_count)
        self.txt_count.Location = Point(185, y_ctrl)
        self.txt_count.Size = Size(65, 26)
        self.txt_count.Leave += self._on_count_changed
        self.Controls.Add(self.txt_count)

        btn_apply_cnt = Button()
        btn_apply_cnt.Text = "Ap dung"
        btn_apply_cnt.Location = Point(258, y_ctrl - 1)
        btn_apply_cnt.Size = Size(78, 28)
        btn_apply_cnt.Click += self._on_count_changed
        self.Controls.Add(btn_apply_cnt)

        self.pnl_top = y_ctrl + 34
        self.pnl_layers = Panel()
        self.pnl_layers.Location = Point(14, self.pnl_top)
        self.pnl_layers.Size = Size(430, 270)
        self.pnl_layers.AutoScroll = True
        self.Controls.Add(self.pnl_layers)

        self.btn_ok = Button()
        self.btn_ok.Text = "Cap nhat" if self.is_update_mode else "Tao Fill Region"
        self.btn_ok.Size = Size(120, 30)
        self.btn_ok.Click += self._on_ok
        self.Controls.Add(self.btn_ok)

        self.btn_cancel = Button()
        self.btn_cancel.Text = "Huy"
        self.btn_cancel.Size = Size(92, 30)
        self.btn_cancel.DialogResult = DialogResult.Cancel
        self.Controls.Add(self.btn_cancel)

        self.AcceptButton = self.btn_ok
        self.CancelButton = self.btn_cancel

        initial_presets = []
        if self.preset_regions:
            for fr in self.preset_regions:
                lbl = self.id_to_label.get(fr.GetTypeId())
                thick_ft = _estimate_region_thickness_feet(fr)
                if thick_ft and thick_ft > 1e-4:
                    mm_val = feet_to_mm(thick_ft)
                    thick_str = "{0:g}".format(round(mm_val, 1))
                else:
                    thick_str = "50"
                initial_presets.append((lbl, thick_str))

        self._rebuild_layer_rows(default_count, preset_items=initial_presets)

    def _on_mode_changed(self, sender, args):
        self.is_update_mode = bool(self.chk_update.Checked)
        self.btn_ok.Text = "Cap nhat" if self.is_update_mode else "Tao Fill Region"

    def _parse_layer_count(self):
        raw = (self.txt_count.Text or "").strip()
        try:
            n = int(raw)
            return n if n >= 1 else None
        except ValueError:
            return None

    def _on_count_changed(self, sender, args):
        n = self._parse_layer_count()
        if n is not None:
            self._rebuild_layer_rows(n)

    def _rebuild_layer_rows(self, count, preset_items=None):
        prev_vals = []
        for cmb, txt in self.layer_rows:
            prev_vals.append((cmb.SelectedItem, txt.Text))

        self.pnl_layers.Controls.Clear()
        self.layer_rows = []

        y = 4
        row_step = 62
        for i in range(count):
            lbl_t = Label()
            lbl_t.Text = "Type {0}".format(i + 1)
            lbl_t.Location = Point(4, y + 4)
            lbl_t.Size = Size(85, 24)
            self.pnl_layers.Controls.Add(lbl_t)

            cmb = ComboBox()
            cmb.DropDownStyle = ComboBoxStyle.DropDownList
            cmb.Location = Point(95, y + 1)
            cmb.Size = Size(305, 26)
            for lbl_text in self.type_labels:
                cmb.Items.Add(str(lbl_text))

            chosen_lbl = None
            chosen_thick = "50"

            if preset_items and i < len(preset_items):
                p_lbl, p_thick = preset_items[i]
                if p_lbl in self.type_labels:
                    chosen_lbl = p_lbl
                if p_thick:
                    chosen_thick = p_thick
            elif i < len(prev_vals):
                if prev_vals[i][0] in self.type_labels:
                    chosen_lbl = prev_vals[i][0]
                if prev_vals[i][1]:
                    chosen_thick = prev_vals[i][1]

            if chosen_lbl is not None:
                cmb.SelectedItem = chosen_lbl
            elif cmb.Items.Count > 0:
                cmb.SelectedIndex = min(i, cmb.Items.Count - 1)
            self.pnl_layers.Controls.Add(cmb)

            lbl_d = Label()
            lbl_d.Text = "Do day"
            lbl_d.Location = Point(4, y + 33)
            lbl_d.Size = Size(85, 24)
            self.pnl_layers.Controls.Add(lbl_d)

            txt = TextBox()
            txt.Text = chosen_thick
            txt.Location = Point(95, y + 30)
            txt.Size = Size(130, 26)
            self.pnl_layers.Controls.Add(txt)

            self.layer_rows.append((cmb, txt))
            y += row_step

        visible_h = min(max(count * row_step + 8, 90), 340)
        self.pnl_layers.Size = Size(430, visible_h)
        btn_y = self.pnl_top + visible_h + 12
        self.btn_ok.Location = Point(220, btn_y)
        self.btn_cancel.Location = Point(348, btn_y)
        self.ClientSize = Size(458, btn_y + 44)

    def _on_ok(self, sender, args):
        n = self._parse_layer_count()
        if n is None:
            return
        if len(self.layer_rows) != n:
            self._rebuild_layer_rows(n)

        configs = []
        for cmb, txt in self.layer_rows:
            chosen = cmb.SelectedItem
            eid = self.label_to_id.get(chosen, ElementId.InvalidElementId)
            if eid == ElementId.InvalidElementId:
                return

            raw_txt = (txt.Text or "").strip().replace(",", ".")
            try:
                val_mm = float(raw_txt)
            except ValueError:
                return

            if val_mm <= 0.0:
                return

            configs.append((eid, val_mm))

        self.is_update_mode = bool(self.chk_update.Checked)
        self.layer_configs = configs
        self.DialogResult = DialogResult.OK
        self.Close()


def _same_pt(a, b, tol=PT_TOL):
    return a.DistanceTo(b) <= tol


def build_ordered_chains(line_items):
    segments = []
    for eid, crv in line_items:
        p0 = crv.GetEndPoint(0)
        p1 = crv.GetEndPoint(1)
        if p0.DistanceTo(p1) > 1e-6:
            segments.append({"eid": eid, "p0": p0, "p1": p1})

    used = [False] * len(segments)
    chains = []

    for i in range(len(segments)):
        if used[i]:
            continue
        used[i] = True
        pts = [segments[i]["p0"], segments[i]["p1"]]
        ids = [segments[i]["eid"]]

        extended = True
        while extended:
            extended = False
            tail = pts[-1]
            head = pts[0]

            for j in range(len(segments)):
                if used[j]:
                    continue
                s0, s1 = segments[j]["p0"], segments[j]["p1"]
                if _same_pt(tail, s0):
                    pts.append(s1)
                    ids.append(segments[j]["eid"])
                    used[j] = True
                    extended = True
                    break
                elif _same_pt(tail, s1):
                    pts.append(s0)
                    ids.append(segments[j]["eid"])
                    used[j] = True
                    extended = True
                    break
                elif _same_pt(head, s1):
                    pts.insert(0, s0)
                    ids.insert(0, segments[j]["eid"])
                    used[j] = True
                    extended = True
                    break
                elif _same_pt(head, s0):
                    pts.insert(0, s1)
                    ids.insert(0, segments[j]["eid"])
                    used[j] = True
                    extended = True
                    break

        chains.append({"pts": pts, "ids": ids})

    return chains


def _line_intersection_2d(p1, d1, p2, d2):
    n_perp = d1.CrossProduct(d2)
    if n_perp.GetLength() <= 1e-7:
        return None

    w = p1 - p2
    u_ax = d1.Normalize()
    v_ax = w - u_ax.Multiply(w.DotProduct(u_ax))
    if v_ax.GetLength() <= 1e-9:
        v_ax = d2 - u_ax.Multiply(d2.DotProduct(u_ax))
    if v_ax.GetLength() <= 1e-9:
        return None
    v_ax = v_ax.Normalize()

    a11, a12 = d1.DotProduct(u_ax), -d2.DotProduct(u_ax)
    a21, a22 = d1.DotProduct(v_ax), -d2.DotProduct(v_ax)
    b1, b2 = -(p1 - p2).DotProduct(u_ax), -(p1 - p2).DotProduct(v_ax)

    det = a11 * a22 - a12 * a21
    if abs(det) <= 1e-9:
        return None

    t = (b1 * a22 - b2 * a12) / det
    return p1 + d1.Multiply(t)


def _segment_normal(p_start, p_end, view_dir, flip=False):
    seg_vec = p_end - p_start
    if seg_vec.GetLength() <= 1e-7:
        return XYZ.Zero
    tangent = seg_vec.Normalize()
    n = view_dir.CrossProduct(tangent) if flip else tangent.CrossProduct(view_dir)
    if n.GetLength() <= 1e-7:
        n = tangent.CrossProduct(XYZ(0, 0, 1))
    return n.Normalize()


def _compute_offset_vertices(pts, is_closed, seg_dirs, seg_normals, dist_feet):
    if dist_feet <= 1e-7:
        return list(pts)

    n_seg = len(seg_dirs)
    off_pts = []
    max_miter_dist = max(dist_feet * 4.0, 0.5)

    for idx in range(len(pts)):
        p_curr = pts[idx]
        if not is_closed and idx == 0:
            off_pts.append(p_curr + seg_normals[0].Multiply(dist_feet))
        elif not is_closed and idx == len(pts) - 1:
            off_pts.append(p_curr + seg_normals[-1].Multiply(dist_feet))
        else:
            prev_i = (idx - 1) % n_seg
            curr_i = idx % n_seg
            q_prev = p_curr + seg_normals[prev_i].Multiply(dist_feet)
            q_curr = p_curr + seg_normals[curr_i].Multiply(dist_feet)
            inter = _line_intersection_2d(q_prev, seg_dirs[prev_i], q_curr, seg_dirs[curr_i])
            if inter is not None and inter.DistanceTo(p_curr) <= max_miter_dist:
                off_pts.append(inter)
            else:
                avg_n = seg_normals[prev_i] + seg_normals[curr_i]
                if avg_n.GetLength() > 1e-6:
                    avg_n = avg_n.Normalize()
                    off_pts.append(p_curr + avg_n.Multiply(dist_feet))
                else:
                    off_pts.append(q_curr)

    return off_pts


def build_layer_band_loop(chain_pts, inner_dist_feet, outer_dist_feet, view_dir, flip=False):
    if len(chain_pts) < 2 or outer_dist_feet <= inner_dist_feet + 1e-6:
        return None

    pts = [chain_pts[0]]
    for p in chain_pts[1:]:
        if not _same_pt(pts[-1], p, 1e-6):
            pts.append(p)

    if len(pts) < 2:
        return None

    is_closed = len(pts) >= 3 and _same_pt(pts[0], pts[-1], PT_TOL)
    if is_closed:
        pts = pts[:-1]
    if len(pts) < 2:
        return None

    n_seg = len(pts) if is_closed else len(pts) - 1
    seg_dirs = []
    seg_normals = []
    for i in range(n_seg):
        a = pts[i]
        b = pts[(i + 1) % len(pts)]
        seg_dirs.append((b - a).Normalize())
        seg_normals.append(_segment_normal(a, b, view_dir, flip=flip))

    inner_pts = _compute_offset_vertices(pts, is_closed, seg_dirs, seg_normals, inner_dist_feet)
    outer_pts = _compute_offset_vertices(pts, is_closed, seg_dirs, seg_normals, outer_dist_feet)

    boundary_pts = list(outer_pts) + list(reversed(inner_pts))

    clean_pts = []
    for p in boundary_pts:
        if not clean_pts or not _same_pt(clean_pts[-1], p, 1e-6):
            clean_pts.append(p)
    if len(clean_pts) > 2 and _same_pt(clean_pts[-1], clean_pts[0], 1e-6):
        clean_pts.pop()

    if len(clean_pts) < 3:
        return None

    loop = CurveLoop()
    for i in range(len(clean_pts)):
        a = clean_pts[i]
        b = clean_pts[(i + 1) % len(clean_pts)]
        if a.DistanceTo(b) > 1e-6:
            loop.Append(Line.CreateBound(a, b))

    if loop.NumberOfCurves() < 3:
        return None
    return loop


def _collect_line_items(line_ids):
    line_items = []
    for eid in line_ids:
        elem = doc.GetElement(eid)
        if isinstance(elem, DetailCurve) and isinstance(elem.GeometryCurve, Line):
            line_items.append((eid, elem.GeometryCurve))
    return line_items


def _infer_preferred_flip_from_regions(chains, target_regions, view_dir):
    """Xac dinh huong flip (False/True) nam cung phia voi cac FilledRegion cu."""
    region_pts = []
    for fr in target_regions:
        try:
            loops = fr.GetBoundaries()
            if not loops:
                continue
            for lp in loops:
                for crv in lp:
                    region_pts.append(crv.GetEndPoint(0))
                    region_pts.append(crv.GetEndPoint(1))
        except Exception:
            pass

    if not region_pts or not chains:
        return None

    score_false = 0.0
    score_true = 0.0

    for ch in chains:
        ch_pts = ch["pts"]
        if len(ch_pts) < 2:
            continue
        for i in range(len(ch_pts) - 1):
            a = ch_pts[i]
            b = ch_pts[i + 1]
            if a.DistanceTo(b) <= 1e-7:
                continue
            mid = (a + b).Multiply(0.5)
            n_false = _segment_normal(a, b, view_dir, flip=False)
            n_true = _segment_normal(a, b, view_dir, flip=True)

            # Tinh tong tich vo huong tu diem giua doan line den cac dinh cua fill region cu
            for rp in region_pts:
                v = rp - mid
                if v.GetLength() > 1e-6:
                    score_false += v.DotProduct(n_false)
                    score_true += v.DotProduct(n_true)

    if abs(score_false - score_true) <= 1e-7:
        return None
    return True if score_true > score_false else False


def _build_band_loops_for_chain(ch_pts, layer_configs_feet, view_dir, preferred_flip=None):
    if not layer_configs_feet:
        return None, []

    first_type_id, first_thick = layer_configs_feet[0]
    candidate_flips = [preferred_flip] if preferred_flip is not None else [False, True]
    if preferred_flip is not None:
        candidate_flips.append(not preferred_flip)

    chosen_flip = None
    first_loop = None
    for flp in candidate_flips:
        lp = build_layer_band_loop(ch_pts, 0.0, first_thick, view_dir, flip=flp)
        if lp is not None:
            chosen_flip = flp
            first_loop = lp
            break

    if chosen_flip is None or first_loop is None:
        return None, []

    results = [(first_type_id, first_loop)]
    cum_inner = first_thick
    for idx in range(1, len(layer_configs_feet)):
        layer_type_id, layer_thick = layer_configs_feet[idx]
        cum_outer = cum_inner + layer_thick
        band_loop = build_layer_band_loop(ch_pts, cum_inner, cum_outer, view_dir, flip=chosen_flip)
        if band_loop is not None:
            results.append((layer_type_id, band_loop))
        cum_inner = cum_outer

    return chosen_flip, results


def create_multilayer_fill_regions(target_view, line_ids, layer_configs_feet):
    if not layer_configs_feet:
        return 0

    line_items = _collect_line_items(line_ids)
    if not line_items:
        return 0

    chains = build_ordered_chains(line_items)
    view_dir = target_view.ViewDirection.Normalize() if target_view.ViewDirection else XYZ(0, 0, 1)
    created_count = 0
    ids_to_delete = []
    seen_del = set()

    with Transaction(doc, "Create Multi-Layer Fill Region & Delete Ref Lines") as t:
        t.Start()
        for ch in chains:
            chosen_flip, band_loops = _build_band_loops_for_chain(ch["pts"], layer_configs_feet, view_dir)
            if chosen_flip is None:
                continue

            for layer_type_id, band_loop in band_loops:
                try:
                    FilledRegion.Create(doc, layer_type_id, target_view.Id, [band_loop])
                    created_count += 1
                except Exception:
                    pass

            for eid in ch["ids"]:
                if eid not in seen_del:
                    seen_del.add(eid)
                    ids_to_delete.append(eid)

        for eid in ids_to_delete:
            try:
                if doc.GetElement(eid) is not None:
                    doc.Delete(eid)
            except Exception:
                pass

        t.Commit()

    return created_count


def update_fill_regions_from_new_lines(target_view, line_ids, region_ids, layer_configs_feet):
    if not layer_configs_feet:
        return 0

    line_items = _collect_line_items(line_ids)
    if not line_items:
        return 0

    chains = build_ordered_chains(line_items)
    if not chains:
        return 0

    target_regions = []
    for rid in region_ids:
        elem = doc.GetElement(rid)
        if isinstance(elem, FilledRegion):
            target_regions.append(elem)

    if not target_regions:
        return 0

    view_dir = target_view.ViewDirection.Normalize() if target_view.ViewDirection else XYZ(0, 0, 1)
    locked_flip = _infer_preferred_flip_from_regions(chains, target_regions, view_dir)

    generated_bands = []
    ids_to_delete = []
    seen_del = set()

    for ch in chains:
        chosen_flip, band_loops = _build_band_loops_for_chain(
            ch["pts"], layer_configs_feet, view_dir, preferred_flip=locked_flip
        )
        if chosen_flip is not None:
            for layer_type_id, band_loop in band_loops:
                generated_bands.append((layer_type_id, band_loop))
        for eid in ch["ids"]:
            if eid not in seen_del:
                seen_del.add(eid)
                ids_to_delete.append(eid)

    if not generated_bands:
        return 0

    updated_count = 0
    with Transaction(doc, "Update Fill Regions from New Ref Lines") as t:
        t.Start()

        pair_count = min(len(target_regions), len(generated_bands))
        for i in range(pair_count):
            fr = target_regions[i]
            new_type_id, new_loop = generated_bands[i]
            try:
                if fr.GetTypeId() != new_type_id:
                    fr.ChangeTypeId(new_type_id)
                fr.SetBoundaries([new_loop])
                updated_count += 1
            except Exception:
                try:
                    owner_view_id = fr.OwnerViewId if fr.OwnerViewId != ElementId.InvalidElementId else target_view.Id
                    FilledRegion.Create(doc, new_type_id, owner_view_id, [new_loop])
                    doc.Delete(fr.Id)
                    updated_count += 1
                except Exception:
                    pass

        for i in range(pair_count, len(generated_bands)):
            new_type_id, new_loop = generated_bands[i]
            try:
                FilledRegion.Create(doc, new_type_id, target_view.Id, [new_loop])
                updated_count += 1
            except Exception:
                pass

        for i in range(pair_count, len(target_regions)):
            extra_fr = target_regions[i]
            try:
                if doc.GetElement(extra_fr.Id) is not None:
                    doc.Delete(extra_fr.Id)
            except Exception:
                pass

        for eid in ids_to_delete:
            try:
                if doc.GetElement(eid) is not None:
                    doc.Delete(eid)
            except Exception:
                pass

        t.Commit()

    return updated_count


def _pick_element_ids(prompt_text, selection_filter):
    try:
        refs = uidoc.Selection.PickObjects(ObjectType.Element, selection_filter, prompt_text)
    except OperationCanceledException:
        return None

    result = []
    seen = set()
    for r in refs:
        if r and r.ElementId != ElementId.InvalidElementId and r.ElementId not in seen:
            seen.add(r.ElementId)
            result.append(r.ElementId)
    return result


def main():
    type_labels, label_to_id, id_to_label = get_filled_region_types(doc)
    if not type_labels:
        raise Exception("Du an hien tai chua co Filled Region Type nao.")

    dlg_init = MultiLayerFillRegionForm(
        line_count=0,
        type_labels=type_labels,
        label_to_id=label_to_id,
        id_to_label=id_to_label,
        preset_regions=None,
        default_update=False,
        lock_update_checkbox=False
    )
    if dlg_init.ShowDialog() != DialogResult.OK:
        return

    line_filter = DetailLineSelectionFilter()

    if dlg_init.is_update_mode:
        new_line_ids = _pick_element_ids(
            "Quet chon 2D Line ref MOI (Ctrl: them, Shift: bo), sau do bam Finish",
            line_filter
        )
        if not new_line_ids:
            return

        region_filter = FilledRegionSelectionFilter()
        region_ids = _pick_element_ids(
            "Quet chon cac Fill Region CAN CAP NHAT (Ctrl: them, Shift: bo), sau do bam Finish",
            region_filter
        )
        if not region_ids:
            return

        selected_regions = []
        for rid in region_ids:
            el = doc.GetElement(rid)
            if isinstance(el, FilledRegion):
                selected_regions.append(el)
        if not selected_regions:
            return

        dlg_edit = MultiLayerFillRegionForm(
            line_count=len(new_line_ids),
            type_labels=type_labels,
            label_to_id=label_to_id,
            id_to_label=id_to_label,
            preset_regions=selected_regions,
            default_update=True,
            lock_update_checkbox=True
        )
        if dlg_edit.ShowDialog() != DialogResult.OK or not dlg_edit.layer_configs:
            return

        configs_feet = [(type_eid, mm_to_feet(thick_mm)) for type_eid, thick_mm in dlg_edit.layer_configs]
        update_fill_regions_from_new_lines(view, new_line_ids, region_ids, configs_feet)
    else:
        if not dlg_init.layer_configs:
            return

        selected_line_ids = _pick_element_ids(
            "Quet hoac click chon 2D Line (Ctrl: them, Shift: bo), sau do bam Finish",
            line_filter
        )
        if not selected_line_ids:
            return

        configs_feet = [(type_eid, mm_to_feet(thick_mm)) for type_eid, thick_mm in dlg_init.layer_configs]
        create_multilayer_fill_regions(view, selected_line_ids, configs_feet)


if __name__ == "__main__":
    main()