"""Print every material instance under a folder side by side, so parameter drift shows up.

The motivating case: forty instances of M_Rock, and three of them have Roughness
0.9 because somebody was testing something at 2am.

    python examples/audit_material_params.py --folder /Game/Materials
    python examples/audit_material_params.py --folder /Game/Materials --param Roughness

Requires a running editor with Remote Execution enabled (see the README).

Note `get_material_params` reads the *effective* value, which is what the renderer
uses — not necessarily what was written into the instance.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
from collections import Counter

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
    ap.add_argument("--folder", required=True, help="asset folder, e.g. /Game/Materials")
    ap.add_argument("--param", default="", help="only report this parameter name")
    ap.add_argument("--limit", type=int, default=100)
    args = ap.parse_args()

    tools = build_tools(make_backend(Config.from_env()))

    found = call(
        tools,
        "find_assets",
        path=args.folder,
        class_name="MaterialInstanceConstant",
        limit=args.limit,
    )
    assets = found.get("assets", [])
    if not assets:
        print(f"No material instances under {args.folder}")
        return 0
    print(f"{found['total_matched']} instance(s) under {args.folder}, inspecting {len(assets)}\n")

    # parameter name -> list of (instance, value)
    seen: dict[str, list[tuple[str, object]]] = {}

    for asset in assets:
        info = call(tools, "get_material_params", asset=asset["path"])
        name = asset["path"].rsplit("/", 1)[-1]
        counts = {k: len(v) for k, v in info.items() if isinstance(v, dict) and v}
        print(f"  {name:<24} {info.get('total', 0):>3} param(s)  {counts}")
        for kind in ("scalar", "vector", "texture", "static_switch"):
            for key, value in (info.get(kind) or {}).items():
                if args.param and key != args.param:
                    continue
                seen.setdefault(key, []).append((name, value))

    if not seen:
        print(f"\nNo parameter named {args.param!r} on any of them.")
        return 0

    print(f"\n{'parameter':<22} {'value':<34} instances")
    print("-" * 78)
    odd = 0
    for key in sorted(seen):
        rows = seen[key]
        tally = Counter(json.dumps(v, sort_keys=True, default=str) for _, v in rows)
        for value, n in tally.most_common():
            marker = "" if n == len(rows) else "  <- differs"
            if marker:
                odd += 1
            print(f"{key:<22} {value:<34} {n}/{len(rows)}{marker}")

    if odd:
        print(
            f"\n{odd} parameter value(s) are not shared by every instance. "
            "Use set_material_params_batch to line them up — it plans first and "
            "refuses the whole batch if one target is wrong."
        )
    else:
        print("\nEvery instance agrees on every parameter. Nothing to fix.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
