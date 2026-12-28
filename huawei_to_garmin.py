#!/usr/bin/env python3
"""Convert a Huawei Health data export into files Garmin Connect can import.

No third-party packages are needed: plain Python 3.7 or newer.

INPUT
    The Huawei Health export: the password-protected HUAWEI_HEALTH_<timestamp>.zip
    as downloaded from Huawei, or a folder it was extracted to. Huawei's data
    download comes as several zips; use the HUAWEI_HEALTH_ one. Two
    sub-folders are read:
      "Motion path detail data & description/*.json"      workouts
      "Sport per minute merged data & description/*.json"  daily steps

    For a zip, the script asks for the password Huawei gave you (it is not
    shown, stored or written anywhere). For scripts, put it in a file and
    pass --password-file FILE, or set the HUAWEI_ZIP_PASSWORD environment
    variable. Only the two sub-folders are decrypted, in memory; nothing
    decrypted is written to disk except the output files. Huawei encrypts
    the zip with WinZip AES, which this script decrypts itself, so 7-Zip is
    not needed.

COMMANDS
    summary    Print workout counts per type, date ranges and the average
               daily steps per month. Writes nothing.
    workouts   Write one .fit file per workout (GPS track, heart rate,
               altitude, totals, activity type) into a folder; with
               --format tcx, one .tcx file instead.
    steps      Write daily steps and distance as Fitbit-format CSV files.
    all        Run workouts and steps together.

EXAMPLES
    python3 huawei_to_garmin.py summary  HUAWEI_HEALTH_<timestamp>.zip
    python3 huawei_to_garmin.py workouts HUAWEI_HEALTH_<timestamp> -o fit_out
    python3 huawei_to_garmin.py workouts HUAWEI_HEALTH_<timestamp> -o tcx_out --format tcx
    python3 huawei_to_garmin.py steps    HUAWEI_HEALTH_<timestamp> -o steps_out \\
            --to 2024-06-30 --exclude-from 2024-06-01 --units km
    python3 huawei_to_garmin.py all      HUAWEI_HEALTH_<timestamp>.zip -o garmin_import

IMPORTING INTO GARMIN CONNECT
    Use the Import Data page in the Garmin Connect website
    (https://connect.garmin.com/modern/import-data).

    Workouts: drop in the .fit files, a few dozen at a time. FIT files carry
    the activity type, so walks, pool swims, pilates, strength workouts etc.
    arrive with the right type (see SPORT_TABLE for the mapping). Workouts
    that Huawei saved without detail data (no heart rate or GPS samples)
    become summary-only activities with just the totals.

    With --format tcx: TCX only knows the sports Running, Biking and Other, so
    running and cycling arrive as such and everything else (walks, swims,
    pilates, strength) arrives as "Other". The Notes field and the file name
    say what each workout was; change the activity type in Garmin Connect
    afterwards. Workouts without detail data are skipped.

    Pick one format. Garmin does not recognise a FIT file and a TCX file of
    the same workout as the same activity, so importing the FIT files after
    the TCX files (or the other way round) creates duplicates.

    Steps: drop in the .csv files. Garmin recognises them as Fitbit data and
    shows an "Import Fitbit Data" dialog. Choose:
        Length Units  = the --units you used (Kilometers for km, Miles for mi)
        Date Format   = 2026-12-31
        Number Format = 1,234.56
    If you already wear a Garmin watch, pass --exclude-from with the first day
    the watch recorded, so imported days do not overlap with watch days.

    Days with 0 steps are left out: Garmin's importer never finishes a file
    that contains one. The default is one CSV file per calendar month. If an
    upload still stays at "Your upload is still processing", upload the same
    days again in smaller files (--chunk-days 7).
"""

import argparse
import collections
import datetime as dt
import getpass
import glob
import hashlib
import hmac
import json
import math
import os
import re
import struct
import sys
import zipfile
import zlib

# ---------------------------------------------------- constants and tables

WORKOUT_DIR = "Motion path detail data & description"
STEPS_DIR = "Sport per minute merged data & description"

