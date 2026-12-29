"""Bounded, read-only mesh diagnostics returned with execute results (no Blender needed)."""
import itertools
import json
import math
import unittest
from pathlib import Path
from unittest import mock

from blendrelay_blender import mesh_diagnostics as md

CUBE_VERTICES = [(-1, -1, -1), (1, -1, -1), (1, 1, -1), (-1, 1, -1), (-1, -1, 1), (1, -1, 1), (1, 1, 1), (-1, 1, 1)]
CUBE_FACES = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (2, 3, 7, 6), (0, 4, 7, 3), (1, 2, 6, 5)]  # Outward.


def arrays(vertices, faces):
    """(co, loop_vertices, loop_edges, loop_starts, loop_totals, areas) as foreach_get would fill them."""
    edges, loop_vertices, loop_edges, starts, totals, areas = {}, [], [], [], [], []
    for face in faces:
        starts.append(len(loop_vertices))
        totals.append(len(face))
        normal = [0.0, 0.0, 0.0]
        for a, b in zip(face, face[1:] + face[:1]):
            loop_vertices.append(a)
            loop_edges.append(edges.setdefault(tuple(sorted((a, b))), len(edges)))
            p, q = vertices[a], vertices[b]
            normal[0] += (p[1] - q[1]) * (p[2] + q[2])
            normal[1] += (p[2] - q[2]) * (p[0] + q[0])
            normal[2] += (p[0] - q[0]) * (p[1] + q[1])
        areas.append(math.sqrt(sum(n * n for n in normal)) / 2)
    co = [float(c) for vertex in vertices for c in vertex]
    return co, loop_vertices, loop_edges, starts, totals, areas


class Collection:
    def __init__(self, length, values, log):
        self.length, self.values, self.log = length, values, log

    def __len__(self):
        return self.length

    def foreach_get(self, attribute, buffer):
        self.log.append(attribute)
        for index, value in enumerate(self.values[attribute]):
            buffer[index] = value

    def foreach_set(self, *_):
        raise AssertionError('diagnostics must never write mesh data')


class Mesh:
    def __init__(self, vertices, faces, editing=False):
        co, lv, le, starts, totals, areas = arrays(vertices, list(faces))
        self.log, self.is_editmode = [], editing
        self.vertices = Collection(len(vertices), {'co': co}, self.log)
        self.loops = Collection(len(lv), {'vertex_index': lv, 'edge_index': le}, self.log)
        self.polygons = Collection(len(starts), {'loop_start': starts, 'loop_total': totals, 'area': areas}, self.log)

    def as_pointer(self):
        return id(self)


class Matrix:
    def __init__(self, sign=1):
        self.sign = sign

    def to_3x3(self):
        return self

    def determinant(self):
        return self.sign


class Obj:
    def __init__(self, name, data, kind='MESH', scale=(1, 1, 1), sign=1):
        self.name, self.data, self.type, self.scale, self.matrix_world = name, data, kind, scale, Matrix(sign)


def cube(name, flipped=False, **kwargs):
    faces = [tuple(reversed(face)) for face in CUBE_FACES] if flipped else CUBE_FACES
    return Obj(name, Mesh(CUBE_VERTICES, faces), **kwargs)


def run(objects, **kwargs):
    table = {obj.name: obj for obj in objects}
    return md.diagnose([obj.name for obj in objects], lookup=table.get, **kwargs)


class Analyse(unittest.TestCase):
    def test_closed_outward_cube_is_clean(self):
        self.assertEqual(md.analyse(*arrays(CUBE_VERTICES, CUBE_FACES)), {})

    def test_inside_out_shell_and_mirrored_objects(self):
        flipped = [tuple(reversed(face)) for face in CUBE_FACES]
        self.assertEqual(md.analyse(*arrays(CUBE_VERTICES, flipped)), {'inside_out': 1})
        # A negative scale flips the shell back: the world-space result is what counts.
        self.assertEqual(md.analyse(*arrays(CUBE_VERTICES, flipped), mirrored=True), {})
        self.assertEqual(md.analyse(*arrays(CUBE_VERTICES, CUBE_FACES), mirrored=True), {'inside_out': 1})

    def test_open_shell_and_plane(self):
        self.assertEqual(md.analyse(*arrays(CUBE_VERTICES, CUBE_FACES[:1] + CUBE_FACES[2:])), {'open_edges': 4})
        self.assertEqual(md.analyse(*arrays(CUBE_VERTICES[:4], [(0, 1, 2, 3)])), {'open_edges': 4})

    def test_duplicates_loose_degenerate_and_non_manifold(self):
        vertices = CUBE_VERTICES + [(-1, -1, -1)]
        self.assertEqual(md.analyse(*arrays(vertices, CUBE_FACES)), {'overlapping_vertices': 1, 'loose_vertices': 1})
        line = [(0, 0, 0), (1, 0, 0), (2, 0, 0)]
        self.assertEqual(md.analyse(*arrays(line, [(0, 1, 2)]))['zero_area_faces'], 1)
        fin = CUBE_VERTICES + [(0, -2, 0)]
        found = md.analyse(*arrays(fin, CUBE_FACES + [(0, 1, 8)]))
        self.assertEqual(found['non_manifold_edges'], 1)
        self.assertNotIn('inside_out', found, 'orientation is only judged on closed manifold shells')

    def test_empty_nonfinite_and_faceless(self):
        self.assertEqual(md.analyse([], [], [], [], [], []), {'empty_mesh': 1})
        self.assertEqual(md.analyse(*arrays([(0, 0, float('nan'))] + CUBE_VERTICES[1:], CUBE_FACES)),
                         {'nonfinite_geometry': 1})
        self.assertEqual(md.analyse([0.0, 0, 0, 1, 0, 0], [], [], [], [], []), {'no_faces': 2})


