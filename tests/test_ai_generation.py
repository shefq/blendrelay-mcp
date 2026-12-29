"""Intent-first routing, task-specific guidance and the compact target region (no Blender needed)."""
import math
import re
import unittest
from pathlib import Path

from blendrelay_blender import workflow as w

README_LAMP = ('Create a studio product shot of a sculptural desk lamp. Give it a deep teal enamel\n'
               'shade, brushed brass hinges, an ivory ceramic base and a warm diffuser. Stage it on a\n'
               'charcoal plinth with soft lighting and a three-quarter camera. Keep the parts separately\n'
               'editable in Blender.')
EVERY_RECIPE = ('br.blob(', 'br.skin_body(', 'br.fuse(', 'br.paint(', 'br.natural_material(', 'br.surface_at(', 'br.tree(',
                'br.bush(', 'br.rock(', 'br.terrain(', 'br.height_at(', 'br.grass(', 'br.scatter(', 'br.forest(', 'br.eyes(',
                'br.mouth(', 'br.line_on(', 'br.spikes(', 'br.daylight(', 'br.check(', 'br.sculpt(', 'br.tint(', 'br.quads(',
                'br.unwrap(', 'br.rig(', 'look="around"', 'look_only', 'progress.problems', "kind='pine'", 'peaks=[', 'lake=(')
CREATION_ONLY = ('br.blob(', 'br.skin_body(', 'br.fuse(', 'br.tree(', 'br.forest(', 'br.terrain(', 'br.rock(', 'br.eyes(')


def prompt_text(prompt, requested='AUTO', selected=False, mode='OBJECT', default_cube_only=False):
    """The add-on's production composition, as start_agent builds it (without the context block)."""
    description = w.task(prompt, requested, selected, mode, default_cube_only)
    category = description['category']
    return description, (w.instructions(category, 'a' * 32, None if mode == 'OBJECT' else mode, True, selected, autonomous=True)
                         + w.guidance(description, prompt) + w.rough_first_rule(category))


