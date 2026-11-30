"""Rename every texture in a folder so they share one prefix.

Prints the plan first and touches nothing. Add --apply when the plan looks right.

    python examples/batch_rename_textures.py --folder /Game/Textures --from "^T_" --to "TEX_"
    python examples/batch_rename_textures.py --folder /Game/Textures --from "^T_" --to "TEX_" --apply

Requires a running editor with Remote Execution enabled (see the README).

The interesting part is that `rename_assets` refuses the whole batch if two assets
would collapse onto one target name, so this script never has to worry about
half-succeeding.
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
    """Run a tool through the same path the agent uses: errors come back as text."""
    ok, text = execute_tool(tools, name, arguments)
    if not ok:
        raise SystemExit(text)
    return json.loads(text)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--folder", required=True, help="asset folder, e.g. /Game/Textures")
    ap.add_argument("--from", dest="pattern", required=True, help="regex applied to the asset name only")
    ap.add_argument("--to", dest="replacement", default="", help="replacement; use r'\\1' for backreferences")
    ap.add_argument("--apply", action="store_true", help="actually rename (default is a dry run)")
    args = ap.parse_args()

    tools = build_tools(make_backend(Config.from_env()))

    found = call(tools, "find_assets", path=args.folder, class_name="Texture2D", limit=200)
    paths = [a["path"] for a in found.get("assets", [])]
    if not paths:
        print(f"No Texture2D under {args.folder}")
        return 0
    print(f"{found['total_matched']} texture(s) under {args.folder}, showing {len(paths)}\n")

    plan = call(
        tools,
        "rename_assets",
        assets=paths,
        pattern=args.pattern,
        replacement=args.replacement,
        dry_run=True,
    )
    for item in plan.get("plan", []):
        print(f"  {item['old_name']}  ->  {item['new_name']}")
    if plan.get("skipped"):
        print(f"\n  {plan['skipped']} asset(s) did not match the pattern (counted, not a failure)")
    print(f"\n{plan.get('count', 0)} would change.")

    if not args.apply:
        print("Dry run. Re-run with --apply to do it.")
        return 0

    done = call(
        tools,
        "rename_assets",
        assets=paths,
        pattern=args.pattern,
        replacement=args.replacement,
        dry_run=False,
    )
    renamed = done.get("renamed", [])
    failed = done.get("failed", [])
    print(f"\nRenamed {len(renamed)}, failed {len(failed)}")
    for item in failed:
        print(f"  FAILED {item}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