class Diagnose(unittest.TestCase):
    def test_only_meshes_among_the_names_are_read(self):
        self.assertIsNone(md.diagnose(['Missing'], lookup={}.get))
        self.assertIsNone(run([Obj('Lamp', None, kind='LIGHT'), Obj('Empty', None, kind='EMPTY')]))
        report = run([cube('Box'), Obj('Lamp', None, kind='LIGHT')])
        self.assertEqual((report['checked'], report['complete'], report['issues']), (1, True, []))
        self.assertNotIn('hints', report)
        self.assertIn('modifiers not evaluated', report['scope'])

    def test_issues_are_named_with_hints_and_nothing_is_written(self):
        box = cube('Box', flipped=True)
        report = run([box, cube('Flat', scale=(1, 0, 1))])
        self.assertEqual(report['issues'], [{'object': 'Box', 'code': 'inside_out', 'count': 1},
                                            {'object': 'Flat', 'code': 'zero_scale', 'count': 1}])
        self.assertEqual(set(report['hints']), {'inside_out', 'zero_scale'})
        self.assertEqual(sorted(set(box.data.log)), ['area', 'co', 'edge_index', 'loop_start', 'loop_total', 'vertex_index'])

    def test_object_cap_is_reported_incomplete(self):
        report = run([cube(f'Part {i}') for i in range(md.MAX_OBJECTS + 3)])
        self.assertEqual(report['checked'], md.MAX_OBJECTS)
        self.assertFalse(report['complete'])
        self.assertEqual((report['skipped_count'], report['skipped_reason']), (3, ['object limit']))
        self.assertLessEqual(len(report['skipped']), md.MAX_SKIPPED)

    def test_element_budget_skips_large_meshes_and_keeps_going(self):
        big = cube('Big')
        with mock.patch.object(md, 'MAX_ELEMENTS', 40):  # A cube is 8 vertices + 24 corners.
            report = run([cube('Small'), big, cube('Also small')])
        self.assertEqual(report['skipped'], ['Big', 'Also small'])
        self.assertEqual((report['checked'], report['complete'], report['skipped_reason']), (1, False, ['size limit']))
        self.assertEqual(big.data.log, [], 'a mesh over budget is not read at all')

    def test_time_cap_stops_between_objects(self):
        ticks = itertools.count(0, md.MAX_SECONDS * .6)
        report = run([cube(f'Part {i}') for i in range(5)], clock=lambda: next(ticks))
        self.assertLess(report['checked'], 5)
        self.assertEqual(report['skipped_reason'], ['time limit'])
        self.assertFalse(report['complete'])

    def test_linked_copies_are_read_once_and_edit_mode_is_skipped(self):
        source = cube('Spoke')
        copies = [Obj(f'Spoke {i}', source.data) for i in range(4)]
        report = run([source] + copies)
        self.assertEqual(report['checked'], 5)
        self.assertEqual(source.data.log.count('co'), 1)
        editing = Obj('Editing', Mesh(CUBE_VERTICES, CUBE_FACES, editing=True))
        report = run([editing])
        self.assertEqual((report['checked'], report['skipped'], report['skipped_reason']), (0, ['Editing'], ['edit mode']))
        self.assertEqual(editing.data.log, [])

    def test_linked_copies_can_have_opposite_handedness(self):
        source = cube('Original')
        report = run([source, Obj('Mirror', source.data, sign=-1)])
        self.assertEqual(report['issues'], [{'object': 'Mirror', 'code': 'inside_out', 'count': 1}])

    def test_cut_short_name_list_is_never_called_complete(self):
        report = run([cube('Box')], truncated=True)
        self.assertFalse(report['complete'])
        self.assertIn('validate_mesh_selection', report['note'])

    def test_report_stays_compact(self):
        objects = [cube(f'A rather long generated part name {i}', flipped=True, scale=(0, 1, 1))
                   for i in range(md.MAX_OBJECTS + 8)]
        report = run(objects, truncated=True)
        self.assertEqual(len(report['issues']), md.MAX_ISSUES)
        self.assertGreater(report['omitted_issues'], 0)
        self.assertLess(len(json.dumps(report)), 1800, len(json.dumps(report)))

    def test_source_has_no_scene_scan_evaluation_or_writes(self):
        source = (Path(md.__file__)).read_text(encoding='utf-8')
        for forbidden in ('evaluated_depsgraph_get', 'view_layer.update', 'foreach_set', 'scene.objects',
                          'bpy.data.objects:', 'bpy.ops', 'to_mesh('):
            self.assertNotIn(forbidden, source, forbidden)
        general = (Path(md.__file__).parent / 'general.py').read_text(encoding='utf-8')
        self.assertIn('_mesh_report(_evidence(', general)
        self.assertEqual(general.count('_mesh_report('), 3)  # Defined once, used on success and failure.


if __name__ == '__main__':
    unittest.main()