# Huawei sport types:
#   (record subType, summaryData.sportType, name, TCX Sport, FIT sport, FIT sub_sport)
# Taken from the field description spreadsheet in Huawei's own export. Its
# column headers are swapped: the column it calls "sportType" holds the record's
# subType and the column it calls "subType" holds summaryData.sportType (checked
# against real workouts). Outdoor walking (5/257) is missing from the
# spreadsheet and was added from real data. The spreadsheet's 9999/9999
# "Unknown type" is left out on purpose so such workouts get the generic
# "Workout" label and a warning.
# TCX only allows Running, Biking and Other. Running: outdoor/indoor/trail/track
# running and marathon. Biking: outdoor/indoor cycling, spinning and BMX.
# Everything else (walking, hiking, orienteering, triathlon, ...) is Other.
# FIT sport/sub_sport are names from the "sport" and "sub_sport" types of
# Garmin's FIT profile (FIT SDK 21.223, Profile.xlsx; see FIT_SPORT and
# FIT_SUB_SPORT below). The pairing is a judgement call aimed at Garmin
# Connect's activity types, e.g. treadmill = running/treadmill, elliptical/
# stepper/rowing machine = fitness_equipment/..., yoga/pilates/strength =
# training/...; "generic" where no FIT sport fits.
# Triathlon is generic: a FIT multisport file needs one session per leg.
SPORT_TABLE = [
    (1, 261, "Climbing stairs", "Other", "floor_climbing", "generic"),
    (2, 260, "Mountain climbing", "Other", "mountaineering", "generic"),
    (3, 259, "Outdoor cycling", "Biking", "cycling", "generic"),
    (4, 258, "Outdoor running", "Running", "running", "generic"),
    (5, 257, "Outdoor walking", "Other", "walking", "generic"),
    (9, 9, "Swimming", "Other", "swimming", "generic"),
    (11, 11, "Kids' footprints", "Other", "walking", "generic"),
    (12, 12, "Dense kids' footprints", "Other", "walking", "generic"),
    (101, 264, "Indoor running", "Running", "running", "treadmill"),
    (102, 262, "Pool swimming", "Other", "swimming", "lap_swimming"),
    (103, 265, "Indoor cycling", "Biking", "cycling", "indoor_cycling"),
    (104, 266, "Open water", "Other", "swimming", "open_water"),
    (105, 128, "Table tennis", "Other", "racket", "table_tennis"),
    (106, 129, "Badminton", "Other", "racket", "badminton"),
    (107, 130, "Tennis", "Other", "tennis", "generic"),
    (108, 270, "Football", "Other", "soccer", "generic"),
    (109, 271, "Basketball", "Other", "basketball", "generic"),
    (110, 133, "Volleyball", "Other", "volleyball", "generic"),
    (111, 273, "Elliptical trainer", "Other", "fitness_equipment", "elliptical"),
    (112, 274, "Rowing machine", "Other", "fitness_equipment", "indoor_rowing"),
    (113, 275, "Stepmill", "Other", "fitness_equipment", "stair_climbing"),
    (114, 137, "Yoga", "Other", "training", "yoga"),
    (115, 138, "Pilates", "Other", "training", "pilates"),
    (116, 139, "Aerobics", "Other", "training", "cardio_training"),
    (117, 279, "Free weights", "Other", "training", "strength_training"),
    (118, 280, "Trail run", "Running", "running", "trail"),
    (140, 140, "Strength training", "Other", "training", "strength_training"),
    (141, 141, "Spinning", "Biking", "cycling", "spin"),
    (142, 142, "Walking machine", "Other", "walking", "indoor_walking"),
    (143, 143, "HIIT", "Other", "hiit", "generic"),
    (144, 144, "Group exercise", "Other", "training", "cardio_training"),
    (145, 145, "CrossFit", "Other", "training", "generic"),
    (146, 146, "Functional training", "Other", "training", "generic"),
    (147, 147, "Fitness training", "Other", "training", "generic"),
    (148, 148, "Taekwondo", "Other", "generic", "generic"),
    (149, 149, "Boxing", "Other", "boxing", "generic"),
    (150, 150, "Mixed martial arts", "Other", "mixed_martial_arts", "generic"),
    (151, 151, "Karate", "Other", "generic", "generic"),
    (152, 152, "Fencing", "Other", "generic", "generic"),
    (153, 153, "Belly dancing", "Other", "dance", "generic"),
    (154, 154, "Jazz dance", "Other", "dance", "generic"),
    (155, 155, "Latin dance", "Other", "dance", "generic"),
    (156, 156, "Ballet", "Other", "dance", "generic"),
    (157, 157, "Core training", "Other", "training", "strength_training"),
    (158, 158, "Combat aerobics", "Other", "training", "cardio_training"),
    (159, 159, "Kendo", "Other", "generic", "generic"),
    (160, 160, "Pull-up bar", "Other", "training", "strength_training"),
    (161, 161, "Parallel bars", "Other", "training", "strength_training"),
    (162, 162, "Street dance", "Other", "dance", "generic"),
    (163, 163, "Roller skating", "Other", "inline_skating", "generic"),
    (164, 164, "Martial arts", "Other", "generic", "generic"),
    (165, 165, "Square dancing", "Other", "dance", "generic"),
    (166, 166, "Tai Chi", "Other", "generic", "generic"),
    (167, 167, "Dance", "Other", "dance", "generic"),
    (168, 168, "Hula hoop", "Other", "generic", "generic"),
    (169, 169, "Frisbee", "Other", "generic", "generic"),
    (170, 170, "Darts", "Other", "generic", "generic"),
    (171, 171, "Archery", "Other", "archery", "generic"),
    (172, 172, "Horseback riding", "Other", "horseback_riding", "generic"),
    (173, 173, "Hunting (battle game)", "Other", "generic", "generic"),
    (174, 174, "Kite flying", "Other", "generic", "generic"),
    (175, 175, "Tug of war", "Other", "generic", "generic"),
    (176, 176, "Swing", "Other", "generic", "generic"),
    (178, 178, "Obstacle course", "Other", "running", "obstacle"),
    (179, 179, "Billiards", "Other", "generic", "generic"),
    (180, 180, "Bowling", "Other", "generic", "generic"),
    (181, 181, "Shuttlecock", "Other", "generic", "generic"),
    (182, 182, "Handball", "Other", "team_sport", "generic"),
    (183, 183, "Baseball", "Other", "baseball", "generic"),
    (184, 184, "Softball", "Other", "team_sport", "generic"),
    (185, 185, "Cricket", "Other", "cricket", "generic"),
    (186, 186, "Rugby", "Other", "rugby", "generic"),
    (187, 187, "Beach soccer", "Other", "soccer", "generic"),
    (188, 188, "Beach volleyball", "Other", "volleyball", "generic"),
    (189, 189, "Golf croquet", "Other", "generic", "generic"),
    (190, 190, "Hockey", "Other", "hockey", "generic"),
    (191, 191, "Squash", "Other", "racket", "squash"),
    (192, 192, "Volleyball", "Other", "volleyball", "generic"),
    (193, 193, "Dodgeball", "Other", "team_sport", "generic"),
    (194, 194, "Sailing", "Other", "sailing", "generic"),
    (195, 195, "Surfing", "Other", "surfing", "generic"),
    (196, 196, "Fishing", "Other", "fishing", "generic"),
    (197, 197, "Rafting", "Other", "rafting", "generic"),
    (198, 198, "Dragon boat", "Other", "paddling", "generic"),
    (199, 199, "Kayaking", "Other", "kayaking", "generic"),
    (200, 200, "Rowing", "Other", "rowing", "generic"),
    (201, 201, "Jet skiing", "Other", "water_sport", "generic"),
    (202, 202, "Stand-up paddleboarding", "Other", "stand_up_paddleboarding", "generic"),
    (203, 203, "Ice skating", "Other", "ice_skating", "generic"),
    (204, 204, "Ice hockey", "Other", "hockey", "ice"),
    (205, 205, "Curling", "Other", "winter_sport", "generic"),
    (206, 206, "Bobsleigh", "Other", "winter_sport", "generic"),
    (207, 207, "Sled", "Other", "winter_sport", "generic"),
    (208, 208, "Biathlon", "Other", "cross_country_skiing", "generic"),
    (209, 209, "Skateboarding", "Other", "generic", "generic"),
    (210, 210, "Rock climbing", "Other", "rock_climbing", "generic"),
    (211, 211, "Bungee jumping", "Other", "generic", "generic"),
    (212, 212, "Parkour", "Other", "generic", "generic"),
    (213, 213, "BMX", "Biking", "cycling", "bmx"),
    (214, 214, "Orienteering", "Other", "generic", "generic"),
    (215, 215, "Parachuting", "Other", "sky_diving", "generic"),
    (216, 216, "Racing", "Other", "generic", "generic"),
    (217, 217, "Skiing", "Other", "alpine_skiing", "generic"),
    (218, 218, "Snowboarding", "Other", "snowboarding", "generic"),
    (219, 219, "Cross-country skiing", "Other", "cross_country_skiing", "generic"),
    (220, 220, "Golf (range)", "Other", "golf", "generic"),
    (221, 221, "Track running", "Running", "running", "track"),
    (222, 222, "Adventure mode (outdoor adventure)", "Other", "generic", "generic"),
    (223, 223, "Esports", "Other", "video_gaming", "esport"),
    (224, 224, "Lacrosse", "Other", "lacrosse", "generic"),
    (225, 225, "Fitness moves", "Other", "training", "generic"),
    (226, 226, "Wheelchair rowing", "Other", "generic", "generic"),
    (227, 227, "Marathon", "Running", "running", "generic"),
    (228, 228, "Pickleball", "Other", "racket", "pickleball"),
    (229, 229, "Outdoor snowboard", "Other", "snowboarding", "generic"),
    (230, 230, "Outdoor snowskate", "Other", "winter_sport", "generic"),
    (231, 231, "Indoor snowboard", "Other", "snowboarding", "generic"),
    (232, 232, "Indoor snowskate", "Other", "winter_sport", "generic"),
    (233, 233, "Alpine skiing", "Other", "alpine_skiing", "generic"),
    (281, 281, "Indoor walking", "Other", "walking", "indoor_walking"),
    (282, 282, "Hiking", "Other", "hiking", "generic"),
    (287, 287, "Free diving", "Other", "diving", "apnea_diving"),
    (288, 288, "Breath-hold training", "Other", "generic", "generic"),
    (289, 289, "Breath-hold test", "Other", "generic", "generic"),
    (291, 291, "Scuba diving", "Other", "diving", "single_gas_diving"),
    (512, 512, "Triathlon", "Other", "generic", "generic"),
]
SPORTS = {row[0]: row[2:] for row in SPORT_TABLE}
SPORTS_BY_SPORTTYPE = {row[1]: row[2:] for row in SPORT_TABLE}

# FIT enum values used above, from the FIT profile's "sport" / "sub_sport" types.
FIT_SPORT = {
    "generic": 0, "running": 1, "cycling": 2, "fitness_equipment": 4, "swimming": 5,
    "basketball": 6, "soccer": 7, "tennis": 8, "training": 10, "walking": 11,
    "cross_country_skiing": 12, "alpine_skiing": 13, "snowboarding": 14, "rowing": 15,
    "mountaineering": 16, "hiking": 17, "paddling": 19, "golf": 25, "horseback_riding": 27,
    "fishing": 29, "inline_skating": 30, "rock_climbing": 31, "sailing": 32,
    "ice_skating": 33, "sky_diving": 34, "stand_up_paddleboarding": 37, "surfing": 38,
    "kayaking": 41, "rafting": 42, "boxing": 47, "floor_climbing": 48, "baseball": 49,
    "diving": 53, "winter_sport": 58, "hiit": 62, "video_gaming": 63, "racket": 64,
    "team_sport": 70, "cricket": 71, "rugby": 72, "hockey": 73, "lacrosse": 74,
    "volleyball": 75, "water_sport": 78, "archery": 79, "mixed_martial_arts": 80,
    "dance": 83,
}
FIT_SUB_SPORT = {
    "generic": 0, "treadmill": 1, "trail": 3, "track": 4, "spin": 5, "indoor_cycling": 6,
    "indoor_rowing": 14, "elliptical": 15, "stair_climbing": 16, "lap_swimming": 17,
    "open_water": 18, "strength_training": 20, "cardio_training": 26, "indoor_walking": 27,
    "bmx": 29, "yoga": 43, "pilates": 44, "single_gas_diving": 53, "apnea_diving": 56,
    "obstacle": 59, "esport": 77, "pickleball": 84, "ice": 91, "squash": 94,
    "badminton": 95, "table_tennis": 97,
}
# When two consecutive GPS fixes are further apart than this, the track is
# split there (a new TCX <Track>; distance is not counted across the gap).
# Only Huawei pause markers stop the FIT timer; plain GPS gaps do not.
GPS_GAP_MS = 30000