class RoutingTable(unittest.TestCase):
    def test_readme_lamp_is_a_product_creation_with_lighting_as_secondary(self):
        description, text = prompt_text(README_LAMP)
        self.assertEqual(description['category'], 'CREATE')
        self.assertIn('product', description['subjects'])
        for item in ('materials', 'lighting', 'camera', 'separate_parts'):
            self.assertIn(item, description['secondary'])
        self.assertIn('PRODUCT:', text)
        self.assertIn('separate named object', text)
        self.assertIn('ROUGH VERSION FIRST', text)
        self.assertTrue(description['expects_change'])

    def test_sports_car_with_studio_lighting(self):
        description, text = prompt_text('Create a sports car with studio lighting')
        self.assertEqual(description['category'], 'CREATE')
        self.assertEqual(description['subjects'], ['vehicle'])
        self.assertIn('lighting', description['secondary'])
        self.assertIn('VEHICLE:', text)

    def test_selected_chair_taller_is_a_measurable_edit(self):
        description, text = prompt_text('Make the selected chair 15% taller', selected=True)
        self.assertEqual(description['category'], 'EDIT')
        self.assertEqual(description['measurable']['axes'], 'z')
        self.assertAlmostEqual(description['measurable']['factor'], 1.15)
        self.assertEqual(description['check'], 'transform')
        self.assertNotIn('ROUGH VERSION FIRST', text)
        self.assertIn('no rebuild', text)

    def test_bevel_on_selected_edges_in_edit_mode(self):
        description, text = prompt_text('Add a bevel to the selected edges', selected=True, mode='EDIT_MESH')
        self.assertEqual(description['category'], 'EDIT')
        self.assertEqual(description['scope'], 'edit_mode')
        self.assertEqual(description['check'], 'topology')
        self.assertNotIn('ROUGH VERSION FIRST', text)
        self.assertIn('unrelated geometry stays', text)

    def test_inspect_is_read_only(self):
        description, text = prompt_text('Inspect the scene', selected=True)
        self.assertEqual(description['category'], 'INSPECT')
        self.assertFalse(description['expects_change'])
        self.assertIn('read-only', text)
        for absent in ('ROUGH VERSION FIRST', 'Apply corrections', 'TASK FOCUS', 'br.'):
            self.assertNotIn(absent, text)
        for question in ('What is the height of the selected chair?', 'How many objects are in the scene',
                         'Show me the materials', 'List all lights'):
            self.assertEqual(w.choose('AUTO', question, True), 'INSPECT', question)

    def test_a_change_anywhere_is_not_read_only(self):
        for prompt in ('Inspect the scene and fix the floating parts',
                       'FINAL VISUAL AUDIT AND REPAIR. Original user goal: a lamp. Use BlendRelay to make every useful correction.',
                       'VISUAL AUDIT & REPAIR PASS:\nUser goal: x\nWrite and execute targeted Python code to fix all issues'):
            description = w.task(prompt)
            self.assertFalse(description['read_only'], prompt)
            self.assertTrue(description['expects_change'], prompt)

    def test_recolor_selected_tree_is_a_material_edit_without_creation_recipes(self):
        description, text = prompt_text('Recolor the selected tree', selected=True)
        self.assertEqual(description['category'], 'SHADING')
        self.assertEqual(description['check'], 'material')
        for absent in CREATION_ONLY + ('ROUGH VERSION FIRST', 'ORGANIC FORMS'):
            self.assertNotIn(absent, text)
        self.assertIn('br.natural_material(', text)

    def test_animate_selected_fox_does_not_recreate_it(self):
        description, text = prompt_text('Animate the selected fox', selected=True)
        self.assertEqual(description['category'], 'ANIMATION')
        for absent in CREATION_ONLY + ('ROUGH VERSION FIRST', 'br.natural_material('):
            self.assertNotIn(absent, text)
        self.assertIn('br.rig(', text)
        self.assertIn('restore the current frame', text)

    def test_fox_on_mossy_rock_keeps_body_detail_and_rock_guidance_only(self):
        description, text = prompt_text('Create a cute fox sitting on a mossy rock.')
        self.assertEqual(description['category'], 'CREATE')
        for present in ('br.blob(', 'br.skin_body(', 'br.fuse(', 'br.eyes(', 'br.spikes(', 'br.rock(', 'br.natural_material(',
                        'br.check(', 'look="around"'):
            self.assertIn(present, text)
        for absent in ('br.forest(', 'lake=(', 'br.terrain(', 'br.tree(', 'br.grass(', 'br.rig('):
            self.assertNotIn(absent, text)

    def test_oak_trees_behind_the_house(self):
        description, text = prompt_text('Add three oak trees behind the house')
        self.assertEqual(description['category'], 'CREATE')
        self.assertEqual(description['subjects'], ['trees'])
        self.assertEqual(description['context_subjects'], ['building'])
        self.assertIn('br.tree(', text)
        for absent in ('br.blob(', 'br.eyes(', 'br.fuse(', 'br.rig(', 'BUILDING:', 'br.forest('):
            self.assertNotIn(absent, text)
        self.assertIn('br.forest(', prompt_text('Add a forest of pine trees behind the house')[1])

    def test_specialized_routing_is_preserved(self):
        self.assertEqual(w.choose('AUTO', 'Rig this selected character', True), 'RIGGING')
        self.assertEqual(w.choose('AUTO', 'Add cloth simulation', False), 'SIMULATION')
        self.assertEqual(w.choose('AUTO', 'Bevel these edges', True), 'EDIT')
        self.assertEqual(w.choose('AUTO', 'Create a complete character', True), 'CREATE')
        self.assertEqual(w.choose('AUTO', 'Add a camera looking at the table'), 'RENDERING')
        self.assertEqual(w.choose('AUTO', 'Change the color of the selected chair to red', True), 'SHADING')
        self.assertEqual(w.choose('AUTO', 'Create geometry nodes that scatter cubes'), 'NODES')

    def test_explicit_workflow_overrides_win(self):
        self.assertEqual(w.choose('EDIT', 'Create a forest with a lake'), 'EDIT')
        self.assertEqual(w.choose('BUILD', 'Recolor the selected tree', True), 'BUILD')
        self.assertEqual(w.choose('SHADING', 'Build a car'), 'SHADING')
        description, text = prompt_text('Create a forest with a lake', requested='EDIT')
        self.assertTrue(description['explicit'])
        self.assertNotIn('ROUGH VERSION FIRST', text)
        self.assertIn('ROUGH VERSION FIRST', prompt_text('Inspect the scene', requested='BUILD')[1])

    def test_explicit_workflow_keeps_the_guidance_the_request_needs(self):
        # The category is the user's, but a forest still needs tree and terrain recipes,
        # and a recolor on Full Creation needs the material helpers, not tree building.
        description, text = prompt_text('Create a forest with a lake', requested='EDIT')
        self.assertEqual(description['category'], 'EDIT')
        for marker in ('br.tree(', 'br.forest(', 'br.terrain(', 'lake=('):
            self.assertIn(marker, text)
        description, text = prompt_text('Recolor the selected tree', requested='BUILD', selected=True)
        self.assertEqual(description['category'], 'BUILD')
        self.assertIn('trees', description['subjects'])
        self.assertIn('br.natural_material(', text)
        for marker in ('br.tree(', 'br.forest('):
            self.assertNotIn(marker, text)

    def test_default_cube_alone_is_not_an_edit_target(self):
        self.assertEqual(w.choose('AUTO', 'a wooden stool', True), 'EDIT')
        self.assertEqual(w.task('a wooden stool', 'AUTO', True, 'OBJECT', default_cube_only=True)['category'], 'CREATE')
        # A request that refers to the selection still edits it.
        self.assertEqual(w.task('this but blue and taller', 'AUTO', True, 'OBJECT', default_cube_only=True)['category'], 'EDIT')
        self.assertEqual(w.task('Make a wooden stool', 'AUTO', True, 'OBJECT', default_cube_only=True)['category'], 'CREATE')

    def test_broad_make_and_add_are_resolved_by_their_object(self):
        self.assertEqual(w.choose('AUTO', 'Make a wooden stool'), 'CREATE')
        self.assertEqual(w.choose('AUTO', 'Make it blue', True), 'SHADING')
        self.assertEqual(w.choose('AUTO', 'Make the legs thinner', True), 'EDIT')
        self.assertEqual(w.choose('AUTO', 'Add a subdivision modifier to the selected mesh', True), 'EDIT')
        self.assertEqual(w.choose('AUTO', 'Add a red material to the chair', True), 'SHADING')
        self.assertEqual(w.choose('AUTO', 'Please add two chairs next to the table'), 'CREATE')

    def test_measurable_targets(self):
        self.assertEqual(w.task('make the box 2x wider', 'AUTO', True)['measurable']['factor'], 2)
        self.assertAlmostEqual(w.task('the shelf 20 percent shorter', 'AUTO', True)['measurable']['factor'], .8)
        self.assertIsNone(w.task('Make it taller', 'AUTO', True)['measurable'])


