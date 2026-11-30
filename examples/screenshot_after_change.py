"""Change something, then take a picture of it, and put the camera back.

This is the loop the whole screenshot tool exists for: an agent that can check its
own work instead of assuming it worked.

    python examples/screenshot_after_change.py --actor DirectionalLight --intensity 12
    python examples/screenshot_after_change.py --actor DirectionalLight --intensity 12 --out C:/tmp/shot.png

Requires a running editor with Remote Execution enabled (see the README).

The camera is moved with focus_viewport, which is why the previous camera position
is returned and restored with restore_viewport in a finally block — focus_viewport
is not its own inverse.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from ue5_agent.backends import make_backend  # noqa: E402
from ue5_agent.config import Config  # noqa: E402
from ue5_agent.tools import build_tools, execute_tool  # noqa: E402


def call(tools, name: str, **arguments) -> dict:
    ok, text = execute_tool(tools, name, arguments)
    if not ok:
        raise SystemExit(text)
    return json.loads(text)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--actor", required=True, help="actor label, e.g. DirectionalLight")
    ap.add_argument("--path", default="light_component.intensity", help="dot path to write")
    ap.add_argument("--intensity", type=float, required=True, help="value to write")
    ap.add_argument("--out", default="", help="file name inside the screenshot folder")
    ap.add_argument("--width", type=int, default=960)
    ap.add_argument("--height", type=int, default=540)
    ap.add_argument("--keep", action="store_true", help="leave the new value in place instead of undoing it")
    args = ap.parse_args()

    tools = build_tools(make_backend(Config.from_env()))

    before = call(tools, "get_actor_props", actor_label=args.actor, paths=[args.path])
    previous = (before.get("properties") or {}).get(args.path)
    print(f"{args.actor}.{args.path} = {previous}")

    written = call(tools, "set_actor_props", actor_label=args.actor, properties={args.path: args.intensity})
    applied = (written.get("applied") or {})
    print(f"wrote {args.intensity} -> read back {applied.get(args.path)}")
    for path, error in (written.get("failed") or {}).items():
        print(f"  FAILED {path}: {error}")

    # focus_viewport hands back where the camera was; restore_viewport is the only
    # reliable way back, because focus_viewport with no label recomputes the scene
    # bounds every call and drifts further each time.
    focus = call(tools, "focus_viewport", actor_label=args.actor, distance=600.0)
    try:
        shot = call(
            tools,
            "screenshot",
            width=args.width,
            height=args.height,
            file_name=args.out or "after_change.png",
        )
        print(f"\n{shot['width']}x{shot['height']}  {shot['bytes']} bytes")
        print(f"  {shot['path']}")
        print(f"  camera came from: {shot['camera_source']}  {shot['camera_location']}")
    finally:
        call(
            tools,
            "restore_viewport",
            location=focus["previous_location"],
            rotation=focus["previous_rotation"],
        )
        print("\ncamera restored")

    if not args.keep and previous is not None:
        call(tools, "set_actor_props", actor_label=args.actor, properties={args.path: previous})
        print(f"{args.actor}.{args.path} back to {previous}  (--keep to leave the new value)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
