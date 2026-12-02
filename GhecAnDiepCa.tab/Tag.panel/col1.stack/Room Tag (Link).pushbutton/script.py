# -*- coding: utf-8 -*-
import clr
clr.AddReference("System.Windows.Forms")
clr.AddReference("System.Drawing")

from System.Windows.Forms import (
    Form, ComboBox, ComboBoxStyle, Button, Label, DialogResult,
    FormStartPosition, FormBorderStyle
)
from System.Drawing import Point, Size, Font, FontStyle

from Autodesk.Revit.DB import (
    FilteredElementCollector, FamilySymbol, BuiltInCategory, BuiltInParameter,
    IndependentTag, TagOrientation, LinkElementId, LeaderEndCondition,
    LocationPoint, RevitLinkInstance, XYZ, Transaction, ElementId, UV
)
from Autodesk.Revit.UI.Selection import ObjectType, ISelectionFilter
from Autodesk.Revit.Exceptions import OperationCanceledException

uidoc = __revit__.ActiveUIDocument
doc = uidoc.Document
view = doc.ActiveView

TAG_ROWS = [
    "Tên phòng",
    "Trần",
    "Tường",
    "Chân tường",
    "Sàn",
    "Tường eo",
]


class LinkedRoomSelectionFilter(ISelectionFilter):
    """Chỉ cho phép chọn Room thuộc các file Revit Link."""
    def AllowElement(self, elem):
        return isinstance(elem, RevitLinkInstance)

    def AllowReference(self, reference, position):
        if reference is None:
            return False
        link_inst = doc.GetElement(reference.ElementId)
        if not isinstance(link_inst, RevitLinkInstance):
            return False
        link_doc = link_inst.GetLinkDocument()
        if link_doc is None:
            return False
        linked_elem = link_doc.GetElement(reference.LinkedElementId)
        if linked_elem is None or linked_elem.Category is None:
            return False
        return linked_elem.Category.Id.IntegerValue == int(BuiltInCategory.OST_Rooms)


def get_room_tag_types(document):
    """Lấy danh sách tên hiển thị và dict ánh xạ tên -> ElementId của Room Tag Types."""
    collector = (
        FilteredElementCollector(document)
        .OfClass(FamilySymbol)
        .OfCategory(BuiltInCategory.OST_RoomTags)
    )
    labels = ["None"]
    label_to_id = {"None": ElementId.InvalidElementId}
    entries = []

    for sym in collector:
        try:
            fam_name = sym.Family.Name if sym.Family else ""
            p = sym.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
            type_name = p.AsString() if (p and p.AsString()) else sym.Name
            base_label = "{0} : {1}".format(fam_name, type_name) if fam_name else type_name

            label = base_label
            idx_dup = 2
            while label in label_to_id:
                label = "{0} ({1})".format(base_label, idx_dup)
                idx_dup += 1

            entries.append((label.lower(), label, sym.Id))
        except Exception:
            pass

    entries.sort(key=lambda x: x[0])
    for _, label, eid in entries:
        labels.append(label)
        label_to_id[label] = eid

    return labels, label_to_id


