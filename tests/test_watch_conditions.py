"""Exercise native watch decisions with controlled runner and file observations."""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from automation import conditions, native
from automation.codes import COND_FALSE, COND_TRUE, COND_UNKNOWN


MNCS = native.find_mncs()


@unittest.skipUnless(shutil.which(MNCS), "MNCS unavailable")
class WatchConditions(unittest.TestCase):
    def test_runner_classifications(self):
        for label, expected in [
            ("passed", COND_TRUE), ("failed", COND_FALSE), ("test_failure", COND_FALSE),
            ("passed!", COND_UNKNOWN), ("失敗", COND_UNKNOWN), (None, COND_UNKNOWN),
            ("passed" * 8, COND_UNKNOWN),
        ]:
            with self.subTest(label=label), patch.object(
                native, "run_test_suite", return_value={"classification": label}
            ):
                value, evidence = conditions.evaluate_test_verdict(
                    mncs=MNCS, program="fixture", libraries=[], test_identities=[], timeout_s=5)
                self.assertEqual(value, expected)
                self.assertEqual(evidence["classification"], label)
                self.assertEqual("note" in evidence, expected == COND_UNKNOWN)

    def test_path_baseline_and_change(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "sample"

            def observe(previous):
                return conditions.evaluate_path_changed(
                    mncs=MNCS, path=str(path), last_observed=previous, allowed_roots=[root])

            self.assertEqual(observe(None), (COND_UNKNOWN, None))
            path.write_bytes(b"a")
            value, baseline = observe(None)
            self.assertEqual(value, COND_FALSE)
            self.assertEqual(observe(baseline), (COND_FALSE, baseline))
            path.write_bytes(b"b")
            self.assertEqual(observe(baseline)[0], COND_TRUE)


if __name__ == "__main__":
    unittest.main()