class GuidanceSize(unittest.TestCase):
    def old_text(self, prompt, category, selected):
        # The earlier composition: the whole organic catalog for any natural subject.
        return (w.instructions(category, 'a' * 32, None, True, selected, autonomous=True)
                + w.organic_rules(prompt) + w.rough_first_rule(category))

    def test_tree_recolor_instructions_at_least_halve(self):
        old = self.old_text('Recolor the selected tree', 'EDIT', True)
        new = prompt_text('Recolor the selected tree', selected=True)[1]
        self.assertLessEqual(len(new.encode()), .5 * len(old.encode()), (len(new), len(old)))

    def test_fox_guidance_is_shorter_and_keeps_its_recipes(self):
        prompt = 'Create a cute fox sitting on a mossy rock.'
        old = self.old_text(prompt, 'CREATE', False)
        new = prompt_text(prompt)[1]
        self.assertLess(len(new.encode()), len(old.encode()))

    def test_catalog_is_complete_and_each_section_once(self):
        catalog = w.ORGANIC_RULES
        for recipe in EVERY_RECIPE:
            self.assertIn(recipe, catalog)
        self.assertEqual(catalog, ''.join(w.ORGANIC_SECTIONS.values()))
        # Every organic helper scene_helpers exports as `br.<name>` is documented in some section.
        source = (Path(w.__file__).parent / 'scene_helpers.py').read_text(encoding='utf-8')
        exported = re.search(r"from \.organic import \(([^)]*)\)", source).group(1)
        for name in re.findall(r"[a-z_]+", exported.split('#')[0] + exported.split('\n', 1)[-1]):
            self.assertTrue(any(f'br.{name}(' in body for body in w.ORGANIC_SECTIONS.values()), name)

    def test_mixed_request_composes_without_repeating(self):
        prompt = 'Create a fox in a forest clearing with a lake and mountains'
        description = w.task(prompt)
        sections = w.organic_sections(description, prompt)
        self.assertEqual(len(sections), len(set(sections)))
        text = w.guidance(description, prompt)
        for present in ('br.blob(', 'br.forest(', 'lake=(', 'br.daylight('):
            self.assertIn(present, text)
        self.assertEqual(text.count('ORGANIC FORMS'), 1)

    def test_compatibility_wrapper_returns_the_whole_catalog(self):
        self.assertEqual(w.organic_rules('a fox'), w.ORGANIC_RULES)
        self.assertEqual(w.organic_rules('a sports car'), '')