class RoomTagOptionForm(Form):
    def __init__(self, room_count, tag_labels, label_to_id):
        self.Text = "Tùy chọn Tag Linked Room"
        self.label_to_id = label_to_id
        row_h = 38
        top_offset = 44
        form_h = top_offset + len(TAG_ROWS) * row_h + 68
        self.Size = Size(520, form_h)
        self.StartPosition = FormStartPosition.CenterScreen
        self.FormBorderStyle = FormBorderStyle.FixedDialog
        self.MaximizeBox = False
        self.MinimizeBox = False
        self.selected_options = None
        self.combos = {}

        lbl_info = Label()
        lbl_info.Text = "Đã chọn {0} Linked Room. Chọn Type tag (hoặc None để bỏ qua):".format(room_count)
        lbl_info.Location = Point(16, 12)
        lbl_info.Size = Size(480, 22)
        lbl_info.Font = Font(lbl_info.Font, FontStyle.Bold)
        self.Controls.Add(lbl_info)

        for idx, row_name in enumerate(TAG_ROWS):
            y = top_offset + idx * row_h

            lbl = Label()
            lbl.Text = row_name
            lbl.Location = Point(16, y + 5)
            lbl.Size = Size(145, 24)
            self.Controls.Add(lbl)

            cmb = ComboBox()
            cmb.DropDownStyle = ComboBoxStyle.DropDownList
            cmb.Location = Point(168, y + 2)
            cmb.Size = Size(325, 26)
            for lbl_text in tag_labels:
                cmb.Items.Add(str(lbl_text))
            cmb.SelectedIndex = 0
            self.Controls.Add(cmb)
            self.combos[row_name] = cmb

        btn_y = top_offset + len(TAG_ROWS) * row_h + 10

        btn_ok = Button()
        btn_ok.Text = "Tag Room"
        btn_ok.Location = Point(285, btn_y)
        btn_ok.Size = Size(98, 30)
        btn_ok.Click += self._on_ok
        self.Controls.Add(btn_ok)

        btn_cancel = Button()
        btn_cancel.Text = "Hủy"
        btn_cancel.Location = Point(395, btn_y)
        btn_cancel.Size = Size(98, 30)
        btn_cancel.DialogResult = DialogResult.Cancel
        self.Controls.Add(btn_cancel)

        self.AcceptButton = btn_ok
        self.CancelButton = btn_cancel

    def _on_ok(self, sender, args):
        result = {}
        for row_name in TAG_ROWS:
            cmb = self.combos[row_name]
            chosen = cmb.SelectedItem
            eid = self.label_to_id.get(chosen, ElementId.InvalidElementId)
            if eid != ElementId.InvalidElementId:
                result[row_name] = eid
        self.selected_options = result
        self.DialogResult = DialogResult.OK
        self.Close()


def get_linked_room_view_frame(room, link_transform, target_view):
    """Tính tọa độ tham chiếu của Linked Room (đã quy về hệ tọa độ host) theo hệ trục Right / Up của view."""
    right_vec = target_view.RightDirection.Normalize() if target_view.RightDirection else XYZ(1, 0, 0)
    up_vec = target_view.UpDirection.Normalize() if target_view.UpDirection else XYZ(0, 0, 1)

    loc = room.Location
    raw_pt = loc.Point if (isinstance(loc, LocationPoint) and loc.Point) else XYZ.Zero
    base_pt = link_transform.OfPoint(raw_pt)

    bb = room.get_BoundingBox(None)
    if bb and bb.Min and bb.Max:
        local_corners = [
            XYZ(bb.Min.X, bb.Min.Y, bb.Min.Z),
            XYZ(bb.Max.X, bb.Min.Y, bb.Min.Z),
            XYZ(bb.Min.X, bb.Max.Y, bb.Min.Z),
            XYZ(bb.Max.X, bb.Max.Y, bb.Min.Z),
            XYZ(bb.Min.X, bb.Min.Y, bb.Max.Z),
            XYZ(bb.Max.X, bb.Min.Y, bb.Max.Z),
            XYZ(bb.Min.X, bb.Max.Y, bb.Max.Z),
            XYZ(bb.Max.X, bb.Max.Y, bb.Max.Z),
        ]
        corners = [link_transform.OfPoint(c) for c in local_corners]
        u_vals = [c.DotProduct(right_vec) for c in corners]
        v_vals = [c.DotProduct(up_vec) for c in corners]
        u_min, u_max = min(u_vals), max(u_vals)
        v_min, v_max = min(v_vals), max(v_vals)
        u_center = 0.5 * (u_min + u_max)
        v_center = 0.5 * (v_min + v_max)
        if abs(v_center - base_pt.DotProduct(up_vec)) > 15.0:
            v_center = base_pt.DotProduct(up_vec)
    else:
        u_center = base_pt.DotProduct(right_vec)
        v_center = base_pt.DotProduct(up_vec)
        u_min, u_max = u_center - 4.0, u_center + 4.0
        v_min, v_max = v_center - 4.0, v_center + 4.0

    normal = target_view.ViewDirection.Normalize() if target_view.ViewDirection else XYZ(0, 1, 0)
    plane_offset = base_pt.DotProduct(normal)

    def to_xyz(u, v):
        p = right_vec.Multiply(u) + up_vec.Multiply(v)
        d = p.DotProduct(normal)
        return p + normal.Multiply(plane_offset - d)

    return {
        "to_xyz": to_xyz,
        "u_min": u_min,
        "u_max": u_max,
        "u_center": u_center,
        "v_min": v_min,
        "v_max": v_max,
        "v_center": v_center,
    }


