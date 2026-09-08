"""
Reference Scale / Rotate Tool for Autodesk Maya

AutoCAD-style reference scale workflow plus vector-based rotation for mesh vertices and edges.

Usage:
  1. In Maya Script Editor, run:
       exec(open(r"C:/Users/atoyr/Documents/Codex/2026-06-06/autodesk-maya-autocad-a-b-a/outputs/reference_scale_rotate_tool.py").read())
  2. Use refScaleTool.show_ui()

Quick command:
  Select vertex A, vertex B, vertex C in order, then run:
       refScaleTool.scale_from_ordered_selection()
       refScaleTool.rotate_from_ordered_selection()
       refScaleTool.scale_and_rotate_from_ordered_selection()

The tool scales the target mesh transform by:
  vertex mode scale ratio = distance(A, C) / distance(A, B)
  edge mode scale ratio = target edge length / source edge length

The tool rotates the target mesh transform around the selected pivot so that:
  vector A->B aligns to vector A->C

Optional normal alignment adds a twist rotation so that:
  the selected A-B normal axis aligns to the selected C normal axis

Default pivot is vertex A, matching the requested reference-scale base point.

Apply Mode controls whether transforms are written to channels or baked into vertex positions.
Affect Mode controls whether vertex-baked operations affect the whole mesh or stored vertices only.
"""

import math
import re

import maya.cmds as cmds
from maya.api import OpenMaya as om