class VerificationAgreement(unittest.TestCase):
    """The task guidance asks for pictures only when the Verification setting allows them."""

    def test_no_picture_advice_when_visual_checks_are_off(self):
        for prompt, selected in (('Create a cute fox sitting on a mossy rock.', False), ('Build a desk lamp', False),
                                 ('Recolor the selected tree', True), ('Add three oak trees behind the house', True)):
            description = w.task(prompt, 'AUTO', selected)
            base = w.instructions(description['category'], 'a' * 32, None, False, selected, autonomous=True)
            self.assertIn('visual verification is disabled', base)
            text = w.guidance(description, prompt, visual=False)
            for phrase in ('look="around"', 'look at it once', 'Seeing your work', 'Look around a creature',
                           'Look at it from the front', 'Use an image'):
                self.assertNotIn(phrase, text, (prompt, phrase))
            if description['check'] == 'visual':
                self.assertIn('take no captures', text)

    def test_visual_guidance_is_unchanged_by_default(self):
        prompt = 'Create a cute fox sitting on a mossy rock.'
        description = w.task(prompt)
        self.assertEqual(w.guidance(description, prompt), w.guidance(description, prompt, visual=True))
        self.assertIn('look="around"', w.guidance(description, prompt))
        self.assertIn('Seeing your work', w.guidance(description, prompt))


class ModelingHelperHints(unittest.TestCase):
    def test_hints_only_where_useful(self):
        self.assertEqual(w.modeling_helpers(w.task(README_LAMP), README_LAMP),
                         list(w.MODELING_HELPERS) + list(w.ASSEMBLY_HELPERS))
        self.assertIn('br.loft_profiles(', prompt_text(README_LAMP)[1])
        placing = 'Put the selected vase on the table'
        self.assertEqual(w.modeling_helpers(w.task(placing, 'AUTO', True), placing), ['place_on', 'fit_inside'])
        for prompt, selected in (('Recolor the selected tree', True), ('Create a cute fox', False),
                                 ('Inspect the scene', True), ('Animate the selected fox', True)):
            self.assertNotIn('Modeling helpers', prompt_text(prompt, selected=selected)[1], prompt)

    def test_only_implemented_helpers_are_named(self):
        source = (Path(w.__file__).parent / 'scene_helpers.py').read_text(encoding='utf-8')
        modeling = (Path(w.__file__).parent / 'modeling.py').read_text(encoding='utf-8')
        for name, line in w.MODELING_HELPERS.items():
            self.assertIn(f'def {name}(', source)
            self.assertIn(f'def {name}(', modeling)
            self.assertTrue(line.startswith(f'- br.{name}('), name)

    def test_global_tool_list_does_not_grow_with_helpers(self):
        from blendrelay_mcp.server import TOOLS
        description = TOOLS['execute_blender_python']['description']
        for name in list(w.MODELING_HELPERS) + list(w.SPATIAL_HELPERS):
            self.assertNotIn(name, description)
        self.assertNotIn('align', TOOLS)
        self.assertNotIn('distribute', TOOLS)


class SpatialHelperHints(unittest.TestCase):
    CASES = (('Align the selected crates to the shelf edge', 'align'),
             ('Line up the selected chairs along the wall', 'align'),
             ('Resize the selected box to match the width of the table', 'match_dimensions'),
             ('Scale the selected crate to the same height as the shelf', 'match_dimensions'),
             ('Distribute the selected posts along X', 'distribute'),
             ('Move the selected lamps so they are evenly spaced', 'distribute'))

    def test_explicit_requests_name_only_their_helper(self):
        for prompt, name in self.CASES:
            text = prompt_text(prompt, selected=True)[1]
            self.assertIn(f'br.{name}(', text, prompt)
            for other in set(w.SPATIAL_HELPERS) - {name}:
                self.assertNotIn(f'br.{other}(', text, (prompt, other))

    def test_non_building_prompts_get_no_spatial_helpers(self):
        for prompt, selected in (('Put the selected vase on the table', True),
                                 ('Create a cute fox', False), ('Recolor the selected tree', True)):
            text = prompt_text(prompt, selected=selected)[1]
            for name in w.SPATIAL_HELPERS:
                self.assertNotIn(f'br.{name}(', text, (prompt, name))

    def test_made_object_builds_get_one_compact_assembly_line(self):
        for prompt in (README_LAMP, 'Create a modern office chair'):
            text = prompt_text(prompt)[1]
            self.assertEqual(text.count(w.ASSEMBLY_LINE), 1, prompt)
            for line in list(w.SPATIAL_HELPERS.values()) + list(w.VALIDATION_HELPERS.values()):
                self.assertNotIn(line, text, prompt)  # The long per-helper lines are for explicit requests.

    def test_read_only_requests_get_no_spatial_helpers(self):
        for prompt in ('How are the selected posts distributed?', 'Inspect whether the crates are aligned'):
            self.assertNotIn('br.', w.guidance(w.task(prompt, 'AUTO', True), prompt) or '', prompt)

    def test_only_implemented_spatial_helpers_are_named(self):
        source = (Path(w.__file__).parent / 'scene_helpers.py').read_text(encoding='utf-8')
        modeling = (Path(w.__file__).parent / 'modeling.py').read_text(encoding='utf-8')
        for name, line in w.SPATIAL_HELPERS.items():
            self.assertIn(f'def {name}(', source)
            self.assertIn(f'def {name}(', modeling)
            self.assertTrue(line.startswith(f'- br.{name}('), name)