FITBIT_HEADER = [
    "Activities",
    "Date,Calories Burned,Steps,Distance,Floors,Minutes Sedentary,"
    "Minutes Lightly Active,Minutes Fairly Active,Minutes Very Active,"
    "Activity Calories",
]


def log(msg):
    print(msg, file=sys.stderr)


# --------------------------------------------------------- reading the zip
#
# Huawei's export is a password-protected zip using WinZip AES encryption
# (compression method 99), which Python's zipfile cannot decrypt. The
# members the converter needs are decrypted here into memory, so no
# decrypted health data is written to disk. WinZip AES (AE-1/AE-2) is
# described at https://www.winzip.com/en/support/aes-encryption/ : PBKDF2-
# HMAC-SHA1 key derivation, AES in CTR mode with a little-endian counter
# starting at 1, and HMAC-SHA1 over the encrypted data. Legacy ZipCrypto and
# unencrypted zips are left to the standard zipfile module.
#
# AES is written out by hand because Python's standard library has no AES and
# this tool has no dependencies. It only decrypts the user's own local file;
# do not reuse it for anything else. It is slow, about 1 MB/s.

PASSWORD_ENV = "HUAWEI_ZIP_PASSWORD"
# Largest zip member read into memory. Huawei's export files are a few MB.
MAX_MEMBER_SIZE = 512 * 1024 * 1024
DAMAGED_ZIP = "damaged or incomplete zip (download it again)"
NOT_HUAWEI_HINT = ("it does not look like a Huawei Health export (no %r or %r folder). Huawei "
                   "sends its data download as several zips (HUAWEI_HEALTH_..., HUAWEI_ID_..., "
                   "HUAWEI_HICLOUD_..., ...); use the HUAWEI_HEALTH_... one."
                   % (WORKOUT_DIR, STEPS_DIR))


class ExportError(Exception):
    """A problem with the input that ends the run with a message."""


def _aes_tables():
    sbox, p, q = [0] * 256, 1, 1
    sbox[0] = 0x63
    while True:  # walk GF(2^8) with generator 3; q = p^-1 (FIPS-197 S-box)
        p ^= ((p << 1) ^ (0x1B if p & 0x80 else 0)) & 0xFF
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xFF
        if q & 0x80:
            q ^= 0x09
        x = q ^ (q << 1) ^ (q << 2) ^ (q << 3) ^ (q << 4)
        sbox[p] = (x ^ (x >> 8) ^ 0x63) & 0xFF
        if p == 1:
            break
    te = [[0] * 256 for _ in range(4)]
    for i, v in enumerate(sbox):
        v2 = ((v << 1) ^ (0x1B if v & 0x80 else 0)) & 0xFF
        w = (v2 << 24) | (v << 16) | (v << 8) | (v2 ^ v)
        for t in te:
            t[i] = w
            w = (w >> 8) | ((w & 0xFF) << 24)
    return sbox, te


AES_SBOX, AES_TE = _aes_tables()


def aes_expand_key(key):
    """AES key schedule (FIPS-197) as a list of 32-bit words."""
    nk = len(key) // 4
    w = [int.from_bytes(key[4 * i:4 * i + 4], "big") for i in range(nk)]
    rcon, sb = 1, AES_SBOX
    for i in range(nk, 4 * (nk + 7)):
        t = w[-1]
        if i % nk == 0:
            t = ((t << 8) | (t >> 24)) & 0xFFFFFFFF
            t = (sb[t >> 24] << 24 | sb[(t >> 16) & 255] << 16 | sb[(t >> 8) & 255] << 8
                 | sb[t & 255]) ^ (rcon << 24)
            rcon = ((rcon << 1) ^ (0x11B if rcon & 0x80 else 0))
        elif nk > 6 and i % nk == 4:
            t = sb[t >> 24] << 24 | sb[(t >> 16) & 255] << 16 | sb[(t >> 8) & 255] << 8 | sb[t & 255]
        w.append(w[i - nk] ^ t)
    return w


def aes_ctr_keystream(key, nblocks, first=1):
    """WinZip AES-CTR keystream: AES encryptions of the counter first,
    first+1, ... as 16-byte little-endian blocks, nblocks blocks."""
    rk = aes_expand_key(key)
    rounds = len(rk) // 4 - 1
    t0, t1, t2, t3 = AES_TE
    sb = AES_SBOX
    k0, k1, k2, k3 = rk[:4]
    mid = [tuple(rk[4 * r:4 * r + 4]) for r in range(1, rounds)]
    f0, f1, f2, f3 = rk[-4:]
    out = []
    append = out.append
    for n in range(first, first + nblocks):
        c = int.from_bytes(n.to_bytes(16, "little"), "big")
        s0, s1, s2, s3 = (c >> 96) ^ k0, ((c >> 64) & 0xFFFFFFFF) ^ k1, \
            ((c >> 32) & 0xFFFFFFFF) ^ k2, (c & 0xFFFFFFFF) ^ k3
        for r0, r1, r2, r3 in mid:
            s0, s1, s2, s3 = (
                t0[s0 >> 24] ^ t1[(s1 >> 16) & 255] ^ t2[(s2 >> 8) & 255] ^ t3[s3 & 255] ^ r0,
                t0[s1 >> 24] ^ t1[(s2 >> 16) & 255] ^ t2[(s3 >> 8) & 255] ^ t3[s0 & 255] ^ r1,
                t0[s2 >> 24] ^ t1[(s3 >> 16) & 255] ^ t2[(s0 >> 8) & 255] ^ t3[s1 & 255] ^ r2,
                t0[s3 >> 24] ^ t1[(s0 >> 16) & 255] ^ t2[(s1 >> 8) & 255] ^ t3[s2 & 255] ^ r3)
        append(((sb[s0 >> 24] << 24 | sb[(s1 >> 16) & 255] << 16 | sb[(s2 >> 8) & 255] << 8
                 | sb[s3 & 255]) ^ f0) << 96
               | ((sb[s1 >> 24] << 24 | sb[(s2 >> 16) & 255] << 16 | sb[(s3 >> 8) & 255] << 8
                   | sb[s0 & 255]) ^ f1) << 64
               | ((sb[s2 >> 24] << 24 | sb[(s3 >> 16) & 255] << 16 | sb[(s0 >> 8) & 255] << 8
                   | sb[s1 & 255]) ^ f2) << 32
               | ((sb[s3 >> 24] << 24 | sb[(s0 >> 16) & 255] << 16 | sb[(s1 >> 8) & 255] << 8
                   | sb[s2 & 255]) ^ f3))
    return b"".join(x.to_bytes(16, "big") for x in out)