class ReferenceScaleTool(object):
    WINDOW = "referenceScaleToolWindow"
    WINDOW_WIDTH = 460
    WINDOW_HEIGHT = 720

    def __init__(self):
        self.vertex_a = None
        self.vertex_b = None
        self.vertex_c = None
        self.source_edge = None
        self.target_edge = None
        self.target = None
        self.targets = []
        self.reference_mode = "VERTICES"
        self.pivot_mode = "A"
        self.rotate_mode = "KEEP_TWIST"
        self.scale_mode = "UNIFORM"
        self.apply_mode = "TRANSFORM"
        self.affect_mode = "WHOLE"
        self.edge_up_mode = "NORMAL"
        self.source_edge_sign = 1.0
        self.target_edge_sign = 1.0
        self.source_normal_axis = "X"
        self.target_normal_axis = "X"
        self.normal_axes = ("X", "-X", "Y", "-Y")
        self.affected_vertices = []
        self.ordered_vertex_capture = []
        self.ordered_reference_capture = []
        self.selection_job = None

    def show_ui(self):
        if cmds.window(self.WINDOW, exists=True):
            cmds.deleteUI(self.WINDOW)

        cmds.window(
            self.WINDOW,
            title="Reference Scale Rotate Tool",
            sizeable=True,
            widthHeight=(self.WINDOW_WIDTH, self.WINDOW_HEIGHT),
        )
        cmds.scrollLayout(childResizable=True)
        cmds.columnLayout(adjustableColumn=True, rowSpacing=8, columnOffset=("both", 10))

        cmds.frameLayout(label="Reference", collapsable=True, collapse=False, marginWidth=6, marginHeight=6)
        cmds.columnLayout(adjustableColumn=True, rowSpacing=8)

        cmds.radioButtonGrp(
            "refScaleReferenceMode",
            label="Reference",
            labelArray2=("Vertices A/B/C", "Edges"),
            numberOfRadioButtons=2,
            select=1,
            annotation="Choose whether reference values come from three vertices or from source/target edges.",
            changeCommand=self._on_reference_mode_changed,
        )
        cmds.radioButtonGrp(
            "refScaleEdgeUpMode",
            label="Edge Up",
            labelArray2=("Edge Normal", "B/C Up Vertex"),
            numberOfRadioButtons=2,
            select=1,
            enable=False,
            annotation="Edges mode only: choose whether twist is aligned by edge normals or by B/C up vertices.",
            changeCommand=self._on_edge_up_mode_changed,
        )

        cmds.button(
            label="Ordered Selection Set",
            annotation="Set references from selection order: A/B/C, A + two edges, or two edges.",
            command=lambda *_: self.set_reference_from_ordered_selection(),
        )

        self.status_text = cmds.text(label=self._status(), align="left")
        self.reference_fields = {}
        self._build_reference_rows()
        cmds.rowLayout(numberOfColumns=5, columnWidth5=(105, 150, 42, 54, 48), adjustableColumn=2)
        cmds.text(label="All References", align="left")
        cmds.text(label="", align="left")
        cmds.text(label="", align="left")
        cmds.button(label="Select", annotation="Select all stored reference vertices and edges.", command=lambda *_: self.select_all_references())
        cmds.button(label="Clear", annotation="Clear all stored reference vertices and edges.", command=lambda *_: self.clear_all_references())
        cmds.setParent("..")
        cmds.rowLayout(numberOfColumns=2, columnWidth2=(130, 90), adjustableColumn=1)
        cmds.text(label="Edge Direction", align="left")
        cmds.button(label="Flip", annotation="Reverse the Source Edge direction used for edge rotation.", command=lambda *_: self.flip_edge_direction("SOURCE"))
        cmds.setParent("..")
        cmds.setParent("..")
        cmds.setParent("..")

        cmds.frameLayout(label="Preview", collapsable=True, collapse=False, marginWidth=6, marginHeight=6)
        cmds.columnLayout(adjustableColumn=True, rowSpacing=8)
        self.preview_message_text = cmds.text(label="", align="left")
        cmds.button(label="Refresh Preview", annotation="Recalculate preview values after undo or scene changes.", command=lambda *_: self.refresh_preview())
        self.preview_fields = {}
        self._build_preview_rows()
        cmds.setParent("..")
        cmds.setParent("..")

        cmds.frameLayout(label="Target", collapsable=True, collapse=False, marginWidth=6, marginHeight=6)
        cmds.columnLayout(adjustableColumn=True, rowSpacing=8)
        cmds.rowLayout(numberOfColumns=5, columnWidth5=(105, 150, 42, 54, 48), adjustableColumn=2)
        cmds.text(label="Target Meshes", align="left")
        self.target_text = cmds.text(label="Auto: Vertex A", align="left")
        cmds.button(label="Set", annotation="Store selected mesh transforms or component owner meshes as targets.", command=lambda *_: self.set_target_from_selection())
        cmds.button(label="Select", annotation="Select all stored target meshes.", command=lambda *_: self.select_target_meshes())
        cmds.button(label="Clear", annotation="Clear stored target meshes.", command=lambda *_: self.clear_target_meshes())
        cmds.setParent("..")
        cmds.rowLayout(numberOfColumns=5, columnWidth5=(105, 150, 42, 54, 48), adjustableColumn=2)
        cmds.text(label="Affected Vertices", align="left")
        self.affected_text = cmds.text(label=self._affected_status(), align="left")
        cmds.button(label="Set", annotation="Store selected vertices as the affected vertex subset.", command=lambda *_: self.set_affected_vertices_from_selection())
        cmds.button(label="Select", annotation="Select stored affected vertices.", command=lambda *_: self.select_affected_vertices())
        cmds.button(label="Clear", annotation="Clear stored affected vertices.", command=lambda *_: self.clear_affected_vertices())
        cmds.setParent("..")
        cmds.setParent("..")
        cmds.setParent("..")

        cmds.frameLayout(label="Settings", collapsable=True, collapse=False, marginWidth=6, marginHeight=6)
        cmds.columnLayout(adjustableColumn=True, rowSpacing=8)
        cmds.radioButtonGrp(
            "refScalePivotMode",
            label="Pivot",
            labelArray2=("Vertex A", "Per Mesh Pivot"),
            numberOfRadioButtons=2,
            select=1,
            annotation="Choose the transform pivot: stored A vertex or each target mesh pivot.",
            changeCommand=self._on_pivot_changed,
        )
        cmds.radioButtonGrp(
            "refScaleApplyMode",
            label="Apply Mode",
            labelArray2=("Channels", "Move Vertices"),
            numberOfRadioButtons=2,
            select=1,
            annotation="Transform Channels changes object transforms. Move Vertices edits vertex positions directly.",
            changeCommand=self._on_apply_mode_changed,
        )
        cmds.radioButtonGrp(
            "refScaleScaleMode",
            label="Scale Mode",
            labelArray2=("Uniform", "Reference Axis Only"),
            numberOfRadioButtons=2,
            select=1,
            annotation="Uniform scales in all directions. Reference Axis Only scales only along A-B or Source Edge and uses Move Vertices.",
            changeCommand=self._on_scale_mode_changed,
        )
        cmds.radioButtonGrp(
            "refScaleAffectMode",
            label="Affect Mode",
            labelArray2=("Whole Mesh", "Stored Vertices"),
            numberOfRadioButtons=2,
            select=1,
            annotation="Choose whether vertex-baked operations affect the full mesh or only stored affected vertices.",
            changeCommand=self._on_affect_mode_changed,
        )
        cmds.radioButtonGrp(
            "refScaleRotateMode",
            label="Rotate Mode",
            labelArray2=("Keep Twist", "Align Normal"),
            numberOfRadioButtons=2,
            select=1,
            annotation="Keep Twist aligns direction only. Align Normal also aligns selected normal axes.",
            changeCommand=self._on_rotate_mode_changed,
        )
        cmds.rowLayout(numberOfColumns=2, columnWidth2=(145, 145))
        cmds.optionMenu(
            "refScaleSourceNormalAxis",
            label="Source Axis",
            annotation="Choose which source normal axis is aligned in Align Normal mode.",
            changeCommand=self._on_source_normal_axis_changed,
        )
        cmds.menuItem(label="X")
        cmds.menuItem(label="-X")
        cmds.menuItem(label="Y")
        cmds.menuItem(label="-Y")
        cmds.optionMenu(
            "refScaleTargetNormalAxis",
            label="Target Axis",
            annotation="Choose which target normal axis the source axis aligns to.",
            changeCommand=self._on_target_normal_axis_changed,
        )
        cmds.menuItem(label="X")
        cmds.menuItem(label="-X")
        cmds.menuItem(label="Y")
        cmds.menuItem(label="-Y")
        cmds.setParent("..")
        cmds.setParent("..")
        cmds.setParent("..")

        cmds.frameLayout(label="Execute", collapsable=True, collapse=False, marginWidth=6, marginHeight=6)
        cmds.columnLayout(adjustableColumn=True, rowSpacing=8)
        cmds.button(
            label="Scale Target",
            height=34,
            backgroundColor=(0.35, 0.55, 0.35),
            annotation="Scale stored targets using the current reference ratio.",
            command=lambda *_: self.scale_from_stored_vertices(),
        )
        cmds.rowLayout(numberOfColumns=3, columnWidth3=(205, 60, 60), adjustableColumn=1)
        cmds.text(label="Scale From Ordered Selection", align="left")
        cmds.button(label="A,B,C", annotation="Scale using three vertices selected in order.", command=lambda *_: self.scale_from_ordered_selection())
        cmds.button(label="Edges", annotation="Scale using source/target edges selected in order.", command=lambda *_: self.scale_from_ordered_edges())
        cmds.setParent("..")
        cmds.button(
            label="Rotate Target",
            height=34,
            backgroundColor=(0.35, 0.45, 0.60),
            annotation="Rotate stored targets using the current reference direction and normal settings.",
            command=lambda *_: self.rotate_from_stored_vertices(),
        )
        cmds.rowLayout(numberOfColumns=3, columnWidth3=(205, 60, 60), adjustableColumn=1)
        cmds.text(label="Rotate From Ordered Selection", align="left")
        cmds.button(label="A,B,C", annotation="Rotate using three vertices selected in order.", command=lambda *_: self.rotate_from_ordered_selection())
        cmds.button(label="Edges", annotation="Rotate using source/target edges selected in order.", command=lambda *_: self.rotate_from_ordered_edges())
        cmds.setParent("..")
        cmds.separator(height=8, style="in")
        cmds.button(
            label="Scale + Rotate Target",
            height=38,
            backgroundColor=(0.50, 0.42, 0.25),
            annotation="Apply both reference rotation and reference scale to stored targets.",
            command=lambda *_: self.scale_and_rotate_from_stored_vertices(),
        )
        cmds.rowLayout(numberOfColumns=3, columnWidth3=(205, 60, 60), adjustableColumn=1)
        cmds.text(label="Scale + Rotate From Ordered Selection", align="left")
        cmds.button(label="A,B,C", annotation="Scale and rotate using three vertices selected in order.", command=lambda *_: self.scale_and_rotate_from_ordered_selection())
        cmds.button(label="Edges", annotation="Scale and rotate using source/target edges selected in order.", command=lambda *_: self.scale_and_rotate_from_ordered_edges())
        cmds.setParent("..")

        cmds.separator(height=8, style="in")
        cmds.text(
            label="Scale: vertex mode AC / AB, edge mode Target Edge / Source Edge",
            align="left",
        )
        cmds.text(
            label="Rotate: align A-B to A-C, optionally align selected normal axes",
            align="left",
        )
        cmds.setParent("..")
        cmds.setParent("..")

        self.selection_job = cmds.scriptJob(
            event=["SelectionChanged", self._record_ordered_selection],
            parent=self.WINDOW,
        )
        self._record_ordered_selection()
        self._refresh_edge_up_enabled()
        cmds.showWindow(self.WINDOW)
        cmds.window(self.WINDOW, edit=True, widthHeight=(self.WINDOW_WIDTH, self.WINDOW_HEIGHT))

    def set_vertex(self, slot):
        vertex = self._single_selected_vertex()
        if slot == "A":
            self.vertex_a = vertex
            if self.target is None:
                self.target = self._transform_from_component(vertex)
                self.targets = [self.target]
        elif slot == "B":
            self.vertex_b = vertex
        elif slot == "C":
            self.vertex_c = vertex

        self._refresh_ui()

    def set_edge(self, slot):
        edge = self._single_selected_edge()
        if slot == "SOURCE":
            self.source_edge = edge
            if self.target is None:
                self.target = self._transform_from_component(edge)
                self.targets = [self.target]
        elif slot == "TARGET":
            self.target_edge = edge

        self._refresh_ui()

    def set_target_from_selection(self):
        selection = cmds.ls(selection=True, flatten=True, long=True) or []
        if not selection:
            raise RuntimeError("Select one or more mesh transforms or mesh vertices.")

        targets = []
        for item in selection:
            target = self._mesh_transform_from_selection_item(item)
            if target and target not in targets:
                targets.append(target)

        if not targets:
            raise RuntimeError("Selection does not contain any mesh transforms or mesh vertices.")

        self.targets = targets
        self.target = targets[0]

        self._refresh_ui()

    def select_target_meshes(self):
        targets = self._target_list_or_empty()
        if not targets:
            raise RuntimeError("No target meshes are set.")
        cmds.select(targets, replace=True)
        cmds.inViewMessage(amg="Selected target meshes.", pos="topCenter", fade=True)

    def clear_target_meshes(self):
        self.target = None
        self.targets = []
        self._refresh_ui()
        cmds.inViewMessage(amg="Cleared target meshes.", pos="topCenter", fade=True)

    def set_vertices_from_ordered_selection(self):
        self.set_reference_from_ordered_selection()

    def set_reference_from_ordered_selection(self):
        ordered = self._ordered_reference_items()
        vertices = [item for item in ordered if ".vtx[" in item]
        edges = [item for item in ordered if ".e[" in item]

        if len(vertices) == 3 and len(edges) == 0:
            self.vertex_a, self.vertex_b, self.vertex_c = vertices
            if self.target is None:
                self.target = self._transform_from_component(vertices[0])
                self.targets = [self.target]
            self.reference_mode = "VERTICES"
            self._set_reference_mode_ui()
            message = "Set A/B/C from ordered selection."
        elif len(vertices) == 1 and len(edges) == 2:
            self.vertex_a = vertices[0]
            self.source_edge = edges[0]
            self.target_edge = edges[1]
            if self.target is None:
                self.target = self._transform_from_component(edges[0])
                self.targets = [self.target]
            self.reference_mode = "EDGES"
            self._set_reference_mode_ui()
            message = "Set A, Source Edge, and Target Edge from ordered selection."
        elif len(vertices) == 0 and len(edges) == 2:
            self.source_edge = edges[0]
            self.target_edge = edges[1]
            if self.target is None:
                self.target = self._transform_from_component(edges[0])
                self.targets = [self.target]
            self.reference_mode = "EDGES"
            self._set_reference_mode_ui()
            message = "Set Source Edge and Target Edge from ordered selection."
        else:
            raise RuntimeError(
                "Select either 3 vertices, 1 vertex then 2 edges, or 2 edges in order."
            )

        self._refresh_ui()
        cmds.inViewMessage(amg=message, pos="topCenter", fade=True)
        print(message)

    def set_affected_vertices_from_selection(self):
        vertices = self._selected_vertices()
        if not vertices:
            raise RuntimeError("Select one or more mesh vertices to store as affected vertices.")

        self.affected_vertices = vertices
        if self.target is None:
            self.target = self._transform_from_component(vertices[0])
            self.targets = [self.target]
        self._refresh_ui()

        message = "Stored affected vertices: {0}".format(len(self.affected_vertices))
        cmds.inViewMessage(amg=message, pos="topCenter", fade=True)
        print(message)

    def clear_affected_vertices(self):
        self.affected_vertices = []
        self._refresh_ui()
        cmds.inViewMessage(amg="Cleared affected vertices.", pos="topCenter", fade=True)

    def select_affected_vertices(self):
        vertices = [vertex for vertex in self.affected_vertices if cmds.objExists(vertex)]
        if not vertices:
            raise RuntimeError("No affected vertices are stored.")
        cmds.select(vertices, replace=True)
        cmds.inViewMessage(amg="Selected affected vertices.", pos="topCenter", fade=True)

    def clear_all_references(self):
        self.vertex_a = None
        self.vertex_b = None
        self.vertex_c = None
        self.source_edge = None
        self.target_edge = None
        self.ordered_vertex_capture = []
        self.ordered_reference_capture = []
        self._refresh_ui()
        cmds.inViewMessage(amg="Cleared all reference items.", pos="topCenter", fade=True)

    def flip_edge_direction(self, slot):
        if slot == "SOURCE":
            self.source_edge_sign *= -1.0
        elif slot == "TARGET":
            self.target_edge_sign *= -1.0
        else:
            raise RuntimeError("Unknown edge direction slot: {0}".format(slot))
        self._refresh_ui()
        cmds.inViewMessage(amg="Flipped {0} edge direction.".format(slot.lower()), pos="topCenter", fade=True)

    def select_all_references(self):
        items = []
        for key in ("A", "B", "C", "SOURCE_EDGE", "TARGET_EDGE"):
            item = self._reference_item(key)
            if item and cmds.objExists(item) and item not in items:
                items.append(item)

        if not items:
            raise RuntimeError("No reference items are set.")

        cmds.select(items, replace=True)
        cmds.inViewMessage(amg="Selected all reference items.", pos="topCenter", fade=True)

    def refresh_preview(self):
        self._refresh_ui()
        cmds.inViewMessage(amg="Preview refreshed.", pos="topCenter", fade=True)

    def select_reference_item(self, key):
        item = self._reference_item(key)
        if not item:
            raise RuntimeError("No reference item is set for {0}.".format(key))
        if not cmds.objExists(item):
            raise RuntimeError("Reference item no longer exists: {0}".format(item))
        cmds.select(item, replace=True)

    def clear_reference_item(self, key):
        if key == "A":
            self.vertex_a = None
        elif key == "B":
            self.vertex_b = None
        elif key == "C":
            self.vertex_c = None
        elif key == "SOURCE_EDGE":
            self.source_edge = None
        elif key == "TARGET_EDGE":
            self.target_edge = None
        else:
            raise RuntimeError("Unknown reference item: {0}".format(key))
        self._refresh_ui()

    def set_reference_item_from_selection(self, key):
        if key == "A":
            self.set_vertex("A")
        elif key == "B":
            self.set_vertex("B")
        elif key == "C":
            self.set_vertex("C")
        elif key == "SOURCE_EDGE":
            self.set_edge("SOURCE")
        elif key == "TARGET_EDGE":
            self.set_edge("TARGET")
        else:
            raise RuntimeError("Unknown reference item: {0}".format(key))

    def copy_preview_value(self, key):
        try:
            values = self._preview_value_map()
        except Exception as error:
            raise RuntimeError("Could not calculate preview value: {0}".format(error))

        if key not in values:
            raise RuntimeError("Unknown preview value: {0}".format(key))

        value = values[key]
        self._set_clipboard_text(value)
        cmds.inViewMessage(amg="Copied {0}: {1}".format(key, value), pos="topCenter", fade=True)
        print(value)

    def scale_from_stored_vertices(self):
        self._scale(self.vertex_a, self.vertex_b, self.vertex_c, self.target)

    def rotate_from_stored_vertices(self):
        self._rotate(self.vertex_a, self.vertex_b, self.vertex_c, self.target)

    def scale_and_rotate_from_stored_vertices(self):
        self._scale_and_rotate(self.vertex_a, self.vertex_b, self.vertex_c, self.target)

    def scale_from_ordered_selection(self):
        vertices = self._ordered_three_vertices()
        self.vertex_a, self.vertex_b, self.vertex_c = vertices
        if self.target is None:
            self.target = self._transform_from_component(vertices[0])
            self.targets = [self.target]

        self._scale(vertices[0], vertices[1], vertices[2], self.target)
        self._refresh_ui()

    def rotate_from_ordered_selection(self):
        vertices = self._ordered_three_vertices()
        self.vertex_a, self.vertex_b, self.vertex_c = vertices
        if self.target is None:
            self.target = self._transform_from_component(vertices[0])
            self.targets = [self.target]

        self._rotate(vertices[0], vertices[1], vertices[2], self.target)
        self._refresh_ui()

    def scale_and_rotate_from_ordered_selection(self):
        vertices = self._ordered_three_vertices()
        self.vertex_a, self.vertex_b, self.vertex_c = vertices
        if self.target is None:
            self.target = self._transform_from_component(vertices[0])
            self.targets = [self.target]

        self._scale_and_rotate(vertices[0], vertices[1], vertices[2], self.target)
        self._refresh_ui()

    def scale_from_ordered_edges(self):
        self._set_edges_from_ordered_execution()
        self._scale(self.vertex_a, self.vertex_b, self.vertex_c, self.target)
        self._refresh_ui()

    def rotate_from_ordered_edges(self):
        self._set_edges_from_ordered_execution()
        self._rotate(self.vertex_a, self.vertex_b, self.vertex_c, self.target)
        self._refresh_ui()

    def scale_and_rotate_from_ordered_edges(self):
        self._set_edges_from_ordered_execution()
        self._scale_and_rotate(self.vertex_a, self.vertex_b, self.vertex_c, self.target)
        self._refresh_ui()

    def _set_edges_from_ordered_execution(self):
        ordered = self._ordered_reference_items()
        vertices = [item for item in ordered if ".vtx[" in item]
        edges = [item for item in ordered if ".e[" in item]

        if len(vertices) == 1 and len(edges) == 2:
            self.vertex_a = vertices[0]
        elif len(vertices) != 0:
            raise RuntimeError("Edges execution accepts either A + 2 edges or 2 edges.")

        if len(edges) != 2:
            raise RuntimeError("Select Source Edge and Target Edge in order.")

        self.source_edge = edges[0]
        self.target_edge = edges[1]
        if self.target is None:
            self.target = self._transform_from_component(edges[0])
            self.targets = [self.target]

        self.reference_mode = "EDGES"
        self._set_reference_mode_ui()

    def _ordered_three_vertices(self):
        self._record_ordered_selection()
        if len(self.ordered_vertex_capture) == 3:
            return list(self.ordered_vertex_capture)

        previous_track_order = cmds.selectPref(query=True, trackSelectionOrder=True)
        cmds.selectPref(trackSelectionOrder=True)

        try:
            ordered = cmds.ls(orderedSelection=True, flatten=True, long=True) or []
            vertices = [item for item in ordered if ".vtx[" in item]

            if len(vertices) != 3:
                raise RuntimeError(
                    "Select exactly three vertices in order: A, then B, then C. "
                    "For order-independent capture, open this tool first, clear selection, "
                    "then select A, B, and C one by one."
                )
            return vertices
        finally:
            cmds.selectPref(trackSelectionOrder=previous_track_order)

    def _ordered_reference_items(self):
        self._record_ordered_selection()
        if len(self.ordered_reference_capture) in (2, 3):
            return list(self.ordered_reference_capture)

        previous_track_order = cmds.selectPref(query=True, trackSelectionOrder=True)
        cmds.selectPref(trackSelectionOrder=True)

        try:
            ordered = cmds.ls(orderedSelection=True, flatten=True, long=True) or []
            items = [item for item in ordered if ".vtx[" in item or ".e[" in item]
            if len(items) not in (2, 3):
                raise RuntimeError(
                    "Select either 3 vertices, 1 vertex then 2 edges, or 2 edges in order."
                )
            return items
        finally:
            cmds.selectPref(trackSelectionOrder=previous_track_order)

    def _record_ordered_selection(self):
        selection = cmds.ls(selection=True, flatten=True, long=True) or []
        current_vertices = [item for item in selection if ".vtx[" in item]
        current_items = [item for item in selection if ".vtx[" in item or ".e[" in item]
        current_set = set(current_vertices)
        current_item_set = set(current_items)

        self.ordered_vertex_capture = [
            vertex for vertex in self.ordered_vertex_capture
            if vertex in current_set
        ]
        self.ordered_reference_capture = [
            item for item in self.ordered_reference_capture
            if item in current_item_set
        ]

        for vertex in current_vertices:
            if vertex not in self.ordered_vertex_capture:
                self.ordered_vertex_capture.append(vertex)
        for item in current_items:
            if item not in self.ordered_reference_capture:
                self.ordered_reference_capture.append(item)

        if len(self.ordered_vertex_capture) > 3:
            self.ordered_vertex_capture = self.ordered_vertex_capture[-3:]
        if len(self.ordered_reference_capture) > 3:
            self.ordered_reference_capture = self.ordered_reference_capture[-3:]

    def _scale(self, vertex_a, vertex_b, vertex_c, target, open_undo=True, show_message=True, force_pivot_a=False):
        self._validate_reference("scaling")

        targets = self._target_list(target, vertex_a)

        scale_data = self._scale_reference_data(vertex_a, vertex_b, vertex_c)
        pos_a = scale_data["pivot"]
        reference_distance = scale_data["source_length"]
        target_distance = scale_data["target_length"]
        source_axis = scale_data["source_vector"]

        if reference_distance <= 1.0e-8:
            raise RuntimeError("Source reference length is zero or too small.")
        if target_distance <= 1.0e-8:
            raise RuntimeError("Target reference length is zero or too small.")

        ratio = target_distance / reference_distance
        if self.scale_mode == "AXIS_ONLY":
            self.apply_mode = "VERTICES"
        if open_undo:
            cmds.undoInfo(openChunk=True)
        try:
            for target_item in targets:
                pivot = pos_a if force_pivot_a or self.pivot_mode == "A" else self._target_pivot(target_item)
                scale_matrix = self._scale_matrix(ratio)
                if self.scale_mode == "AXIS_ONLY":
                    scale_matrix = self._axis_scale_matrix(ratio, source_axis)
                operation_matrix = (
                    self._translation_matrix(-self._vector_from_position(pivot)) *
                    scale_matrix *
                    self._translation_matrix(self._vector_from_position(pivot))
                )
                if self.apply_mode == "VERTICES" or self.affect_mode == "STORED":
                    self._apply_vertex_matrix(target_item, operation_matrix)
                else:
                    current_matrix = om.MMatrix(cmds.xform(target_item, query=True, worldSpace=True, matrix=True))
                    new_matrix = current_matrix * operation_matrix
                    cmds.xform(target_item, worldSpace=True, matrix=self._matrix_to_list(new_matrix))
        finally:
            if open_undo:
                cmds.undoInfo(closeChunk=True)

        message = (
            "Reference Scale complete: source={0:.6f}, target={1:.6f}, ratio={2:.6f}, targets={3}"
            .format(reference_distance, target_distance, ratio, len(targets))
        )
        if show_message:
            cmds.inViewMessage(amg=message, pos="topCenter", fade=True)
            print(message)
        return ratio

    def _rotate(self, vertex_a, vertex_b, vertex_c, target, open_undo=True, show_message=True, force_pivot_a=False):
        self._validate_reference("rotating")

        targets = self._target_list(target, vertex_a)

        rotate_data = self._rotate_reference_data(vertex_a, vertex_b, vertex_c)
        pos_a = rotate_data["pivot"]
        vector_ab = rotate_data["source_vector"]
        vector_ac = rotate_data["target_vector"]

        if vector_ab.length() <= 1.0e-8:
            raise RuntimeError("Source reference vector is zero or too small.")
        if vector_ac.length() <= 1.0e-8:
            raise RuntimeError("Target reference vector is zero or too small.")

        vector_ab.normalize()
        vector_ac.normalize()
        rotation_matrix, angle, twist_angle = self._rotation_matrix(vertex_b, vertex_c, vector_ab, vector_ac)

        if open_undo:
            cmds.undoInfo(openChunk=True)
        try:
            for target_item in targets:
                current_matrix = om.MMatrix(cmds.xform(target_item, query=True, worldSpace=True, matrix=True))
                pivot_position = pos_a if force_pivot_a or self.pivot_mode == "A" else self._target_pivot(target_item)
                pivot = om.MVector(pivot_position[0], pivot_position[1], pivot_position[2])
                operation_matrix = (
                    self._translation_matrix(-pivot) *
                    rotation_matrix *
                    self._translation_matrix(pivot)
                )
                new_matrix = current_matrix * operation_matrix
                if self.apply_mode == "VERTICES" or self.affect_mode == "STORED":
                    self._apply_vertex_matrix(target_item, operation_matrix)
                else:
                    cmds.xform(target_item, worldSpace=True, matrix=self._matrix_to_list(new_matrix))
        finally:
            if open_undo:
                cmds.undoInfo(closeChunk=True)

        message = (
            "Reference Rotate complete: mode={0}, angle={1:.6f}, twist={2:.6f}, pivot={3}, targets={4}"
            .format(self._rotate_mode_label(), angle, twist_angle, self._pivot_label(force_pivot_a), len(targets))
        )
        if show_message:
            cmds.inViewMessage(amg=message, pos="topCenter", fade=True)
            print(message)
        return angle

    def _scale_and_rotate(self, vertex_a, vertex_b, vertex_c, target):
        self._validate_reference("scaling and rotating")

        targets = self._target_list(target, vertex_a)

        cmds.undoInfo(openChunk=True)
        try:
            angle = self._rotate(
                vertex_a,
                vertex_b,
                vertex_c,
                target,
                open_undo=False,
                show_message=False,
                force_pivot_a=False,
            )
            ratio = self._scale(
                vertex_a,
                vertex_b,
                vertex_c,
                target,
                open_undo=False,
                show_message=False,
                force_pivot_a=False,
            )
        finally:
            cmds.undoInfo(closeChunk=True)

        message = (
            "Reference Scale + Rotate complete: ratio={0:.6f}, angle={1:.6f}, targets={2}"
            .format(ratio, angle, len(targets))
        )
        cmds.inViewMessage(amg=message, pos="topCenter", fade=True)
        print(message)

    def _validate_reference(self, action):
        if self.reference_mode == "EDGES":
            if not self.source_edge or not self.target_edge:
                raise RuntimeError("Set Source Edge and Target Edge before {0}.".format(action))
            if self.pivot_mode == "A" and not self.vertex_a:
                raise RuntimeError("Set pivot vertex A before {0}, or switch Pivot to Per Mesh Pivot.".format(action))
            return

        if not self.vertex_a or not self.vertex_b or not self.vertex_c:
            raise RuntimeError("Set vertices A, B, and C before {0}.".format(action))

    def _has_reference(self):
        if self.reference_mode == "EDGES":
            return bool(self.source_edge and self.target_edge and (self.vertex_a or self.pivot_mode != "A"))
        return bool(self.vertex_a and self.vertex_b and self.vertex_c)

    def _scale_reference_data(self, vertex_a, vertex_b, vertex_c):
        if self.reference_mode == "EDGES":
            return {
                "pivot": self._edge_reference_pivot(),
                "source_length": self._edge_length(self.source_edge),
                "target_length": self._edge_length(self.target_edge),
                "source_vector": self._edge_vector(self.source_edge),
            }

        pos_a = self._world_position(vertex_a)
        pos_b = self._world_position(vertex_b)
        pos_c = self._world_position(vertex_c)
        return {
            "pivot": pos_a,
            "source_length": self._distance(pos_a, pos_b),
            "target_length": self._distance(pos_a, pos_c),
            "source_vector": self._vector_between(pos_a, pos_b),
        }

    def _rotate_reference_data(self, vertex_a, vertex_b, vertex_c):
        if self.reference_mode == "EDGES":
            return {
                "pivot": self._edge_reference_pivot(),
                "source_vector": self._edge_vector(self.source_edge),
                "target_vector": self._edge_vector(self.target_edge),
            }

        pos_a = self._world_position(vertex_a)
        pos_b = self._world_position(vertex_b)
        pos_c = self._world_position(vertex_c)
        return {
            "pivot": pos_a,
            "source_vector": self._vector_between(pos_a, pos_b),
            "target_vector": self._vector_between(pos_a, pos_c),
        }

    def _rotation_matrix(self, vertex_b, vertex_c, vector_ab, vector_ac):
        direction_rotation = vector_ab.rotateTo(vector_ac)
        direction_angle = math.degrees(direction_rotation.asAxisAngle()[1])

        if self.reference_mode == "EDGES":
            if self.rotate_mode == "ALIGN_VERTEX_NORMAL":
                if self.edge_up_mode == "NORMAL":
                    return self._edge_normal_rotation_matrix(vector_ab, vector_ac)
                if self.vertex_b and self.vertex_c:
                    return self._edge_up_vertex_rotation_matrix(vector_ab, vector_ac)
                raise RuntimeError("Set B and C before using B/C Up Vertex edge alignment.")
            if self.edge_up_mode == "UP_VERTEX" and self.vertex_b and self.vertex_c:
                return self._edge_up_vertex_rotation_matrix(vector_ab, vector_ac)

        if self.rotate_mode != "ALIGN_VERTEX_NORMAL":
            return direction_rotation.asMatrix(), direction_angle, 0.0

        source_frame = self._normal_frame(vector_ab, self._vertex_normal(vertex_b), "A-B")
        target_frame = self._normal_frame(vector_ac, self._vertex_normal(vertex_c), "C")
        source_axis = self._axis_from_frame(source_frame, self.source_normal_axis).rotateBy(direction_rotation)
        target_axis = self._axis_from_frame(target_frame, self.target_normal_axis)

        source_projected = self._project_to_plane(source_axis, vector_ac)
        target_projected = self._project_to_plane(target_axis, vector_ac)

        if source_projected.length() <= 1.0e-8:
            raise RuntimeError("Selected source normal axis is parallel to A-C, so normal alignment cannot calculate twist.")
        if target_projected.length() <= 1.0e-8:
            raise RuntimeError("Selected target normal axis is parallel to A-C, so normal alignment cannot calculate twist.")

        source_projected.normalize()
        target_projected.normalize()

        dot_value = max(-1.0, min(1.0, source_projected * target_projected))
        cross_value = source_projected ^ target_projected
        twist_radians = math.atan2(vector_ac * cross_value, dot_value)
        twist_rotation = om.MQuaternion(twist_radians, vector_ac)

        return (
            direction_rotation.asMatrix() * twist_rotation.asMatrix(),
            direction_angle,
            math.degrees(twist_radians),
        )

    def _edge_up_vertex_rotation_matrix(self, source_forward, target_forward):
        source_forward = om.MVector(source_forward)
        target_forward = om.MVector(target_forward)
        source_forward.normalize()
        target_forward.normalize()

        source_mid = self._edge_midpoint(self.source_edge)
        target_mid = self._edge_midpoint(self.target_edge)
        source_up = self._vector_between(source_mid, self._world_position(self.vertex_b))
        target_up = self._vector_between(target_mid, self._world_position(self.vertex_c))

        source_matrix = self._frame_matrix(source_forward, source_up, "Source Edge / B")
        target_matrix = self._frame_matrix(target_forward, target_up, "Target Edge / C")
        return self._frame_rotation_result(source_matrix, target_matrix)

    def _edge_normal_rotation_matrix(self, source_forward, target_forward):
        source_forward = om.MVector(source_forward)
        target_forward = om.MVector(target_forward)
        source_forward.normalize()
        target_forward.normalize()

        direction_rotation = source_forward.rotateTo(target_forward)
        direction_angle = math.degrees(direction_rotation.asAxisAngle()[1])
        source_normal = self._edge_normal(self.source_edge)
        target_normal = self._edge_normal(self.target_edge)

        source_frame = self._normal_frame(source_forward, source_normal, "Source Edge normal")
        target_frame = self._normal_frame(target_forward, target_normal, "Target Edge normal")
        source_axis = self._axis_from_frame(source_frame, self.source_normal_axis).rotateBy(direction_rotation)
        target_axis = self._axis_from_frame(target_frame, self.target_normal_axis)

        source_projected = self._project_to_plane(source_axis, target_forward)
        target_projected = self._project_to_plane(target_axis, target_forward)

        if source_projected.length() <= 1.0e-8:
            raise RuntimeError("Selected source edge normal axis is parallel to target edge, so normal alignment cannot calculate twist.")
        if target_projected.length() <= 1.0e-8:
            raise RuntimeError("Selected target edge normal axis is parallel to target edge, so normal alignment cannot calculate twist.")

        source_projected.normalize()
        target_projected.normalize()

        dot_value = max(-1.0, min(1.0, source_projected * target_projected))
        cross_value = source_projected ^ target_projected
        twist_radians = math.atan2(target_forward * cross_value, dot_value)
        twist_rotation = om.MQuaternion(twist_radians, target_forward)

        return (
            direction_rotation.asMatrix() * twist_rotation.asMatrix(),
            direction_angle,
            math.degrees(twist_radians),
        )

    def _frame_rotation_result(self, source_matrix, target_matrix):
        rotation_matrix = source_matrix.inverse() * target_matrix
        euler = om.MTransformationMatrix(rotation_matrix).rotation()
        angle = math.degrees(math.sqrt(euler.x * euler.x + euler.y * euler.y + euler.z * euler.z))
        return rotation_matrix, angle, 0.0

    def _frame_matrix(self, forward, up, label):
        x_axis = om.MVector(forward)
        x_axis.normalize()

        y_axis = self._project_to_plane(up, x_axis)
        if y_axis.length() <= 1.0e-8:
            raise RuntimeError("{0} up vertex is parallel to its edge, so an up direction cannot be calculated.".format(label))
        y_axis.normalize()

        z_axis = x_axis ^ y_axis
        if z_axis.length() <= 1.0e-8:
            raise RuntimeError("{0} frame could not calculate a Z axis.".format(label))
        z_axis.normalize()

        y_axis = z_axis ^ x_axis
        y_axis.normalize()

        return om.MMatrix((
            x_axis.x, x_axis.y, x_axis.z, 0.0,
            y_axis.x, y_axis.y, y_axis.z, 0.0,
            z_axis.x, z_axis.y, z_axis.z, 0.0,
            0.0, 0.0, 0.0, 1.0,
        ))

    def _normal_frame(self, direction, normal, label):
        direction_axis = om.MVector(direction)
        direction_axis.normalize()

        x_axis = self._project_to_plane(normal, direction_axis)
        if x_axis.length() <= 1.0e-8:
            raise RuntimeError("{0} normal is parallel to its direction, so a normal frame cannot be calculated.".format(label))
        x_axis.normalize()

        z_axis = om.MVector(direction_axis)
        y_axis = z_axis ^ x_axis
        if y_axis.length() <= 1.0e-8:
            raise RuntimeError("{0} normal frame could not calculate a Y axis.".format(label))
        y_axis.normalize()

        return {
            "X": x_axis,
            "Y": y_axis,
            "Z": z_axis,
        }

    def _axis_from_frame(self, frame, axis_name):
        sign = -1.0 if axis_name.startswith("-") else 1.0
        base_axis = axis_name[-1]
        if base_axis not in ("X", "Y"):
            raise RuntimeError("Normal alignment axis must be X, -X, Y, or -Y.")
        return frame[base_axis] * sign

    def _vertex_normal(self, vertex):
        selection = om.MSelectionList()
        selection.add(vertex)
        dag_path, component = selection.getComponent(0)

        if dag_path.node().hasFn(om.MFn.kTransform):
            dag_path.extendToShape()

        vertex_ids = om.MFnSingleIndexedComponent(component).getElements()
        if not vertex_ids:
            raise RuntimeError("Could not read vertex id from: {0}".format(vertex))

        mesh_fn = om.MFnMesh(dag_path)
        normal = om.MVector(mesh_fn.getVertexNormal(vertex_ids[0], True, om.MSpace.kWorld))
        if normal.length() <= 1.0e-8:
            raise RuntimeError("Vertex normal is zero or too small: {0}".format(vertex))
        normal.normalize()
        return normal

    def _project_to_plane(self, vector, plane_normal):
        return vector - (plane_normal * (vector * plane_normal))

    def _pivot_label(self, force_pivot_a=False):
        if force_pivot_a or self.pivot_mode == "A":
            return "Vertex A"
        return "Per Mesh Pivot"

    def _rotate_mode_label(self):
        if self.rotate_mode == "ALIGN_VERTEX_NORMAL":
            return "A-B to A-C + {0} axis to {1} axis".format(
                self.source_normal_axis,
                self.target_normal_axis,
            )
        return "A-B to A-C, keep current twist"

    def _preview_text(self):
        if not self._has_reference():
            return "Preview: set required reference items to calculate transform values."

        try:
            ratio, rotation_xyz, direction_angle, twist_angle = self._preview_transform_values()
        except Exception as error:
            return "Preview: {0}".format(error)

        return (
            "Preview Values\n"
            "Rotate X: {0:.6f}\n"
            "Rotate Y: {1:.6f}\n"
            "Rotate Z: {2:.6f}\n"
            "Scale: {3:.6f}\n"
            "Direction Angle: {4:.6f}\n"
            "Twist: {5:.6f}"
        ).format(
            rotation_xyz[0], rotation_xyz[1], rotation_xyz[2],
            ratio,
            direction_angle, twist_angle,
        )

    def _preview_value_map(self):
        ratio, rotation_xyz, direction_angle, twist_angle = self._preview_transform_values()
        return {
            "rotate_x": "{0:.6f}".format(rotation_xyz[0]),
            "rotate_y": "{0:.6f}".format(rotation_xyz[1]),
            "rotate_z": "{0:.6f}".format(rotation_xyz[2]),
            "scale": "{0:.6f}".format(ratio),
            "direction_angle": "{0:.6f}".format(direction_angle),
            "twist": "{0:.6f}".format(twist_angle),
        }

    def _build_reference_rows(self):
        cmds.columnLayout(adjustableColumn=True, rowSpacing=2)
        self._add_reference_row("A / Pivot", "A")
        self._add_reference_row("B / Source Up", "B")
        self._add_reference_row("C / Target Up", "C")
        self._add_reference_row("Source Edge", "SOURCE_EDGE")
        self._add_reference_row("Target Edge", "TARGET_EDGE")
        cmds.setParent("..")
        self._refresh_reference_fields()

    def _add_reference_row(self, label, key):
        cmds.rowLayout(numberOfColumns=5, columnWidth5=(105, 150, 42, 54, 48), adjustableColumn=2)
        cmds.text(label=label, align="left")
        self.reference_fields[key] = cmds.text(label="-", align="left")
        cmds.button(label="Set", annotation="Store the current selection in this reference slot.", command=lambda *_args, item_key=key: self.set_reference_item_from_selection(item_key))
        cmds.button(label="Select", annotation="Select the stored reference item in this row.", command=lambda *_args, item_key=key: self.select_reference_item(item_key))
        cmds.button(label="Clear", annotation="Clear the stored reference item in this row.", command=lambda *_args, item_key=key: self.clear_reference_item(item_key))
        cmds.setParent("..")

    def _refresh_reference_fields(self):
        if not hasattr(self, "reference_fields"):
            return
        for key, field in self.reference_fields.items():
            if cmds.control(field, exists=True):
                cmds.text(field, edit=True, label=self._short_name(self._reference_item(key)))

    def _reference_item(self, key):
        if key == "A":
            return self.vertex_a
        if key == "B":
            return self.vertex_b
        if key == "C":
            return self.vertex_c
        if key == "SOURCE_EDGE":
            return self.source_edge
        if key == "TARGET_EDGE":
            return self.target_edge
        return None

    def _build_preview_rows(self):
        cmds.columnLayout(adjustableColumn=True, rowSpacing=2)
        self._add_preview_row("Rotate X", "rotate_x")
        self._add_preview_row("Rotate Y", "rotate_y")
        self._add_preview_row("Rotate Z", "rotate_z")
        self._add_preview_row("Scale", "scale")
        self._add_preview_row("Direction Angle", "direction_angle")
        self._add_preview_row("Twist", "twist")
        cmds.setParent("..")
        self._refresh_preview_fields()

    def _add_preview_row(self, label, key):
        cmds.rowLayout(numberOfColumns=3, columnWidth3=(110, 220, 56), adjustableColumn=2)
        cmds.text(label=label, align="left")
        self.preview_fields[key] = cmds.text(label="", align="right")
        cmds.button(label="Copy", annotation="Copy only this numeric preview value to the clipboard.", command=lambda *_args, copy_key=key: self.copy_preview_value(copy_key))
        cmds.setParent("..")

    def _refresh_preview_fields(self):
        if not hasattr(self, "preview_fields"):
            return

        if not self._has_reference():
            if hasattr(self, "preview_message_text") and cmds.control(self.preview_message_text, exists=True):
                cmds.text(self.preview_message_text, edit=True, label="Preview: set required reference items to calculate transform values.")
            for field in self.preview_fields.values():
                if cmds.control(field, exists=True):
                    cmds.text(field, edit=True, label="")
            return

        try:
            values = self._preview_value_map()
            message = ""
        except Exception as error:
            values = {}
            message = "Preview: {0}".format(error)

        if hasattr(self, "preview_message_text") and cmds.control(self.preview_message_text, exists=True):
            cmds.text(self.preview_message_text, edit=True, label=message)

        for key, field in self.preview_fields.items():
            if cmds.control(field, exists=True):
                cmds.text(field, edit=True, label=values.get(key, ""))

    def _preview_transform_values(self):
        scale_data = self._scale_reference_data(self.vertex_a, self.vertex_b, self.vertex_c)
        rotate_data = self._rotate_reference_data(self.vertex_a, self.vertex_b, self.vertex_c)
        vector_ab = rotate_data["source_vector"]
        vector_ac = rotate_data["target_vector"]
        reference_distance = scale_data["source_length"]
        target_distance = scale_data["target_length"]

        if reference_distance <= 1.0e-8:
            raise RuntimeError("Source reference length is zero or too small.")
        if target_distance <= 1.0e-8:
            raise RuntimeError("Target reference length is zero or too small.")

        vector_ab.normalize()
        vector_ac.normalize()
        rotation_matrix, direction_angle, twist_angle = self._rotation_matrix(
            self.vertex_b,
            self.vertex_c,
            vector_ab,
            vector_ac,
        )
        euler = om.MTransformationMatrix(rotation_matrix).rotation()
        rotation_xyz = (
            math.degrees(euler.x),
            math.degrees(euler.y),
            math.degrees(euler.z),
        )

        return target_distance / reference_distance, rotation_xyz, direction_angle, twist_angle

    def _set_clipboard_text(self, text):
        try:
            from PySide2 import QtWidgets
        except ImportError:
            try:
                from PySide6 import QtWidgets
            except ImportError:
                QtWidgets = None

        if QtWidgets:
            app = QtWidgets.QApplication.instance()
            if app:
                app.clipboard().setText(text)
                return

        cmds.warning("Could not access Qt clipboard. Preview was printed to Script Editor.")

    def _on_pivot_changed(self, *_):
        selected = cmds.radioButtonGrp("refScalePivotMode", query=True, select=True)
        self.pivot_mode = "A" if selected == 1 else "TARGET"
        self._refresh_ui()

    def _on_reference_mode_changed(self, *_):
        selected = cmds.radioButtonGrp("refScaleReferenceMode", query=True, select=True)
        self.reference_mode = "VERTICES" if selected == 1 else "EDGES"
        self._refresh_ui()

    def _set_reference_mode_ui(self):
        if cmds.control("refScaleReferenceMode", exists=True):
            cmds.radioButtonGrp(
                "refScaleReferenceMode",
                edit=True,
                select=1 if self.reference_mode == "VERTICES" else 2,
            )

    def _on_rotate_mode_changed(self, *_):
        selected = cmds.radioButtonGrp("refScaleRotateMode", query=True, select=True)
        self.rotate_mode = "KEEP_TWIST" if selected == 1 else "ALIGN_VERTEX_NORMAL"
        self._refresh_ui()

    def _on_apply_mode_changed(self, *_):
        if self.scale_mode == "AXIS_ONLY":
            self.apply_mode = "VERTICES"
            if cmds.control("refScaleApplyMode", exists=True):
                cmds.radioButtonGrp("refScaleApplyMode", edit=True, select=2)
            self._refresh_ui()
            return
        selected = cmds.radioButtonGrp("refScaleApplyMode", query=True, select=True)
        self.apply_mode = "TRANSFORM" if selected == 1 else "VERTICES"
        self._refresh_ui()

    def _on_scale_mode_changed(self, *_):
        selected = cmds.radioButtonGrp("refScaleScaleMode", query=True, select=True)
        self.scale_mode = "UNIFORM" if selected == 1 else "AXIS_ONLY"
        if self.scale_mode == "AXIS_ONLY":
            self.apply_mode = "VERTICES"
            if cmds.control("refScaleApplyMode", exists=True):
                cmds.radioButtonGrp("refScaleApplyMode", edit=True, select=2)
        self._refresh_ui()

    def _on_affect_mode_changed(self, *_):
        selected = cmds.radioButtonGrp("refScaleAffectMode", query=True, select=True)
        self.affect_mode = "WHOLE" if selected == 1 else "STORED"
        if self.affect_mode == "STORED":
            self.apply_mode = "VERTICES"
            if cmds.control("refScaleApplyMode", exists=True):
                cmds.radioButtonGrp("refScaleApplyMode", edit=True, select=2)
        self._refresh_ui()

    def _on_edge_up_mode_changed(self, *_):
        selected = cmds.radioButtonGrp("refScaleEdgeUpMode", query=True, select=True)
        self.edge_up_mode = "NORMAL" if selected == 1 else "UP_VERTEX"
        self._refresh_ui()

    def _on_source_normal_axis_changed(self, *_):
        self.source_normal_axis = cmds.optionMenu("refScaleSourceNormalAxis", query=True, value=True)
        if self.source_normal_axis not in self.normal_axes:
            self.source_normal_axis = "X"
        self._refresh_ui()

    def _on_target_normal_axis_changed(self, *_):
        self.target_normal_axis = cmds.optionMenu("refScaleTargetNormalAxis", query=True, value=True)
        if self.target_normal_axis not in self.normal_axes:
            self.target_normal_axis = "X"
        self._refresh_ui()

    def _refresh_ui(self):
        if hasattr(self, "status_text") and cmds.control(self.status_text, exists=True):
            cmds.text(self.status_text, edit=True, label=self._status())
        self._refresh_reference_fields()
        if hasattr(self, "target_text") and cmds.control(self.target_text, exists=True):
            label = self._target_status()
            cmds.text(self.target_text, edit=True, label=label)
        if hasattr(self, "affected_text") and cmds.control(self.affected_text, exists=True):
            cmds.text(self.affected_text, edit=True, label=self._affected_status())
        self._refresh_scale_mode_ui()
        self._refresh_apply_mode_enabled()
        self._refresh_edge_up_enabled()
        self._refresh_preview_fields()

    def _refresh_scale_mode_ui(self):
        if cmds.control("refScaleScaleMode", exists=True):
            cmds.radioButtonGrp(
                "refScaleScaleMode",
                edit=True,
                select=1 if self.scale_mode == "UNIFORM" else 2,
            )

    def _refresh_apply_mode_enabled(self):
        if not cmds.control("refScaleApplyMode", exists=True):
            return
        if self.scale_mode == "AXIS_ONLY":
            self.apply_mode = "VERTICES"
            cmds.radioButtonGrp("refScaleApplyMode", edit=True, select=2, enable=False)
        elif self.affect_mode == "STORED":
            cmds.radioButtonGrp("refScaleApplyMode", edit=True, select=2, enable=False)
        else:
            cmds.radioButtonGrp("refScaleApplyMode", edit=True, enable=True)

    def _refresh_edge_up_enabled(self):
        if cmds.control("refScaleEdgeUpMode", exists=True):
            cmds.radioButtonGrp("refScaleEdgeUpMode", edit=True, enable=self.reference_mode == "EDGES")

    def _affected_status(self):
        return "Affected Vertices: {0}".format(len(self.affected_vertices))

    def _target_status(self):
        targets = self._target_list_or_empty()
        if not targets:
            return "Auto: Vertex A"
        if len(targets) == 1:
            return "Target: {0}".format(targets[0])
        return "Targets: {0} meshes".format(len(targets))

    def _status(self):
        if self.reference_mode == "EDGES":
            return "Mode: Edges ({0}, Source {1}, Target {2})".format(
                "Edge Normal" if self.edge_up_mode == "NORMAL" else "B/C Up Vertex",
                "normal" if self.source_edge_sign > 0 else "flipped",
                "normal" if self.target_edge_sign > 0 else "flipped",
            )
        return "Mode: {0}".format(
            "Vertices A/B/C"
        )

    def _single_selected_vertex(self):
        vertices = self._selected_vertices()
        if len(vertices) != 1:
            raise RuntimeError("Select exactly one mesh vertex.")
        return vertices[0]

    def _selected_vertices(self):
        selection = cmds.ls(selection=True, flatten=True, long=True) or []
        return [item for item in selection if ".vtx[" in item]

    def _single_selected_edge(self):
        selection = cmds.ls(selection=True, flatten=True, long=True) or []
        edges = [item for item in selection if ".e[" in item]
        if len(edges) != 1:
            raise RuntimeError("Select exactly one mesh edge.")
        return edges[0]

    def _transform_from_component(self, component):
        node = re.split(r"\.(?:vtx|e)\[", component, 1)[0]
        if cmds.nodeType(node) == "mesh":
            parents = cmds.listRelatives(node, parent=True, fullPath=True) or []
            if parents:
                return parents[0]
        return cmds.ls(node, long=True)[0]

    def _mesh_transform_from_selection_item(self, item):
        if ".vtx[" in item or ".e[" in item:
            return self._transform_from_component(item)

        long_item = cmds.ls(item, long=True)
        if not long_item:
            return None
        item = long_item[0]

        if cmds.nodeType(item) == "mesh":
            parents = cmds.listRelatives(item, parent=True, fullPath=True) or []
            return parents[0] if parents else item

        shapes = cmds.listRelatives(item, shapes=True, fullPath=True) or []
        mesh_shapes = [shape for shape in shapes if cmds.nodeType(shape) == "mesh"]
        if mesh_shapes:
            return item

        return None

    def _target_list(self, target, vertex_a):
        targets = []
        if self.targets:
            targets = list(self.targets)
        elif target:
            targets = [target]
        else:
            targets = [self._transform_from_component(vertex_a)]

        existing = []
        for item in targets:
            if not cmds.objExists(item):
                continue
            long_item = cmds.ls(item, long=True)[0]
            if long_item not in existing:
                existing.append(long_item)

        if not existing:
            raise RuntimeError("No valid target mesh exists.")
        return existing

    def _target_list_or_empty(self):
        targets = []
        for item in self.targets or ([self.target] if self.target else []):
            if item and cmds.objExists(item):
                long_item = cmds.ls(item, long=True)[0]
                if long_item not in targets:
                    targets.append(long_item)
        return targets

    def _world_position(self, vertex):
        return cmds.pointPosition(vertex, world=True)

    def _target_pivot(self, target):
        return cmds.xform(target, query=True, worldSpace=True, rotatePivot=True)

    def _edge_vertices(self, edge):
        converted = cmds.polyListComponentConversion(edge, fromEdge=True, toVertex=True)
        vertices = cmds.ls(converted, flatten=True, long=True) or []
        if len(vertices) != 2:
            raise RuntimeError("Could not resolve exactly two vertices from edge: {0}".format(edge))
        return vertices

    def _edge_positions(self, edge):
        vertices = self._edge_vertices(edge)
        return self._world_position(vertices[0]), self._world_position(vertices[1])

    def _edge_vector(self, edge):
        pos_1, pos_2 = self._edge_positions(edge)
        sign = self.source_edge_sign if edge == self.source_edge else self.target_edge_sign
        return self._vector_between(pos_1, pos_2) * sign

    def _edge_length(self, edge):
        return self._edge_vector(edge).length()

    def _edge_normal(self, edge):
        dag_path, edge_id = self._edge_dag_and_id(edge)
        mesh_fn = om.MFnMesh(dag_path)
        normal = om.MVector()

        edge_iter = om.MItMeshEdge(dag_path)
        edge_iter.setIndex(edge_id)
        connected_faces = edge_iter.getConnectedFaces()
        for face_id in connected_faces:
            normal += om.MVector(mesh_fn.getPolygonNormal(face_id, om.MSpace.kWorld))

        if normal.length() <= 1.0e-8:
            vertex_ids = mesh_fn.getEdgeVertices(edge_id)
            for vertex_id in vertex_ids:
                normal += om.MVector(mesh_fn.getVertexNormal(vertex_id, True, om.MSpace.kWorld))

        if normal.length() <= 1.0e-8:
            raise RuntimeError("Could not calculate edge normal: {0}".format(edge))

        normal.normalize()
        return normal

    def _edge_dag_and_id(self, edge):
        selection = om.MSelectionList()
        selection.add(edge)
        dag_path, component = selection.getComponent(0)

        if dag_path.node().hasFn(om.MFn.kTransform):
            dag_path.extendToShape()

        edge_ids = om.MFnSingleIndexedComponent(component).getElements()
        if not edge_ids:
            raise RuntimeError("Could not read edge id from: {0}".format(edge))
        return dag_path, edge_ids[0]

    def _edge_midpoint(self, edge):
        pos_1, pos_2 = self._edge_positions(edge)
        return (
            (pos_1[0] + pos_2[0]) * 0.5,
            (pos_1[1] + pos_2[1]) * 0.5,
            (pos_1[2] + pos_2[2]) * 0.5,
        )

    def _edge_reference_pivot(self):
        if self.vertex_a:
            return self._world_position(self.vertex_a)
        if self.pivot_mode != "A":
            return self._edge_midpoint(self.source_edge)
        raise RuntimeError("Set pivot vertex A, or switch Pivot to Per Mesh Pivot.")

    def _distance(self, p1, p2):
        return math.sqrt(
            (p2[0] - p1[0]) ** 2 +
            (p2[1] - p1[1]) ** 2 +
            (p2[2] - p1[2]) ** 2
        )

    def _vector_between(self, p1, p2):
        return om.MVector(p2[0] - p1[0], p2[1] - p1[1], p2[2] - p1[2])

    def _translation_matrix(self, vector):
        return om.MMatrix((
            1.0, 0.0, 0.0, 0.0,
            0.0, 1.0, 0.0, 0.0,
            0.0, 0.0, 1.0, 0.0,
            vector.x, vector.y, vector.z, 1.0,
        ))

    def _scale_matrix(self, ratio):
        return om.MMatrix((
            ratio, 0.0, 0.0, 0.0,
            0.0, ratio, 0.0, 0.0,
            0.0, 0.0, ratio, 0.0,
            0.0, 0.0, 0.0, 1.0,
        ))

    def _axis_scale_matrix(self, ratio, axis):
        axis = om.MVector(axis)
        if axis.length() <= 1.0e-8:
            raise RuntimeError("Reference scale axis is zero or too small.")
        axis.normalize()
        x, y, z = axis.x, axis.y, axis.z
        amount = ratio - 1.0
        return om.MMatrix((
            1.0 + amount * x * x, amount * x * y, amount * x * z, 0.0,
            amount * y * x, 1.0 + amount * y * y, amount * y * z, 0.0,
            amount * z * x, amount * z * y, 1.0 + amount * z * z, 0.0,
            0.0, 0.0, 0.0, 1.0,
        ))

    def _vector_from_position(self, position):
        return om.MVector(position[0], position[1], position[2])

    def _apply_vertex_matrix(self, target, matrix):
        self._warn_vertex_bake_risk(target)
        for vertex in self._vertices_to_affect(target):
            position = cmds.pointPosition(vertex, world=True)
            point = om.MPoint(position[0], position[1], position[2]) * matrix
            cmds.xform(vertex, worldSpace=True, translation=(point.x, point.y, point.z))

    def _warn_vertex_bake_risk(self, target):
        history = cmds.listHistory(target, pruneDagObjects=True) or []
        risky_types = {
            "skinCluster",
            "blendShape",
            "cluster",
            "ffd",
            "wire",
            "wrap",
            "tweak",
        }
        risky_nodes = [
            node for node in history
            if cmds.nodeType(node) in risky_types or cmds.nodeType(node).startswith("poly")
        ]
        if risky_nodes:
            cmds.warning(
                "Move Vertices is editing vertex positions on {0}. History/deformer nodes may affect the result: {1}"
                .format(target, ", ".join(risky_nodes[:8]))
            )

    def _vertices_to_affect(self, target):
        if self.affect_mode == "STORED":
            vertices = self._affected_vertices_for_target(target)
            if not vertices:
                raise RuntimeError("Affect Mode is Stored Vertices, but no affected vertices are stored for the target.")
            return vertices
        return self._target_vertices(target)

    def _affected_vertices_for_target(self, target):
        target_long = cmds.ls(target, long=True)[0]
        vertices = []
        for vertex in self.affected_vertices:
            if not cmds.objExists(vertex):
                continue
            if self._transform_from_component(vertex) == target_long:
                vertices.append(vertex)
        return vertices

    def _target_vertices(self, target):
        vertex_count = cmds.polyEvaluate(target, vertex=True)
        if vertex_count is None:
            raise RuntimeError("Target mesh has no vertices: {0}".format(target))
        return ["{0}.vtx[{1}]".format(target, index) for index in range(vertex_count)]

    def _matrix_to_list(self, matrix):
        return [
            matrix.getElement(0, 0), matrix.getElement(0, 1), matrix.getElement(0, 2), matrix.getElement(0, 3),
            matrix.getElement(1, 0), matrix.getElement(1, 1), matrix.getElement(1, 2), matrix.getElement(1, 3),
            matrix.getElement(2, 0), matrix.getElement(2, 1), matrix.getElement(2, 2), matrix.getElement(2, 3),
            matrix.getElement(3, 0), matrix.getElement(3, 1), matrix.getElement(3, 2), matrix.getElement(3, 3),
        ]

    def _short_name(self, item):
        if not item:
            return "-"
        item = item.split("|")[-1]
        return re.sub(r"Shape(\.vtx)", r"\1", item)


refScaleTool = ReferenceScaleTool()
refScaleTool.show_ui()
