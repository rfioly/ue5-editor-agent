"""打包一致性测试 —— 抓那类「本地全绿、pip 装完就死」的问题。

这些测试不测功能，测的是「别人 `pip install` 之后能不能用」。四条都是
真实事故换来的：

1. `ue5_remote.py` 躺在仓库根目录，`remote_exec` 后端靠 `from ue5_remote
   import EditorSession` 取它。`[tool.setuptools] packages` 只列了
   `ue5_agent` 和 `ue5_agent.backends`，于是 wheel 里根本没有这个文件。
   本仓库里 `sys.path` 修一下就能 import，测试全绿；从 PyPI 装到干净
   venv 里跑 `ue5-agent check`，得到的是
   `远程执行失败（get_editor_state）：No module named 'ue5_remote'`。
   核心功能对外完全不可用，而 151 条测试一条都没响。

2. `pyproject.toml` 的 version 与 `ue5_agent/__init__.py` 的 `__version__`
   各写一份，靠人记得同步。

3. `serverInfo.version` 曾经硬编码 `"0.1.0"`，包发到 0.2.0 后客户端看到的
   仍是 0.1.0（这一条在 test_mcp_server.py 里守）。

4. README 里 `](docs/tools.md)` 这类相对链接在 GitHub 上能点，在 PyPI
   项目页上全是 404 —— PyPI 只提供 README 正文，不带仓库文件。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = ROOT / "pyproject.toml"
README = ROOT / "README.md"


def _pyproject_text() -> str:
    return PYPROJECT.read_text(encoding="utf-8")


def _declared_top_level_modules() -> set[str]:
    """从 [tool.setuptools] 读出会被装进 wheel 的顶层模块名。

    packages 里的 "ue5_agent" 贡献 "ue5_agent"；py-modules 里的
    "ue5_remote" 贡献 "ue5_remote"。
    """
    text = _pyproject_text()
    names: set[str] = set()

    m = re.search(r"^packages\s*=\s*\[(.*?)\]", text, re.S | re.M)
    if m:
        for item in re.findall(r'"([^"]+)"', m.group(1)):
            names.add(item.split(".")[0])

    m = re.search(r"^py-modules\s*=\s*\[(.*?)\]", text, re.S | re.M)
    if m:
        for item in re.findall(r'"([^"]+)"', m.group(1)):
            names.add(item.strip())

    return names


def _local_imports_of_root_modules() -> set[str]:
    """扫 ue5_agent/ 下所有 `from X import ...` / `import X`，挑出指向
    仓库根目录里真实存在的 .py 文件的那些。"""
    root_modules = {p.stem for p in ROOT.glob("*.py")}
    used: set[str] = set()
    for path in (ROOT / "ue5_agent").rglob("*.py"):
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            m = re.match(r"from\s+([A-Za-z_][\w]*)\s+import\b", stripped)
            if not m:
                m = re.match(r"import\s+([A-Za-z_][\w]*)", stripped)
            if not m:
                continue
            name = m.group(1)
            if name in root_modules:
                used.add(name)
    return used


def test_every_root_module_the_code_imports_is_actually_packaged():
    """根目录的 .py 被 import 了，就必须写进 py-modules，否则 wheel 里没有。"""
    used = _local_imports_of_root_modules()
    assert used, "没扫到任何根目录模块的 import —— 扫描逻辑坏了"
    declared = _declared_top_level_modules()

    missing = sorted(used - declared)
    assert not missing, (
        "这些根目录模块被 ue5_agent/ 里的代码 import，却没写进 "
        f"[tool.setuptools] py-modules，wheel 里不会有：{missing}。"
        "本地能跑是因为仓库根目录在 sys.path 上，pip 装完之后会 "
        "ModuleNotFoundError。"
    )


def test_pyproject_version_matches_dunder_version():
    """两个地方各写一份版本号，必须一致。"""
    sys.path.insert(0, str(ROOT))
    try:
        import ue5_agent
    finally:
        sys.path.pop(0)

    m = re.search(r'^version\s*=\s*"([^"]+)"', _pyproject_text(), re.M)
    assert m, "pyproject.toml 里没有 version 字段"
    assert m.group(1) == ue5_agent.__version__, (
        f"pyproject.toml 写 {m.group(1)}，ue5_agent.__version__ 写 "
        f"{ue5_agent.__version__} —— 发布出去的版本号会与代码自报的不一致"
    )


def test_readme_has_no_relative_links():
    """README 里的链接必须是绝对地址。

    PyPI 项目页只渲染 README 正文，不带仓库里的 docs/ 与 examples/，
    相对链接在那里全是 404。GitHub 上正常、PyPI 上全死，很难自己发现。
    """
    text = README.read_text(encoding="utf-8")
    bad = [
        target
        for target in re.findall(r"\]\(([^)\s]+)\)", text)
        if not target.startswith(("http://", "https://", "#", "mailto:"))
    ]
    assert not bad, (
        "README 里有相对链接，PyPI 项目页上会 404（GitHub 上却正常）："
        f"{bad}"
    )


def test_readme_images_are_served_as_bytes_not_html_pages():
    """README 里的图片地址必须直接返回图片字节。

    `github.com/.../blob/.../x.png` 返回的是一个 HTML 页面，`<img src>` 指
    过去拿到的不是像素 —— PyPI 上显示成碎图，GitHub 上却能正常渲染，所以
    只有装个包看 PyPI 页面才会发现。

    badge（`.../badge.svg`、shields.io）本身就是图片字节，不受这条约束；
    这里只拦「指向仓库文件、却用了页面地址」的那种。
    """
    text = README.read_text(encoding="utf-8")
    images = re.findall(r"!\[[^\]]*\]\(([^)\s]+)\)", text)
    assert images, "README 里一张图都没有 —— 这个项目靠截图说服人"

    offenders = [
        url for url in images
        if "github.com" in url
        and "/blob/" in url
        and "raw.githubusercontent.com" not in url
    ]
    assert not offenders, (
        "这些图片用了 github.com 的页面地址而不是 raw 直链，"
        f"渲染出来是碎图：{offenders}"
    )