def winzip_aes_decrypt(raw, password, strength, name):
    """Decrypt one WinZip AES member's data (salt, verifier, data, auth code).
    Raises ExportError for a wrong password or failed authentication."""
    keylen = {1: 16, 2: 24, 3: 32}[strength]
    salt_len = keylen // 2
    if len(raw) < salt_len + 12:  # salt, 2-byte verifier, 10-byte auth code
        raise ExportError("%s in the zip is truncated" % name)
    salt, verifier = raw[:salt_len], raw[salt_len:salt_len + 2]
    data, auth = raw[salt_len + 2:-10], raw[-10:]
    keys = hashlib.pbkdf2_hmac("sha1", password, salt, 1000, 2 * keylen + 2)
    if keys[-2:] != verifier:
        raise ExportError("wrong password for the zip")
    mac = hmac.new(keys[keylen:2 * keylen], data, hashlib.sha1).digest()[:10]
    if not hmac.compare_digest(mac, auth):
        raise ExportError("%s in the zip failed its integrity check: the zip is damaged "
                          "(or, very rarely, the password is wrong)" % name)
    stream = aes_ctr_keystream(keys[:keylen], (len(data) + 15) // 16)[:len(data)]
    return (int.from_bytes(data, "little") ^ int.from_bytes(stream, "little")).to_bytes(
        len(data), "little")


def _aes_extra(info):
    """(vendor version, vendor id, AES strength, real compression method) from
    the 0x9901 extra field, or None."""
    ex, i = info.extra, 0
    while i + 4 <= len(ex):
        hid, size = struct.unpack("<HH", ex[i:i + 4])
        if hid == 0x9901 and size >= 7 and i + 11 <= len(ex):
            return struct.unpack("<H2sBH", ex[i + 4:i + 11])
        i += 4 + size
    return None


class ZipExport:
    """The parts of a Huawei Health export zip the converter reads, decrypted
    into memory. files: {sub folder: [member name, ...]}, data: {member name: bytes}."""

    def __init__(self, path, get_password):
        self.path, self.files, self.data = path, {}, {}
        try:
            zf = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, EOFError, ValueError) as e:
            raise ExportError("%s: %s (%s)" % (path, DAMAGED_ZIP, e)) from e
        except OSError as e:
            raise ExportError("cannot read %s: %s" % (path, e)) from e
        with zf, open(path, "rb") as raw:
            for info in zf.infolist():
                folder, _, base = info.filename.rpartition("/")
                sub = folder.rpartition("/")[2]
                if (sub in (WORKOUT_DIR, STEPS_DIR) and base.endswith(".json")
                        and not base.startswith(".") and not info.is_dir()):
                    self.files.setdefault(sub, []).append(info)
            if not self.files:
                raise ExportError("%s: %s" % (path, NOT_HUAWEI_HINT))
            password = None
            for sub, infos in self.files.items():
                for info in infos:
                    if info.flag_bits & 1 and password is None:
                        password = get_password()
                    if info.filename in self.data:
                        raise ExportError("%s: the zip contains %s more than once"
                                          % (path, info.filename))
                    self.data[info.filename] = self._read(zf, raw, info, password)
                self.files[sub] = sorted(i.filename for i in infos)

    @staticmethod
    def _read(zf, raw, info, password):
        """Return one member's uncompressed bytes. Every failure becomes an
        ExportError; no message includes the password."""
        name = info.filename
        encrypted = bool(info.flag_bits & 1)
        if info.file_size > MAX_MEMBER_SIZE:
            raise ExportError("%s in the zip is too large (%d bytes, the limit is %d)"
                              % (name, info.file_size, MAX_MEMBER_SIZE))
        try:
            if info.compress_type != 99:  # stored/deflated/..., maybe ZipCrypto
                with zf.open(info, pwd=password if encrypted else None) as fh:
                    data = fh.read(info.file_size + 1)
            else:
                data = ZipExport._read_aes(raw, info, password)
            if len(data) != info.file_size:
                raise ExportError("%s in the zip is damaged: it unpacks to %d bytes, not %d"
                                  % (name, len(data), info.file_size))
            return data
        except ExportError:
            raise
        except NotImplementedError as e:  # a RuntimeError subclass, so caught first
            raise ExportError("%s: unsupported compression method (%s)" % (name, e)) from e
        except RuntimeError as e:  # zipfile: "Bad password for file"
            if encrypted:
                raise ExportError("wrong password for the zip (%s)" % e) from e
            raise ExportError("cannot read %s from the zip: %s" % (name, e)) from e
        except (zipfile.BadZipFile, zlib.error, EOFError, OSError) as e:
            raise ExportError("cannot read %s from the zip: %s; %s%s"
                              % (name, e, DAMAGED_ZIP, ", or wrong password" if encrypted else "")) from e
        except Exception as e:  # e.g. lzma/bz2/zstd errors on corrupt data
            raise ExportError("cannot read %s from the zip: %s" % (name, e)) from e

    @staticmethod
    def _read_aes(raw, info, password):
        """Decrypt and unpack a WinZip AES member (compression method 99)."""
        name = info.filename
        aes = _aes_extra(info)
        if (not info.flag_bits & 1 or aes is None or aes[1] != b"AE"
                or aes[0] not in (1, 2) or aes[2] not in (1, 2, 3)):
            raise ExportError("%s: unsupported encryption" % name)
        version, _vendor, strength, method = aes
        raw.seek(info.header_offset)
        head = raw.read(30)
        if len(head) != 30 or head[:4] != b"PK\x03\x04":
            raise ExportError("%s: bad local header in the zip (%s)" % (name, DAMAGED_ZIP))
        n, m = struct.unpack("<HH", head[26:30])
        raw.seek(info.header_offset + 30 + n + m)
        payload = raw.read(info.compress_size)
        if len(payload) != info.compress_size:
            raise ExportError("%s in the zip is truncated (%s)" % (name, DAMAGED_ZIP))
        data = winzip_aes_decrypt(payload, password, strength, name)
        if method == 8:
            # Inflate at most one byte more than the declared size, so a bad
            # or hostile member cannot fill the memory.
            d = zlib.decompressobj(-15)
            out = d.decompress(data, info.file_size + 1)
            if len(out) != info.file_size or not d.eof:
                raise ExportError("%s in the zip is damaged: it does not unpack to the "
                                  "%d bytes the zip lists" % (name, info.file_size))
            data = out
        elif method != 0:
            raise ExportError("%s: unsupported compression method %d" % (name, method))
        # AE-1 keeps the CRC; AE-2 sets it to 0 and relies on the HMAC.
        if version == 1 and zlib.crc32(data) != info.CRC:
            raise ExportError("%s in the zip failed its CRC check" % name)
        return data


def password_getter(password_file):
    """Return a function that gets the zip password: from --password-file,
    the HUAWEI_ZIP_PASSWORD environment variable, or a prompt."""
    def get():
        if password_file:
            try:
                with open(password_file, encoding="utf-8-sig") as fh:
                    pw = fh.readline().rstrip("\r\n")
            except (OSError, UnicodeDecodeError) as e:
                raise ExportError("cannot read the password file: %s" % e) from e
        elif os.environ.get(PASSWORD_ENV):
            pw = os.environ[PASSWORD_ENV]
        else:
            try:
                pw = getpass.getpass("Password for the Huawei export zip: ")
            except (EOFError, KeyboardInterrupt):
                raise ExportError("no password given") from None
        if not pw:
            raise ExportError("no password given")
        return pw.encode("utf-8")
    return get


def open_export(path, password_file=None):
    """Return what the readers take as src: the folder itself or a ZipExport.

    A folder may hold the Huawei sub-folders directly or one level down (the
    folder a zip was extracted into), like the zip, where any depth works."""
    if os.path.isdir(path):
        top = glob.escape(path)
        if not any(glob.glob(os.path.join(top, d)) + glob.glob(os.path.join(top, "*", d))
                   for d in (WORKOUT_DIR, STEPS_DIR)):
            raise ExportError("%s: %s" % (path, NOT_HUAWEI_HINT))
        return path
    if not os.path.isfile(path):
        raise ExportError("input not found: %s" % path)
    if not zipfile.is_zipfile(path):
        if path.lower().endswith(".zip"):
            raise ExportError("%s: %s" % (path, DAMAGED_ZIP))
        raise ExportError("%s is neither a folder nor a zip file" % path)
    return ZipExport(path, password_getter(password_file))


# -------------------------------------------------- parsing and validation

def load_json_files(src, sub):
    """Yield (file name, list of records) for every .json file in sub, where
    src is an export folder or a ZipExport."""
    if isinstance(src, ZipExport):
        path, files = "%s: %s" % (src.path, sub), src.files.get(sub, [])
    else:
        path = os.path.join(src, sub)
        files = sorted(glob.glob(os.path.join(glob.escape(src), sub, "*.json"))
                       + glob.glob(os.path.join(glob.escape(src), "*", sub, "*.json")))
    if not files:
        log("warning: no .json files in %r" % path)
    for f in files:
        try:
            if isinstance(src, ZipExport):
                # Reading is one-shot: each member's decrypted bytes are freed once
                # parsed, so a ZipExport folder cannot be read a second time.
                data = json.loads(src.data.pop(f).decode("utf-8"))
            else:
                with open(f, encoding="utf-8") as fh:
                    data = json.load(fh)
        except (OSError, ValueError, RecursionError) as e:
            log("skipping unreadable file %s: %s" % (f, e))
            continue
        yield f, (data if isinstance(data, list) else [data])


def as_int(v):
    """int(v), or None if v is not a number (sport codes may arrive as strings)."""
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return None


