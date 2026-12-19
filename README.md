# BlendRelay MCP — Create and Edit Blender Scenes with AI

**An open-source Blender AI add-on and MCP server for prompt-based 3D modeling, scene generation, Edit Mode changes, reference images, and viewport sketches.**

Open the **BlendRelay** workspace in Blender 4.5+ to chat with Codex, Claude Code, Antigravity, or OpenCode beside your scene. Create models and scenes, make targeted edits with selections or reference images, and follow the agent’s progress and viewport previews. The resulting objects, materials, and animations stay editable in Blender.

[Visit the BlendRelay website](https://shefq.github.io/blendrelay-mcp/) · [Watch Demo](https://www.youtube.com/watch?v=AaTDT457A3U) · [Install from PyPI](https://pypi.org/project/blendrelay-mcp/) · [⭐ Star on GitHub](https://github.com/shefq/blendrelay-mcp)

[![BlendRelay AI Editor showing a teal desk lamp in the Blender viewport, the prompt, and a six-view inspection of the model](https://raw.githubusercontent.com/shefq/blendrelay-mcp/main/docs/images/blendrelay-ai-editor.webp)](https://raw.githubusercontent.com/shefq/blendrelay-mcp/main/docs/images/blendrelay-ai-editor.webp)

[![Watch the BlendRelay demo on YouTube to see a dragon built, rigged, and animated in Blender](https://raw.githubusercontent.com/shefq/blendrelay-mcp/main/docs/images/blendrelay-youtube-demo.jpg)](https://www.youtube.com/watch?v=AaTDT457A3U)

> ⭐ **Enjoying BlendRelay MCP?** If this project helps your workflow, please consider [giving it a star on GitHub](https://github.com/shefq/blendrelay-mcp) — it helps more 3D creators and developers discover the tool!

## What you can do

- Generate complete scenes, environments, props, buildings, products, and abstract artwork.
- Edit selected objects with natural-language instructions.
- Work with selected vertices, edges, and faces in Blender Edit Mode.
- Use one or more reference images for shape, composition, material, or style guidance.
- Draw viewport sketches and adjustable target boxes to show where changes should happen.
- Create materials, lighting, cameras, modifiers, Geometry Nodes, animation, and renders.
- Save and restore automatic scene checkpoints if a result needs to be undone.



## Before you install

You need:

- Blender 4.5 or newer. Open Blender once before running setup.
- [`uvx`](https://docs.astral.sh/uv/guides/tools/) or Python 3.11+ with `pip`.
- One supported AI command-line agent, installed and signed in:
  - OpenAI Codex CLI
  - Google Antigravity CLI
  - Anthropic Claude Code
  - OpenCode


## Install BlendRelay

Open PowerShell or a terminal and run:

```powershell
uvx blendrelay-mcp setup
```

Alternatively, install it with `pip`:

```powershell
python -m pip install blendrelay-mcp
blendrelay-mcp setup
```

Setup creates the local runtime folders and installs the bundled Blender extension into the newest compatible Blender installation it finds.

To target a particular Blender version:

```powershell
uvx blendrelay-mcp setup --blender-version 4.5
```

## Enable it in Blender

1. Restart Blender after installation.
2. Open **Edit → Preferences → Add-ons / Get Extensions**.
3. Search for **BlendRelay MCP** and enable it.
4. Open the **BlendRelay** workspace tab at the top of Blender. You can also open it with the workspace icon in the **BlendRelay** sidebar panel (press `N` in the 3D Viewport).
5. Choose your agent and model in the AI Editor. Follow the setup checklist if it appears. Use **Locate…** if BlendRelay can’t find the agent, or **Register** if Codex or OpenCode needs the MCP server registered.

The MCP gateway starts the local runtime when the agent connects. The sidebar’s **Connect** button reconnects Blender to a running runtime.

### Viewport HUD

The floating HUD can be shown or hidden from the panel. Its prompt supports multiple lines: use `Enter` for a new line and `Ctrl+Enter` to run. Click to position the cursor, drag to select text, and scroll to review longer prompts. Arrow keys, Home/End, selection, clipboard shortcuts, and undo/redo work inside the prompt.

The viewport prompt editor can be resized vertically by dragging its top or bottom edge. Drag the bottom-right grip to adjust width and height together. Height can also be set in Settings → Viewport HUD. HUD size, scale, adaptive mode, and position are saved automatically for future Blender sessions, independently of the .blend file.

## Connect your AI agent

Use the AI Editor’s setup checklist for registration. The commands below are also available for manual setup. If you installed with `pip`, use `blendrelay-mcp mcp` in place of `uvx blendrelay-mcp mcp`. In MCP JSON, use `"command": "blendrelay-mcp"` with `"args": ["mcp"]`.

### Codex CLI

Register BlendRelay once with Codex:

```powershell
codex mcp add blendrelay -- uvx blendrelay-mcp mcp
codex mcp list
```

Make sure `blendrelay` appears as enabled. In Blender, choose **Codex**, select a model available to your signed-in account, and click **Connect**.

### Antigravity CLI

Install and sign in to Antigravity, then select **Antigravity** in the Blender panel. BlendRelay prepares the task-specific MCP configuration when it launches the agent. If your Antigravity permission policy blocks MCP tools, allow `mcp(blendrelay/*)` in the Antigravity settings.

### Claude Code

Install and sign in to [Claude Code](https://code.claude.com/docs/en/setup), then select **Claude** in the Blender panel. BlendRelay detects the `claude` executable, supplies an isolated MCP configuration for each run, and approves only tools from `mcp__blendrelay__*`. You can use Claude Code's configured default model or enter an alias such as `sonnet` or `opus` under **Settings**.

Conversation continuation is supported: enable **Continue** to resume the Claude session associated with the current Blender workspace, or click **New** to start cleanly.

### OpenCode

Install and sign in to [OpenCode](https://opencode.ai), then register BlendRelay once:

```sh
opencode mcp add blendrelay --global -- uvx blendrelay-mcp mcp
opencode reload
opencode mcp list
```

`opencode reload` makes the running OpenCode service load the new server. Confirm `blendrelay` is connected. In Blender, choose **OpenCode**, pick a `provider/model` from the list (or leave **CLI default**), and generate. BlendRelay launches `opencode run --format json` and sends the prompt on stdin. Enable **Continue** to resume the OpenCode session for this workspace, or click **New** to start cleanly.

OpenCode does not receive a per-run MCP config. The global registration above is required. If the panel prints that the server is missing, run the command again and check `~/.config/opencode/opencode.json` for `mcp.servers.blendrelay`.

### Other MCP clients

Claude Desktop, Claude Code, Cursor, and other MCP clients can connect to Blender through the published package:

```json
{
  "mcpServers": {
    "blendrelay": {
      "command": "uvx",
      "args": ["blendrelay-mcp", "mcp"]
    }
  }
}
```

This external-client connection does not require the Blender panel to launch Codex, Claude, Antigravity, or OpenCode. Blender and the BlendRelay add-on still need to be open and connected.

OpenCode V2 stores MCP servers under `mcp.servers`, not `mcpServers`:

```json
{
  "mcp": {
    "servers": {
      "blendrelay": {
        "type": "local",
        "command": ["uvx", "blendrelay-mcp", "mcp"]
      }
    }
  }
}
```

## Your first creation

In the **BlendRelay** workspace, keep the workflow on **Auto** or choose **Full Creation**. For a new scene, leave **Only selected objects** off under **Target Scope** in the sidebar.

Paste the prompt below into the AI Editor. Press **Enter** to send or **Shift+Enter** for a new line. Use **+**, paste, or drop an image into the chat to attach a reference. Follow the agent’s steps and viewport previews in the chat, then inspect the result in Blender.

Try the desk-lamp prompt from the screenshot.

```text
Create a studio product shot of a sculptural desk lamp. Give it a deep teal enamel
shade, brushed brass hinges, an ivory ceramic base and a warm diffuser. Stage it on a
charcoal plinth with soft lighting and a three-quarter camera. Keep the parts separately
editable in Blender.
```

Strong prompts usually include the subject, dimensions or scale, visual style, materials, lighting, camera composition, required separate parts, and the desired final output.

## Edit existing work

For object-level edits:

1. Select one or more objects in Blender.
2. Enable **Only selected objects**.
3. Describe the requested change, including what must be preserved.

```text
Only edit the selected chair. Make the backrest 15% taller, soften the outer edges,
replace the upholstery with dark green velvet, and preserve its location and dimensions.
```

For mesh edits, enter Blender Edit Mode, select the relevant vertices, edges, or faces, and enable **Only selected geometry**.

```text
Only modify the selected faces. Inset them slightly, extrude inward by 3 cm,
and bevel the new boundary with three segments. Preserve the surrounding topology.
```

BlendRelay can capture focused views of the selection so the agent receives both scene data and visual context.

## Use references, sketches, and target regions

- Add multiple images from **Reference Images**, or drag images onto the 3D Viewport.
- In **Sketch & Region**, draw strokes over the viewport to communicate paths, silhouettes, placement, or corrections.
- Use an adjustable target box when the requested creation or change belongs in a specific volume. **Apply to Region** sends the box with its rotation, corners and the scene’s unit scale; a box left visible otherwise is marked as a guide the agent must not change.
- State how each reference should be used. For example: “use image 1 for shape and image 2 only for materials.”

Reference images guide the agent; they are not automatically converted into exact production geometry. Include known dimensions whenever accuracy matters.

## Choose a generation profile

| Profile | Best for |
| --- | --- |
| Focused Task | A contained edit to selected objects or geometry |
| Full Creation | A complete object or moderately detailed scene |
| Creation + Assets | Scenes that should search the enabled asset providers |
| Complex Production | Large scenes, multi-stage builds, animation, or detailed verification |

Start with **High** quality for normal work. Use **Maximum** when visual finish matters more than generation time and token usage.

On **Auto**, BlendRelay reads what the request asks for before what it is about: “Create a desk lamp with soft lighting” is a creation, “Make the selected chair 15% taller” an edit of the chair, and “Inspect the scene” a read-only request. A workflow you choose yourself always wins. The agent gets only the guidance that fits the task, and checks its own result in the same run; an explicit **Full Creation** keeps its extra visual check after the build. If a run finishes without a change BlendRelay can confirm, the chat says so instead of reporting success.

## Chat history and Undo

**History** reopens saved chats for the current scene. **New chat** starts a fresh conversation and keeps the previous one in History. If the editor is narrow, look for History under **More**.

**Undo** below a response restores the checkpoint from before that turn, including rolling back later scene changes. Read the confirmation before proceeding. Undo can save the restored state over an eligible single-scene file. For a multi-scene project or an unsaved file, it opens a working copy. Use **Save As** to keep a working copy under your own filename.

BlendRelay saves a checkpoint before an AI task and another after successful completion. Open **Versions** in the sidebar to save or restore scene states.

Save the main `.blend` file normally as well. The workspace identity is stored in the Blender file, allowing BlendRelay to reconnect the file to its existing references, logs, and checkpoints when you reopen it.

## Update BlendRelay

For an `uvx` installation:

```powershell
uvx --refresh blendrelay-mcp setup
```

For a `pip` installation:

```powershell
python -m pip install --upgrade blendrelay-mcp
blendrelay-mcp setup
```

Restart Blender after updating so it loads the newly installed extension files.

## Troubleshooting

Run the diagnostic command first:

```powershell
uvx blendrelay-mcp doctor
```

If Blender shows **Waiting for runtime**, open your configured MCP client or start the runtime in a separate terminal with `uvx blendrelay-mcp runtime serve`. If you installed with `pip`, run `blendrelay-mcp runtime serve`. Keep that terminal open and use **Connect** in the Blender sidebar.

If Blender shows **Disconnected**:

- Keep Blender open and click **Connect** again.
- Confirm the selected AI CLI is installed and signed in.
- For Codex, run `codex mcp list` and confirm the server is named `blendrelay`.
- For Claude, run `claude doctor` and confirm the CLI is healthy. BlendRelay supplies the MCP configuration automatically when Claude is launched from the panel.
- For OpenCode, run `opencode mcp list` and confirm `blendrelay` is connected. Register it with `opencode mcp add blendrelay --global -- uvx blendrelay-mcp mcp`, then run `opencode reload`, if it is missing.
- Rerun `uvx --refresh blendrelay-mcp setup` after installing a new Blender version.
- Restart Blender after updating the add-on.

If an agent finishes without changing the scene, inspect the task log shown in the Blender panel. Common causes are a disconnected Blender bridge, an MCP permission denial, or an AI client registered under a different server name.

## Local data

BlendRelay stores shared runtime data under `%LOCALAPPDATA%\BlendRelayMCP` on Windows. Each Blender scene receives its own folder under `workspaces/<workspace-id>/` for saved chats, references, agent logs, screenshots, sketches, and scene versions.

Set `BLENDRELAY_DATA_DIR` if you need a different storage location.

## Advanced commands

- `blendrelay-mcp doctor`: Check the installation and runtime status.
- `blendrelay-mcp install-addon`: Reinstall the bundled Blender extension.
- `blendrelay-mcp mcp`: Start the MCP stdio gateway.
- `blendrelay-mcp runtime serve`: Start the local runtime bridge manually.

## Support the project

If you find BlendRelay MCP helpful, please consider:
- ⭐ **Starring the repository on [GitHub](https://github.com/shefq/blendrelay-mcp)** to show your support
- 🐛 Reporting bugs or suggesting features on [GitHub Issues](https://github.com/shefq/blendrelay-mcp/issues)
- 📢 Sharing your AI 3D creations with the community

## License

BlendRelay MCP is open-source software. Contributions, bug reports, feature requests, and documentation improvements are welcome.

- The Python MCP server and runtime are released under the MIT License.
- The Blender extension is released under GPL-3.0-or-later.

See the repository license files for the complete terms.
