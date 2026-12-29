"""The synthetic print example runs end to end."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]


class PrintExampleTests(unittest.TestCase):
    def test_composite_and_paperback_packages_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([sys.executable, str(ROOT / "examples/print-collection/run.py"), tmp],
                           check=True, capture_output=True)
            release = yaml.safe_load((Path(tmp) / "collection/build/print/release.yml").read_text())
        self.assertEqual(set(release["books"]), {"volume", "north"})
        self.assertGreaterEqual(release["books"]["volume"]["pages"], 32)