# summaryData fields used as numbers; Huawei may store them as strings.
SUMMARY_NUMBERS = ("avgHeartRate", "maxHeartRate", "minHeartRate", "totalDistance",
                   "totalCalories", "totalTime", "totalSteps")
# Larger than any real value in an export, epoch milliseconds included.
MAX_NUMBER = 10 ** 15


def as_number(v):
    """v as an int or float; numeric strings are converted. Raises ValueError
    or TypeError for anything else (including booleans, NaN, infinity and
    numbers beyond MAX_NUMBER)."""
    if isinstance(v, bool):
        raise TypeError("expected a number, got %r" % v)
    if isinstance(v, str):
        try:
            v = int(v)
        except ValueError:
            v = float(v)
    if not isinstance(v, (int, float)):
        raise TypeError("expected a number, got %s" % type(v).__name__)
    if isinstance(v, float) and not math.isfinite(v):
        raise ValueError("expected a finite number, got %r" % v)
    if abs(v) > MAX_NUMBER:
        raise ValueError("number too large")
    return v


TZ_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")


def tz_offset(tz):
    """'+0200' or '+02:00' -> 7200 (seconds east of UTC), or None if tz is not usable."""
    m = TZ_RE.fullmatch(tz) if isinstance(tz, str) else None
    if m is None:
        return None
    hours, minutes = int(m.group(2)), int(m.group(3))
    if hours > 23 or minutes > 59:
        return None
    return (-1 if m.group(1) == "-" else 1) * (hours * 3600 + minutes * 60)


def parse_tz(tz):
    """'+0200' or '+02:00' -> timezone(+2h). Falls back to UTC."""
    off = tz_offset(tz)
    return dt.timezone(dt.timedelta(seconds=off)) if off is not None else dt.timezone.utc


def local_start(rec):
    return dt.datetime.fromtimestamp(rec["startTime"] / 1000, parse_tz(rec.get("timeZone", "+0000")))


