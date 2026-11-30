"""Drop everything you have selected in the viewport onto one plane.

Select a few actors in the level editor, then:

    python examples/align_selected_on_ground.py                          # dry run, align z on the minimum
    python examples/align_selected_on_ground.py --mode average --apply
    python examples/align_selected_on_ground.py --to 120 --apply         # put them all at z=120

Nothing needs a label: `align_actors` and `transform_actors` fall back to the
editor's current selection when `labels` is empty, which is the whole point of the
selection tools.

Requires a running editor with Remote Execution enabled (see the README).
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
    ap.add_argument("--axis", default="z", choices=["x", "y", "z"])
    ap.add_argument(
        "--mode",
        default="min",
        choices=["min", "max", "center", "average"],
        help="min/max = the extreme, center = midpoint of extremes, average = the mean",
    )
    ap.add_argument("--to", type=float, default=None, help="absolute coordinate to place them at")
    ap.add_argument("--apply", action="store_true", help="actually move them (default is a dry run)")
    args = ap.parse_args()

    tools = build_tools(make_backend(Config.from_env()))

    selection = call(tools, "get_selection")
    if not selection.get("count"):
        print(selection.get("note") or "Nothing is selected in the editor.")
        return 1
    print(f"{selection['count']} actor(s) selected:")
    for actor in selection["actors"]:
        print(f"  {actor['label']:<28} {actor['class']:<22} {actor['location']}")

    if args.to is not None:
        # An explicit coordinate means "put them all exactly here" — that is a
        # transform, not an align.
        vector = [0.0, 0.0, 0.0]
        vector[{"x": 0, "y": 1, "z": 2}[args.axis]] = args.to
        result = call(tools, "transform_actors", location=vector, dry_run=not args.apply)
        moved = result.get("applied") or result.get("would_change") or []
        print(f"\n{args.axis}={args.to}: {len(moved)} actor(s) {'moved' if args.apply else 'would move'}")
        return 0

    if not args.apply:
        # align_actors has no dry run — it converges to one value and is one Ctrl+Z
        # away — so simulate the plan by printing where each axis value lands.
        values = [
            actor["location"][{"x": 0, "y": 1, "z": 2}[args.axis]]
            for actor in selection["actors"]
        ]
        if args.mode == "min":
            target = min(values)
        elif args.mode == "max":
            target = max(values)
        elif args.mode == "center":
            target = (min(values) + max(values)) / 2
        else:
            target = sum(values) / len(values)
        print(
            f"\nDry run: align {args.axis} {args.mode} -> {round(target, 6)}\n"
            f"  ({selection['count']} actor(s) would move). Re-run with --apply."
        )
        return 0

    result = call(tools, "align_actors", axis=args.axis, mode=args.mode)
    print(
        f"\nAligned {result['count']} actor(s) on {result['axis']} "
        f"({result['mode']}) to {result['target']}, moved {result['moved']}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
