"""Runs the command on unusual and broken exports."""

import datetime as dt
import os
import subprocess
import sys
import unittest

from tests.helpers import T0, CommandTest, crc16, h2g, steps_entries, tcx_texts, workout_records

RUN = "2023-12-30_1100_outdoor-running"


def points(*samples):
    """Detail data with a GPS point for each (seconds after T0, latitude)."""
    return "\n".join("tp=lbs;k=0;lat=%s;lon=15.0;alt=0;t=%d.0;" % (lat, T0 // 1000 + s)
                     for s, lat in samples)


class ChecksumTest(unittest.TestCase):
    def test_crc_check_value(self):
        # read_fit checks every file with this CRC-16/ARC; its published check value is 0xBB3D.
        self.assertEqual(crc16(b"123456789"), 0xBB3D)


class BadRecordTest(CommandTest):
    def write_bad_and_good(self, **bad):
        good = workout_records()[0]
        self.write_workouts(dict(good, **bad), good)

    def test_impossible_times_are_skipped(self):
        year_10000 = 253402300800000
        cases = [
            dict(startTime=10 ** 18, endTime=10 ** 18 + 1000),
            dict(startTime=-10 ** 18),
            dict(startTime=10 ** 400, endTime=10 ** 400 + 1000),  # too large for a float
            # The last hour of year 9999 in UTC is year 10000 at +0100.
            dict(startTime=year_10000 - 3600000, endTime=year_10000 - 1000),
            # Seconds instead of milliseconds: a day in January 1970, before FIT's first date.
            dict(startTime=T0 // 1000, endTime=T0 // 1000 + 600),
            dict(endTime=10 ** 14),  # a date (year 5138), but later than FIT can store
            dict(endTime=10 ** 18),
            dict(endTime=10 ** 400),
            dict(endTime=T0 + 50 * 86400000),
        ]
        for n, bad in enumerate(cases):
            self.write_bad_and_good(**bad)
            for fmt in ("fit", "tcx"):
                with self.subTest(case=n, fmt=fmt):
                    code, _, err = self.run_command("workouts", "--format", fmt)
                    self.assertEqual(code, 0)
                    self.assertIn("skipping malformed record 0 in data.json", err)
                    self.assertEqual(os.listdir(self.out), [RUN + "." + fmt])
            with self.subTest(case=n, command="summary"):
                self.assertIn("Workouts: 1 ", self.run_command("summary")[1])

    def test_long_workout_is_kept(self):
        self.write_bad_and_good(endTime=T0 + 14 * 86400000)
        self.run_command("workouts")
        self.assertEqual(len(os.listdir(self.out)), 2)

    def test_garbage_sport_code_becomes_a_plain_workout(self):
        good = workout_records()[0]
        for code in (float("inf"), float("-inf"), float("nan"), "\ud800", "<&"):
            with self.subTest(code=repr(code)):
                bad = dict(good, subType=code, summaryData={"sportType": code})
                self.assertEqual(list(self.convert(bad, good)),
                                 [RUN + ".fit", "2023-12-30_1100_workout.fit"])
                self.assertIn("Workouts: 2 ", self.run_command("summary")[1])
                tcx = self.convert(bad, good, fmt="tcx")["2023-12-30_1100_workout.tcx"]
                self.assertIn("(sportType None, subType None)", tcx_texts(tcx, "Notes")[0])

    def test_only_the_bad_detail_point_is_lost(self):
        t = T0 // 1000
        for line in ("tp=lbs;k=0;lat=45.1;lon=15.0;alt=0;t=1e999;",
                     "tp=lbs;k=0;lat=nan;lon=15.0;alt=0;t=%d;" % (t + 5),
                     "tp=h-r;k=%d;v=inf;" % (T0 + 5000),
                     "tp=alti;k=%d;v=nan;" % (T0 + 5000),
                     "tp=alti;k=%d;v=1e308;" % (T0 + 5000)):
            with self.subTest(line=line):
                detail = line + "\n" + points((0, 45.0))
                (fit,) = self.convert(dict(workout_records()[0], detailData=detail)).values()
                (record,) = fit["record"]
                self.assertEqual(set(record), {"timestamp", "position_lat", "position_long", "distance"})
                self.assertEqual((record["timestamp"], record["position_lat"]),
                                 ("2023-12-30 10:00:00", 45.0))
                self.assertIn("Workouts: 1 (2023-12-30 .. 2023-12-30), 0 without",
                              self.run_command("summary")[1])

    def test_huge_total_is_dropped_like_other_bad_totals(self):
        for total in (10 ** 400, 1e308):
            with self.subTest(type=type(total).__name__):
                self.write_bad_and_good(summaryData={"totalDistance": total})
                self.run_command("workouts")
                self.assertEqual(len(os.listdir(self.out)), 2)


class TrackTest(CommandTest):
    """Times in the written files, in seconds after T0."""

    def record(self, times, pauses=(), start_ms=0, end_ms=200000):
        detail = points(*[(s, 45 + s / 10000) for s in times])
        for s in pauses:
            detail += "\ntp=lbs;k=0;lat=90.0;lon=-80.0;alt=0;t=%d.0;" % (T0 // 1000 + s)
        return dict(startTime=T0 + start_ms, endTime=T0 + end_ms, subType=4, detailData=detail)

    def times(self, record):
        """(times of the samples, [(time, type)] of the timer events; 0 is start and 4 is stop)"""
        def seconds(text):
            return int((dt.datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
                        - dt.datetime(2023, 12, 30, 10)).total_seconds())

        (fit,) = self.convert(record).values()
        self.assertEqual({part["start_time"] for part in fit["lap"] + fit["session"]},
                         {"2023-12-30 10:00:00"})
        return ([seconds(r["timestamp"]) for r in fit["record"]],
                [(seconds(e["timestamp"]), e["event_type"]) for e in fit["event"]])

    def test_first_sample_kept_when_start_has_milliseconds(self):
        # -1 and 11 are outside the workout; 0 is the second it started in.
        record = self.record([-1, 0, 5, 10, 11], start_ms=750, end_ms=10250)
        self.assertEqual(self.times(record), ([0, 5, 10], [(0, 0), (10, 4)]))
        (tcx,) = self.convert(record, fmt="tcx").values()
        self.assertEqual(tcx_texts(tcx, "Activity/Id"), ["2023-12-30T10:00:00Z"])
        self.assertEqual(tcx_texts(tcx, "Trackpoint/Time"),
                         ["2023-12-30T10:00:00Z", "2023-12-30T10:00:05Z", "2023-12-30T10:00:10Z"])

    def test_heart_rate_sample_in_the_starting_second_is_kept(self):
        record = dict(startTime=T0 + 250, endTime=T0 + 5000, subType=4,
                      detailData="tp=h-r;k=%d;v=120;\ntp=h-r;k=%d;v=121;" % (T0 + 900, T0 + 1900))
        self.assertEqual(self.times(record)[0], [0, 1])

    def test_two_pause_markers_in_one_gap(self):
        # Order in the file must not matter.
        for pauses in ([11, 109], [109, 11]):
            with self.subTest(pauses=pauses):
                self.assertEqual(self.times(self.record([0, 5, 10, 111, 116], pauses)),
                                 ([0, 5, 10, 111, 116], [(0, 0), (11, 4), (111, 0), (200, 4)]))

    def test_single_pause_markers(self):
        self.assertEqual(self.times(self.record([0, 5, 10, 60, 65, 100], [12, 70]))[1],
                         [(0, 0), (12, 4), (60, 0), (70, 4), (100, 0), (200, 4)])

    def test_gps_gap_without_marker_keeps_the_timer_running(self):
        record = self.record([0, 5, 10, 111, 116])
        self.assertEqual(self.times(record)[1], [(0, 0), (200, 4)])
        (tcx,) = self.convert(record, fmt="tcx").values()
        self.assertEqual(len(tcx_texts(tcx, "Track")), 2)

    def test_missing_totals_come_from_the_track_without_its_gaps(self):
        # 0.001 degrees of latitude is 111.2 m; the 60 s between the pairs are a gap.
        record = dict(self.record([]), endTime=T0 + 100000, detailData=points(
            (0, 45.0), (10, 45.001), (70, 45.005), (80, 45.006)))
        (fit,) = self.convert(record).values()
        for row, metres in zip(fit["record"], [0, 111.2, 111.2, 222.4]):
            self.assertAlmostEqual(row["distance"], metres, delta=0.1)
        self.assertAlmostEqual(fit["session"][0]["total_distance"], 222.4, delta=0.1)
        self.assertEqual(fit["session"][0]["total_timer_time"], 100)
        (tcx,) = self.convert(record, fmt="tcx").values()
        self.assertEqual(tcx_texts(tcx, "Lap/DistanceMeters"), ["222.4"])
        self.assertEqual(tcx_texts(tcx, "Lap/TotalTimeSeconds"), ["100"])

    def test_timer_is_never_longer_than_the_workout(self):
        record = dict(self.record([0, 5]), summaryData={"totalTime": 900000})
        (fit,) = self.convert(record).values()
        self.assertEqual(fit["session"][0]["total_timer_time"], 200)

    def test_zero_heart_rate_is_left_out(self):
        record = dict(self.record([0]), summaryData={"avgHeartRate": 0, "maxHeartRate": 0})
        record["detailData"] += "\ntp=h-r;k=%d;v=0;" % T0
        (fit,) = self.convert(record).values()
        self.assertNotIn("heart_rate", fit["record"][0])
        self.assertNotIn("avg_heart_rate", fit["session"][0])
        (tcx,) = self.convert(record, fmt="tcx").values()
        self.assertEqual(tcx_texts(tcx, "HeartRateBpm") + tcx_texts(tcx, "AverageHeartRateBpm"), [])

    def test_gps_point_at_0_0_is_ignored(self):
        detail = "tp=lbs;k=0;lat=0.0;lon=0.0;alt=0;t=%d.0;\n" % (T0 // 1000) + points((5, 45.0))
        (fit,) = self.convert(dict(self.record([]), detailData=detail)).values()
        self.assertEqual([r["position_lat"] for r in fit["record"]], [45.0])
        self.assertEqual(fit["session"][0]["start_position_lat"], 45.0)

    def test_mixed_pool_lengths_give_no_pool_length(self):
        record = dict(self.record([]), subType=102, summaryData={"mSwimSegments": [
            {"mDistance": 25, "mPullTimes": 10}, {"mDistance": 50, "mPullTimes": 20}]})
        (fit,) = self.convert(record).values()
        self.assertNotIn("pool_length", fit["session"][0])
        self.assertEqual(fit["session"][0]["num_active_lengths"], 2)


class SportTest(CommandTest):
    def record(self, sub_type, sport_type, **more):
        return dict(startTime=T0, endTime=T0 + 60000, subType=sub_type, detailData=points((0, 45.0)),
                    summaryData={"sportType": sport_type}, **more)

    def test_lookup(self):
        for sub_type, sport_type, name, tcx_sport, fit_sport in [
                (102, 262, "pool-swimming", "Other", (5, 17)),
                (3, 259, "outdoor-cycling", "Biking", (2, 0)),
                (9999, "258", "outdoor-running", "Running", (1, 0)),  # subType unknown
                (101, 262, "indoor-running", "Running", (1, 1))]:  # they disagree: subType wins
            with self.subTest(sub_type=sub_type, sport_type=sport_type):
                record = self.record(sub_type, sport_type)
                fit = self.convert(record)["2023-12-30_1000_%s.fit" % name]["session"][0]
                self.assertEqual((fit["sport"], fit["sub_sport"]), fit_sport)
                tcx = self.convert(record, fmt="tcx")["2023-12-30_1000_%s.tcx" % name]
                self.assertEqual(tcx[0][0].get("Sport"), tcx_sport)
                self.assertEqual(self.run_command("workouts")[2], "")

    def test_unknown_code_is_reported_once(self):
        self.write_workouts(self.record(9998, 9997), self.record(9998, 9997))
        # In its own process: a code is reported once per process.
        done = subprocess.run([sys.executable, h2g.__file__, "workouts", self.tmp, "-o", self.out],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stderr.count("unknown Huawei sport subType 9998 / sportType 9997"), 1)
        fit = self.read_output()
        self.assertEqual(list(fit), ["2023-12-30_1000_workout.fit", "2023-12-30_1000_workout_2.fit"])
        for contents in fit.values():
            session = contents["session"][0]
            self.assertEqual((session["sport"], session["sub_sport"]), (0, 0))

    def test_every_sport_code_is_converted(self):
        records = [self.record(code, code) for code in range(600)]
        self.assertEqual(len(self.convert(*records)), 600)
        tcx = self.convert(*records, fmt="tcx")
        self.assertEqual(len(tcx), 600)
        self.assertEqual({root[0][0].get("Sport") for root in tcx.values()}, {"Running", "Biking", "Other"})


class StepsTest(CommandTest):
    GOOD = {"steps": 100, "distance": 1000, "calorie": 1}
    ROW = '"2024-01-02","0","100","1.00","0","0","0","0","0","0"'

    def entry(self, day, *infos):
        return {"recordDay": day, "sportDataUserData": [{"sportBasicInfos": list(infos)}]}

    def steps(self, *entries, options=()):
        """Run steps; return ({file name: rows}, stdout, stderr)."""
        self.write_steps(*entries)
        code, printed, err = self.run_command("steps", *options)
        self.assertEqual(code, 0)
        files = {}
        for name in sorted(os.listdir(self.out)):
            with open(os.path.join(self.out, name), encoding="utf-8") as fh:
                files[name] = fh.read().splitlines()[2:]  # rows after the header
        return files, printed, err

    def test_months_across_new_year_and_zero_day_left_out(self):
        files, printed, _ = self.steps(*steps_entries())
        self.assertEqual(list(files), ["steps_2023-12-30_to_2023-12-31.csv",
                                       "steps_2024-01-02_to_2024-01-03.csv"])
        self.assertEqual(files["steps_2023-12-30_to_2023-12-31.csv"][0],
                         '"2023-12-30","0","5,000","3.33","0","0","0","0","0","0"')
        self.assertNotIn("2024-01-01", "".join(sum(files.values(), [])))
        self.assertIn("wrote 4 days", printed)
        self.assertIn("left out 1 day(s) with 0 steps", printed)

    def test_chunk_days(self):
        for days, expected in [
                ("1", ["2023-12-30_to_2023-12-30", "2023-12-31_to_2023-12-31",
                       "2024-01-02_to_2024-01-02", "2024-01-03_to_2024-01-03"]),
                ("2", ["2023-12-30_to_2023-12-31", "2024-01-02_to_2024-01-03"]),
                ("5", ["2023-12-30_to_2024-01-03"])]:
            with self.subTest(days=days):
                files, _, _ = self.steps(*steps_entries(), options=("--chunk-days", days))
                self.assertEqual(list(files), ["steps_%s.csv" % name for name in expected])
                self.assertEqual(sum(len(rows) for rows in files.values()), 4)

    def test_summary(self):
        self.write_steps(*steps_entries())
        printed = self.run_command("summary")[1]
        self.assertIn("Daily steps: 4 days with steps", printed)
        self.assertIn("plus 1 day(s) with 0 steps", printed)
        # The average is over the days with steps: 5000 and 7000, then 3000 and 4000.
        self.assertRegex(printed, r"2023-12 +2 +6,000\n +2024-01 +2 +3,500\n")

    def test_malformed_record_day_is_skipped(self):
        for day in ("garbage1", "../../x", 20240231, 2024, None, float("nan"), [], 10 ** 400):
            for options in ((), ("--chunk-days", "7")):
                with self.subTest(day=str(day)[:20], options=options):
                    files, _, err = self.steps(self.entry(day, self.GOOD),
                                               self.entry(20240102, self.GOOD), options=options)
                    self.assertEqual(list(files.values()), [[self.ROW]])
                    self.assertIn("skipping malformed steps entry in data.json", err)
                    self.assertIn("Daily steps: 1 days with steps", self.run_command("summary")[1])

    def test_only_the_bad_minute_is_lost(self):
        for key in ("steps", "distance"):
            for bad in (float("inf"), float("-inf"), float("nan"), 1e308, 10 ** 400, "x", [1]):
                with self.subTest(key=key, bad=str(bad)[:20]):
                    files, _, err = self.steps(
                        self.entry(20240102, dict(self.GOOD, **{key: bad}), self.GOOD))
                    self.assertEqual(list(files.values()), [[self.ROW]])
                    self.assertIn("skipping malformed steps entry in data.json", err)
                    self.assertIn("100 steps total", self.run_command("summary")[1])

    def test_bad_calories_do_not_lose_steps(self):
        # Calories are not written, so a bad value costs nothing and is not reported.
        for bad in (float("nan"), 10 ** 400, "x"):
            with self.subTest(bad=str(bad)[:20]):
                infos = [dict(self.GOOD, steps=50, distance=500, calorie=c) for c in (1.5, bad)]
                files, _, err = self.steps(self.entry(20240102, *infos))
                self.assertEqual((list(files.values()), err), ([[self.ROW]], ""))

    def test_last_possible_day_with_chunk_days(self):
        files, _, _ = self.steps(self.entry(20240102, self.GOOD), self.entry(99991231, self.GOOD),
                                 options=("--chunk-days", "7"))
        self.assertEqual(len(files), 2)


if __name__ == "__main__":
    unittest.main()