def compute_tag_placements(active_rows, frame):
    """
    Trả về dict {row_name: (tag_pt, use_leader, leader_end_pt, leader_elbow_pt)}.
    'Tên phòng' luôn không có leader; các tag còn lại luôn có leader.
    """
    to_xyz = frame["to_xyz"]
    u_min, u_max, u_mid = frame["u_min"], frame["u_max"], frame["u_center"]
    v_min, v_max, v_mid = frame["v_min"], frame["v_max"], frame["v_center"]

    span_u = max(u_max - u_min, 2.0)
    span_v = max(v_max - v_min, 2.0)

    placements = {}

    if "Tên phòng" in active_rows:
        placements["Tên phòng"] = (to_xyz(u_mid, v_mid), False, None, None)

    leader_rows = [r for r in TAG_ROWS if r in active_rows and r != "Tên phòng"]
    if not leader_rows:
        return placements

    v_tag = v_min + 0.14 * span_v
    v_elbow = v_min + 0.34 * span_v
    u_elbow = u_mid + 0.04 * span_u

    n_l = len(leader_rows)
    step_u = min(0.16 * span_u, (0.55 * span_u) / max(n_l, 1))
    start_u = u_mid - 0.5 * (n_l - 1) * step_u

    end_offsets_u = {
        "Trần": -0.18 * span_u,
        "Tường": -0.35 * span_u,
        "Tường eo": -0.25 * span_u,
        "Chân tường": -0.10 * span_u,
        "Sàn": 0.12 * span_u,
    }
    end_offsets_v = {
        "Trần": 0.96 * span_v,
        "Tường": 0.32 * span_v,
        "Tường eo": 0.18 * span_v,
        "Chân tường": 0.04 * span_v,
        "Sàn": 0.02 * span_v,
    }

    for idx, r_name in enumerate(leader_rows):
        u_tag = start_u + idx * step_u
        tag_pt = to_xyz(u_tag, v_tag)

        u_end = u_mid + end_offsets_u.get(r_name, 0.0)
        v_end = v_min + end_offsets_v.get(r_name, 0.03 * span_v)
        end_pt = to_xyz(u_end, v_end)

        elbow_pt = to_xyz(u_elbow, v_elbow)
        placements[r_name] = (tag_pt, True, end_pt, elbow_pt)

    return placements


def configure_leader(tag, use_leader, leader_end_pt, leader_elbow_pt):
    """Bật/tắt leader line: tắt hẳn nếu use_leader=False, bật và cấu hình nếu use_leader=True."""
    if tag is None:
        return

    if not use_leader:
        try:
            tag.HasLeader = False
        except Exception:
            pass
        return

    try:
        tag.HasLeader = True
    except Exception:
        pass

    try:
        tag.LeaderEndCondition = LeaderEndCondition.Free
    except Exception:
        pass

    try:
        refs = tag.GetTaggedLocalElementIds()
        ref_id = refs[0] if refs and len(refs) > 0 else ElementId.InvalidElementId
        if ref_id != ElementId.InvalidElementId:
            if leader_end_pt is not None:
                tag.SetLeaderEnd(ref_id, leader_end_pt)
            if leader_elbow_pt is not None:
                tag.SetLeaderElbow(ref_id, leader_elbow_pt)
    except Exception:
        pass


