# huawei-to-garmin

Moves your workouts and daily steps from Huawei Health to Garmin Connect.

It reads the password-protected zip Huawei sends you and writes files that Garmin's Import Data page accepts. It is one Python file with no dependencies.

Built with Claude Code. I set the requirements, made the design decisions and tested it on my own data.

## Requirements

Python 3.7 or newer. I tested it with Python 3.14 on Linux.

## 1. Get your Huawei export

1. Open the privacy centre of your Huawei ID account and choose "Request your data". The Huawei Health app links there from its privacy settings. Menu names may differ between app versions.
2. Huawei sends you several zip files and a password.
3. Download the one named `HUAWEI_HEALTH_<date and time>.zip`. The others hold no workouts or steps.

## 2. Convert it

1. Download the script. On GitHub, choose **Code**, then **Download ZIP**, and unzip it.
2. Put your Huawei zip in the unzipped folder and open a terminal there.
3. Run these commands with your own file name. The script asks for the zip password.

An extracted export folder works too.

```
# See what the export holds. Writes nothing.
python3 huawei_to_garmin.py summary HUAWEI_HEALTH_20250101120000.zip

# Convert workouts and steps
python3 huawei_to_garmin.py all HUAWEI_HEALTH_20250101120000.zip -o garmin_import

# Or only one of them
python3 huawei_to_garmin.py workouts HUAWEI_HEALTH_20250101120000.zip -o fit_out
python3 huawei_to_garmin.py steps HUAWEI_HEALTH_20250101120000.zip -o steps_out
```

Useful options:

- `--from YYYY-MM-DD` and `--to YYYY-MM-DD` limit the days.
- `--exclude-from YYYY-MM-DD` leaves out steps from that day on. Use the first day you wore your Garmin watch.
- `--units mi` writes step distances in miles instead of km.

Run `python3 huawei_to_garmin.py all -h` for the rest.

## 3. Import into Garmin Connect

Before you import, check the `summary` totals against the Huawei Health app.

Open https://connect.garmin.com/modern/import-data.

**Workouts.** Drop in the `.fit` files from `garmin_import/workouts_fit`, a few dozen at a time. Workouts that Huawei saved without heart rate or GPS samples arrive with totals only.

**Steps.** Drop in the `.csv` files from `garmin_import/steps_csv`. Garmin opens an "Import Fitbit Data" dialog, because the files use Fitbit's format. Choose:

- Length Units: Kilometers, or Miles if you used `--units mi`
- Date Format: 2026-12-31
- Number Format: 1,234.56

If an upload stays at "Your upload is still processing" and the steps never show up, convert again with `--chunk-days 7` and a new `-o` folder. Then upload those smaller files.

If Garmin already has steps from its own device for a day, it keeps those. If you import a day twice, the last upload wins.

## Known limitations

- `--format tcx` writes TCX files instead of FIT. TCX only knows Running, Biking and Other, so you have to fix the type of walks, swims and gym workouts by hand. It also skips workouts without heart rate or GPS samples. Use FIT unless you have a reason not to.
- Don't import the same workout as both FIT and TCX. Garmin creates duplicates.
- Pool swims show no lengths or SWOLF, because Huawei doesn't record the time of each length.
- Days with 0 steps are left out. Garmin's importer never finishes a file that contains one.
- Sleep, all-day heart rate, weight and everything else in the export are ignored.
- I have tested it on one export. Huawei may lay out others differently.

## Privacy

The script runs on your computer and makes no network connections. It decrypts the zip in memory and writes only the output files to disk. It never stores or prints the password.

Your export holds GPS tracks of where you live and train. Don't put it, or the converted files, in a public repository.

## Contributing

If you see `warning: unknown Huawei sport`, please open an issue with the two numbers and what the workout was.

Run the tests from the repository root with `python3 -m unittest`.

## License

MIT. See [LICENSE](LICENSE). Not affiliated with Huawei or Garmin.
