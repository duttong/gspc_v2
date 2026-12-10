import builtins
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import gspc.output as output


class OutputRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = str(Path(self.temp_dir.name) / "cycles")
        output.set_output_name(self.base)
        output.set_lock_alert_handler(None)

    def tearDown(self):
        output.set_output_name(None)
        output.set_lock_alert_handler(None)
        self.temp_dir.cleanup()

    def _lock_primary(self, lock_recovery=False):
        real_open = builtins.open
        primary = self.base + ".xl"
        recovery = primary + ".recovery"

        def selective_open(name, *args, **kwargs):
            path = str(name)
            if path == primary or (lock_recovery and path == recovery):
                raise PermissionError(path)
            return real_open(name, *args, **kwargs)

        return mock.patch("builtins.open", side_effect=selective_open)

    def test_locked_row_is_written_to_recovery_immediately(self):
        with self._lock_primary():
            output.CycleData.header("heading")
            output.CycleData.write("locked row")

        recovery = Path(self.base + ".xl.recovery")
        self.assertEqual(recovery.read_text().splitlines(), ["heading", "locked row"])
        self.assertEqual(output._pending_data, [])
        self.assertIsNone(output._pending_header)

    def test_failed_recovery_write_remains_buffered(self):
        with self._lock_primary(lock_recovery=True):
            output.CycleData.header("heading")
            output.CycleData.write("row one")

        self.assertEqual(output._pending_header, "heading")
        self.assertEqual(output._pending_data, ["row one"])

        output.CycleData.write("row two")

        primary = Path(self.base + ".xl")
        self.assertEqual(primary.read_text().splitlines(), ["heading", "row one", "row two"])
        self.assertEqual(output._pending_data, [])
        self.assertIsNone(output._pending_header)

    def test_recovery_rows_are_not_duplicated_into_primary(self):
        output.CycleData.header("heading")
        with self._lock_primary():
            output.CycleData.write("locked row")

        output.CycleData.write("normal row")

        primary = Path(self.base + ".xl")
        recovery = Path(self.base + ".xl.recovery")
        self.assertEqual(primary.read_text().splitlines(), ["heading", "normal row"])
        self.assertEqual(recovery.read_text().splitlines(), ["locked row"])


if __name__ == "__main__":
    unittest.main()


class RunOutputNameTest(unittest.TestCase):
    def test_run_table_task_files(self):
        f = output.run_output_name
        folder = str(Path("M4 GSPC Files"))
        # the last run's output: switch to this run's, same folder
        self.assertEqual(f("GSPC Sequences/120726_seq.txt", str(Path(folder, "bd120426"))),
                         str(Path(folder, "bd120726")))
        # second run that day keeps the letter
        self.assertEqual(f("120726b_seq.txt", str(Path(folder, "bd120726"))),
                         str(Path(folder, "bd120726b")))
        # already right (case doesn't matter): nothing to do
        self.assertIsNone(f("120726_seq.txt", str(Path(folder, "BD120726"))))
        # no output set: just the name
        self.assertEqual(f("120726_seq.txt", ""), "bd120726")
        self.assertEqual(f("120726_seq.txt", None), "bd120726")

    def test_other_task_files_left_alone(self):
        for name in ("tasks.txt", "flush_all.csv", "120726.txt", "x120726_seq.txt", "1207_seq.txt"):
            self.assertIsNone(output.run_output_name(name, "M4 GSPC Files/bd120426"), name)