def place_linked_room_tag(target_view, link_inst, room_elem, tag_type_id, pt, use_leader, leader_end_pt, leader_elbow_pt):
    """Đặt 1 Room Tag cho Room thuộc RevitLinkInstance tại điểm pt trong target_view."""
    link_elem_id = LinkElementId(link_inst.Id, room_elem.Id)
    try:
        tag = IndependentTag.Create(
            doc,
            tag_type_id,
            target_view.Id,
            link_elem_id,
            bool(use_leader),
            TagOrientation.Horizontal,
            pt
        )
        configure_leader(tag, use_leader, leader_end_pt, leader_elbow_pt)
        return tag is not None
    except Exception:
        try:
            uv = UV(pt.X, pt.Y)
            tag = doc.Create.NewRoomTag(link_elem_id, uv, target_view.Id)
            if tag and tag_type_id != ElementId.InvalidElementId:
                tag.ChangeTypeId(tag_type_id)
            configure_leader(tag, use_leader, leader_end_pt, leader_elbow_pt)
            return tag is not None
        except Exception:
            return False


def tag_selected_linked_rooms(target_view, linked_room_items, selected_options):
    if not selected_options:
        return

    with Transaction(doc, "Tag Selected Linked Rooms") as t:
        t.Start()
        for _, sym_id in selected_options.items():
            sym = doc.GetElement(sym_id)
            if isinstance(sym, FamilySymbol) and not sym.IsActive:
                sym.Activate()

        for link_inst, room in linked_room_items:
            if link_inst is None or room is None:
                continue

            loc = room.Location
            if not isinstance(loc, LocationPoint) or loc.Point is None:
                continue

            link_transform = link_inst.GetTotalTransform()
            frame = get_linked_room_view_frame(room, link_transform, target_view)
            placements = compute_tag_placements(selected_options, frame)

            for row_name in TAG_ROWS:
                if row_name not in placements:
                    continue
                sym_id = selected_options[row_name]
                tag_pt, use_leader, leader_end_pt, leader_elbow_pt = placements[row_name]
                if row_name == "Tên phòng":
                    use_leader = False
                    leader_end_pt = None
                    leader_elbow_pt = None
                else:
                    use_leader = True
                place_linked_room_tag(
                    target_view, link_inst, room, sym_id,
                    tag_pt, use_leader, leader_end_pt, leader_elbow_pt
                )

        t.Commit()


def main():
    tag_labels, label_to_id = get_room_tag_types(doc)
    if len(tag_labels) <= 1:
        raise Exception("Dự án hiện tại chưa có Room Tag Family/Type nào.")

    linked_room_filter = LinkedRoomSelectionFilter()

    try:
        refs = uidoc.Selection.PickObjects(
            ObjectType.LinkedElement,
            linked_room_filter,
            "Quét hoặc click chọn Room thuộc file Revit Link (Ctrl: thêm, Shift: bỏ), sau đó bấm Finish"
        )
    except OperationCanceledException:
        return

    linked_room_items = []
    seen = set()
    for r in refs:
        if r is None:
            continue
        link_inst = doc.GetElement(r.ElementId)
        if not isinstance(link_inst, RevitLinkInstance):
            continue
        link_doc = link_inst.GetLinkDocument()
        if link_doc is None:
            continue
        room = link_doc.GetElement(r.LinkedElementId)
        if room is None or room.Category is None:
            continue
        if room.Category.Id.IntegerValue != int(BuiltInCategory.OST_Rooms):
            continue

        key = (link_inst.Id.IntegerValue, room.Id.IntegerValue)
        if key not in seen:
            seen.add(key)
            linked_room_items.append((link_inst, room))

    if not linked_room_items:
        return

    dlg = RoomTagOptionForm(len(linked_room_items), tag_labels, label_to_id)
    if dlg.ShowDialog() == DialogResult.OK and dlg.selected_options:
        tag_selected_linked_rooms(view, linked_room_items, dlg.selected_options)


if __name__ == "__main__":
    main()