"""Ensure the project root is importable from every test.

pytest inserts the rootdir for package-based collection, but this makes it
explicit and also lets `python -m pytest` be run from any cwd.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