def parse_detail(detail):
    """Return ({time_ms: {hr, alt, lat, lon}}, [pause_ms, ...])."""
    pts, pauses = {}, []
    if not isinstance(detail, str) or detail.strip() in ("", "DETAIL_NULL", "null"):
        return pts, pauses
    for line in detail.split("\n"):
        kv = dict(x.split("=", 1) for x in line.split(";") if "=" in x)
        tp = kv.get("tp")
        try:
            if tp == "h-r":
                pts.setdefault(int(kv["k"]) // 1000 * 1000, {})["hr"] = int(as_number(kv["v"]))
            elif tp == "alti":
                pts.setdefault(int(kv["k"]) // 1000 * 1000, {})["alt"] = float(as_number(kv["v"]))
            elif tp == "lbs":
                lat, lon = float(as_number(kv["lat"])), float(as_number(kv["lon"]))
                t = int(as_number(kv["t"])) * 1000  # epoch seconds -> ms
                if abs(lat) >= 89:
                    pauses.append(t)  # pause marker (lat=90, lon=-80)
                elif abs(lon) < 179 and not (lat == 0 and lon == 0):
                    pts.setdefault(t, {}).update(lat=lat, lon=lon)
        except (KeyError, ValueError):
            pass
    return pts, pauses


_warned_codes = set()


def sport_info(rec, summ):
    """Return (readable name, file name slug, TCX Sport, (FIT sport, FIT sub_sport))
    for a workout record.

    Looks up the record's subType, then summaryData.sportType, then falls back
    to a generic workout and warns once per unknown code pair."""
    sub, st = as_int(rec.get("subType")), as_int(summ.get("sportType"))
    row = SPORTS.get(sub) or SPORTS_BY_SPORTTYPE.get(st)
    if row is None:
        row = ("Workout", "Other", "generic", "generic")
        if (sub, st) not in _warned_codes:
            _warned_codes.add((sub, st))
            log("warning: unknown Huawei sport subType %s / sportType %s, labelled 'workout' "
                "(please report it)" % (sub, st))
    name, tcx_sport, fit_sport, fit_sub = row
    slug = "".join(c if c.isalnum() else "-" for c in name.lower())
    return (name, "-".join(p for p in slug.split("-") if p), tcx_sport,
            (FIT_SPORT[fit_sport], FIT_SUB_SPORT[fit_sub]))


def iter_workouts(src, counts=None):
    """Yield (record, summary dict) for every workout; bad records are reported,
    skipped and added to counts["skipped"] if a Counter is given.

    startTime/endTime are stored back on the record as ints (ms), and the
    numeric summary fields in SUMMARY_NUMBERS as numbers; summary fields that
    are not numbers at all are dropped, as if missing."""
    counts = collections.Counter() if counts is None else counts
    for f, records in load_json_files(src, WORKOUT_DIR):
        for i, rec in enumerate(records):
            try:
                summ = rec.get("summaryData") or "{}"
                summ = json.loads(summ) if isinstance(summ, str) else summ
                if not isinstance(summ, dict):
                    raise TypeError("summaryData is %s, not an object" % type(summ).__name__)
                start, end = int(as_number(rec["startTime"])), int(as_number(rec["endTime"]))
                rec["startTime"], rec["endTime"] = start, end
                local_start(rec)  # raises if startTime is not a possible date
                # FIT stores times as 32-bit seconds from 1989 and durations as
                # 32-bit ms (49 days); anything outside that is not a real workout.
                if (start < FIT_EPOCH * 1000 or end // 1000 - FIT_EPOCH > 0xFFFFFFFE
                        or end - start > 0xFFFFFFFE):
                    raise ValueError("impossible startTime %d / endTime %d" % (start, end))
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError,
                    RecursionError) as e:
                log("skipping malformed record %d in %s: %s" % (i, os.path.basename(f), e))
                counts["skipped"] += 1
                continue
            if end <= start:
                log("skipping record %d in %s: endTime %d is not after startTime %d"
                    % (i, os.path.basename(f), end, start))
                counts["skipped"] += 1
                continue
            for k in SUMMARY_NUMBERS:
                if k in summ:
                    try:
                        summ[k] = as_number(summ[k])
                    except (TypeError, ValueError):
                        del summ[k]
            yield rec, summ


# ---------------------------------------------------------- track building

def haversine(a, b):
    r = 6371000
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = p2 - p1, math.radians(b[1] - a[1])
    return 2 * r * math.asin(math.sqrt(math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2))


def build_track(rec, summ):
    """Turn a workout's detail data into track points, shared by TCX and FIT.

    Returns (segments, total distance in m). segments is a list of
    (pause_ms, points): a new segment starts at a pause or a GPS gap, and
    distance is not counted across the split. pause_ms is the time of the first
    pause marker after the previous segment (None for the first segment and
    for plain GPS gaps). Each point is a dict with "t" (ms) and, where
    present, "lat", "lon", "alt", "hr" (only if > 0) and "dist": the GPS
    distance so far, scaled so the last point equals the watch's summary
    total (None before the first GPS fix). Only points between start and end
    are kept; segments is empty when there are none."""
    start, end = rec["startTime"], rec["endTime"]
    pts, pauses = parse_detail(rec.get("detailData"))
    # Point times are whole seconds, so compare them with the second it started in.
    pts = {k: v for k, v in pts.items() if start // 1000 * 1000 <= k <= end}

    segments = [(None, [])]
    dist, last, lastk = 0.0, None, None
    for k in sorted(pts):
        p = pts[k]
        pt = {"t": k}
        if "lat" in p:
            hit = [q for q in pauses if lastk is not None and lastk < q <= k]
            gap = lastk is not None and (k - lastk > GPS_GAP_MS or bool(hit))
            if gap and segments[-1][1]:
                segments.append((min(hit) if hit else None, []))
            if last and not gap:
                dist += haversine(last, (p["lat"], p["lon"]))
            last, lastk = (p["lat"], p["lon"]), k
            pt["lat"], pt["lon"] = p["lat"], p["lon"]
        if "alt" in p:
            pt["alt"] = p["alt"]
        if p.get("hr", 0) > 0:
            pt["hr"] = p["hr"]
        pt["dist"] = round(dist, 1) if last else None
        segments[-1][1].append(pt)

    total = summ.get("totalDistance") or dist
    # Scale GPS distance so the last trackpoint equals the watch's summary total.
    scale = total / dist if dist > 0 and total > 0 else 1.0
    for _, seg in segments:
        for pt in seg:
            if pt["dist"] is not None:
                pt["dist"] *= scale
    return [s for s in segments if s[1]], total


# -------------------------------------------------------------- TCX output

def iso_utc(ms):
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_tcx(rec, summ):
    """Return (xml, label) or (None, reason)."""
    name, label, sport, _ = sport_info(rec, summ)
    start, end = rec["startTime"], rec["endTime"]
    segments, total = build_track(rec, summ)
    if not segments:
        return None, "no detail data"

    body = ""
    for _, seg in segments:
        body += "<Track>"
        for pt in seg:
            body += "<Trackpoint><Time>%s</Time>" % iso_utc(pt["t"])
            if "lat" in pt:
                body += ("<Position><LatitudeDegrees>%.7f</LatitudeDegrees>"
                         "<LongitudeDegrees>%.7f</LongitudeDegrees></Position>" % (pt["lat"], pt["lon"]))
            if "alt" in pt:
                body += "<AltitudeMeters>%s</AltitudeMeters>" % pt["alt"]
            if pt["dist"] is not None:
                body += "<DistanceMeters>%.1f</DistanceMeters>" % pt["dist"]
            if "hr" in pt:
                body += "<HeartRateBpm><Value>%d</Value></HeartRateBpm>" % pt["hr"]
            body += "</Trackpoint>"
        body += "</Track>"

    hr = ""
    if summ.get("avgHeartRate", 0) > 0:
        hr = ("<AverageHeartRateBpm><Value>%s</Value></AverageHeartRateBpm>"
              "<MaximumHeartRateBpm><Value>%s</Value></MaximumHeartRateBpm>"
              % (summ["avgHeartRate"], summ.get("maxHeartRate", summ["avgHeartRate"])))
    st = iso_utc(start)
    total_time = summ.get("totalTime") or (end - start)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2">'
        '<Activities><Activity Sport="%s"><Id>%s</Id><Lap StartTime="%s">'
        "<TotalTimeSeconds>%.0f</TotalTimeSeconds><DistanceMeters>%.1f</DistanceMeters>"
        "<Calories>%d</Calories>%s<Intensity>Active</Intensity><TriggerMethod>Manual</TriggerMethod>"
        "%s</Lap><Notes>Huawei %s (sportType %s, subType %s), steps %s</Notes>"
        '<Creator xsi:type="Device_t" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        "<Name>Huawei Health export</Name><UnitId>0</UnitId><ProductID>0</ProductID>"
        "<Version><VersionMajor>1</VersionMajor><VersionMinor>0</VersionMinor></Version></Creator>"
        "</Activity></Activities></TrainingCenterDatabase>"
        % (sport, st, st, total_time / 1000, total, round(summ.get("totalCalories", 0) / 1000), hr,
           body, name, as_int(summ.get("sportType")), as_int(rec.get("subType")), summ.get("totalSteps", 0))
    )
    return xml, label


# -------------------------------------------------------------- FIT output
#
# A minimal encoder for FIT activity files (Garmin's binary format). FIT lets
# Garmin Connect set the real activity type from session.sport/sub_sport,
# which TCX cannot. Message and field numbers, base types, scales and enum
# values are from the FIT profile (FIT SDK 21.223, Profile.xlsx) and follow the
# SDK's "Encoding Activity Files" cookbook: file_id, device_info, timer start
# event, records (with timer stop/start events around pauses), timer stop
# event, lap, session, activity.

FIT_EPOCH = 631065600  # 1989-12-31T00:00:00Z as a Unix timestamp
FIT_PROFILE_VERSION = 21223  # header encoding: major * 1000 + minor
FIT_MANUFACTURER = 255  # "development": no real device or vendor is claimed
FIT_PRODUCT = 0
FIT_CREATOR = "huawei_to_garmin"

# base type name -> (FIT base type byte, struct format, lowest, highest valid value)
_FIT_TYPES = {
    "enum": (0x00, "B", 0, 0xFE),
    "uint8": (0x02, "B", 0, 0xFE),
    "uint16": (0x84, "H", 0, 0xFFFE),
    "sint32": (0x85, "i", -0x7FFFFFFF, 0x7FFFFFFE),
    "uint32": (0x86, "I", 0, 0xFFFFFFFE),
    "uint32z": (0x8C, "I", 1, 0xFFFFFFFF),
    "string": (0x07, None, None, None),
}
_FIT_CRC_TABLE = (0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
                  0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400)

# message numbers (profile "mesg_num")
FIT_FILE_ID, FIT_DEVICE_INFO, FIT_EVENT, FIT_RECORD = 0, 23, 21, 20
FIT_LAP, FIT_SESSION, FIT_ACTIVITY = 19, 18, 34


def fit_crc(data, crc=0):
    """FIT CRC-16 (from the FIT protocol document)."""
    for b in data:
        for nib in (b & 0xF, b >> 4):
            tmp = _FIT_CRC_TABLE[crc & 0xF]
            crc = (crc >> 4) & 0x0FFF
            crc ^= tmp ^ _FIT_CRC_TABLE[nib]
    return crc


class FitWriter:
    """Writes FIT data messages with normal headers, little endian, no
    compressed timestamps and no developer fields."""

    def __init__(self):
        self.data = bytearray()
        self.local = {}  # definition -> local message type (0..15)

    def write(self, mesg_num, fields):
        """fields: [(field number, base type name, value)]; None values are left out.
        Numbers are rounded and clamped into the type's valid range."""
        vals = []
        for num, bt, v in fields:
            if v is None:
                continue
            code, fmt, lo, hi = _FIT_TYPES[bt]
            if fmt is None:
                raw = v.encode("utf-8")[:254] + b"\0"
            else:
                raw = struct.pack("<" + fmt, min(hi, max(lo, int(round(v)))))
            vals.append((num, code, raw))
        key = (mesg_num,) + tuple((num, code, len(raw)) for num, code, raw in vals)
        local = self.local.get(key)
        if local is None:
            if len(self.local) == 16:
                self.local.clear()
            local = self.local[key] = len(self.local)
            self.data += struct.pack("<BBBHB", 0x40 | local, 0, 0, mesg_num, len(vals))
            for num, code, raw in vals:
                self.data += struct.pack("<BBB", num, len(raw), code)
        self.data.append(local)
        for _, _, raw in vals:
            self.data += raw

    def to_bytes(self):
        header = struct.pack("<BBHI4s", 14, 0x20, FIT_PROFILE_VERSION, len(self.data), b".FIT")
        out = header + struct.pack("<H", fit_crc(header)) + bytes(self.data)
        return out + struct.pack("<H", fit_crc(out))


def semicircles(deg):
    return deg * (2 ** 31 / 180.0)


def swim_info(summ, sub_sport):
    """(pool length m, number of lengths, total strokes) for pool swims, else Nones.

    Huawei lists one entry per pool length in summaryData.mSwimSegments
    (mDistance = pool length, mPullTimes = strokes)."""
    segs = summ.get("mSwimSegments")
    if sub_sport != FIT_SUB_SPORT["lap_swimming"] or not isinstance(segs, list) or not segs:
        return None, None, None
    segs = [s for s in segs if isinstance(s, dict)]
    lengths = {s.get("mDistance") for s in segs}
    pool = lengths.pop() if len(lengths) == 1 else None
    pool = pool if isinstance(pool, (int, float)) and pool > 0 else None
    strokes = sum(s.get("mPullTimes") or 0 for s in segs
                  if isinstance(s.get("mPullTimes"), (int, float)))
    return pool, len(segs), strokes or None


def build_fit(rec, summ):
    """Return (FIT file bytes, label).

    Workouts without usable detail data still become a valid, summary-only
    activity: lap and session totals plus two records (start and end) that
    carry only time and distance."""
    name, label, _, (sport, sub_sport) = sport_info(rec, summ)
    start, end = rec["startTime"], rec["endTime"]
    segments, total = build_track(rec, summ)
    points = [pt for _, seg in segments for pt in seg]
    gps = [pt for pt in points if "lat" in pt]

    def ts(ms):
        return ms // 1000 - FIT_EPOCH

    t0, t1 = ts(start), ts(end)
    elapsed_ms = end - start
    timer_ms = min(summ.get("totalTime") or elapsed_ms, elapsed_ms)
    # Same workout -> same serial, so re-exported files look identical to Garmin.
    serial = (start // 1000) & 0xFFFFFFFF or 1
    calories = round(summ.get("totalCalories", 0) / 1000)
    avg_hr = max_hr = min_hr = None
    if summ.get("avgHeartRate", 0) > 0:
        avg_hr = summ["avgHeartRate"]
        max_hr = summ.get("maxHeartRate", avg_hr)
        min_hr = summ.get("minHeartRate") if summ.get("minHeartRate", 0) > 0 else None
    pos0 = (semicircles(gps[0]["lat"]), semicircles(gps[0]["lon"])) if gps else (None, None)
    pos1 = (semicircles(gps[-1]["lat"]), semicircles(gps[-1]["lon"])) if gps else (None, None)
    pool, lengths, strokes = swim_info(summ, sub_sport)
    tz = tz_offset(rec.get("timeZone"))

    w = FitWriter()
    w.write(FIT_FILE_ID, [(0, "enum", 4),  # type = activity
                          (1, "uint16", FIT_MANUFACTURER), (2, "uint16", FIT_PRODUCT),
                          (3, "uint32z", serial), (4, "uint32", t0),
                          (8, "string", FIT_CREATOR)])
    w.write(FIT_DEVICE_INFO, [(253, "uint32", t0), (0, "uint8", 0),  # device_index = creator
                              (2, "uint16", FIT_MANUFACTURER), (4, "uint16", FIT_PRODUCT),
                              (3, "uint32z", serial), (5, "uint16", 100),  # version 1.00
                              (27, "string", FIT_CREATOR)])

    def timer_event(t, event_type):  # event = timer; type start (0) / stop_all (4)
        w.write(FIT_EVENT, [(253, "uint32", t), (0, "enum", 0), (1, "enum", event_type),
                            (4, "uint8", 0)])

    timer_event(t0, 0)
    if not points:
        # Summary-only workout: two records (start at 0 m, end at the total)
        # so the file still has the usual record messages.
        points = [{"t": start, "dist": 0}, {"t": end, "dist": total}]
    # Pause markers stop the timer; it restarts at the first point after them.
    events = []
    for pause, seg in segments[1:]:
        if pause is not None:
            events += [(pause, 4), (seg[0]["t"], 0)]
    ei = 0
    for pt in points:
        while ei < len(events) and events[ei][0] <= pt["t"]:
            timer_event(ts(events[ei][0]), events[ei][1])
            ei += 1
        alt = pt.get("alt")
        w.write(FIT_RECORD, [
            (253, "uint32", ts(pt["t"])),
            (0, "sint32", semicircles(pt["lat"]) if "lat" in pt else None),
            (1, "sint32", semicircles(pt["lon"]) if "lon" in pt else None),
            (2, "uint16", (alt + 500) * 5 if alt is not None else None),  # altitude
            (78, "uint32", (alt + 500) * 5 if alt is not None else None),  # enhanced_altitude
            (3, "uint8", pt.get("hr")),
            (5, "uint32", pt["dist"] * 100 if pt["dist"] is not None else None),
        ])
    timer_event(t1, 4)

    totals = [(2, "uint32", t0),  # start_time
              (3, "sint32", pos0[0]), (4, "sint32", pos0[1]),  # start_position
              (7, "uint32", elapsed_ms), (8, "uint32", timer_ms),  # elapsed / timer, ms
              (9, "uint32", total * 100), (11, "uint16", calories)]  # distance cm, kcal
    w.write(FIT_LAP, [(254, "uint16", 0), (253, "uint32", t1)] + totals + [
        (5, "sint32", pos1[0]), (6, "sint32", pos1[1]),  # end_position
        (15, "uint8", avg_hr), (16, "uint8", max_hr),
        (24, "enum", 7),  # lap_trigger = session_end
        (25, "enum", sport), (39, "enum", sub_sport)])
    w.write(FIT_SESSION, [(254, "uint16", 0), (253, "uint32", t1)] + totals + [
        (5, "enum", sport), (6, "enum", sub_sport),
        (16, "uint8", avg_hr), (17, "uint8", max_hr), (64, "uint8", min_hr),
        (25, "uint16", 0), (26, "uint16", 1),  # first_lap_index, num_laps
        (28, "enum", 0),  # trigger = activity_end
        (10, "uint32", strokes),  # total_cycles (= total_strokes for swims)
        (44, "uint16", pool * 100 if pool else None),  # pool_length
        (46, "enum", 0 if pool else None),  # pool_length_unit = metric
        (47, "uint16", lengths)])  # num_active_lengths
    # local_timestamp: end time in the workout's own time zone (Huawei's
    # timeZone field); left out when the record has no usable time zone.
    w.write(FIT_ACTIVITY, [(253, "uint32", t1), (0, "uint32", timer_ms),
                           (1, "uint16", 1),  # num_sessions
                           (2, "enum", 0),  # type = manual
                           (3, "enum", 26), (4, "enum", 1),  # event activity, stop
                           (5, "uint32", t1 + tz if tz is not None else None)])
    return w.to_bytes(), label


# ------------------------------------------------------------------- steps

def daily_steps(src):
    """{'YYYY-MM-DD': [steps, distance_m]} summed over all per-minute records."""
    days = collections.defaultdict(lambda: [0, 0])
    for f, entries in load_json_files(src, STEPS_DIR):
        for e in entries:
            try:
                rd = str(e["recordDay"])
                key = "%s-%s-%s" % (rd[:4], rd[4:6], rd[6:8])
                dt.date.fromisoformat(key)  # raises if recordDay is not a date
                for r in e.get("sportDataUserData") or []:
                    for b in r.get("sportBasicInfos") or []:
                        try:
                            steps = as_number(b.get("steps", 0) or 0)
                            dist = as_number(b.get("distance", 0) or 0)
                            x = days[key]
                            x[0] += steps
                            x[1] += dist
                        except (TypeError, ValueError, AttributeError, OverflowError) as ex:
                            log("skipping malformed steps entry in %s: %s"
                                % (os.path.basename(f), ex))
            except (KeyError, TypeError, ValueError, AttributeError) as ex:
                log("skipping malformed steps entry in %s: %s" % (os.path.basename(f), ex))
    return dict(sorted(days.items()))


def fitbit_row(day, steps, dist_m, units):
    d = dist_m / 1000 if units == "km" else dist_m / 1609.344
    return '"%s","0","%s","%s","0","0","0","0","0","0"' % (day, format(int(steps), ","), format(d, ",.2f"))


# ---------------------------------------------------------------- commands

def cmd_workouts(args, outdir=None):
    fmt = args.format
    out = outdir or args.output or "huawei_%s" % fmt
    build = build_fit if fmt == "fit" else build_tcx
    os.makedirs(out, exist_ok=True)
    written, counts, used = 0, collections.Counter(), set()
    for rec, summ in iter_workouts(args.input, counts):
        loc = local_start(rec)
        day = loc.strftime("%Y-%m-%d")
        if (args.date_from and day < args.date_from) or (args.date_to and day > args.date_to):
            continue
        try:
            data, label = build(rec, summ)
        except Exception as e:  # never let one bad record stop the run
            data, label = None, "error: %s" % e
        if data is None:
            log("skipping workout %s (%s): %s"
                % (loc.strftime("%Y-%m-%d %H:%M"), sport_info(rec, summ)[0], label))
            counts["skipped"] += 1
            continue
        name = "%s_%s" % (loc.strftime("%Y-%m-%d_%H%M"), label)
        n = 2
        fname = name
        while fname in used:
            fname = "%s_%d" % (name, n)
            n += 1
        used.add(fname)
        if fmt == "fit":
            with open(os.path.join(out, fname + ".fit"), "wb") as fh:
                fh.write(data)
        else:
            with open(os.path.join(out, fname + ".tcx"), "w", encoding="utf-8") as fh:
                fh.write(data)
        written += 1
    print("workouts: wrote %d %s files to %s, skipped %d" % (written, fmt.upper(), out, counts["skipped"]))


def cmd_steps(args, outdir=None):
    out = outdir or args.output
    days = daily_steps(args.input)
    sel = [(k, v) for k, v in days.items()
           if (not args.date_from or k >= args.date_from)
           and (not args.date_to or k <= args.date_to)
           and (not args.exclude_from or k < args.exclude_from)]
    # Garmin's Fitbit importer never finishes ("still processing") on a file
    # that contains a day with 0 steps, so such days are left out.
    zero = sum(1 for _, v in sel if int(v[0]) == 0)
    sel = [(k, v) for k, v in sel if int(v[0]) != 0]
    if not sel:
        print("steps: no days with steps in the selected range, nothing written")
        return
    os.makedirs(out, exist_ok=True)
    files = 0
    # One file per calendar month by default, or with --chunk-days N files
    # that each span at most N calendar days.
    i = 0
    while i < len(sel):
        if args.chunk_days:
            first = dt.date.fromisoformat(sel[i][0])
            try:
                limit = (first + dt.timedelta(days=args.chunk_days - 1)).isoformat()
            except OverflowError:  # past the year 9999
                limit = dt.date.max.isoformat()
        else:
            limit = sel[i][0][:7] + "-99"  # last day of the month
        part = []
        while i < len(sel) and sel[i][0] <= limit:
            part.append(sel[i])
            i += 1
        lines = FITBIT_HEADER + [fitbit_row(k, v[0], v[1], args.units) for k, v in part]
        fname = os.path.join(out, "steps_%s_to_%s.csv" % (part[0][0], part[-1][0]))
        with open(fname, "w", encoding="utf-8", newline="") as fh:
            fh.write("\n".join(lines) + "\n")
        files += 1
    tot_steps = sum(v[0] for _, v in sel)
    tot_dist = sum(v[1] for _, v in sel) / 1000
    print("steps: wrote %d days (%s .. %s) in %d CSV file(s) to %s; total %s steps, %.2f km"
          % (len(sel), sel[0][0], sel[-1][0], files, out, format(tot_steps, ","), tot_dist))
    if zero:
        print("       left out %d day(s) with 0 steps (Garmin's importer stalls on them)" % zero)
    print("       In Garmin's 'Import Fitbit Data' dialog choose Length Units=%s, "
          "Date Format=2026-12-31, Number Format=1,234.56"
          % ("Kilometers" if args.units == "km" else "Miles"))


def cmd_summary(args):
    types = collections.Counter()
    no_detail = 0
    dates = []
    for rec, summ in iter_workouts(args.input):
        dates.append(local_start(rec).strftime("%Y-%m-%d"))
        types[sport_info(rec, summ)[0]] += 1
        if not parse_detail(rec.get("detailData"))[0]:
            no_detail += 1
    print("Workouts: %d" % len(dates), end="")
    if dates:
        print(" (%s .. %s), %d without usable detail data (summary-only in FIT, skipped in TCX)"
              % (min(dates), max(dates), no_detail))
        for t, c in types.most_common():
            print("  %-22s %d" % (t, c))
    else:
        print()
    all_days = daily_steps(args.input)
    # Same rule as the steps command: days with 0 steps are not written.
    days = {k: v for k, v in all_days.items() if int(v[0]) != 0}
    zero = len(all_days) - len(days)
    if not days:
        print("Daily steps: none found" + (" (%d day(s) with 0 steps)" % zero if zero else ""))
        return
    total = sum(v[0] for v in days.values())
    print("Daily steps: %d days with steps (%s .. %s), %s steps total"
          % (len(days), min(days), max(days), format(total, ",")))
    if zero:
        print("  plus %d day(s) with 0 steps, which the steps command leaves out" % zero)
    months = collections.defaultdict(list)
    for k, v in days.items():
        months[k[:7]].append(v[0])
    print("  month    days  avg steps/day")
    for m, vals in sorted(months.items()):
        print("  %s  %4d  %13s" % (m, len(vals), format(round(sum(vals) / len(vals)), ",")))


def cmd_all(args):
    cmd_workouts(args, os.path.join(args.output, "workouts_%s" % args.format))
    cmd_steps(args, os.path.join(args.output, "steps_csv"))


# --------------------------------------------------------------------- CLI

def date_arg(s):
    try:
        return dt.date.fromisoformat(s).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError("expected YYYY-MM-DD, got %r" % s) from None


def main(argv=None):
    p = argparse.ArgumentParser(
        description="Convert a Huawei Health export into files Garmin Connect can import "
                    "(Garmin Connect > Import Data). The export can be the password-protected "
                    "HUAWEI_HEALTH_....zip itself (the password is asked for, or read from "
                    "--password-file or the %s environment variable) or its extracted "
                    "folder." % PASSWORD_ENV,
        epilog="Run '%(prog)s <command> -h' for command options. See the top of this file for "
               "import instructions.")
    sub = p.add_subparsers(dest="command", metavar="command")
    sub.required = True

    def input_opts(sp):
        sp.add_argument("input", help="the Huawei Health export: the HUAWEI_HEALTH_....zip file "
                                      "or its extracted folder")
        sp.add_argument("--password-file", metavar="FILE",
                        help="read the zip password from the first line of FILE instead of "
                             "asking for it (or set %s)" % PASSWORD_ENV)

    def common(sp, out_default=None, out_help="output folder (default: %(default)s)"):
        input_opts(sp)
        if out_default is not None:
            sp.add_argument("-o", "--output", default=out_default or None, help=out_help)
        sp.add_argument("--from", dest="date_from", type=date_arg, metavar="YYYY-MM-DD",
                        help="first day to include")
        sp.add_argument("--to", dest="date_to", type=date_arg, metavar="YYYY-MM-DD",
                        help="last day to include")

    def steps_opts(sp):
        sp.add_argument("--exclude-from", type=date_arg, metavar="YYYY-MM-DD",
                        help="leave out this day and every later day (e.g. the first day your "
                             "Garmin watch recorded steps)")
        sp.add_argument("--chunk-days", type=int, metavar="N",
                        help="at most N days per CSV file (default: one file per calendar "
                             "month; if an upload stays 'processing', use smaller chunks)")
        sp.add_argument("--units", choices=("km", "mi"), default="km",
                        help="distance units in the CSV (default: %(default)s)")

    steps_note = ("When importing, Garmin shows an 'Import Fitbit Data' dialog: pick the Length "
                  "Units matching --units (Kilometers/Miles), Date Format 2026-12-31 and Number "
                  "Format 1,234.56. Days with 0 steps are left out because Garmin's importer "
                  "stalls on them. If an upload stays 'still processing', upload "
                  "the same days again in smaller files (--chunk-days 7).")
    workouts_note = ("--format fit (the default) writes FIT activity files, which Garmin Connect "
                     "imports with the right activity type (walk, pool swim, pilates, strength, ...). "
                     "--format tcx writes TCX instead; TCX supports only Running/Biking/Other, so "
                     "change each activity's type in Garmin Connect after importing (the Notes field "
                     "and file name say what it was). Pick one format: importing FIT files for "
                     "workouts already imported as TCX creates duplicate activities.")

    def format_opt(sp):
        sp.add_argument("--format", choices=("fit", "tcx"), default="fit",
                        help="workout file format (default: %(default)s)")

    sp = sub.add_parser("summary", help="print counts, date ranges and monthly average steps")
    input_opts(sp)
    sp.set_defaults(func=cmd_summary)

    sp = sub.add_parser("workouts", help="write one FIT (or TCX) file per workout",
                        description=workouts_note)
    common(sp, "", "output folder (default: huawei_fit, or huawei_tcx with --format tcx)")
    format_opt(sp)
    sp.set_defaults(func=cmd_workouts)

    sp = sub.add_parser("steps", help="write daily steps as Fitbit-format CSV", description=steps_note)
    common(sp, "huawei_steps")
    steps_opts(sp)
    sp.set_defaults(func=cmd_steps)

    sp = sub.add_parser("all", help="workouts and steps (into OUTPUT/workouts_fit or "
                                    "OUTPUT/workouts_tcx, and OUTPUT/steps_csv)",
                        description=workouts_note + " " + steps_note + " --from/--to apply to both.")
    common(sp, "huawei_garmin_import")
    format_opt(sp)
    steps_opts(sp)
    sp.set_defaults(func=cmd_all)

    args = p.parse_args(argv)
    if getattr(args, "chunk_days", None) is not None and args.chunk_days < 1:
        p.error("--chunk-days must be at least 1")
    try:
        args.input = open_export(args.input, args.password_file)
    except ExportError as e:
        log("error: %s" % e)
        return 1
    try:
        args.func(args)
    except OSError as e:  # reading errors are handled where they happen
        log("error: cannot write the output: %s" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