class CompactRegion(unittest.TestCase):
    def region(self, angle):
        c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
        matrix = [[c * 2, -s * 3, 0, 1.0012345], [s * 2, c * 3, 0, 2], [0, 0, 4, 3], [0, 0, 0, 1]]
        corners = [[sum(matrix[r][k] * p for k, p in enumerate((x, y, z, 1))) for r in range(3)]
                   for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
        return dict(guide_object='BlendRelay Target Region', center=[1.0012345, 2, 3], dimensions=[4, 6, 8],
                    matrix_world=matrix, world_corners=corners, units='METRIC', meters_per_blender_unit=.01,
                    axes={'X': 'width', 'Y': 'length', 'Z': 'height'},
                    selected_objects=[f'Object {i}' for i in range(21)],
                    overlapping_bounds=[{'name': f'Part {i}', 'type': 'MESH', 'center': [0, 0, 0], 'dimensions': [1, 1, 1],
                                         'materials': ['A']} for i in range(11)])

    def test_orientation_units_and_bounded_lists(self):
        straight = w.compact(w.compact_region(self.region(0)))
        turned = w.compact(w.compact_region(self.region(37)))
        self.assertNotEqual(straight['matrix_world'], turned['matrix_world'])
        self.assertEqual(straight['center'], turned['center'])
        self.assertEqual(straight['center'][0], 1.001235)  # Millimetres survive (six decimals).
        self.assertEqual(turned['meters_per_blender_unit'], .01)
        self.assertEqual(len(turned['world_corners']), 8)
        self.assertEqual((turned['overlapping_count'], turned['overlapping_truncated'], len(turned['overlapping_bounds'])), (11, True, 10))
        self.assertEqual((turned['selected_count'], turned['selected_truncated'], len(turned['selected_objects'])), (21, True, 20))
        self.assertEqual(set(turned['overlapping_bounds'][0]), {'name', 'type'})
        self.assertTrue(turned['applied'])
        self.assertNotIn('note', turned)
        # Each corner sits on the guide's local unit box when mapped back through the kept matrix.
        for region in (straight, turned):
            m = region['matrix_world']
            for corner in region['world_corners']:
                rel = [corner[i] - m[i][3] for i in range(3)]
                cols = [[m[r][k] for r in range(3)] for k in range(3)]
                local = [sum(rel[i] * cols[k][i] for i in range(3)) / sum(v * v for v in cols[k]) for k in range(3)]
                for value in local:
                    self.assertAlmostEqual(abs(value), 1, places=4)

    def test_a_visible_guide_is_not_the_target(self):
        region = w.compact_region(self.region(0), applied=False)
        self.assertFalse(region['applied'])
        self.assertIn('never modify', region['note'])
        self.assertIsNone(w.compact_region(None))


if __name__ == '__main__':
    unittest.main()


class EditEvidence(unittest.TestCase):
    """Stage E: what counts as an edit, and what a finished run reports."""

    def script(self, created=0, changed=0, removed=0):
        return {'output': '', 'result': None, 'progress': {'created_object_count': created, 'removed_object_count': removed,
                                                           'created_materials': [], 'changed': {'count': changed}}}

    def run_jobs(self, *jobs):
        from blendrelay_blender import agent_permissions as ap
        state = {}
        for action, error, result in jobs:
            ap.record_job_outcome(state, action, 'op', error, result)
        return state

    def test_auto_creation_without_any_edit_fails(self):
        from blendrelay_blender import agent_permissions as ap
        self.assertTrue(w.task('Build a desk lamp')['expects_change'])
        self.assertIn('without completing', ap.agent_failure(0, expected_edit=True, successful_edits=0))
        self.assertIsNone(ap.agent_failure(0, expected_edit=False))  # Inspection may change nothing.

    def test_in_place_edit_counts_without_creating_objects(self):
        state = self.run_jobs(('execute', None, self.script(changed=1)))
        self.assertEqual(state.get('agent_successful_edits'), 1)

    def test_failed_edit_then_no_op_keeps_the_failure(self):
        from blendrelay_blender import agent_permissions as ap
        state = self.run_jobs(('execute', 'Traceback: NameError', self.script()), ('execute', None, self.script()))
        self.assertEqual(len(state['agent_job_errors']), 1)
        self.assertEqual(state.get('agent_unverified_edits'), 1)
        failure = ap.agent_failure(0, blender_errors=state['agent_job_errors'], expected_edit=True,
                                   successful_edits=0, unverified_edits=1)
        self.assertIn('NameError', failure)

    def test_genuine_repair_recovers(self):
        state = self.run_jobs(('execute', 'Traceback: NameError', self.script()), ('execute', None, self.script(created=2)))
        self.assertEqual((state['agent_job_errors'], state['agent_recovered_errors'], state['agent_successful_edits']), ([], 1, 1))

    def test_unverified_script_is_reported_not_claimed(self):
        from blendrelay_blender import agent_permissions as ap
        state = self.run_jobs(('execute', None, self.script()))
        self.assertIsNone(ap.agent_failure(0, expected_edit=True, successful_edits=0, unverified_edits=1))
        self.assertIn('No change to the scene was detected', ap.outcome_note(True, 0, 1))
        self.assertEqual(ap.outcome_note(True, 1, 1), '')
        self.assertEqual(state.get('agent_successful_edits', 0), 0)

    def test_typed_edits_and_older_results_still_count(self):
        state = self.run_jobs(('build_batch', None, {'executed': True}), ('mesh_edit', None, None), ('execute', None, {'result': 1}))
        self.assertEqual(state['agent_successful_edits'], 3)
        self.assertEqual(self.run_jobs(('inspect', None, {}),).get('agent_successful_edits', 0), 0)


class ResultBudget(unittest.TestCase):
    """Stage E: one tool result with several views stays within the response budget."""

    def test_four_views_and_unicode_fit(self):
        import base64
        import json
        import tempfile
        from io import BytesIO
        from PIL import Image
        from blendrelay_mcp import server
        with tempfile.TemporaryDirectory() as root:
            paths = []
            for index in range(4):
                image = Image.effect_noise((900, 700), 90).convert('RGB')
                out = BytesIO()
                image.save(out, 'PNG')
                path = Path(root) / 'focused_views' / f'view-{index}.png'
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(out.getvalue())
                paths.append(str(path))
            self.assertGreater(sum(Path(p).stat().st_size for p in paths) * 4 // 3, server.MAX_RESULT_IMAGE_CHARS)
            raw = {'operation_id': 'v', 'status': 'complete', 'result': {
                'note': 'Vue de face — ✓ 四つの視点', 'images': [{'path': p, 'mime_type': 'image/png'} for p in paths]}}
            out = server.tool_result('capture_focused_view', raw, root)
            images = [c for c in out['content'] if c['type'] == 'image']
            self.assertEqual(len(images), 4)
            self.assertLessEqual(sum(len(c['data']) for c in images), server.MAX_RESULT_IMAGE_CHARS)
            budget = out['structuredContent']['result']['image_budget']
            self.assertEqual(sorted(item['path'] for item in budget), sorted(paths))  # Originals stay on disk.
            self.assertTrue(all(Path(p).is_file() for p in paths))
            text = [c['text'] for c in out['content'] if c['type'] == 'text'][0]
            self.assertIn('四つの視点', text)
            # The whole result as the client receives it (content and structuredContent) stays under 1 MiB.
            self.assertLessEqual(server.response_size(out['content'], out['structuredContent']), server.MAX_RESPONSE_BYTES)
            self.assertLess(server.MAX_RESPONSE_BYTES, 1024 * 1024)

    def test_long_text_leaves_less_room_for_images(self):
        import tempfile
        from io import BytesIO
        from PIL import Image
        from blendrelay_mcp import server
        with tempfile.TemporaryDirectory() as root:
            paths = []
            for index in range(4):
                out = BytesIO()
                Image.effect_noise((900, 700), 90).convert('RGB').save(out, 'PNG')
                path = Path(root) / 'focused_views' / f'view-{index}.png'
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(out.getvalue())
                paths.append(str(path))
            for text_size in (100_000, 300_000, 480_000):
                raw = {'operation_id': 'v', 'status': 'complete', 'result': {
                    'output': 'é✓' * (text_size // 5), 'images': [{'path': p, 'mime_type': 'image/png'} for p in paths]}}
                out = server.tool_result('capture_focused_view', raw, root)
                size = server.response_size(out['content'], out['structuredContent'])
                self.assertLessEqual(size, server.MAX_RESPONSE_BYTES, text_size)
                self.assertLessEqual(len(server.json.dumps({'result': out}, ensure_ascii=True)), server.MAX_RESPONSE_BYTES + 100)
                result = out['structuredContent']['result']
                if result.get('oversized'):  # Sent escaped (\\uXXXX), this text alone is over the limit: kept whole in a file.
                    kept = server.json.loads(Path(result['path']).read_text(encoding='utf-8'))
                    self.assertEqual(kept['output'], raw['result']['output'], 'text is never cut')
                else:
                    self.assertEqual(result['output'], raw['result']['output'], 'text is never cut')
                shown = [c for c in out['content'] if c['type'] == 'image']
                named = out['structuredContent']['result'].get('image_budget', [])
                self.assertEqual(len(named), 4, 'every changed or omitted image is named with its file')
                self.assertLessEqual(len(shown), 4)

    def test_an_oversized_result_drops_whole_images_last(self):
        from blendrelay_mcp import server
        images = [{'type': 'image', 'data': 'A' * 400_000, 'mimeType': 'image/jpeg'} for _ in range(3)]
        content, final = server.fit_response(images, ['a.png', 'b.png', 'c.png'], [], {'status': 'complete'}, {'note': 'x'})
        self.assertLessEqual(server.response_size(content, final), server.MAX_RESPONSE_BYTES)
        self.assertEqual(len([c for c in content if c['type'] == 'image']), 2)
        self.assertEqual(final['result']['image_budget'], [{'path': 'a.png', 'returned': 'file reference only (response size limit)'}])

    def test_oversized_text_is_set_aside_whole_and_read_back_in_pages(self):
        import json
        import tempfile
        from blendrelay_mcp import server
        from blendrelay_runtime.service import Service
        with tempfile.TemporaryDirectory() as root:
            service = Service(root)

            class Client:
                def __init__(self): self.root = service.storage.root
                def call(self, method, args): return service.dispatch(method, args)

            value = {'rows': [{'name': f'Objekt "{i}" — ✓', 'z': i * .5} for i in range(12_000)], 'note': 'end'}
            raw = {'operation_id': 'big-1', 'status': 'complete', 'result': value}
            self.assertGreater(len(json.dumps(raw)) * 2, server.MAX_RESPONSE_BYTES)
            out = server.tool_result('execute_blender_python', raw, Client().root)
            self.assertLessEqual(server.response_size(out['content'], out['structuredContent']), server.MAX_RESPONSE_BYTES)
            summary = out['structuredContent']['result']
            self.assertTrue(summary['oversized'])
            self.assertEqual(summary['keys'], ['rows', 'note'])
            self.assertIn('blendrelay_read_artifact', summary['next_step'])
            self.assertFalse(out['isError'])
            # Read back through the public tool, page by page, until the end: the result is whole.
            pages, offset = [], 0
            while True:
                args = {'path': summary['path']} | ({'offset': offset} if offset else {})
                page = server.call_tool('blendrelay_read_artifact', args, Client())
                self.assertLessEqual(server.response_size(page['content'], page['structuredContent']), server.MAX_RESPONSE_BYTES)
                pages.append(page['content'][0]['text'])
                if page['structuredContent']['eof']:
                    break
                offset = page['structuredContent']['next_offset']
            self.assertGreater(len(pages), 1)
            self.assertEqual(json.loads(''.join(pages)), value)

    def test_oversized_text_without_a_data_folder_still_fits(self):
        from blendrelay_mcp import server
        raw = {'operation_id': 'big-2', 'status': 'complete', 'result': {'text': '"' * 600_000}}
        out = server.tool_result('execute_blender_python', raw)
        self.assertLessEqual(server.response_size(out['content'], out['structuredContent']), server.MAX_RESPONSE_BYTES)
        self.assertNotIn('path', out['structuredContent']['result'])
        self.assertIn('smaller result', out['structuredContent']['result']['next_step'])

    def test_set_aside_results_are_pruned_and_only_json_there_is_readable(self):
        import tempfile
        from blendrelay_mcp import server
        from blendrelay_runtime.errors import BlendRelayError
        from blendrelay_runtime.service import Service
        with tempfile.TemporaryDirectory() as root:
            for i in range(server.KEEP_RESULTS + 5):
                server.spill_result({'operation_id': f'op-{i}'}, {'x': i}, root)
            self.assertEqual(len(list((Path(root) / server.RESULTS_DIR).glob('*.json'))), server.KEEP_RESULTS)
            stray = Path(root) / 'workspaces' / 'w' / 'job.json'
            stray.parent.mkdir(parents=True)
            stray.write_text('{}')
            with self.assertRaises(BlendRelayError):
                Service(root).rpc_artifact_read(str(stray))

    def test_text_pages_never_split_a_character(self):
        from blendrelay_mcp import server
        data = ('✓' * 50).encode('utf-8')
        content, out = server.text_page(data[:100], {'offset': 0, 'eof': False, 'total_bytes': len(data)})
        self.assertEqual(content[0]['text'], '✓' * 33)
        self.assertEqual(out['next_offset'], 99)

    def test_small_results_are_unchanged(self):
        import tempfile
        from blendrelay_mcp import server
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'captures' / 'a.jpg'
            path.parent.mkdir()
            path.write_bytes(b'tiny')
            out = server.tool_result('capture_viewport', {'operation_id': 'c', 'status': 'complete',
                                                          'result': {'image_path': str(path), 'mime_type': 'image/jpeg'}}, root)
            self.assertNotIn('image_budget', out['structuredContent']['result'])


class OrdinaryBuildGuidance(unittest.TestCase):
    """Ordinary generation prompts discover the assembly helpers and a staged component plan."""
    ORDINARY = ('Make a desk lamp', 'Create a bike', 'Build a car', 'Model a wooden stool', 'Generate a robot',
                'Create a windmill')

    def test_ordinary_builds_name_every_assembly_helper_once(self):
        for prompt in self.ORDINARY:
            text = prompt_text(prompt)[1]
            for name in w.ASSEMBLY_HELPERS + ('loft_profiles', 'connect_between'):
                self.assertEqual(text.count(f'br.{name}('), 1, (prompt, name))
            self.assertEqual(text.count(w.MODELING_INTRO), 1, prompt)
            self.assertIn('COMPONENT PLAN', text, prompt)
            self.assertIn('attaches to', text, prompt)

    def test_assembly_line_is_compact(self):
        full = sum(len(w.SPATIAL_HELPERS[name]) for name in ('align', 'match_dimensions', 'distribute'))
        full += len(w.VALIDATION_HELPERS['validate_model'])
        self.assertLess(len(w.ASSEMBLY_LINE), .7 * full)
        self.assertLess(len(w.ASSEMBLY_LINE), 520)

    def test_complex_builds_are_staged_simple_ones_are_not(self):
        for prompt in ('Create a bike', 'Build a car', README_LAMP, 'Build a detailed desk lamp with several parts'):
            text = prompt_text(prompt)[1]
            self.assertIn('PROGRESSIVE CONSTRUCTION', text, prompt)
            for marker in ('short separate execute_blender_python calls', 'br.validate_model', 'progress.mesh'):
                self.assertIn(marker, text, (prompt, marker))
        for prompt in ('Make a desk lamp', 'Model a wooden stool'):
            self.assertNotIn('PROGRESSIVE CONSTRUCTION', prompt_text(prompt)[1], prompt)

    def test_organic_edits_and_reads_get_no_component_plan(self):
        for prompt, selected in (('Create a cute fox', False), ('Add three oak trees behind the house', False),
                                 ('Recolor the selected tree', True), ('Make the selected chair 15% taller', True),
                                 ('Inspect the scene', True), ('Animate the selected fox', True)):
            text = prompt_text(prompt, selected=selected)[1]
            for marker in ('COMPONENT PLAN', 'PROGRESSIVE CONSTRUCTION', w.ASSEMBLY_LINE):
                self.assertNotIn(marker, text, (prompt, marker))

    def test_heavy_organic_work_is_split_into_separate_calls(self):
        staging = w.ORGANIC_SECTIONS['staging']
        for prompt in ('Create a cute fox sitting on a mossy rock.', 'Add three oak trees behind the house',
                       'Create a mountain landscape with a forest'):
            description = w.task(prompt)
            self.assertIn('staging', w.organic_sections(description, prompt), prompt)
            for visual in (True, False):
                self.assertIn(staging, w.guidance(description, prompt, visual=visual), prompt)
        self.assertIn('own short execute_blender_python call', staging)
        self.assertIn('Never chain several heavy recipes in one script', staging)
        for prompt, selected in (('Recolor the selected tree', True), ('Animate the selected fox', True),
                                 ('Make a desk lamp', False)):
            self.assertNotIn(staging, prompt_text(prompt, selected=selected)[1], prompt)

    def test_explicit_layout_edits_still_get_only_their_full_line(self):
        text = prompt_text('Distribute the selected posts along X', selected=True)[1]
        self.assertIn(w.SPATIAL_HELPERS['distribute'], text)
        self.assertNotIn(w.ASSEMBLY_LINE, text)
        self.assertNotIn('COMPONENT PLAN', text)
