import datetime as dt
import json
import os
import subprocess
import sys
import unittest

from tests.helpers import (
    T0,
    WORKOUT_DIR,
    CommandTest,
    crc16_arc,
    h2g,
    steps_entries,
    tcx_texts,
    utc_ms,
    workout_records,
)

RUN = "2023-12-30_1100_outdoor-running"
TIMER_START, TIMER_STOP = 0, 4
METRES_PER_MILLIDEGREE = 111.2


def gps_detail(*seconds_and_latitudes):
    return "\n".join("tp=lbs;k=0;lat=%s;lon=15.0;alt=0;t=%d.0;" % (lat, T0 // 1000 + s)
                     for s, lat in seconds_and_latitudes)


class ChecksumTest(unittest.TestCase):
    def test_crc16_arc_matches_its_published_check_value(self):
        self.assertEqual(crc16_arc(b"123456789"), 0xBB3D)


class BadRecordTest(CommandTest):
    def write_bad_and_good(self, **bad):
        good = workout_records()[0]
        self.write_workouts(dict(good, **bad), good)

    def test_impossible_times_are_skipped(self):
        year_10000 = utc_ms(9999, 12, 31) + 86400000
        cases = {
            "both too late": dict(startTime=10 ** 18, endTime=10 ** 18 + 1000),
            "start too early": dict(startTime=-10 ** 18),
            "too large for a float": dict(startTime=10 ** 400, endTime=10 ** 400 + 1000),
            "year 10000 in local time only": dict(startTime=year_10000 - 3600000, endTime=year_10000 - 1000),
            "seconds instead of milliseconds": dict(startTime=T0 // 1000, endTime=T0 // 1000 + 600),
            "valid date but too late for FIT": dict(endTime=10 ** 14),
            "end too late": dict(endTime=10 ** 18),
            "end too large for a float": dict(endTime=10 ** 400),
            "50 days long": dict(endTime=T0 + 50 * 86400000),
        }
        for case, bad in cases.items():
            self.write_bad_and_good(**bad)
            for fmt in ("fit", "tcx"):
                with self.subTest(case=case, fmt=fmt):
                    code, _, err = self.run_command("workouts", "--format", fmt)
                    self.assertEqual(code, 0)
                    self.assertIn("skipping malformed record 0 in data.json", err)
                    self.assertEqual(os.listdir(self.out), [RUN + "." + fmt])
            with self.subTest(case=case, command="summary"):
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
                detail = line + "\n" + gps_detail((0, 45.0))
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
    def record(self, times, pauses=(), start_ms=0, end_ms=200000):
        detail = gps_detail(*[(s, 45 + s / 10000) for s in times])
        for s in pauses:
            detail += "\ntp=lbs;k=0;lat=90.0;lon=-80.0;alt=0;t=%d.0;" % (T0 // 1000 + s)
        return dict(startTime=T0 + start_ms, endTime=T0 + end_ms, subType=4, detailData=detail)

    def sample_times_and_timer_events(self, record):
        def seconds_after_t0(text):
            return int((dt.datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
                        - dt.datetime(2023, 12, 30, 10)).total_seconds())

        (fit,) = self.convert(record).values()
        self.assertEqual({part["start_time"] for part in fit["lap"] + fit["session"]},
                         {"2023-12-30 10:00:00"})
        return ([seconds_after_t0(r["timestamp"]) for r in fit["record"]],
                [(seconds_after_t0(e["timestamp"]), e["event_type"]) for e in fit["event"]])

    def test_first_sample_kept_when_start_has_milliseconds(self):
        record = self.record([-1, 0, 5, 10, 11], start_ms=750, end_ms=10250)
        self.assertEqual(self.sample_times_and_timer_events(record), ([0, 5, 10], [(0, TIMER_START), (10, TIMER_STOP)]))
        (tcx,) = self.convert(record, fmt="tcx").values()
        self.assertEqual(tcx_texts(tcx, "Activity/Id"), ["2023-12-30T10:00:00Z"])
        self.assertEqual(tcx_texts(tcx, "Trackpoint/Time"),
                         ["2023-12-30T10:00:00Z", "2023-12-30T10:00:05Z", "2023-12-30T10:00:10Z"])

    def test_heart_rate_sample_in_the_starting_second_is_kept(self):
        record = dict(startTime=T0 + 250, endTime=T0 + 5000, subType=4,
                      detailData="tp=h-r;k=%d;v=120;\ntp=h-r;k=%d;v=121;" % (T0 + 900, T0 + 1900))
        self.assertEqual(self.sample_times_and_timer_events(record)[0], [0, 1])

    def test_pause_starts_at_the_earliest_marker_in_any_file_order(self):
        for pauses in ([11, 109], [109, 11]):
            with self.subTest(pauses=pauses):
                times, events = self.sample_times_and_timer_events(self.record([0, 5, 10, 111, 116], pauses))
                self.assertEqual(times, [0, 5, 10, 111, 116])
                self.assertEqual(events, [(0, TIMER_START), (11, TIMER_STOP),
                                          (111, TIMER_START), (200, TIMER_STOP)])

    def test_timer_stops_at_a_pause_and_restarts_at_the_next_point(self):
        self.assertEqual(self.sample_times_and_timer_events(self.record([0, 5, 10, 60, 65, 100], [12, 70]))[1],
                         [(0, TIMER_START), (12, TIMER_STOP), (60, TIMER_START),
                          (70, TIMER_STOP), (100, TIMER_START), (200, TIMER_STOP)])

    def test_gps_gap_without_marker_keeps_the_timer_running(self):
        record = self.record([0, 5, 10, 111, 116])
        self.assertEqual(self.sample_times_and_timer_events(record)[1],
                         [(0, TIMER_START), (200, TIMER_STOP)])
        (tcx,) = self.convert(record, fmt="tcx").values()
        self.assertEqual(len(tcx_texts(tcx, "Track")), 2)

    def test_gps_gap_longer_than_30_seconds_splits_the_track(self):
        for times, tracks in ([0, 30, 60], 1), ([0, 30, 61], 2):
            with self.subTest(times=times):
                (tcx,) = self.convert(self.record(times), fmt="tcx").values()
                self.assertEqual(len(tcx_texts(tcx, "Track")), tracks)

    def test_pause_in_the_same_second_as_a_gps_point_counts_once(self):
        record = self.record([0, 5, 10, 15], [10])
        self.assertEqual(self.sample_times_and_timer_events(record),
                         ([0, 5, 10, 15], [(0, TIMER_START), (10, TIMER_STOP),
                                           (10, TIMER_START), (200, TIMER_STOP)]))
        (tcx,) = self.convert(record, fmt="tcx").values()
        self.assertEqual(len(tcx_texts(tcx, "Track")), 2)

    def test_every_mix_of_samples_in_one_workout_stays_readable(self):
        heart_rate, zero_heart_rate = "tp=h-r;k=%(ms)d;v=120;", "tp=h-r;k=%(ms)d;v=0;"
        altitude, position = "tp=alti;k=%(ms)d;v=100;", "tp=lbs;lat=45.0;lon=15.0;t=%(s)d;"
        without_position = [[zero_heart_rate], [heart_rate], [altitude], [heart_rate, altitude]]
        with_position = [[position] + samples for samples in without_position]
        seconds = without_position + with_position + without_position
        detail = "\n".join(sample % {"ms": T0 + 1000 * n, "s": T0 // 1000 + n}
                           for n, samples in enumerate(seconds) for sample in samples)
        (fit,) = self.convert(dict(self.record([]), detailData=detail)).values()
        self.assertEqual(len(fit["record"]), 12)
        self.assertEqual(len({frozenset(record) for record in fit["record"]}), 12)
        self.assertEqual([len(fit[name]) for name in ("lap", "session", "activity")], [1, 1, 1])

    def test_missing_totals_come_from_the_track_without_its_gaps(self):
        record = dict(self.record([]), endTime=T0 + 100000, detailData=gps_detail(
            (0, 45.0), (10, 45.001), (70, 45.005), (80, 45.006)))
        (fit,) = self.convert(record).values()
        step = METRES_PER_MILLIDEGREE
        for row, metres in zip(fit["record"], [0, step, step, 2 * step]):
            self.assertAlmostEqual(row["distance"], metres, delta=0.1)
        self.assertAlmostEqual(fit["session"][0]["total_distance"], 2 * step, delta=0.1)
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
        detail = "tp=lbs;k=0;lat=0.0;lon=0.0;alt=0;t=%d.0;\n" % (T0 // 1000) + gps_detail((5, 45.0))
        (fit,) = self.convert(dict(self.record([]), detailData=detail)).values()
        self.assertEqual([r["position_lat"] for r in fit["record"]], [45.0])
        self.assertEqual(fit["session"][0]["start_position_lat"], 45.0)

    def record_along_the_equator(self, *longitudes):
        detail = "\n".join("tp=lbs;k=0;lat=0.0;lon=%r;alt=0;t=%d.0;" % (lon, T0 // 1000 + 5 * n)
                           for n, lon in enumerate(longitudes))
        return dict(self.record([]), detailData=detail)

    def test_fit_track_continues_across_the_180_degree_line(self):
        record = self.record_along_the_equator(179.998, 179.999, 180.0, -179.999, -179.998)
        (fit,) = self.convert(record).values()
        self.assertEqual(len(fit["record"]), 5)
        for row, lon in zip(fit["record"], [179.998, 179.999, 180.0, -179.999, -179.998]):
            self.assertAlmostEqual(row["position_long"], lon, delta=1e-6)
        self.assertAlmostEqual(fit["session"][0]["total_distance"], 4 * METRES_PER_MILLIDEGREE, delta=0.2)
        self.assertEqual(self.sample_times_and_timer_events(record)[1],
                         [(0, TIMER_START), (200, TIMER_STOP)])

    def test_tcx_track_continues_across_the_180_degree_line(self):
        record = self.record_along_the_equator(179.998, 179.999, 180.0, -179.999, -179.998)
        (tcx,) = self.convert(record, fmt="tcx").values()
        self.assertEqual(len(tcx_texts(tcx, "Track")), 1)
        self.assertEqual([float(lon) for lon in tcx_texts(tcx, "Position/LongitudeDegrees")],
                         [179.998, 179.999, -180.0, -179.999, -179.998])
        self.assertAlmostEqual(float(tcx_texts(tcx, "Lap/DistanceMeters")[0]),
                               4 * METRES_PER_MILLIDEGREE, delta=0.2)

    def test_tcx_longitude_never_rounds_up_to_180(self):
        (tcx,) = self.convert(self.record_along_the_equator(179.99999999, -180.0), fmt="tcx").values()
        self.assertEqual(tcx_texts(tcx, "Position/LongitudeDegrees"), ["-180.0000000", "-180.0000000"])

    def test_impossible_longitudes_are_ignored(self):
        (tcx,) = self.convert(self.record_along_the_equator(15.0, 180.001, -180.001, 999.0), fmt="tcx").values()
        self.assertEqual(tcx_texts(tcx, "Position/LongitudeDegrees"), ["15.0000000"])

    def test_mixed_pool_lengths_give_no_pool_length(self):
        record = dict(self.record([]), subType=102, summaryData={"mSwimSegments": [
            {"mDistance": 25, "mPullTimes": 10}, {"mDistance": 50, "mPullTimes": 20}]})
        (fit,) = self.convert(record).values()
        self.assertNotIn("pool_length", fit["session"][0])
        self.assertEqual(fit["session"][0]["num_active_lengths"], 2)


class SportTest(CommandTest):
    def record(self, sub_type, sport_type, **more):
        return dict(startTime=T0, endTime=T0 + 60000, subType=sub_type, detailData=gps_detail((0, 45.0)),
                    summaryData={"sportType": sport_type}, **more)

    def test_sub_type_decides_the_sport_and_sport_type_is_the_fallback(self):
        for sub_type, sport_type, name, tcx_sport, fit_sport in [
                (102, 262, "pool-swimming", "Other", (5, 17)),
                (3, 259, "outdoor-cycling", "Biking", (2, 0)),
                (9999, "258", "outdoor-running", "Running", (1, 0)),
                (101, 262, "indoor-running", "Running", (1, 1))]:
            with self.subTest(sub_type=sub_type, sport_type=sport_type):
                record = self.record(sub_type, sport_type)
                fit = self.convert(record)["2023-12-30_1000_%s.fit" % name]["session"][0]
                self.assertEqual((fit["sport"], fit["sub_sport"]), fit_sport)
                tcx = self.convert(record, fmt="tcx")["2023-12-30_1000_%s.tcx" % name]
                self.assertEqual(tcx[0][0].get("Sport"), tcx_sport)
                self.assertEqual(self.run_command("workouts")[2], "")

    def test_unknown_code_is_reported_once_per_process(self):
        self.write_workouts(self.record(9998, 9997), dict(self.record(9998, 9997), endTime=T0 + 120000))
        new_process = subprocess.run([sys.executable, h2g.__file__, "workouts", self.tmp, "-o", self.out],
                                     capture_output=True, text=True)
        self.assertEqual(new_process.returncode, 0)
        self.assertEqual(new_process.stderr.count("unknown Huawei sport subType 9998 / sportType 9997"), 1)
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


    def test_sports_get_their_numbers_from_the_fit_profile(self):
        expected = {
            1: (48, 0), 2: (16, 0), 3: (2, 0), 4: (1, 0), 5: (11, 0), 9: (5, 0), 101: (1, 1),
            102: (5, 17), 103: (2, 6), 104: (5, 18), 105: (64, 97), 106: (64, 95), 107: (8, 0), 108: (7, 0),
            109: (6, 0), 110: (75, 0), 111: (4, 15), 112: (4, 14), 113: (4, 16), 114: (10, 43), 115: (10, 44),
            116: (10, 26), 117: (10, 20), 118: (1, 3), 141: (2, 5), 142: (11, 27), 143: (62, 0), 145: (10, 0),
            148: (0, 0), 149: (47, 0), 150: (80, 0), 153: (83, 0), 163: (30, 0), 171: (79, 0), 172: (27, 0),
            178: (1, 59), 182: (70, 0), 183: (49, 0), 185: (71, 0), 186: (72, 0), 190: (73, 0), 191: (64, 94),
            194: (32, 0), 195: (38, 0), 196: (29, 0), 197: (42, 0), 198: (19, 0), 199: (41, 0), 200: (15, 0),
            201: (78, 0), 202: (37, 0), 203: (33, 0), 204: (73, 91), 205: (58, 0), 208: (12, 0), 210: (31, 0),
            213: (2, 29), 215: (34, 0), 217: (13, 0), 218: (14, 0), 220: (25, 0), 221: (1, 4), 223: (63, 77),
            224: (74, 0), 228: (64, 84), 282: (17, 0), 287: (53, 56), 291: (53, 53),
        }
        records = [dict(self.record(sub_type, None), startTime=T0 + 60000 * n, endTime=T0 + 60000 * (n + 1))
                   for n, sub_type in enumerate(expected)]
        converted = self.convert(*records).values()
        for sub_type, fit in zip(expected, converted):
            with self.subTest(sub_type=sub_type):
                session = fit["session"][0]
                self.assertEqual((session["sport"], session["sub_sport"]), expected[sub_type])


class SummaryTest(CommandTest):
    def test_workouts_are_counted_per_sport_and_without_detail(self):
        self.write_workouts(*workout_records(), workout_records()[0])
        printed = self.run_command("summary")[1]
        self.assertIn("Workouts: 4 (2023-12-30 .. 2024-01-01), 1 without usable detail data", printed)
        self.assertRegex(printed, r"Outdoor running +2\n")
        self.assertRegex(printed, r"Pool swimming +1\n")

    def test_non_ascii_export_is_read_on_a_system_that_does_not_default_to_utf8(self):
        record = dict(workout_records()[0], note="\u0160etnja")
        self.write_export(WORKOUT_DIR, json.dumps([record], ensure_ascii=False))
        ascii_system = dict(os.environ, LC_ALL="C", PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")
        done = subprocess.run([sys.executable, h2g.__file__, "summary", self.tmp],
                              env=ascii_system, capture_output=True)
        self.assertIn(b"Workouts: 1 ", done.stdout, done.stderr)


class StepsTest(CommandTest):
    GOOD = {"steps": 100, "distance": 1000, "calorie": 1}
    ROW = '"2024-01-02","0","100","1.00","0","0","0","0","0","0"'

    def entry(self, day, *infos):
        return {"recordDay": day, "sportDataUserData": [{"sportBasicInfos": list(infos)}]}

    def steps(self, *entries, options=()):
        self.write_steps(*entries)
        code, printed, err = self.run_command("steps", *options)
        self.assertEqual(code, 0)
        files = {}
        for name in sorted(os.listdir(self.out)):
            with open(os.path.join(self.out, name), encoding="utf-8") as fh:
                _title, _columns, *files[name] = fh.read().splitlines()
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

    def test_each_month_of_a_year_gets_its_own_file(self):
        files, _, _ = self.steps(*[self.entry(day, self.GOOD) for day in (20240105, 20240131, 20240201)])
        self.assertEqual({name: len(rows) for name, rows in files.items()},
                         {"steps_2024-01-05_to_2024-01-31.csv": 2, "steps_2024-02-01_to_2024-02-01.csv": 1})

    def test_chunk_days_limits_the_days_per_file(self):
        for days, expected in [
                ("1", ["2023-12-30_to_2023-12-30", "2023-12-31_to_2023-12-31",
                       "2024-01-02_to_2024-01-02", "2024-01-03_to_2024-01-03"]),
                ("2", ["2023-12-30_to_2023-12-31", "2024-01-02_to_2024-01-03"]),
                ("5", ["2023-12-30_to_2024-01-03"])]:
            with self.subTest(days=days):
                files, _, _ = self.steps(*steps_entries(), options=("--chunk-days", days))
                self.assertEqual(list(files), ["steps_%s.csv" % name for name in expected])
                self.assertEqual(sum(len(rows) for rows in files.values()), 4)

    def test_summary_averages_only_the_days_with_steps(self):
        self.write_steps(*steps_entries())
        printed = self.run_command("summary")[1]
        self.assertIn("Daily steps: 4 days with steps", printed)
        self.assertIn("plus 1 day(s) with 0 steps", printed)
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

    def test_bad_calories_are_ignored(self):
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
