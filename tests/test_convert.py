import argparse
import contextlib
import io
import json
import os
import shutil
import struct
import tempfile
import unittest

from tests.helpers import h2g, workout_records, write_export_folder


class FitTest(unittest.TestCase):
    def test_crc_check_value(self):
        # The FIT CRC is CRC-16/ARC, whose check value for "123456789" is 0xBB3D.
        self.assertEqual(h2g.fit_crc(b"123456789"), 0xBB3D)

    def test_header_and_crcs(self):
        for rec in workout_records()[:2]:  # a run with GPS, a summary-only swim
            summ = json.loads(rec["summaryData"])
            data, _ = h2g.build_fit(rec, summ)
            size, proto, profile, data_size, magic, hcrc = struct.unpack("<BBHI4sH", data[:14])
            self.assertEqual((size, proto, magic), (14, 0x20, b".FIT"))
            self.assertEqual(profile, h2g.FIT_PROFILE_VERSION)
            self.assertEqual(data_size, len(data) - 16)
            self.assertEqual(hcrc, h2g.fit_crc(data[:12]))
            self.assertEqual(struct.unpack("<H", data[-2:])[0], h2g.fit_crc(data[:-2]))


class SportTest(unittest.TestCase):
    def setUp(self):
        h2g._warned_codes.clear()

    def info(self, sub, st):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            result = h2g.sport_info({"subType": sub}, {"sportType": st})
        return result, err.getvalue()

    def test_lookup_by_subtype(self):
        (name, slug, tcx, fit), _ = self.info(102, 262)
        self.assertEqual((name, slug, tcx), ("Pool swimming", "pool-swimming", "Other"))
        self.assertEqual(fit, (h2g.FIT_SPORT["swimming"], h2g.FIT_SUB_SPORT["lap_swimming"]))

    def test_fallback_to_sporttype(self):
        (name, _, tcx, _), err = self.info(9999, "258")
        self.assertEqual((name, tcx), ("Outdoor running", "Running"))
        self.assertEqual(err, "")

    def test_unknown_code(self):
        (name, slug, tcx, fit), err = self.info(9998, 9997)
        self.assertEqual((name, slug, tcx, fit), ("Workout", "workout", "Other", (0, 0)))
        self.assertIn("unknown Huawei sport subType 9998 / sportType 9997", err)
        self.assertEqual(self.info(9998, 9997)[1], "")  # warned only once

    def test_every_table_row_maps_to_fit(self):
        for row in h2g.SPORT_TABLE:
            self.assertIn(row[3], ("Running", "Biking", "Other"))
            self.assertIn(row[4], h2g.FIT_SPORT)
            self.assertIn(row[5], h2g.FIT_SUB_SPORT)


class StepsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.export = write_export_folder(os.path.join(self.tmp, "export"))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def steps(self, chunk_days=None):
        out = os.path.join(self.tmp, "steps%s" % chunk_days)
        args = argparse.Namespace(input=self.export, output=out, date_from=None, date_to=None,
                                  exclude_from=None, chunk_days=chunk_days, units="km")
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            h2g.cmd_steps(args)
        files = {}
        for name in sorted(os.listdir(out)):
            with open(os.path.join(out, name), encoding="utf-8") as fh:
                files[name] = fh.read().splitlines()[2:]  # rows after the header
        return files, printed.getvalue()

    def test_months_across_new_year_and_zero_day_left_out(self):
        files, printed = self.steps()
        self.assertEqual(list(files), ["steps_2023-12-30_to_2023-12-31.csv",
                                       "steps_2024-01-02_to_2024-01-03.csv"])
        self.assertEqual(files["steps_2023-12-30_to_2023-12-31.csv"][0],
                         '"2023-12-30","0","5,000","3.33","0","0","0","0","0","0"')
        self.assertNotIn("2024-01-01", "".join(sum(files.values(), [])))
        self.assertIn("wrote 4 days", printed)
        self.assertIn("left out 1 day(s) with 0 steps", printed)

    def test_chunk_days(self):
        files, _ = self.steps(chunk_days=2)
        self.assertEqual(list(files), ["steps_2023-12-30_to_2023-12-31.csv",
                                       "steps_2024-01-02_to_2024-01-03.csv"])
        files, _ = self.steps(chunk_days=5)
        self.assertEqual(list(files), ["steps_2023-12-30_to_2024-01-03.csv"])
        self.assertEqual(len(files["steps_2023-12-30_to_2024-01-03.csv"]), 4)
        files, _ = self.steps(chunk_days=1)
        self.assertEqual(len(files), 4)

    def test_summary_counts_match_steps(self):
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            h2g.cmd_summary(argparse.Namespace(input=self.export))
        self.assertIn("Daily steps: 4 days with steps", printed.getvalue())
        self.assertIn("plus 1 day(s) with 0 steps", printed.getvalue())


if __name__ == "__main__":
    unittest.main()
