# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.0] — 2026-11-30

The release where the tool went from "spawn a light" to "operate a level".

### Added

**Screenshot** — the agent can look at what it just did.

- `screenshot(width, height, output_dir, file_name, fov)` renders the current
  editor viewport to a PNG and returns its path. Camera is read from
  `get_level_viewport_camera_info`, so it captures the view the user is
  actually looking at.
- Works without PIE, without a C++ plugin, and without leaving an actor behind:
  a temporary `SceneCapture2D` is spawned, used, and destroyed in a `finally`
  block. A transient render target is resized via `set_editor_property` because
  `new_object` targets are 1×1 and expose neither `resize_target` nor
  `init_auto_format`.

**Selection and batch transforms** — 4 tools.

- `get_selection`, `select_actors`, `align_actors`, `transform_actors`.
- Every batch tool falls back to the editor selection when `labels` is omitted,
  so a user can click three things and say "align these".
- `transform_actors` defaults to `dry_run=True`.

**Material parameters** — 3 tools, researched from a real pain point (a hundred
instances of one material needing one parameter changed).

- `get_material_params`, `set_material_params`, `set_material_params_batch`.
- Setters record the engine return value in `returned` and judge success only
  by reading the value back into `readback`.
- Parameter names are validated against `get_*_parameter_names` before any
  write, because writing an unknown name silently succeeds and reads back the
  default.

**Asset operations** — 6 tools.

- `rename_asset`, `rename_assets` (regex batch, plan-first), `duplicate_asset`,
  `delete_asset`, `find_asset_referencers`, `get_asset_props`.
- `rename_assets` applies the regex to the asset name only, never the directory
  path, and refuses the whole batch if two assets would collide on one target
  name.
- `get_asset_props` dispatches by class because probing a texture for material
  fields returns nothing useful on a live editor.

**Actor operations** — 7 tools.

- `get_actor_props` / `set_actor_props` walk dot paths such as
  `light_component.intensity`. `set_actor_props` always reads back.
- `delete_actors` (dry run by default; Remote Execution deletions do not enter
  the undo stack), `duplicate_actor`, `rename_actor`, `save_level`,
  `focus_viewport` / `restore_viewport`.

### Changed

- `find_assets` now returns `{path, class}` objects plus a `class_summary`, and
  reports the true `total_matched` even when `limit` truncates the list.
  Previously it returned bare path strings, so a model could not tell a
  material from a texture, and the total was a page size rather than a total.
- `find_assets` gained a `class_name` filter.
- Scene-bounds framing now ignores world-spanning background actors
  (`Landscape`, `SkyAtmosphere`, `ExponentialHeightFog`, …). Without the filter
  a World Partition level put the camera 120,000 units away.

### Fixed

- `ue5-agent check` / `demo` crashed with `UnicodeEncodeError` on a Chinese
  Windows console, because `✓` (U+2713) and `✗` (U+2717) are not in GBK. All
  progress markers are now `[ok]` / `[x]`.
- `--backend` only accepted `bridge` / `mock`, but `bridge` had been removed
  from the backend registry — passing the real backend name was rejected by
  argparse. Now `remote_exec` / `mock`.

### Packaging

- `LICENSE` (Apache-2.0), `pyproject.toml`, `.github/workflows/ci.yml`,
  `.gitattributes`, `docs/screenshot.png`.
- CI runs 151 tests on Windows and Linux across Python 3.9 / 3.11 / 3.13.
- `examples/` — four runnable scripts (batch rename, material audit, align
  selection, screenshot-after-change) plus `tests/test_examples.py`, so the
  scripts cannot rot.
- `CHANGELOG.md`, and `docs/` split out of the README (architecture, tools,
  screenshot, pitfalls) to keep the front page short.

**31 tools, 151 tests, zero third-party dependencies.** Verified against
UE 5.8.2 on Windows 10.

## [0.1.0] — 2026-09-17

First working version: `get_editor_state`, `list_actors`, `spawn_actor`,
`set_actor_transform`, `find_assets`, `run_python`, and the three toolset
tools. Nine tools, 57 tests, MCP server over stdio, and a `ScriptedLLM` so the
agent loop can be tested without an API key.

[0.2.0]: https://github.com/rfioly/ue5-editor-agent/releases/tag/v0.2.0
[0.1.0]: https://github.com/rfioly/ue5-editor-agent/releases/tag/v0.1.0
