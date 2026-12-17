# Godot MCP

Godot MCP is a local server for Godot 4.8 and GDScript. AI agents use MCP over stdio to edit project files, control the open editor, and test a running game. The server provides 40 tools, three readable resources, and three prompts.

You need Python 3.10 or later with its standard library and the Godot editor. The server uses POSIX `flock` to coordinate processes. It has been tested on macOS with Apple Silicon.

The **[agent guide](GUIDE.md)** covers tool arguments, creating a character and an animation track, using the debugger, and reading logs. MCP clients can also read it at `godot://guide`.

## Connect a client

Choose your client below. Replace `/path/to/game` with the absolute path to the directory containing `project.godot`, the included [demo project](demo/project.godot) directory, or an empty directory for `project_init`. When several agents work on one game, use the same project root and a different `--agent` name for each agent. Each connection also gets its own session ID.

### Codex and Claude Code

Run the generator from the Godot MCP repository root. It prints a configuration entry without changing your client settings. Copy only the `godot` entry into your settings and keep your other servers intact. The linked examples use absolute paths from the original development machine.

| Client | Example configuration | Generate an entry for your project |
|---|---|---|
| Codex | [TOML](clients/codex.toml) | `python3 client_config.py codex "/path/to/game"` |
| Claude Code | [JSON](clients/claude.json) | `python3 client_config.py claude "/path/to/game"` |

### OpenCode

