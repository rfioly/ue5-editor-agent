"""零依赖测试运行器。

为什么不用 pytest：原型阶段希望「clone 下来就能验证」，不装任何东西。
所有 test_*.py 里的 test_* 函数都是 pytest 兼容写法，装了 pytest 也能直接 `pytest tests/`。

用法：python tests/run_all.py
"""

from __future__ import annotations

import importlib
import sys
import traceback
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parent))
sys.path.insert(0, str(TESTS_DIR))


def main() -> int:
    modules = sorted(p.stem for p in TESTS_DIR.glob("test_*.py"))
    passed = failed = 0
    failures: list[tuple[str, str]] = []

    for module_name in modules:
        module = importlib.import_module(module_name)
        cases = sorted(
            (name, obj) for name, obj in vars(module).items()
            if name.startswith("test_") and callable(obj)
        )
        print(f"\n=== {module_name} （{len(cases)} 个用例）===")
        for name, fn in cases:
            try:
                fn()
            except Exception:  # noqa: BLE001
                failed += 1
                failures.append((f"{module_name}::{name}", traceback.format_exc()))
                print(f"  FAIL  {name}")
            else:
                passed += 1
                print(f"  ok    {name}")

    print("\n" + "=" * 70)
    for location, tb in failures:
        print(f"\n--- {location} ---")
        print(tb)
    print(f"通过 {passed} / 失败 {failed}")
    print("=" * 70)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())