import csv
import json
import os
import unittest

from tests.helpers import WORKOUT_DIR, CommandTest, tcx_texts, utc_ms, write_export_folder

NOON = utc_ms(2024, 6, 1, 12)
SPORT_RUNNING, SPORT_SWIMMING = 1, 5
SUB_SPORT_GENERIC, SUB_SPORT_LAP_SWIMMING = 0, 17
POOL_LENGTH_UNIT_METRIC = 0
FILE_TYPE_ACTIVITY = 4
MANUFACTURER_DEVELOPMENT = 255
LAP_TRIGGER_SESSION_END = 7
EVENT_ACTIVITY, EVENT_TYPE_STOP = 26, 1


def run_record():
    detail = ""
    for s, lat, lon, alt, hr in [(0, 45.000, 15.000, 120.0, 101), (20, 45.001, 15.002, 121.4, 125),
                                 (40, 45.003, 15.006, 119.0, 140), (60, 45.006, 15.012, -3.2, 155),
                                 (80, 45.010, 15.020, 130.6, 162)]:
        ms = NOON + s * 1000
        detail += "tp=lbs;k=0;lat=%s;lon=%s;alt=0;t=%d;\n" % (lat, lon, ms // 1000)
        detail += "tp=h-r;k=%d;v=%d;\ntp=alti;k=%d;v=%s;\n" % (ms, hr, ms, alt)
    summary = dict(sportType=258, totalTime=95000, totalDistance=1000, totalCalories=87000,
                   avgHeartRate=137, maxHeartRate=163, minHeartRate=99, totalSteps=1234)
    return dict(startTime=NOON, endTime=NOON + 100000, timeZone="+0000", subType=4,
                detailData=detail, summaryData=json.dumps(summary))


def swim_record():
    summary = dict(sportType=262, totalTime=170000, totalDistance=100, totalCalories=30000,
                   avgHeartRate=118, maxHeartRate=131,
                   mSwimSegments=[{"mDistance": 25, "mPullTimes": 11}] * 4)
    return dict(startTime=NOON, endTime=NOON + 180000, timeZone="+0000", subType=102,
                detailData="DETAIL_NULL", summaryData=json.dumps(summary))


class FitOutputTest(CommandTest):
    def assert_values(self, actual, tolerance=0.0, **expected):
        for name, value in expected.items():
            with self.subTest(field=name):
                if tolerance:
                    self.assertAlmostEqual(actual[name], value, delta=tolerance)
                else:
                    self.assertEqual(actual[name], value)

    def assert_column(self, rows, name, expected, tolerance):
        self.assertEqual(len(rows), len(expected))
        for row, value in zip(rows, expected):
            self.assertAlmostEqual(row[name], value, delta=tolerance, msg=name)

    def test_run_totals(self):
        fit = self.convert(run_record())["2024-06-01_1200_outdoor-running.fit"]
        self.assertEqual((len(fit["session"]), len(fit["lap"])), (1, 1))
        for part in (fit["session"][0], fit["lap"][0]):
            self.assert_values(part, sport=SPORT_RUNNING, sub_sport=SUB_SPORT_GENERIC,
                               start_time="2024-06-01 12:00:00", timestamp="2024-06-01 12:01:40",
                               total_elapsed_time=100, total_timer_time=95, total_distance=1000,
                               total_calories=87, avg_heart_rate=137, max_heart_rate=163)
            self.assert_values(part, 1e-6, start_position_lat=45.0, start_position_long=15.0)
        self.assert_values(fit["session"][0], num_laps=1, min_heart_rate=99)
        self.assert_values(fit["lap"][0], 1e-6, end_position_lat=45.01, end_position_long=15.02)

    def test_file_is_labelled_as_one_finished_activity(self):
        (fit,) = self.convert(run_record()).values()
        self.assert_values(fit["file_id"][0], type=FILE_TYPE_ACTIVITY, manufacturer=MANUFACTURER_DEVELOPMENT)
        self.assert_values(fit["device_info"][0], software_version=1.0)
        self.assert_values(fit["lap"][0], lap_trigger=LAP_TRIGGER_SESSION_END)
        self.assertEqual(len(fit["activity"]), 1)
        self.assert_values(fit["activity"][0], num_sessions=1, event=EVENT_ACTIVITY, event_type=EVENT_TYPE_STOP)

    def test_run_samples(self):
        (fit,) = self.convert(run_record()).values()
        records = fit["record"]
        self.assertEqual([r["timestamp"] for r in records],
                         ["2024-06-01 12:00:00", "2024-06-01 12:00:20", "2024-06-01 12:00:40",
                          "2024-06-01 12:01:00", "2024-06-01 12:01:20"])
        self.assertEqual([r["heart_rate"] for r in records], [101, 125, 140, 155, 162])
        self.assert_column(records, "position_lat", [45.0, 45.001, 45.003, 45.006, 45.01], 1e-6)
        self.assert_column(records, "position_long", [15.0, 15.002, 15.006, 15.012, 15.02], 1e-6)
        for name in ("altitude", "enhanced_altitude"):
            self.assert_column(records, name, [120.0, 121.4, 119.0, -3.2, 130.6], 0.01)
        self.assert_column(records, "distance", [0, 100, 300, 600, 1000], 0.1)

    def test_pool_swim(self):
        fit = self.convert(swim_record())["2024-06-01_1200_pool-swimming.fit"]
        self.assertEqual((len(fit["session"]), len(fit["lap"])), (1, 1))
        for part in (fit["session"][0], fit["lap"][0]):
            self.assert_values(part, sport=SPORT_SWIMMING, sub_sport=SUB_SPORT_LAP_SWIMMING,
                               start_time="2024-06-01 12:00:00", timestamp="2024-06-01 12:03:00",
                               total_elapsed_time=180, total_timer_time=170, total_distance=100,
                               total_calories=30, avg_heart_rate=118, max_heart_rate=131)
        self.assert_values(fit["session"][0], pool_length=25, pool_length_unit=POOL_LENGTH_UNIT_METRIC,
                           num_active_lengths=4, num_laps=1, total_cycles=44)
        self.assertEqual([(r["timestamp"], r["distance"]) for r in fit["record"]],
                         [("2024-06-01 12:00:00", 0), ("2024-06-01 12:03:00", 100)])


class TcxOutputTest(CommandTest):
    def test_run(self):
        root = self.convert(run_record(), fmt="tcx")["2024-06-01_1200_outdoor-running.tcx"]

        def numbers(path):
            return [float(t) for t in tcx_texts(root, path)]

        self.assertEqual(root[0][0].get("Sport"), "Running")
        self.assertEqual(tcx_texts(root, "Activity/Id"), ["2024-06-01T12:00:00Z"])
        self.assertEqual(root[0][0][1].get("StartTime"), "2024-06-01T12:00:00Z")
        self.assertEqual(numbers("Lap/TotalTimeSeconds"), [95])
        self.assertEqual(numbers("Lap/DistanceMeters"), [1000])
        self.assertEqual(numbers("Lap/Calories"), [87])
        self.assertEqual(numbers("AverageHeartRateBpm/Value"), [137])
        self.assertEqual(numbers("MaximumHeartRateBpm/Value"), [163])
        self.assertEqual(tcx_texts(root, "Trackpoint/Time"),
                         ["2024-06-01T12:00:00Z", "2024-06-01T12:00:20Z", "2024-06-01T12:00:40Z",
                          "2024-06-01T12:01:00Z", "2024-06-01T12:01:20Z"])
        self.assertEqual(numbers("Position/LatitudeDegrees"), [45.0, 45.001, 45.003, 45.006, 45.01])
        self.assertEqual(numbers("Position/LongitudeDegrees"),
                         [15.0, 15.002, 15.006, 15.012, 15.02])
        self.assertEqual(numbers("Trackpoint/AltitudeMeters"), [120.0, 121.4, 119.0, -3.2, 130.6])
        self.assertEqual(numbers("Trackpoint/HeartRateBpm/Value"), [101, 125, 140, 155, 162])
        self.assertEqual(tcx_texts(root, "Activity/Notes"),
                         ["Huawei Outdoor running (sportType 258, subType 4), steps 1234"])
        distances = numbers("Trackpoint/DistanceMeters")
        self.assertEqual(len(distances), 5)
        for actual, expected in zip(distances, [0, 100, 300, 600, 1000]):
            self.assertAlmostEqual(actual, expected, delta=0.11)


class WorkoutDatesTest(CommandTest):
    def test_dates_use_the_time_zone_of_the_workout(self):
        self.write_workouts(dict(swim_record(), startTime=utc_ms(2024, 6, 1, 2, 30),
                                 endTime=utc_ms(2024, 6, 1, 2, 33), timeZone="-0500"))
        self.run_command("workouts", "--from", "2024-05-31", "--to", "2024-05-31")
        ((name, fit),) = self.read_output().items()
        self.assertEqual(name, "2024-05-31_2130_pool-swimming.fit")
        self.assertEqual(fit["session"][0]["start_time"], "2024-06-01 02:30:00")
        self.assertEqual(fit["activity"][0]["timestamp"], "2024-06-01 02:33:00")
        self.assertEqual(fit["activity"][0]["local_timestamp"], "2024-05-31 21:33:00")

    def test_from_and_to_include_their_own_day(self):
        day = 86400000
        self.write_workouts(*[dict(swim_record(), startTime=NOON + n * day,
                                   endTime=NOON + n * day + 180000) for n in range(4)])
        _, printed, _ = self.run_command("workouts", "--from", "2024-06-02", "--to", "2024-06-03")
        self.assertEqual(sorted(os.listdir(self.out)), ["2024-06-02_1200_pool-swimming.fit",
                                                        "2024-06-03_1200_pool-swimming.fit"])
        self.assertIn("wrote 2 FIT files", printed)


class RepeatedWorkoutTest(CommandTest):
    def assert_files_and_repeats(self, names, repeats):
        for fmt in ("fit", "tcx"):
            with self.subTest(fmt=fmt):
                code, printed, err = self.run_command("workouts", "--format", fmt)
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(sorted(os.listdir(self.out)), [name + "." + fmt for name in names])
                self.assertIn("wrote %d %s files" % (len(names), fmt.upper()), printed)
                self.assertIn(", skipped 0\n", printed)
                if repeats:
                    self.assertIn("left out %d repeated workout(s)" % repeats, printed)
                else:
                    self.assertEqual(printed.count("\n"), 1)

    def test_exact_copies_are_left_out_and_reported(self):
        self.write_workouts(run_record(), run_record(), run_record())
        self.assert_files_and_repeats(["2024-06-01_1200_outdoor-running"], repeats=2)

    def test_copies_in_different_files_of_the_export_are_left_out(self):
        contents = json.dumps([run_record()]).encode("utf-8")
        write_export_folder(self.tmp, [(WORKOUT_DIR + "/data0.json", contents),
                                       (WORKOUT_DIR + "/data1.json", contents)])
        self.assert_files_and_repeats(["2024-06-01_1200_outdoor-running"], repeats=1)

    def test_workouts_with_any_difference_are_both_kept(self):
        run = run_record()
        summary = json.loads(run["summaryData"])
        run["summaryData"] = summary
        differences = {
            "start in the same minute": dict(startTime=NOON + 5000),
            "end": dict(endTime=NOON + 101000),
            "one heart rate sample": dict(detailData=run["detailData"].replace("v=125", "v=126")),
            "milliseconds lost in the output": dict(startTime=NOON + 1),
            "field the converter ignores": dict(note="second"),
            "invalid total the converter drops": dict(summaryData=dict(summary, totalSteps="unknown")),
        }
        del summary["totalSteps"]
        for case, difference in differences.items():
            with self.subTest(case=case):
                self.write_workouts(run, dict(run, **difference))
                self.assert_files_and_repeats(["2024-06-01_1200_outdoor-running",
                                               "2024-06-01_1200_outdoor-running_2"], repeats=0)


class StepsOutputTest(CommandTest):
    def setUp(self):
        super().setUp()
        def day(date, *groups):
            return {"recordDay": date, "sportDataUserData": [
                {"sportBasicInfos": [{"steps": steps, "distance": metres} for steps, metres in group]}
                for group in groups]}

        self.write_steps(day(20240601, [(1000, 1609.344)]), day(20240602, [(2000, 3218.688)]),
                         day(20240603, [(10000, 7000), (2000, 1000)], [(300, 40)]),
                         day(20240603, [(45, 6.72)]), day(20240604, [(4000, 2500)]))

    def rows(self, *options):
        code, printed, _ = self.run_command("steps", *options)
        self.assertEqual(code, 0)
        (name,) = os.listdir(self.out)
        with open(os.path.join(self.out, name), encoding="utf-8", newline="") as fh:
            self.assertEqual(fh.readline(), "Activities\n")
            table = [(r["Date"], r["Steps"], r["Distance"]) for r in csv.DictReader(fh)]
        return table, printed

    def test_kilometres(self):
        rows, printed = self.rows()
        self.assertEqual(rows, [("2024-06-01", "1,000", "1.61"), ("2024-06-02", "2,000", "3.22"),
                                ("2024-06-03", "12,345", "8.05"), ("2024-06-04", "4,000", "2.50")])
        self.assertIn("total 19,345 steps, 15.37 km", printed)
        self.assertIn("Length Units=Kilometers", printed)

    def test_miles(self):
        rows, printed = self.rows("--units", "mi")
        self.assertEqual(rows, [("2024-06-01", "1,000", "1.00"), ("2024-06-02", "2,000", "2.00"),
                                ("2024-06-03", "12,345", "5.00"), ("2024-06-04", "4,000", "1.55")])
        self.assertIn("Length Units=Miles", printed)

    def test_from_and_to_are_inclusive_and_exclude_from_is_not(self):
        for options, expected in [
                (("--from", "2024-06-02"), ["2024-06-02", "2024-06-03", "2024-06-04"]),
                (("--to", "2024-06-03"), ["2024-06-01", "2024-06-02", "2024-06-03"]),
                (("--exclude-from", "2024-06-03"), ["2024-06-01", "2024-06-02"])]:
            with self.subTest(options=options):
                self.assertEqual([row[0] for row in self.rows(*options)[0]], expected)


class AllCommandTest(CommandTest):
    def test_output_folders(self):
        self.write_workouts(run_record())
        self.write_steps({"recordDay": 20240601, "sportDataUserData": [
            {"sportBasicInfos": [{"steps": 10, "distance": 7}]}]})
        for fmt in ("fit", "tcx"):
            with self.subTest(fmt=fmt):
                self.assertEqual(self.run_command("all", "--format", fmt)[0], 0)
                self.assertEqual(sorted(os.listdir(self.out)), ["steps_csv", "workouts_" + fmt])
                self.assertEqual(os.listdir(os.path.join(self.out, "workouts_" + fmt)),
                                 ["2024-06-01_1200_outdoor-running." + fmt])


class ProblemReportTest(CommandTest):
    def test_bad_output_path(self):
        self.write_workouts(swim_record())
        blocker = os.path.join(self.tmp, "file")
        open(blocker, "w").close()
        for out in (blocker, os.path.join(blocker, "sub")):
            with self.subTest(out=out):
                code, _, err = self.run_command("workouts", out=out)
                self.assertEqual(code, 1)
                self.assertIn("error: cannot write the output: ", err)
                self.assertIn(out, err)

    def test_invalid_options_are_refused(self):
        self.write_steps({"recordDay": 20240601, "sportDataUserData": [
            {"sportBasicInfos": [{"steps": 10, "distance": 7}]}]})
        for options, message in [
                (("--chunk-days", "0"), "--chunk-days must be at least 1"),
                (("--chunk-days", "-1"), "--chunk-days must be at least 1"),
                (("--from", "2024-02-30"), "expected YYYY-MM-DD, got '2024-02-30'"),
                (("--to", "1 June"), "expected YYYY-MM-DD, got '1 June'")]:
            with self.subTest(options=options):
                code, _, err = self.run_command("steps", *options)
                self.assertEqual(code, 2)
                self.assertIn(message, err)
                self.assertFalse(os.path.exists(self.out))

    def test_malformed_records_are_counted_as_skipped(self):
        good = swim_record()
        self.write_workouts({}, "text", dict(good, endTime=good["startTime"]), good)
        self.assertRegex(self.run_command("workouts")[1], "wrote 1 FIT files .*, skipped 3\n")

    def test_too_deeply_nested_json_is_skipped(self):
        deep = "[" * 200000 + "]" * 200000
        self.write_workouts(dict(swim_record(), summaryData=deep), swim_record())
        code, printed, err = self.run_command("workouts")
        self.assertEqual(code, 0)
        self.assertRegex(printed, "wrote 1 FIT files .*, skipped 1\n")
        self.assertIn("skipping malformed record 0 in data.json", err)

        self.write_export(WORKOUT_DIR, deep)
        code, _, err = self.run_command("workouts")
        self.assertEqual(code, 0)
        self.assertIn("skipping unreadable file", err)


if __name__ == "__main__":
    unittest.main()
