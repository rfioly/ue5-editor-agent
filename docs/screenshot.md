# `screenshot`: letting the agent see its own work

![the agent took this itself](screenshot.png)

This is the most practically useful thing in the project. Without it an agent can
only judge "did I change it correctly?" from `list_actors` return values — but
those values are what it just wrote, which is answering its own question. With a
screenshot it can replace "I said I fixed it" with "I looked, it is fixed".

## Why not `unreal.AutomationLibrary`

The intuitive answer is `take_high_res_screenshot()`, but that function belongs to
the **automation test framework**: it returns an `AutomationEditorTask` that only
completes while the test framework is ticking it. Called over Remote Execution it
returns `True` immediately, leaves a task on the heap that never finishes, and
produces **no error and no file on disk**. The `HighResShot` console command fails
the same way (a non-PIE editor viewport has no PlayerController to route it
through). Both paths were disproved experimentally — do not spend time on them.

## The flow that works

Pure Python, no automation framework, no PIE, no plugin:

```python
rt = unreal.new_object(unreal.TextureRenderTarget2D)   # transient, never enters the level package
rt.set_editor_property("size_x", 960)
rt.set_editor_property("size_y", 540)
rt.set_editor_property("render_target_format", unreal.TextureRenderTargetFormat.RTF_RGBA8)

loc, rot = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_level_viewport_camera_info()
cap = actors.spawn_actor_from_class(unreal.SceneCapture2D, loc, rot)
try:
    comp = cap.get_editor_property("capture_component2d")
    comp.set_editor_property("texture_target", rt)
    comp.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR)
    comp.capture_scene()
    unreal.RenderingLibrary.export_render_target(world, rt, out_dir, "shot.png")
finally:
    actors.destroy_actor(cap)      # mandatory — otherwise every screenshot leaves an actor behind
```

Three details that matter:

1. **A RenderTarget from `new_object` is 1×1** and exposes neither `resize_target`
   nor `init_auto_format`. Size it with
   `set_editor_property("size_x"/"size_y")` and nothing else.
2. **You must `spawn_actor_from_class` a real `SceneCapture2D`.** A
   `new_object(SceneCaptureComponent2D)` can be constructed, but it has no
   `register_component`; `capture_scene()` does not complain and exports a
   **pure white image**.
3. **`capture_source` must be `SCS_FINAL_COLOR_LDR`.** `SCS_SCENE_COLOR_HDR`
   yields linear-space data, so the exported PNG is uniformly dark and does not
   match what the viewport shows.

`get_level_viewport_camera_info()` is the only way to get "the screen the user is
actually looking at". When it is unavailable (editor window not focused, for
example) the tool falls back to framing the scene bounding box instead of failing
outright. The return value carries a `camera_source` field so you can tell which
one happened.

## Limits

The capture is the scene render only — **no Slate UI** (no panels, menus, or
Content Browser). Getting the interface in frame means an OS-level window capture,
which is a different road.

Open the returned path yourself: the tool deliberately does **not** load the image
into the model's context. That saves tokens, and more importantly it leaves
"should I look at this?" to the caller — a human, or a multimodal model — rather
than having a tool decide silently.
