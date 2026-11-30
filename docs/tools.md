# Tools

All 31 tools, grouped by what they operate on. Every one of them has been run
against a live UE 5.8.2 editor — the status table in the
[README](../README.md#verified) lists which behaviour was confirmed and how.

## Editor and actors

| Tool | What it does | Notes |
|---|---|---|
| `get_editor_state` | Engine version, project name, current level, actor count | read-only |
| `list_actors` | List level actors (label / class / location), with filters | read-only. Always call this first to get exact names |
| `spawn_actor` | Spawn an actor (class + location + rotation + label) | write, undoable |
| `set_actor_transform` | Move / rotate / scale one actor | write |
| `delete_actors` | Delete actors | **dry run by default** — see below |
| `duplicate_actor` | Duplicate an actor, optionally with a new label and relative offset | write |
| `rename_actor` | Change an actor's label, verified by reading it back | write |
| `get_actor_props` | Read properties, dot paths like `light_component.intensity` | read-only. Per-path errors; one bad path does not spoil the rest |
| `set_actor_props` | Write properties by dot path, read back afterwards | `applied` holds what was read back, not what was sent |
| `save_level` | Save the level explicitly | **never automatic** — see below |

## Viewport and selection

| Tool | What it does | Notes |
|---|---|---|
| `screenshot` | Render the viewport camera to a PNG, return its path | read-only. See [screenshot.md](screenshot.md) |
| `focus_viewport` | Move the viewport camera onto an actor | **side effect** — this changes what the user is looking at |
| `restore_viewport` | Set the camera back to exact coordinates | the undo for `focus_viewport` |
| `get_selection` | Read which actors are selected in the editor | the cheapest interface between a human and an agent |
| `select_actors` | Select / append to the selection | touches only the selection, not the level, not the undo stack |
| `align_actors` | Align a batch onto one value on one axis | falls back to the selection; needs ≥2 actors; moves one axis only |
| `transform_actors` | Move / rotate / scale a whole batch | **dry run by default**. For a single actor use `set_actor_transform` |

## Assets

| Tool | What it does | Notes |
|---|---|---|
| `find_assets` | Search `/Game`, filter by class | read-only. Returns `{path, class}` plus a class summary |
| `get_asset_props` | Read asset properties, dispatched by asset class | read-only. Texture size comes from `blueprint_get_size_*` |
| `rename_asset` | Rename / move a package, verified against disk | write. Refuses an existing destination |
| `rename_assets` | Batch rename: paths + one regex + replacement | **dry run by default**. Batch-internal collision refuses everything |
| `duplicate_asset` | Copy an asset to a new path | write. Original untouched |
| `delete_asset` | Delete assets or directories | **dry run by default**. Force Delete: no reference check, no undo |
| `find_asset_referencers` | Who references this asset | read-only. **Call before any rename or delete** |

## Material instances

| Tool | What it does | Notes |
|---|---|---|
| `get_material_params` | Enumerate every scalar / vector / texture / switch parameter | read-only. **Must run before writing** — names cannot be discovered otherwise |
| `set_material_params` | Write parameters on one instance, read every value back | validates names first; refuses the whole batch on a mismatch |
| `set_material_params_batch` | Apply one set of values across many instances | **dry run by default**. One bad target refuses everything |

## Escape hatches

| Tool | What it does | Notes |
|---|---|---|
| `run_python` | Execute arbitrary Python inside the editor | last resort |
| `list_toolsets` | List what the ToolsetRegistry has registered | read-only |
| `get_toolset_schema` | Full parameter schema for one toolset | read-only |
| `call_toolset_tool` | Call a ToolsetRegistry tool | effect depends on the tool |

## Three tools deliberately made inconvenient

Most tools should be as smooth as possible. These three are the opposite,
because the damage they can do is not undoable.

**`delete_actors` defaults to `dry_run=True`.** Actors deleted over Remote
Execution do not enter the editor undo stack — a `ScopedEditorTransaction` only
holds within one script, and once the call returns there is nothing to Ctrl+Z.
The default therefore returns a `would_delete` list only; deleting for real
requires an explicit `dry_run: false`. If any label in a batch is missing, the
whole batch is refused — deleting half leaves the caller unable to tell which
state the level is in.

**`set_actor_props` returns read-back values.** UE has a pile of setters that
silently ignore illegal values, or clamp and round and still report success. So
every write is followed by a `get_editor_property`, and `applied` holds what came
back. If every path fails it raises rather than returning a cheerful
`applied: {}`.

**`save_level` is never called automatically.** An agent that saves after every
step has no way back once a step is wrong, and the editor undo stack is not
reliable through Remote Execution. When to save is the caller's call.

## Why `focus_viewport` and `restore_viewport` are two tools

Moving the viewport has a side effect: it changes the picture the user is
looking at. Folding that into `screenshot` would mean a "read-only" tool quietly
moves the camera, so it is its own tool and the caller knows what it is changing.

Restoring must set coordinates exactly. Using `focus_viewport` with no label as
the restore is wrong: it recomputes the scene bounding box every time, so each
"restore" drifts further (measured: the camera went from `[-200, 0, 92]` to
`[-12600.91, -12600.0, -3264.58]`).

`focus_viewport` with no label also has to ignore world-spanning background
actors (`Landscape`, `SkyAtmosphere`, `ExponentialHeightFog`,
`WorldPartitionMiniMap`, `SkyLight`). A Landscape sits at `-100800 ~ 75600`, so
including it puts the centre 120,000 units away in empty terrain.

## Why the selection tools exist

Every batch operation needs a way to name a set of actors, and there are two
ways to name them: type labels, or click. Typing requires looking every label up
first; clicking is what the human is already doing. The latter is almost always
faster and less error-prone — `DirectionalLight` and `DirectionalLight2` differ
by one character and are entirely different objects.

So `align_actors` / `transform_actors` / `delete_actors` fall back to the
current selection whenever `labels` is empty. The flow is: the user clicks a few
things, the agent asks what is selected, and then acts.

`select_actors` goes the other way: the agent highlights things in the editor so
the user can see them, without hunting through the outliner. It touches only the
selection, never the level, and never the undo stack — so it needs no dry run.

**One trap found on a live editor:** `set_selected_level_actors` *replaces*. Its
docstring says "Clear the current world editor selection and select the provided
actors". Appending requires `set_actor_selection_state(actor, True)` per actor.
The first version of `clear=False` called it again and silently dropped the
previously selected actors. The test stub now reproduces the clearing semantics
too, otherwise offline tests and production fail in the same way.

## `align_actors` vs `transform_actors`

| | `align_actors` | `transform_actors` |
|---|---|---|
| Axes touched | only the one you name; the other two stay | whichever components you pass |
| Runs by default | yes — aligning is an idempotent "converge to one value" operation | **`dry_run=True`** |
| Why | a wrong alignment is one Ctrl+Z away and the result is visible | one batch, one wrong axis, everything flies off |

`transform_actors` has an asymmetry worth remembering: in `relative` mode,
`location` and `rotation` **add**, while `scale` **multiplies**. "Move right 100"
and "double the size" are different operations, and adding scale would turn
`[1,1,1] + [2,2,2]` into `[3,3,3]`, which is nobody's intent.

`align_actors` has four modes, and `average` is not `center`: for three points
`0 / 90 / 100`, `average` gives 63.333 and `center` gives 50 (the midpoint of
min and max). Both branches exist separately and both are asserted in tests.

## `rename_assets`: plan first, then act

Bulk renaming textures / material instances / outliner items is a request that
keeps resurfacing on the UE forums since 2015 and still has no built-in answer.

**The regex applies to the asset name only, never the directory.** So
`pattern: "^T_"` cannot mangle a path just because a directory happens to contain
`T_`.

**`dry_run=True` by default.** A batch has a much larger blast radius than a
single operation, so the default returns a `plan`: `source` / `destination` /
`old_name` / `new_name` per entry.

**Batch-internal collision checking — this was a real bug.** The first version
only checked whether the target already existed on disk, so this command
half-succeeded on a live editor:

```
assets = ["/Game/X/SM_Item_01", "/Game/X/SM_Item_02", "/Game/X/SM_Item_03"]
pattern = "_\\d+$", replacement = ""
```

All three collapsed to `SM_Item`: the first succeeded, the other two failed
because the target now existed — `renamed_count: 1, failed_count: 2`. A partial
success is the worst outcome, because the caller cannot tell which state it is
in. Worse, the dry run looked completely legal, since `SM_Item` did not exist
yet.

Collision detection now happens while building the **plan** (`_seen_targets`),
so a collision refuses the whole batch with "collides with xxx in this batch"
instead of failing one entry at a time.

**Assets the pattern does not match are not failures.** They simply do not enter
the plan and are counted separately as `skipped` — a batch mixing conforming and
non-conforming names is normal.

## Material instances: three designs that close off silent success

The second-ranked pain point from the research: one material with a hundred
instances, all needing the same parameter changed. The tools are easy; the
failure modes are not — and every one of them is silent. Three were measured:

**1. `set_material_instance_*_parameter_value` can return `False` after a write
that succeeded.** On a live editor,
`set_material_instance_scalar_parameter_value(mi, "Roughness", 0.8)` returned
`False`, and the very next read returned `0.800000011920929`. So the return value
is recorded in a `returned` field and **never used as the verdict**; success is
judged by reading back, and `readback` holds the value after the write.

**2. Writing an unknown parameter name does not raise, and reads back the
default.** `set_(mi, "NoSuchParam", 1.0)` returns `False` without raising;
`get_(mi, "NoSuchParam")` returns `1.0`. "Typo'd the name" and "wrote fine" are
indistinguishable from the return value. Both setters therefore enumerate real
names via `get_scalar_parameter_names` / `get_vector_parameter_names` /
`get_texture_parameter_names` / `get_static_switch_parameter_names` first, and
refuse the whole batch on a mismatch, listing the names that do exist. This is
also why `get_material_params` exists: there is no other way to discover names.

**3. Parent materials can be read but not written.** `get_*_parameter_names` and
`get_material_instance_*_value` work on a plain `Material` (returning the parent
defaults), but writing only means anything on an instance. `set_material_params`
checks the class and rejects a `Material` with a pointer to `run_python`.

Two more known edges:

- **`MaterialEditingLibrary` is a BlueprintFunctionLibrary, not an
  EditorSubsystem.** `unreal.get_editor_subsystem(unreal.MaterialEditingLibrary)`
  raises `TypeError: Parameter must be a 'Class'`. Call it as
  `unreal.MaterialEditingLibrary` directly.
- **`MaterialInstanceConstantFactoryNew` has no `initial_parent` property.**
  Passing one raises `Failed to find property 'initial_parent'`. Set the parent
  after creating the instance: `mi.set_editor_property("parent", mat)`.

`set_material_params` defaults to `dry_run=False` (single target, mandatory
read-back, contained risk); `set_material_params_batch` defaults to `dry_run=True`,
because touching dozens of assets makes a plan far cheaper than a recovery. The
batch form is all-or-nothing: missing asset, wrong class, or unknown parameter
name refuses the entire batch before any write. Neither saves to disk.

## Asset operations: why they look like this

Actors and assets are two entirely different things. Actors live in a level, have
a label, and respond to Ctrl+Z. Assets are packages on disk: operating on them
bypasses the editor undo stack and does **not** fix up references automatically.

**`get_asset_props` dispatches by asset class instead of using one global field
list.** The first version asked every asset for
`asset_import_data / dimensions / lod_group / base_material / …` and came back
with textures almost entirely MISSING and materials nearly the same — different
asset classes simply share no fields. Now textures report `size` (through
`blueprint_get_size_*`; a `dimensions` property does not exist in 5.8), `srgb`,
`compression_settings`, `lod_group`; materials report `blend_mode`,
`shading_model`, `opacity_mask_clip_value` and the four parameter groups; meshes
report LODs and triangle counts; blueprints report their parent class; unknown
classes take a fallback branch that lists their own declared methods. Fields that
cannot be read go into `errors` without spoiling the rest.

**`rename_asset` / `duplicate_asset` read the disk afterwards.** `delete_asset()`
has been observed returning `False` for an asset that was in fact deleted. So
neither trusts a return value: both verify with a two-way `does_asset_exist()`
check (new path exists, old path gone) and raise on disagreement. An existing
destination is refused outright rather than overwritten — overwriting silently
loses data.

**`delete_asset` defaults to `dry_run=True` and is all-or-nothing.** It is Force
Delete underneath: no reference check, closes asset editors, no undo. The default
returns a `would_delete` list (assets by path; directories with a count and the
first five entries). One missing path refuses the whole batch.

**`find_asset_referencers` is the prerequisite for the other two.** Renaming
redirects references, but only for assets already loaded; unloaded blueprints and
levels still hold the old path. So check references first — the note says either
"nothing else references this, renaming or deleting is safe" or "these reference
it … deleting will leave them broken".

**Paths never carry the `.AssetName` suffix.** `list_assets()` returns them with
it (`/Game/X/Copied.Copied`), while `AssetData.package_name` does not
(`/Game/X/Copied`). Tools speak the latter form everywhere and normalise incoming
paths with `split(".")[0]` before comparing, otherwise nothing ever matches. An
actor label is not an asset path, and passing `DirectionalLight` as one is caught
by validation.

## The ToolsetRegistry, honestly

The "830 official tools" figure circulating online does not hold in a default
configuration. Measured on UE 5.8.2 defaults:

```
2 toolsets, 11 tools total
    7  aimodule_toolset.toolsets.behavior_tree.BehaviorTreeTools
    4  ToolsetRegistry.AgentSkillToolset
```

More toolsets only register once the corresponding **Editor Toolset** plugins are
enabled. These three tools are therefore a "look here when the dedicated tools
fall short", not the main path.

Its async result shape (measured):

```
ToolCallAsyncResultString
  ├── is_complete : bool      # immediately True — synchronous, no polling
  ├── value       : str
  ├── error       : str
  ├── get_value_as_json_string()
  └── on_completed / broadcast_on_completed_if_complete
```
