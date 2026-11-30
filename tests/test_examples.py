"""The example scripts are documentation people will actually run, so they get tested too.

Two kinds of check:
  - every example imports cleanly and its argparse accepts --help
  - the two examples whose output is deterministic run end to end against the mock
    backend and print what they promise

The other two need a real editor selection or a real screenshot, so they are only
checked for importability — a fake success there would prove nothing.
"""

import pathlib
import subprocess
import sys

EXAMPLES = pathlib.Path(__file__).resolve().parent.parent / "examples"
ROOT = EXAMPLES.parent


def _run(script, *args):
    env = {
        "PYTHONIOENCODING": "utf-8",
        "UE5_AGENT_BACKEND": "mock",
        "PATH": __import__("os").environ.get("PATH", ""),
        "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", ""),
    }
    return subprocess.run(
        [sys.executable, str(EXAMPLES / script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(ROOT),
        env=env,
        timeout=120,
    )


def test_every_example_is_listed_and_importable():
    names = sorted(p.name for p in EXAMPLES.glob("*.py"))
    assert names == [
        "align_selected_on_ground.py",
        "audit_material_params.py",
        "batch_rename_textures.py",
        "screenshot_after_change.py",
    ], f"examples 目录内容变了：{names}"


def test_every_example_has_a_help_screen():
    for name in sorted(p.name for p in EXAMPLES.glob("*.py")):
        done = _run(name, "--help")
        assert done.returncode == 0, f"{name} --help 失败：{done.stderr}"
        assert "usage:" in done.stdout.lower(), f"{name} 的 --help 没有 usage"


def test_batch_rename_textures_shows_a_plan_and_changes_nothing():
    done = _run("batch_rename_textures.py", "--folder", "/Game", "--from", "^T_", "--to", "TEX_")
    assert done.returncode == 0, done.stderr
    assert "T_Grid" in done.stdout
    assert "TEX_Grid" in done.stdout
    # 没加 --apply 就必须停在这一句，一个都不能改
    assert "Dry run" in done.stdout


def test_audit_material_params_points_at_the_instance_that_differs():
    done = _run("audit_material_params.py", "--folder", "/Game")
    assert done.returncode == 0, done.stderr
    assert "Roughness" in done.stdout
    # mock 里 MI_Rock_A 是 0.5、MI_Rock_B 是 0.25，必须被标出来
    assert "<- differs" in done.stdout
    assert "set_material_params_batch" in done.stdout


def test_align_example_explains_itself_when_nothing_is_selected():
    done = _run("align_selected_on_ground.py")
    assert done.returncode == 1, "-- 没选中任何东西时应该以非 0 退出，否则脚本里没法判断"
    assert "没有选中" in done.stdout


def test_screenshot_example_writes_a_file_and_puts_the_value_back():
    done = _run("screenshot_after_change.py", "--actor", "DirectionalLight", "--intensity", "3.5")
    assert done.returncode == 0, done.stderr
    assert "wrote 3.5 -> read back 3.5" in done.stdout
    assert "camera restored" in done.stdout
    # 默认要还原，不还原就等于跑一次脚本改一次场景
    assert "back to 6.0" in done.stdout
