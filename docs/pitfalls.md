# Pitfalls encountered while building this

Thirty-two things that cost real time. Most were found by running against a live
editor, and several would have shipped silently if the tests had been trusted
alone. They are kept here because every one of them is a trap the next person
will walk into.

## Code generation

**1. Brace-escaping disaster.** Templates initially mixed in `str.format`. The
generated Python is full of dict literals `{...}`, which collide with format
placeholders: one site escaped correctly, another did not, and the output became
`_result = {{"ok": False}}` (a set containing a dict) → `TypeError: unhashable
type: 'dict'` at runtime. Worse, the exception happened *before* the `try` block,
so there was no error output at all. Everything now uses `string.Template`'s
`$name`, and a test pins it down with `compile()`.

**2. Testing syntax is not enough.** Code that passes `compile()` can still blow
up at runtime. `tests/fake_unreal.py` (a fake `unreal` module) exists so generated
snippets are really `exec`'d — that is the only thing that catches the class of
bug above.

**3. `json.dumps` defaults to `ensure_ascii=True`.** Chinese text becomes
`\uXXXX`, which makes generated code unreadable and problems undebuggable.
Strings always pass `ensure_ascii=False`.

## Transport

**4. Windows UDP ICMP reflection.** Sending UDP to a port nobody listens on
produces an ICMP port-unreachable, which Windows surfaces as `WSAECONNRESET
(10054)` on the *next* `recvfrom` — interrupting the receive loop so that even a
reply that did arrive is never read. Requires `ioctl(SIO_UDP_CONNRESET, 0)`.

**5. Multicast probing and unicast probing need separate sockets**, or the ICMP
from the unicast probe poisons the multicast path.

**6. `127.0.0.1:6766` is not a TCP port.** It is the UDP multicast receive port.
The TCP command channel runs the other way and its port is chosen by the client.

## ToolsetRegistry

**7. `execute_tool`'s `tool_name` takes the short name, without the toolset
prefix.** Measured:

- `("ToolsetRegistry.AgentSkillToolset", "ToolsetRegistry.AgentSkillToolset.ListSkills")` → `error: Unknown tool ...`
- `("ToolsetRegistry.AgentSkillToolset", "ListSkills")` → success

But `get_all_toolset_json_schemas()` / `get_toolset_schema()` hand out the full
name, so the backend strips the prefix to accept both spellings.

The related lesson: **this error does not raise.** It hides in the returned
object's `error` attribute, while `is_complete` stays `True`. A first probe that
only reads `is_complete` and `value` concludes success while the call is failing
every time. Always read `error`.

## Actors

**8. Same-label actors silently modify the wrong object.** UE's `set_actor_label`
does not deduplicate, so spawning twice with one label really does produce two
identically-named actors (observed). Lookup by label takes the first match — which
silently edits the wrong actor, the hardest class of bug to find. `set_actor_transform`
now detects multiple matches, raises, and lists their locations rather than
guessing.

**9. `set_selected_level_actors` replaces, it does not append.** Its docstring is
explicit: *"Clear the current world editor selection and select the provided
actors"*. To add to the selection, call `set_actor_selection_state(actor, True)`
per actor. The first version of `clear=False` called it again and dropped whoever
was already selected. The test stub must reproduce the clearing semantics too, or
offline and production fail identically and invisibly.

**10. Validate arguments before touching world state.** `align_actors` initially
resolved labels / selection first and validated `axis` afterwards. Passing
`axis="w"` then reported "align needs at least 2 actors, got 0" — a message
pointing entirely at the scene. A caller (especially a model that is not reading
the source) goes off to inspect the level instead of fixing its own argument.
Order must be: **validate parameters, then touch the world.**

**11. `average` and `center` are not the same thing.** For `0 / 90 / 100`,
`average` is 63.333… and `center` is 50. Both are "centred", one is the mean and
one is the midpoint of the extremes. If you want both, do not hide them behind one
name; and assert them separately or breaking one goes unnoticed.

**12. Three decimals is not enough.** `align_actors` reported its target as
`round(..., 3)`. The mean 63.3333 became 63.333, so a caller writing that value
back landed 0.0003 away from where the batch actually aligned — invisible in the
editor, but the error accumulates when it feeds relative offsets. Now
`round(..., 6)`.

## Viewport and screenshot

**13. `unreal.AutomationLibrary`'s screenshot API is a hollow promise inside
Remote Execution.** `take_high_res_screenshot()` returns a truthy value and an
`AutomationEditorTask`, but that task only completes while the automation test
framework ticks it; the `HighResShot` console command is silently inert as well.
Both are "no error, no file", which makes it very easy to conclude your path is
wrong. Screenshots go through `SceneCapture2D` + a transient RenderTarget instead
(see [screenshot.md](screenshot.md)).

