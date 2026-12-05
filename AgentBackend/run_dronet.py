"""Launcher usable from any working directory: `<venv>/bin/python /abs/path/run_dronet.py`."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dronet.__main__ import main  # noqa: E402

main()
