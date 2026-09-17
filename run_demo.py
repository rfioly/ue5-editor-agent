"""离线演示：不需要 UE5、不需要 API Key，直接跑。

    python run_demo.py

等价于 python -m ue5_agent.cli demo
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ue5_agent.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(["demo"]))