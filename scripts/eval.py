"""Score every detector on generated data: precision and recall per exception type.

Usage: python scripts/eval.py [--seeds 1 2 3] [--pos 120] [--json eval.json]

The data is synthetic and the same author wrote the generator and the detectors, so these
numbers only show the checks fire on the faults planted here, not real-world accuracy.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ap_match.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["eval", *sys.argv[1:]]))
