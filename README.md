# huawei-to-garmin

huawei-to-garmin reads a Huawei Health data export and writes your workouts as FIT or TCX files and your daily step counts as Fitbit-format CSV files. Garmin Connect imports both through its Import Data page.

It is one Python file with no dependencies. It reads the password-protected zip Huawei sends you directly, so you don't need 7-Zip.

Built with Claude Code. I set the requirements, made the design decisions and tested it on my own data.

## Requirements

Python 3.7 or newer. Nothing else to install. I tested it with Python 3.14 on Linux.

## Getting your Huawei export

Request a copy of your data from the privacy centre of your Huawei ID account, under "Request your data". The Huawei Health app also links there from its privacy settings. I'm not sure the menu names are the same in every app version.

Huawei then sends you several password-protected zip files and the password for them. Download the one named `HUAWEI_HEALTH_<date and time>.zip`. The others, such as `HUAWEI_ID_...` and `HUAWEI_HICLOUD_...`, hold no workouts or steps.

You can pass the zip itself or a folder you extracted it to. For the zip, the script asks for the password.

## Usage

Look at what the export holds before converting anything. `summary` prints workout counts per sport, the date range, and average daily steps per month:

```
python3 huawei_to_garmin.py summary HUAWEI_HEALTH_20250101120000.zip
```

Write one FIT file per workout:

```
python3 huawei_to_garmin.py workouts HUAWEI_HEALTH_20250101120000.zip -o fit_out
```

Write TCX files instead:

```
python3 huawei_to_garmin.py workouts HUAWEI_HEALTH_20250101120000.zip -o tcx_out --format tcx
```

Write daily steps as CSV, one file per calendar month. This example stops at the day before a Garmin watch took over:

```
python3 huawei_to_garmin.py steps HUAWEI_HEALTH_20250101120000.zip -o steps_out --exclude-from 2024-06-01
```

Do both at once, into `garmin_import/workouts_fit` and `garmin_import/steps_csv`:

```
python3 huawei_to_garmin.py all HUAWEI_HEALTH_20250101120000.zip -o garmin_import
```

Other options:

- `--from YYYY-MM-DD` and `--to YYYY-MM-DD` limit the days for `workouts`, `steps` and `all`.
- `--units mi` writes step distances in miles. The default is km.
- `--chunk-days N` puts at most N days in each CSV file.
- `--password-file FILE` reads the zip password from the first line of FILE. The `HUAWEI_ZIP_PASSWORD` environment variable works too.

Run `python3 huawei_to_garmin.py <command> -h` for the full list.

## Importing into Garmin Connect

Open the Import Data page on the Garmin Connect website at https://connect.garmin.com/modern/import-data.

For workouts, drop in the `.fit` or `.tcx` files a few dozen at a time. FIT files set the activity type, so a pool swim shows up as a pool swim. Workouts that Huawei saved without heart rate or GPS samples become FIT activities with totals only. TCX skips them.

For steps, drop in the `.csv` files. Garmin recognises them as Fitbit data and opens an "Import Fitbit Data" dialog. Choose these settings:

- Length Units: Kilometers, or Miles if you used `--units mi`
- Date Format: 2026-12-31
- Number Format: 1,234.56

On days where Garmin already has steps from one of its own devices, Garmin keeps its own numbers. If you import the same day twice, the last upload wins. If an upload stays at "Your upload is still processing" and the steps never show up, upload the same days again in smaller files with `--chunk-days 7`.

## Known limitations

- TCX can only say Running, Biking or Other. Walks, swims and gym workouts arrive as Other, and you have to change the type in Garmin Connect. The file name and the Notes field say what each workout was. Use FIT unless you have a reason not to.
- Garmin doesn't match a FIT file to a TCX file of the same workout. Importing FIT after TCX, or the reverse, creates duplicate activities. Pick one format.
- Pool swims import as pool swims with distance, time, calories, heart rate, pool length and stroke count. Garmin Connect shows no lengths or SWOLF for them, because Huawei doesn't record the time of each length.
- Days with 0 steps are left out, because Garmin's importer never finishes a file that contains one.
- Only workouts and daily steps are converted. Sleep, all-day heart rate, weight and the rest of the export are ignored.
- I have tested it on one export. Huawei may lay out other exports differently.

## Privacy

The script runs on your computer and makes no network connections. It decrypts the zip in memory and writes nothing to disk except the output files. It never stores the password or puts it in a message.

Your export holds GPS tracks of where you live and train. Don't commit it, or the converted files, to a public repository. The `.gitignore` here already excludes `HUAWEI_*`, `*.fit`, `*.tcx` and `*.csv`.

## Running the tests

```
python3 -m unittest
```

Run it from the repository root. The tests use only the standard library and generate their own fake export. One test also checks a zip made by 7-Zip and is skipped if `/usr/bin/7z` is missing.

## Contributing

Huawei has many sport codes and I have only seen a few in real data. If the script prints a line like this, please open an issue with the two numbers and what the workout was:

```
warning: unknown Huawei sport subType 300 / sportType 300, labelled 'workout' (please report it)
```

The mapping lives in `SPORT_TABLE` near the top of `huawei_to_garmin.py`.

## License

MIT. See [LICENSE](LICENSE).

Not affiliated with Huawei or Garmin. Trademarks belong to their owners.