From your Godot project root, use [OpenCode’s MCP CLI](https://opencode.ai/docs/mcp-servers/) to register the local server for this project and check the connection. Replace `/path/to/godot-mcp` with the absolute path to this repository.

```sh
opencode mcp add godot -- python3 "/path/to/godot-mcp/src/server.py" --project "/path/to/game" --agent opencode
opencode mcp list
```

### Pi

From your Godot project root, use [Pi’s MCP CLI](https://docs.pi.dev/latest/mcp) with `--local` to register the server in `.pi/mcp.json`. Replace `/path/to/godot-mcp` with the absolute path to this repository. Pi loads project settings once you trust the project.

```sh
pi mcp add --local godot -- python3 "/path/to/godot-mcp/src/server.py" --project "/path/to/game" --agent pi
pi mcp list
```

If Pi is already running, use `/reload` to pick up the new server.

### Manual startup

To start the server manually for a stdio client, run the following command.

```sh
python3 src/server.py --project "/path/to/game" --agent level-designer
```

The server looks for `godot4`, `godot`, and the app at `/Applications/Godot.app`. Use `--godot` to specify the absolute path to a particular executable. Update the client entry if you move the project or switch Python installations.

## Test the connection

Try this prompt in a client connected to the demo project.

> Use the native tools. Check `project_info`, call `game_start` once, inspect `live_tree`, and take a screenshot with `capture`. Use `game_input` to press and release `ui_accept`. Read the `text` property of the `Title` node and take another screenshot in the same session. Verify that the label reads `Count 1`. Run `game_profile` and use the input request’s `trace` to find it in `logs`. Then stop the game.

## Work in the background

On macOS with Godot 4.8, `game_start` and `editor_start` render in the background by default. You can keep typing in another app while agents take screenshots. MCP uses Godot’s [embedded display](https://github.com/godotengine/godot/blob/4.8-stable/platform/macos/godot_main_macos.mm#L96-L124) with silent audio. It reads each PNG from the Godot viewport. No desktop capture permission is needed.

| Launch option | Behavior |
|---|---|
| `display="background"` | Render without a visible window. Requires the macOS embedded driver and a working GPU session. The reported display is `embedded`. |
| `display="headless"` | Skip rendering and audio. Best for logic tests. Screenshots require a renderer. This is the default outside macOS. |
| `display="windowed"` | Open an interactive window that can take focus. Use only when requested. |

On macOS, existing calls with `headless=false` also use background rendering. Use either `display` or the legacy `headless` argument. A failed background launch returns an error and never retries with a visible window.

`test_run` defaults to headless. Set `display="background"` for tests that need real rendering. Editor Play and debugger launches use a separate headless process. For visual checks, reuse one `game_start` session across `game_input`, `game_control`, and `capture` calls.

## Connect the editor

You can work with files, edit scenes on disk, import assets, and run a standalone game without the editor plugin. To control the live editor, close it and call `editor_install` with the revision from `project_info`. This creates the managed directory `addons/godot_mcp` and enables the plugin through `ProjectSettings`. Other plugins stay in place.

The installer refuses to overwrite locally modified plugin files. Godot may reorder settings and remove comments when saving the project file. Put the project under version control before installation if possible. To disable the plugin and keep its files, call `editor_install` with `enabled=false`.

**Upgrading to 2.1.** Stop the old game and restart the MCP server in each client. For background editor Play and reliable captures of an idle editor, close the editor, call `editor_install` with the current project revision as `expected`, and reopen it with `editor_start`. Standalone games and tests need no plugin. The server path and bridge protocol 2 stay the same.

For language services and debugging, pass two distinct, available local ports to `editor_start`, such as `lsp_port=6205` and `dap_port=6206`. The LSP and DAP clients connect only over loopback to the ports of the editor session that MCP launched. To use an editor that is already open, make sure the bridge is installed and active.

## Tools

| Area | Tools |
|---|---|
| Project management and coordination | `project_info`, `project_init`, `project_lease`, `project_settings`, `project_import`, `project_export` |
| Files and scripts | `files`, `file_read`, `file_write`, `file_patch`, `file_move`, `file_delete`, `script_check`, `test_run` |
| Native objects and resources | `api`, `api_audit`, `native_handles`, `asset_info`, `scene_tree`, `scene_edit`, `resource`, `native_batch` |
| Editor and debugging | `editor_install`, `editor_start`, `editor`, `language`, `debug` |
| Shared live state | `live_status`, `live_tree`, `live_edit`, `live_set`, `live_stop`, `capture` |
| Running game | `game_start`, `game_control`, `game_input`, `game_call`, `game_profile` |
| Diagnostics and script fallback | `logs`, `script_task` |

The [server](src/server.py) uses the [tool catalog](src/catalog.py) to validate inputs and route requests. The [process manager](src/engine.py) launches the Godot executable directly without a shell. The [offline bridge](bridge/offline.gd) loads and saves data through `ResourceLoader`, `PackedScene`, `ResourceSaver`, and `ProjectSettings`. [Scene tree operations](bridge/graph.gd) share the same implementation across modes.

The [live bridge](bridge/live.gd) runs on Godot’s main thread. The server and bridge exchange local requests by atomically replacing files in `.godot/gdmcp`. The bridge checks for requests at most once every 25 ms and at most once per frame. Each embedded launch uses an ephemeral loopback listener for Godot’s host connection. The server sends the initial window size, closes the listener and drains the connection until exit. The MCP server opens no public network listener.

## Native API coverage

**Use native APIs first.** Prefer a dedicated tool for common tasks. Use `native_batch` for other public operations. The [native bridge](bridge/native.gd) works with `ClassDB`, runtime singletons, static methods, Variant values, signals, and references to live objects. A client can retain [handles](bridge/handles.gd) across requests in the editor or game.

The [API inventory](src/api.py) reads the output of `--dump-extension-api` from the selected Godot executable. [Runtime reflection](bridge/reflection.gd) discovers the interface available in each process. Use `api` to look up signatures, constants, and types. Use `api_audit` to compare class and method pairs without counting inherited copies. This lets agents discover what a particular project exposes, including classes added at runtime.

The following results come from the demo project running on Godot 4.8 stable on macOS.

| Metric | Editor | Game | Offline |
|---|---:|---:|---:|
| Classes in ClassDB | 1,540 | 1,086 | 1,086 |
| Registered services | 42 | 40 | 40 |
| Exported declarations found in ClassDB | 17,205 / 17,205 | 17,205 / 17,205 | 17,205 / 17,205 |
| Additional declarations in this process | 397 | 192 | 192 |
| Instance methods / static methods | 15,997 / 117 | 15,265 / 110 | 15,265 / 110 |
| Virtual methods called by the engine | 1,461 | 1,461 | 1,461 |
| Methods requiring a switch to the editor | 0 | 535 | 535 |
| Methods with managed lifecycles | 2 | 1 | 1 |
| Restricted methods | 25 | 25 | 25 |

The audit checks which declarations exist. Whether a call succeeds depends on the receiver, arguments, platform, driver, current thread, and engine state. A service can be registered on a platform that lacks its implementation.

The audit also verified all 1,000 built-in method bindings through `Callable` and checked the call syntax of 112 global functions. Two other global functions that serialize and deserialize binary data with embedded objects are restricted. Examples of restricted methods include accessing environment variables, launching processes, and setting script source code directly.

**Use GDScript only when the native API cannot perform the task.** The `script_task` tool runs an existing file after checking its hash and requires a reason. The `game_call` tool also requires a reason for project methods outside `ClassDB`. The agent must determine whether the exception is justified. The server records the reason in the journal. Never use a script to bypass security restrictions.

Game scripts, signals, virtual methods, and tests run as part of Godot’s normal lifecycle. The bridge does not accept GDScript snippets for dynamic compilation.

## Operating limits

- **Trust.** Use trusted local projects without credentials. Neither the server nor Godot isolates untrusted code. File tools stay within the project and reject hidden files, sensitive filenames, symbolic links, and files with multiple hard links. Native methods, importers, and project code run with the permissions of the Godot process.
- **Shared sessions.** Each project shares one active editor and one standalone game. The editor’s Play session with the debugger runs separately from the game started by `game_start`. When a client exits, its server tries to stop the processes it started. It leaves the editor open if it has unsaved scenes. Coordinate with other agents before ending a shared session.
- **Writes and undo.** File edits and saved scene changes use revision checks and atomic replacement of the target file. Operations spanning multiple files, arbitrary native calls, and live batches have no general rollback mechanism. In the editor, `live_edit` and `live_set` use `UndoRedo`. You may need to reload an open scene after external edits. The server cannot see script edits held only in editor memory.
- **Size limits.** Requests can be up to 8 MiB, editable text files 4 MiB, individual reads 1 MiB, and text results 2 MiB. Images are returned separately. Use pagination and request only the properties you need. A scene batch accepts up to 1,000 operations and a native batch up to 512. Use `scene_edit` for `.tscn` files and `resource` for `.tres` files. Godot’s importer handles large binary assets.
- **Journal.** The [journal](src/journal.py) rotates four 4 MiB JSONL files. Entries include a UTC timestamp, sequence number, agent, session, trace ID, source, severity, and call duration where applicable. Filter by `source=native` and the `trace` of a `native_batch` request to see the order and duration of each executed operation in microseconds. These records omit argument values. The server does not store full input documents. It filters messages for common sensitive patterns, but sensitive data may still appear in game output. Godot manages its own system logs separately.
- **Diagnostics.** The native logger captures error locations and available stack frames. It holds up to 256 events between requests and reports how many it dropped. Processes managed by MCP also stream console output. MCP resources include `godot://project`, `godot://issues`, and `godot://guide`. The `diagnose`, `playtest`, and `edit_scene` prompts take a `goal` argument.

## Verification

The tests create temporary projects and use an independent stdio client. Run them from the repository root.

```sh
python3 -m unittest discover -s tests -v
python3 tests/window_test.py
```

The first command covers two concurrent clients, native batches, UID preservation, scene restoration after Undo, LSP, breakpoints, the call stack, variables, PCK export, and journal rotation. The [native API tests](tests/test_native.py) compare an independent engine dump with the inventory, retrieve all 42 editor services, invoke all 156 constructors and 751 operator overloads, and read 210 built-in constants. They also check client isolation, handle invalidation, events, and execution of a project callback.

The first command also exercises background rendering on macOS, including 20 captures in one game session, input, window sizing, editor restart, Play and debugger launches. The second command checks the legacy `headless=false` option in a graphical session. It runs in the background on macOS and opens windows on other platforms.

Verification used Godot 4.8 and Python 3.10 on macOS. Export testing covered a PCK data package. It did not cover standalone debug or release builds, other platforms, every combination of native methods, or installation in actual user profiles for each client.

## Technical references

[MCP lifecycle](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle), [MCP tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools), [ClassDB](https://docs.godotengine.org/en/stable/classes/class_classdb.html), [Engine](https://docs.godotengine.org/en/stable/classes/class_engine.html), [@GlobalScope](https://docs.godotengine.org/en/stable/classes/class_%40globalscope.html), [Callable](https://docs.godotengine.org/en/stable/classes/class_callable.html), [Expression](https://docs.godotengine.org/en/stable/classes/class_expression.html), [EditorInterface](https://docs.godotengine.org/en/stable/classes/class_editorinterface.html), [Godot Logger](https://docs.godotengine.org/en/stable/classes/class_logger.html), [Godot JSON](https://docs.godotengine.org/en/stable/classes/class_json.html), and [LSP and DAP in Godot](https://docs.godotengine.org/en/stable/tutorials/editor/external_editor.html#lsp-dap-support).