**14. A World Partition level's bounding box throws the camera into the
wilderness.** The Landscape in one test level sits in `-100800 ~ 75600`, which
pushes the scene centre more than 120,000 units away; "frame the whole level" put
the viewport over empty terrain, and so did the `scene_bounds` fallback in
`screenshot`. Both templates now drop world-spanning background classes
(`Landscape` / `SkyAtmosphere` / `ExponentialHeightFog` / `WorldPartitionMiniMap` /
`SkyLight`) before computing the box, falling back to the full set only if nothing
remains.

**15. You cannot restore a viewport with the "frame everything" action.**
`focus_viewport` with no label recomputes the bounding box every time, so using it
as an undo drifts further with each call (measured: the camera moved from
`[-200, 0, 92]` to `[-12600.91, -12600.0, -3264.58]`). `restore_viewport` exists
to set coordinates exactly, with no inference.

## Level persistence and PIE

**16. `save_current_level()` has a precondition.** Its docstring reads "Must
already be saved at lease once to have a valid path" — a level that has never been
saved manually returns `False`. When both save paths fail, `save_level` says so
and tells you to Save As once, rather than reporting a bare failure.

**17. PIE is a bad fit for a tool.** `editor_request_begin_play()` is
asynchronous — `is_in_play_in_editor()` is still `False` immediately after the
call. Worse, while PIE is running the asset subsystem's `make_directory` /
`list_assets` / `load_asset` all stop working and `get_all_level_actors()` returns
nothing useful. An editor in PIE effectively disables every other tool, so this
line was abandoned entirely.

## Assets

**18. `get_editor_property("dimensions")` does not exist on Texture2D.** On 5.8 it
raises `Failed to find property 'dimensions'`. The only way to get the size is
`blueprint_get_size_x()` / `blueprint_get_size_y()`. Likewise `get_size_x` /
`get_size_y` / `blueprint_get_texture_source` do not exist. That is why
`get_asset_props` dispatches per asset class instead of applying one global field
list — the latter returns a wall of MISSING on a live editor.

**19. `rename_asset` takes exactly two arguments.** A third raises
`TypeError: rename_asset() takes at most 2 arguments (3 given)`. Also,
`find_asset_data()`'s `asset_class` is `None` for World assets; use
`asset_class_path.asset_name` to identify the class.

**20. Do not trust `delete_asset()`'s return value.** It has been observed
returning `False` for an asset that really was deleted, and returning `False` then
`True` within one batch while both were in fact deleted. So `rename_asset` /
`duplicate_asset` verify by reading the disk after writing (`does_asset_exist` in
both directions) rather than believing a return value.

**21. Asset paths come in two shapes.** `list_assets()` returns them with the
`.AssetName` suffix (`/Game/X/Copied.Copied`), while `AssetData.package_name` has
none (`/Game/X/Copied`). Tools use the suffix-free form everywhere and normalise
incoming paths with `split(".")[0]` — otherwise nothing ever matches.

**22. `delete_directory` only works on an empty directory.** While cleaning probe
leftovers, `/Game/__ProbeMI__` kept reporting `delete_directory: False` because
assets were still inside. The order is: `list_assets`, then `load_asset` +
`delete_loaded_asset` for each, and only then
`EditorAssetLibrary.delete_directory(root)`.

**23. Bulk operations must detect collisions while building the plan, not while
executing.** The first `rename_assets` only checked whether the target already
existed on disk, so three assets collapsing onto one name showed a legal dry run
and then half-succeeded. Collisions between entries of the same batch are now
detected during plan construction and refuse the whole batch.

**24. `\1` means different things in the two languages.** When the caller passes
`replacement="\\1"` intending a regex backreference, writing the literal
`"_v\1"` in Python source makes Python interpret it as an octal escape `\x01`
before the engine ever sees it. Write `r"_v\1"`. On a live editor this showed up
as three assets colliding on one target name — caught by the collision check,
otherwise it would have left assets with control characters in their names.

## Material parameters

**25. Material parameter setters cannot be trusted.** `set_material_instance_scalar_parameter_value`
returns `False` after a write that succeeded. This is not intermittent — it
reproduces reliably. The value is recorded separately in `returned`, and the
verdict always comes from an immediately following read.

**26. Writing an unknown material parameter name passes silently.**
`set_(mi, "NoSuchParam", 1.0)` does not raise, and `get_(mi, "NoSuchParam")`
returns the default `1.0`. "Wrong name" and "wrote fine" are indistinguishable
from the return value; only enumerating the names catches it. This also explains
why the `get_*_parameter_names` functions are essential — in 5.8 **they are the
only** way to enumerate parameter names
(`get_material_instance_scalar_parameter_names` does not exist).

