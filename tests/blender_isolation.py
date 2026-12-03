"""Keep Blender-run tests away from the user's saved BlendRelay settings.

`--factory-startup` does not cover them: the add-on keeps the chosen agent, models
and HUD layout in Blender's config folder and writes every change back. Call
`isolate()` before registering the add-on; the run then reads and writes an empty
temporary folder instead.
"""
from pathlib import Path
import tempfile


def isolate():
    from blendrelay_blender import agent_preferences, hud_preferences
    folder = Path(tempfile.mkdtemp(prefix='blendrelay-test-prefs-'))
    for module in (agent_preferences, hud_preferences):
        name = module.settings_path().name
        module.settings_path = lambda path=folder / name: path
    return folder