**27. `MaterialEditingLibrary` is not an EditorSubsystem.** It is a
BlueprintFunctionLibrary; passing it to `unreal.get_editor_subsystem(...)` raises
`TypeError: NativizeClass: Cannot nativize 'MaterialEditingLibrary' as 'Class'
(allowed Class type: 'EditorSubsystem')`. Call `unreal.MaterialEditingLibrary`
statically.

**28. `MaterialInstanceConstantFactoryNew` has no `initial_parent` property.**
Passing one raises `Failed to find property 'initial_parent'`. The way to set a
parent is to `create_asset(...)` first, then
`mi.set_editor_property("parent", mat)`. Similarly, `MaterialInstanceConstant` has
no `physical_material` — the correct name is `phys_material`.

## Tests

**29. A fake actor subsystem must deep-copy.** The stub was `list(class_attribute)`,
which copies the list but not the actors inside it, and renaming/mutating is an
in-place operation on those objects. One test renamed `Floor` to something else
and every later test could no longer find `Floor`. It must be `copy.deepcopy`.

**30. A fake engine must copy the real engine's *weird* shape, not a plausible
one.** The fake Texture2D originally exposed a `dimensions` attribute because it
sounded right; offline tests all passed and the first live run raised
`Failed to find property 'dimensions'`. The stub now only has
`blueprint_get_size_x/y`, and calling it on a non-texture raises `AttributeError`
— so a template depending on a non-existent API fails offline too.

**31. Missing fields in the mock level become hidden KeyErrors.** Batch transforms
read and rewrite rotation and scale, so the mock's level records had to grow those
fields. A "read then write" template raised `KeyError` offline while the real
engine would have been fine — a divergence worse than a plain test failure,
because it sends you looking at the wrong thing.

**32. Windows consoles with a Chinese code page crash on `print` containing ✓ /
✗.** The default GBK code page cannot encode `U+2713` / `U+2717`, so
`print("连接成功 ✓")` raises `UnicodeEncodeError` — usually on the very line that
was about to report success, which looks like a connection failure. All console
output now uses ASCII markers (`[ok]` / `[x]`) and those two characters no longer
appear in the source.

## Packaging

**33. A module at the repo root is invisible to a green test suite.** `ue5_remote.py`
sits beside `pyproject.toml`, and the `remote_exec` backend imports it lazily.
`[tool.setuptools] packages` listed only `ue5_agent` and `ue5_agent.backends`, so
the file never entered the wheel — but `tests/run_all.py` puts the repo root on
`sys.path`, so all 151 tests passed while every `pip install` user got
`No module named 'ue5_remote'` on their first real editor call. The fix is one
line, `py-modules = ["ue5_remote"]`; the lesson is that a test suite which runs
from the working tree cannot see packaging bugs at all. It has to be installed
and imported from somewhere else.

**34. Installing into a venv and importing is not enough — you have to leave the
repo directory.** The first version of the `package` CI job built the wheel,
installed it, and ran `import ue5_remote`, which printed
`D:\_work\agent\ue5_remote.py` — the working tree, because the checkout was still
`cwd` and therefore still `sys.path[0]`. It passed. The version that actually
catches the bug does `cd "$RUNNER_TEMP/elsewhere"` first and then asserts that
`Path(mod.__file__).parent` contains `site-packages`, so a working-tree import
fails the assertion instead of satisfying it. Verified by deleting `py-modules`
again: the job fails with the same `ModuleNotFoundError` a user sees.

**35. A `try/except` that catches `ValueError` around a call that always raises
`ValueError` is not error handling, it is a comment.** `ue5_remote.py` carried
`sock.ioctl(SIO_UDP_CONNRESET, 0)` inside `except (OSError, AttributeError,
ValueError): pass`. CPython's `socket.ioctl()` supports exactly three control
codes — `SIO_RCVALL`, `SIO_KEEPALIVE_VALS`, `SIO_LOOPBACK_FAST_PATH` — and
`0x9800000C` is not one of them, so the line raised `ValueError` on every call
and the `except` swallowed it. The comment above it said "must be turned off";
nothing was ever turned off. The real protection was, and is, `except
ConnectionResetError: continue` in `collect()`. The fix calls `WSAIoctl` through
`ctypes` — which does return `0` — and `tests/test_wire.py` fails if anyone puts
the old line back. **A silent `except` around an unverified call is
indistinguishable from a no-op, and it will outlive everyone who knew better.**
