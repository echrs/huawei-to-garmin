#!/usr/bin/env python3
"""Convert a Huawei Health data export into files Garmin Connect can import.

Needs only Python 3.7 or newer. Takes the password-protected
HUAWEI_HEALTH_<timestamp>.zip from Huawei, or the folder it was extracted to:

    python3 huawei_to_garmin.py summary HUAWEI_HEALTH_<timestamp>.zip
    python3 huawei_to_garmin.py all     HUAWEI_HEALTH_<timestamp>.zip -o garmin_import

Run it with -h for all commands and options. How to get the export and import
the results: https://github.com/echrs/huawei-to-garmin#readme
"""

import argparse
import collections
import dataclasses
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
from typing import NamedTuple, Optional

# ---------------------------------------------------- constants and tables

README_URL = "https://github.com/echrs/huawei-to-garmin#readme"
WORKOUT_DIR = "Motion path detail data & description"
STEPS_DIR = "Sport per minute merged data & description"


class Sport(NamedTuple):
    sub_type: Optional[int]
    sport_type: Optional[int]
    name: str
    tcx_sport: str
    fit_sport: str
    fit_sub_sport: str

    @property
    def slug(self):
        dashed = "".join(c if c.isalnum() else "-" for c in self.name.lower())
        return "-".join(part for part in dashed.split("-") if part)


# From the spreadsheet in Huawei's own export, whose column headers are swapped:
# its "sportType" column holds the subType codes and its "subType" column the sportType codes.
# Triathlon is generic because a FIT multisport file needs one session per leg.
SPORT_TABLE = [Sport(*row) for row in [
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
]]
SPORT_BY_SUB_TYPE = {sport.sub_type: sport for sport in SPORT_TABLE}
SPORT_BY_SPORT_TYPE = {sport.sport_type: sport for sport in SPORT_TABLE}
UNKNOWN_SPORT = Sport(None, None, "Workout", "Other", "generic", "generic")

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

GPS_GAP_MS = 30000
EARTH_RADIUS_M = 6371000
METRES_PER_MILE = 1609.344

FITBIT_HEADER = [
    "Activities",
    "Date,Calories Burned,Steps,Distance,Floors,Minutes Sedentary,"
    "Minutes Lightly Active,Minutes Fairly Active,Minutes Very Active,"
    "Activity Calories",
]


def log(msg):
    print(msg, file=sys.stderr)


# --------------------------------------------------------- reading the zip

# WinZip AES: https://www.winzip.com/en/support/aes-encryption/
# This hand-written AES is only meant for the user's own local file; do not reuse it.
PASSWORD_ENV = "HUAWEI_ZIP_PASSWORD"
MAX_MEMBER_SIZE = 512 * 1024 * 1024
ZIP_FLAG_ENCRYPTED = 1
ZIP_LOCAL_HEADER_SIZE = 30
WINZIP_AES_METHOD = 99
WINZIP_AES_EXTRA_ID = 0x9901
WINZIP_AE1, WINZIP_AE2 = 1, 2
WINZIP_AES_KEY_LENGTHS = {1: 16, 2: 24, 3: 32}
WINZIP_PBKDF2_ITERATIONS = 1000
WINZIP_VERIFIER_LENGTH = 2
WINZIP_AUTH_CODE_LENGTH = 10
DAMAGED_ZIP = "damaged or incomplete zip (download it again)"
NOT_HUAWEI_HINT = ("it does not look like a Huawei Health export (no %r or %r folder). Huawei "
                   "sends its data download as several zips (HUAWEI_HEALTH_..., HUAWEI_ID_..., "
                   "HUAWEI_HICLOUD_..., ...); use the HUAWEI_HEALTH_... one."
                   % (WORKOUT_DIR, STEPS_DIR))


class ExportError(Exception):
    pass


def _aes_tables():
    """The FIPS-197 S-box, and the round tables that merge it with MixColumns."""
    sbox, element, inverse = [0] * 256, 1, 1
    sbox[0] = 0x63
    while True:
        element ^= ((element << 1) ^ (0x1B if element & 0x80 else 0)) & 0xFF
        inverse ^= inverse << 1
        inverse ^= inverse << 2
        inverse ^= inverse << 4
        inverse &= 0xFF
        if inverse & 0x80:
            inverse ^= 0x09
        x = inverse ^ (inverse << 1) ^ (inverse << 2) ^ (inverse << 3) ^ (inverse << 4)
        sbox[element] = (x ^ (x >> 8) ^ 0x63) & 0xFF
        if element == 1:
            break
    round_tables = [[0] * 256 for _ in range(4)]
    for i, v in enumerate(sbox):
        v2 = ((v << 1) ^ (0x1B if v & 0x80 else 0)) & 0xFF
        w = (v2 << 24) | (v << 16) | (v << 8) | (v2 ^ v)
        for table in round_tables:
            table[i] = w
            w = (w >> 8) | ((w & 0xFF) << 24)
    return sbox, round_tables


AES_SBOX, AES_ROUND_TABLES = _aes_tables()


def aes_expand_key(key):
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


def aes_ctr_keystream(key, block_count, first_counter=1):
    rk = aes_expand_key(key)
    rounds = len(rk) // 4 - 1
    t0, t1, t2, t3 = AES_ROUND_TABLES
    sb = AES_SBOX
    k0, k1, k2, k3 = rk[:4]
    mid = [tuple(rk[4 * r:4 * r + 4]) for r in range(1, rounds)]
    f0, f1, f2, f3 = rk[-4:]
    out = []
    append = out.append
    for n in range(first_counter, first_counter + block_count):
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


def xor_bytes(a, b):
    return (int.from_bytes(a, "little") ^ int.from_bytes(b, "little")).to_bytes(len(a), "little")


def winzip_aes_decrypt(payload, password, strength, name):
    key_len = WINZIP_AES_KEY_LENGTHS[strength]
    salt_len = key_len // 2
    data_start = salt_len + WINZIP_VERIFIER_LENGTH
    if len(payload) < data_start + WINZIP_AUTH_CODE_LENGTH:
        raise ExportError("%s in the zip is truncated" % name)
    salt, verifier = payload[:salt_len], payload[salt_len:data_start]
    data, auth_code = payload[data_start:-WINZIP_AUTH_CODE_LENGTH], payload[-WINZIP_AUTH_CODE_LENGTH:]
    derived = hashlib.pbkdf2_hmac("sha1", password, salt, WINZIP_PBKDF2_ITERATIONS,
                                  2 * key_len + WINZIP_VERIFIER_LENGTH)
    aes_key, mac_key = derived[:key_len], derived[key_len:2 * key_len]
    if derived[2 * key_len:] != verifier:
        raise ExportError("wrong password for the zip")
    mac = hmac.new(mac_key, data, hashlib.sha1).digest()[:WINZIP_AUTH_CODE_LENGTH]
    if not hmac.compare_digest(mac, auth_code):
        raise ExportError("%s in the zip failed its integrity check: the zip is damaged "
                          "(or, very rarely, the password is wrong)" % name)
    return xor_bytes(data, aes_ctr_keystream(aes_key, (len(data) + 15) // 16)[:len(data)])


class AesExtra(NamedTuple):
    version: int
    vendor: bytes
    strength: int
    compress_type: int


def find_aes_extra(info):
    extra, i = info.extra, 0
    while i + 4 <= len(extra):
        header_id, size = struct.unpack("<HH", extra[i:i + 4])
        if header_id == WINZIP_AES_EXTRA_ID and size >= 7 and i + 11 <= len(extra):
            return AesExtra(*struct.unpack("<H2sBH", extra[i + 4:i + 11]))
        i += 4 + size
    return None


class ZipExport:
    def __init__(self, path, get_password):
        self.path, self.names_by_folder, self.contents = path, {}, {}
        try:
            zf = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, NotImplementedError, EOFError, ValueError) as e:
            raise ExportError("%s: %s (%s)" % (path, DAMAGED_ZIP, e)) from e
        except OSError as e:
            raise ExportError("cannot read %s: %s" % (path, e)) from e
        with zf, open(path, "rb") as raw_file:
            members_by_folder = {}
            for info in zf.infolist():
                parent, _, base = info.filename.rpartition("/")
                folder = parent.rpartition("/")[2]
                if (folder in (WORKOUT_DIR, STEPS_DIR) and base.endswith(".json")
                        and not base.startswith(".") and not info.is_dir()):
                    members_by_folder.setdefault(folder, []).append(info)
            if not members_by_folder:
                raise ExportError("%s: %s" % (path, NOT_HUAWEI_HINT))
            password = None
            for folder, members in members_by_folder.items():
                for info in members:
                    if info.flag_bits & ZIP_FLAG_ENCRYPTED and password is None:
                        password = get_password()
                    if info.filename in self.contents:
                        raise ExportError("%s: the zip contains %s more than once"
                                          % (path, info.filename))
                    self.contents[info.filename] = self._read(zf, raw_file, info, password)
                self.names_by_folder[folder] = sorted(info.filename for info in members)

    def take_contents(self, name):
        return self.contents.pop(name)

    @staticmethod
    def _read(zf, raw_file, info, password):
        name = info.filename
        encrypted = bool(info.flag_bits & ZIP_FLAG_ENCRYPTED)
        if info.file_size > MAX_MEMBER_SIZE:
            raise ExportError("%s in the zip is too large (%d bytes, the limit is %d)"
                              % (name, info.file_size, MAX_MEMBER_SIZE))
        try:
            if info.compress_type == WINZIP_AES_METHOD:
                data = ZipExport._read_aes(raw_file, info, password)
            else:
                with zf.open(info, pwd=password if encrypted else None) as fh:
                    data = fh.read(info.file_size + 1)
            if len(data) != info.file_size:
                raise ExportError("%s in the zip is damaged: it unpacks to %d bytes, not %d"
                                  % (name, len(data), info.file_size))
            return data
        except ExportError:
            raise
        except NotImplementedError as e:
            raise ExportError("%s: unsupported compression method (%s)" % (name, e)) from e
        except RuntimeError as e:
            if encrypted:
                raise ExportError("wrong password for the zip (%s)" % e) from e
            raise ExportError("cannot read %s from the zip: %s" % (name, e)) from e
        except (zipfile.BadZipFile, zlib.error, EOFError, OSError) as e:
            raise ExportError("cannot read %s from the zip: %s; %s%s"
                              % (name, e, DAMAGED_ZIP, ", or wrong password" if encrypted else "")) from e
        except Exception as e:
            raise ExportError("cannot read %s from the zip: %s" % (name, e)) from e

    @staticmethod
    def _read_aes(raw_file, info, password):
        name = info.filename
        aes = find_aes_extra(info)
        if (not info.flag_bits & ZIP_FLAG_ENCRYPTED or aes is None or aes.vendor != b"AE"
                or aes.version not in (WINZIP_AE1, WINZIP_AE2)
                or aes.strength not in WINZIP_AES_KEY_LENGTHS):
            raise ExportError("%s: unsupported encryption" % name)
        raw_file.seek(info.header_offset)
        header = raw_file.read(ZIP_LOCAL_HEADER_SIZE)
        if len(header) != ZIP_LOCAL_HEADER_SIZE or header[:4] != b"PK\x03\x04":
            raise ExportError("%s: bad local header in the zip (%s)" % (name, DAMAGED_ZIP))
        name_len, extra_len = struct.unpack("<HH", header[26:30])
        raw_file.seek(info.header_offset + ZIP_LOCAL_HEADER_SIZE + name_len + extra_len)
        payload = raw_file.read(info.compress_size)
        if len(payload) != info.compress_size:
            raise ExportError("%s in the zip is truncated (%s)" % (name, DAMAGED_ZIP))
        data = winzip_aes_decrypt(payload, password, aes.strength, name)
        if aes.compress_type == zipfile.ZIP_DEFLATED:
            inflater = zlib.decompressobj(-15)
            max_inflated_size = info.file_size + 1
            inflated = inflater.decompress(data, max_inflated_size)
            if len(inflated) != info.file_size or not inflater.eof:
                raise ExportError("%s in the zip is damaged: it does not unpack to the "
                                  "%d bytes the zip lists" % (name, info.file_size))
            data = inflated
        elif aes.compress_type != zipfile.ZIP_STORED:
            raise ExportError("%s: unsupported compression method %d" % (name, aes.compress_type))
        has_crc = aes.version == WINZIP_AE1
        if has_crc and zlib.crc32(data) != info.CRC:
            raise ExportError("%s in the zip failed its CRC check" % name)
        return data


def password_getter(password_file):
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
    if os.path.isdir(path):
        top = glob.escape(path)
        if not any(glob.glob(os.path.join(top, d)) + glob.glob(os.path.join(top, "*", d))
                   for d in (WORKOUT_DIR, STEPS_DIR)):
            raise ExportError("%s: %s" % (path, NOT_HUAWEI_HINT))
        return path
    if not os.path.isfile(path):
        raise ExportError("input not found: %s" % path)
    try:
        is_zip = zipfile.is_zipfile(path)
    except zipfile.BadZipFile as e:
        raise ExportError("%s: %s (%s)" % (path, DAMAGED_ZIP, e)) from e
    if not is_zip:
        if path.lower().endswith(".zip"):
            raise ExportError("%s: %s" % (path, DAMAGED_ZIP))
        raise ExportError("%s is neither a folder nor a zip file" % path)
    return ZipExport(path, password_getter(password_file))


# -------------------------------------------------- parsing and validation

def load_json_files(src, folder):
    if isinstance(src, ZipExport):
        path, files = "%s: %s" % (src.path, folder), src.names_by_folder.get(folder, [])
    else:
        path = os.path.join(src, folder)
        files = sorted(glob.glob(os.path.join(glob.escape(src), folder, "*.json"))
                       + glob.glob(os.path.join(glob.escape(src), "*", folder, "*.json")))
    if not files:
        log("warning: no .json files in %r" % path)
    for f in files:
        try:
            if isinstance(src, ZipExport):
                data = json.loads(src.take_contents(f).decode("utf-8"))
            else:
                with open(f, encoding="utf-8") as fh:
                    data = json.load(fh)
        except (OSError, ValueError, RecursionError) as e:
            log("skipping unreadable file %s: %s" % (f, e))
            continue
        records = data if isinstance(data, list) else [data]
        yield f, records


def as_int(v):
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return None


SUMMARY_NUMBERS = ("avgHeartRate", "maxHeartRate", "minHeartRate", "totalDistance",
                   "totalCalories", "totalTime", "totalSteps")
MAX_PLAUSIBLE_NUMBER = 10 ** 15


def as_number(v):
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
    if abs(v) > MAX_PLAUSIBLE_NUMBER:
        raise ValueError("number too large")
    return v


TZ_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")


def tz_offset_seconds(tz):
    m = TZ_RE.fullmatch(tz) if isinstance(tz, str) else None
    if m is None:
        return None
    hours, minutes = int(m.group(2)), int(m.group(3))
    if hours > 23 or minutes > 59:
        return None
    return (-1 if m.group(1) == "-" else 1) * (hours * 3600 + minutes * 60)


def parse_tz(tz):
    offset = tz_offset_seconds(tz)
    return dt.timezone.utc if offset is None else dt.timezone(dt.timedelta(seconds=offset))


def local_start(rec):
    return dt.datetime.fromtimestamp(rec["startTime"] / 1000, parse_tz(rec.get("timeZone", "+0000")))


def whole_second_ms(ms):
    return ms // 1000 * 1000


PAUSE_MARKER_MIN_LAT = 89
MAX_LONGITUDE = 180


def parse_detail(detail):
    samples_by_ms, pauses_ms = {}, []
    if not isinstance(detail, str) or detail.strip() in ("", "DETAIL_NULL", "null"):
        return samples_by_ms, pauses_ms
    for line in detail.split("\n"):
        values = dict(x.split("=", 1) for x in line.split(";") if "=" in x)
        kind = values.get("tp")
        try:
            if kind == "h-r":
                time_ms = whole_second_ms(int(values["k"]))
                samples_by_ms.setdefault(time_ms, {})["hr"] = int(as_number(values["v"]))
            elif kind == "alti":
                time_ms = whole_second_ms(int(values["k"]))
                samples_by_ms.setdefault(time_ms, {})["alt"] = float(as_number(values["v"]))
            elif kind == "lbs":
                lat, lon = float(as_number(values["lat"])), float(as_number(values["lon"]))
                time_s = int(as_number(values["t"]))
                if abs(lat) >= PAUSE_MARKER_MIN_LAT:
                    pauses_ms.append(time_s * 1000)
                elif abs(lon) <= MAX_LONGITUDE and not (lat == 0 and lon == 0):
                    samples_by_ms.setdefault(time_s * 1000, {}).update(lat=lat, lon=lon)
        except (KeyError, ValueError):
            continue
    return samples_by_ms, pauses_ms


_warned_codes = set()


def find_sport(rec, summ):
    sub_type, sport_type = as_int(rec.get("subType")), as_int(summ.get("sportType"))
    sport = SPORT_BY_SUB_TYPE.get(sub_type) or SPORT_BY_SPORT_TYPE.get(sport_type)
    if sport:
        return sport
    if (sub_type, sport_type) not in _warned_codes:
        _warned_codes.add((sub_type, sport_type))
        log("warning: unknown Huawei sport subType %s / sportType %s, labelled 'workout' "
            "(please report it)" % (sub_type, sport_type))
    return UNKNOWN_SPORT


def total_kcal(summ):
    return round(summ.get("totalCalories", 0) / 1000)


def record_digest(rec):
    return hashlib.sha256(json.dumps(rec, sort_keys=True).encode("ascii")).digest()


def iter_workouts(src, counts):
    for f, records in load_json_files(src, WORKOUT_DIR):
        for i, rec in enumerate(records):
            try:
                summ = rec.get("summaryData") or "{}"
                summ = json.loads(summ) if isinstance(summ, str) else summ
                if not isinstance(summ, dict):
                    raise TypeError("summaryData is %s, not an object" % type(summ).__name__)
                digest_before_cleanup = record_digest(rec)
                start_ms, end_ms = int(as_number(rec["startTime"])), int(as_number(rec["endTime"]))
                rec["startTime"], rec["endTime"] = start_ms, end_ms
                start = local_start(rec)
                if (start_ms < FIT_EPOCH * 1000 or fit_timestamp(end_ms) > FIT_MAX_VALID_UINT32
                        or end_ms - start_ms > FIT_MAX_VALID_UINT32):
                    raise ValueError("impossible startTime %d / endTime %d" % (start_ms, end_ms))
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError,
                    RecursionError) as e:
                log("skipping malformed record %d in %s: %s" % (i, os.path.basename(f), e))
                counts["skipped"] += 1
                continue
            if end_ms <= start_ms:
                log("skipping record %d in %s: endTime %d is not after startTime %d"
                    % (i, os.path.basename(f), end_ms, start_ms))
                counts["skipped"] += 1
                continue
            for k in SUMMARY_NUMBERS:
                if k in summ:
                    try:
                        summ[k] = as_number(summ[k])
                    except (TypeError, ValueError):
                        del summ[k]
            yield rec, summ, start, digest_before_cleanup


# ---------------------------------------------------------- track building

@dataclasses.dataclass
class Point:
    time_ms: int
    distance_m: Optional[float]
    lat: Optional[float] = None
    lon: Optional[float] = None
    alt: Optional[float] = None
    hr: Optional[int] = None


class Segment(NamedTuple):
    pause_before_ms: Optional[int]
    points: list


def haversine_m(a, b):
    lat1, lat2 = math.radians(a[0]), math.radians(b[0])
    dlat, dlon = lat2 - lat1, math.radians(b[1] - a[1])
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(
        math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2))


def build_track(rec, summ):
    samples_by_ms, pauses_ms = parse_detail(rec.get("detailData"))
    starting_second_ms = whole_second_ms(rec["startTime"])
    times_ms = sorted(t for t in samples_by_ms if starting_second_ms <= t <= rec["endTime"])

    segments = [Segment(None, [])]
    gps_distance_m, last_position, last_fix_ms = 0.0, None, None
    for time_ms in times_ms:
        sample = samples_by_ms[time_ms]
        if "lat" in sample:
            position = sample["lat"], sample["lon"]
            if last_position:
                pauses_since_fix = [p for p in pauses_ms if last_fix_ms < p <= time_ms]
                if pauses_since_fix or time_ms - last_fix_ms > GPS_GAP_MS:
                    segments.append(Segment(min(pauses_since_fix, default=None), []))
                else:
                    gps_distance_m += haversine_m(last_position, position)
            last_position, last_fix_ms = position, time_ms
        hr = sample.get("hr", 0)
        segments[-1].points.append(Point(
            time_ms, round(gps_distance_m, 1) if last_position else None,
            sample.get("lat"), sample.get("lon"), sample.get("alt"), hr if hr > 0 else None))

    total_m = summ.get("totalDistance") or gps_distance_m
    if gps_distance_m > 0 and total_m > 0:
        scale_to_total = total_m / gps_distance_m
        for segment in segments:
            for point in segment.points:
                if point.distance_m is not None:
                    point.distance_m *= scale_to_total
    return [segment for segment in segments if segment.points], total_m


class SkipWorkout(Exception):
    pass


# -------------------------------------------------------------- TCX output

def iso_utc(ms):
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def tcx_longitude(lon):
    # The TCX schema allows -180 but not 180, which is the same meridian.
    return -180.0 if round(lon, 7) == 180 else lon


def build_tcx(rec, summ, sport):
    segments, total_m = build_track(rec, summ)
    if not segments:
        raise SkipWorkout("no detail data")

    tracks = ""
    for segment in segments:
        tracks += "<Track>"
        for point in segment.points:
            tracks += "<Trackpoint><Time>%s</Time>" % iso_utc(point.time_ms)
            if point.lat is not None:
                tracks += ("<Position><LatitudeDegrees>%.7f</LatitudeDegrees>"
                           "<LongitudeDegrees>%.7f</LongitudeDegrees></Position>"
                           % (point.lat, tcx_longitude(point.lon)))
            if point.alt is not None:
                tracks += "<AltitudeMeters>%s</AltitudeMeters>" % point.alt
            if point.distance_m is not None:
                tracks += "<DistanceMeters>%.1f</DistanceMeters>" % point.distance_m
            if point.hr is not None:
                tracks += "<HeartRateBpm><Value>%d</Value></HeartRateBpm>" % point.hr
            tracks += "</Trackpoint>"
        tracks += "</Track>"

    heart_rate = ""
    if summ.get("avgHeartRate", 0) > 0:
        heart_rate = ("<AverageHeartRateBpm><Value>%s</Value></AverageHeartRateBpm>"
                      "<MaximumHeartRateBpm><Value>%s</Value></MaximumHeartRateBpm>"
                      % (summ["avgHeartRate"], summ.get("maxHeartRate", summ["avgHeartRate"])))
    start_time = iso_utc(rec["startTime"])
    timer_ms = summ.get("totalTime") or (rec["endTime"] - rec["startTime"])
    return (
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
        % (sport.tcx_sport, start_time, start_time, timer_ms / 1000, total_m, total_kcal(summ), heart_rate,
           tracks, sport.name, as_int(summ.get("sportType")), as_int(rec.get("subType")),
           summ.get("totalSteps", 0))
    )


# -------------------------------------------------------------- FIT output

# Names and numbers are from the FIT profile (FIT SDK 21.223, Profile.xlsx); the
# message order follows the SDK's "Encoding Activity Files" cookbook.
FIT_EPOCH = int(dt.datetime(1989, 12, 31, tzinfo=dt.timezone.utc).timestamp())
FIT_MAX_VALID_UINT32 = 0xFFFFFFFE
FIT_HEADER_SIZE = 14
FIT_PROTOCOL_VERSION = 0x20
FIT_PROFILE_VERSION = 21223
FIT_DEFINITION_MESSAGE = 0x40
FIT_MAX_LOCAL_TYPES = 16
FIT_MANUFACTURER_DEVELOPMENT = 255
FIT_PRODUCT = 0
FIT_PRODUCT_NAME = "huawei_to_garmin"
FIT_SOFTWARE_VERSION_1_00 = 100
FIT_ALTITUDE_OFFSET_M = 500
FIT_ALTITUDE_STEPS_PER_M = 5

FIT_FILE_ACTIVITY = 4
FIT_DEVICE_INDEX_CREATOR = 0
FIT_EVENT_TIMER, FIT_EVENT_ACTIVITY = 0, 26
FIT_EVENT_TYPE_START, FIT_EVENT_TYPE_STOP, FIT_EVENT_TYPE_STOP_ALL = 0, 1, 4
FIT_LAP_TRIGGER_SESSION_END = 7
FIT_SESSION_TRIGGER_ACTIVITY_END = 0
FIT_ACTIVITY_MANUAL = 0
FIT_DISPLAY_MEASURE_METRIC = 0


class FitNumberType(NamedTuple):
    code: int
    struct_format: str
    min_valid: int
    max_valid: int


FIT_NUMBER_TYPES = {
    "enum": FitNumberType(0x00, "B", 0, 0xFE),
    "uint8": FitNumberType(0x02, "B", 0, 0xFE),
    "uint16": FitNumberType(0x84, "H", 0, 0xFFFE),
    "sint32": FitNumberType(0x85, "i", -0x7FFFFFFF, 0x7FFFFFFE),
    "uint32": FitNumberType(0x86, "I", 0, FIT_MAX_VALID_UINT32),
    "uint32z": FitNumberType(0x8C, "I", 1, 0xFFFFFFFF),
}
FIT_STRING_CODE = 0x07
FIT_MESSAGES = {
    "file_id": (0, {
        "type": (0, "enum"), "manufacturer": (1, "uint16"), "product": (2, "uint16"),
        "serial_number": (3, "uint32z"), "time_created": (4, "uint32"),
        "product_name": (8, "string")}),
    "device_info": (23, {
        "timestamp": (253, "uint32"), "device_index": (0, "uint8"), "manufacturer": (2, "uint16"),
        "serial_number": (3, "uint32z"), "product": (4, "uint16"),
        "software_version": (5, "uint16"), "product_name": (27, "string")}),
    "event": (21, {
        "timestamp": (253, "uint32"), "event": (0, "enum"), "event_type": (1, "enum"),
        "event_group": (4, "uint8")}),
    "record": (20, {
        "timestamp": (253, "uint32"), "position_lat": (0, "sint32"), "position_long": (1, "sint32"),
        "altitude": (2, "uint16"), "enhanced_altitude": (78, "uint32"), "heart_rate": (3, "uint8"),
        "distance": (5, "uint32")}),
    "lap": (19, {
        "message_index": (254, "uint16"), "timestamp": (253, "uint32"), "start_time": (2, "uint32"),
        "start_position_lat": (3, "sint32"), "start_position_long": (4, "sint32"),
        "end_position_lat": (5, "sint32"), "end_position_long": (6, "sint32"),
        "total_elapsed_time": (7, "uint32"), "total_timer_time": (8, "uint32"),
        "total_distance": (9, "uint32"), "total_calories": (11, "uint16"),
        "avg_heart_rate": (15, "uint8"), "max_heart_rate": (16, "uint8"),
        "lap_trigger": (24, "enum"), "sport": (25, "enum"), "sub_sport": (39, "enum")}),
    "session": (18, {
        "message_index": (254, "uint16"), "timestamp": (253, "uint32"), "start_time": (2, "uint32"),
        "start_position_lat": (3, "sint32"), "start_position_long": (4, "sint32"),
        "sport": (5, "enum"), "sub_sport": (6, "enum"),
        "total_elapsed_time": (7, "uint32"), "total_timer_time": (8, "uint32"),
        "total_distance": (9, "uint32"), "total_cycles": (10, "uint32"),
        "total_calories": (11, "uint16"), "avg_heart_rate": (16, "uint8"),
        "max_heart_rate": (17, "uint8"), "first_lap_index": (25, "uint16"), "num_laps": (26, "uint16"),
        "trigger": (28, "enum"), "pool_length": (44, "uint16"), "pool_length_unit": (46, "enum"),
        "num_active_lengths": (47, "uint16"), "min_heart_rate": (64, "uint8")}),
    "activity": (34, {
        "timestamp": (253, "uint32"), "total_timer_time": (0, "uint32"), "num_sessions": (1, "uint16"),
        "type": (2, "enum"), "event": (3, "enum"), "event_type": (4, "enum"),
        "local_timestamp": (5, "uint32")}),
}

FIT_CRC_TABLE = (0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
                 0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400)


def fit_crc(data):
    crc = 0
    for b in data:
        for nibble in (b & 0xF, b >> 4):
            tmp = FIT_CRC_TABLE[crc & 0xF]
            crc = (crc >> 4) & 0x0FFF
            crc ^= tmp ^ FIT_CRC_TABLE[nibble]
    return crc


def encode_fit_value(base_type, value):
    if base_type == "string":
        return FIT_STRING_CODE, value.encode("utf-8")[:254] + b"\0"
    number = FIT_NUMBER_TYPES[base_type]
    clamped = min(number.max_valid, max(number.min_valid, int(round(value))))
    return number.code, struct.pack("<" + number.struct_format, clamped)


class FitWriter:
    def __init__(self):
        self.data = bytearray()
        self.local_types = {}

    def write(self, message, **values):
        message_number, fields = FIT_MESSAGES[message]
        encoded = []
        for name, value in values.items():
            if value is not None:
                field_number, base_type = fields[name]
                encoded.append((field_number,) + encode_fit_value(base_type, value))
        definition = (message_number,) + tuple((number, code, len(raw)) for number, code, raw in encoded)
        local_type = self.local_types.get(definition)
        if local_type is None:
            if len(self.local_types) == FIT_MAX_LOCAL_TYPES:
                self.local_types.clear()
            local_type = self.local_types[definition] = len(self.local_types)
            reserved = little_endian = 0
            self.data += struct.pack("<BBBHB", FIT_DEFINITION_MESSAGE | local_type, reserved,
                                     little_endian, message_number, len(encoded))
            for field_number, code, raw in encoded:
                self.data += struct.pack("<BBB", field_number, len(raw), code)
        self.data.append(local_type)
        for _, _, raw in encoded:
            self.data += raw

    def to_bytes(self):
        header = struct.pack("<BBHI4s", FIT_HEADER_SIZE, FIT_PROTOCOL_VERSION, FIT_PROFILE_VERSION,
                             len(self.data), b".FIT")
        content = header + struct.pack("<H", fit_crc(header)) + bytes(self.data)
        return content + struct.pack("<H", fit_crc(content))


def fit_timestamp(ms):
    return ms // 1000 - FIT_EPOCH


def semicircles(deg):
    return deg * (2 ** 31 / 180.0) if deg is not None else None


def centimetres(metres):
    return metres * 100 if metres is not None else None


def fit_altitude(metres):
    return (metres + FIT_ALTITUDE_OFFSET_M) * FIT_ALTITUDE_STEPS_PER_M if metres is not None else None


def swim_info(summ, sport):
    lengths = summ.get("mSwimSegments")
    if sport.fit_sub_sport != "lap_swimming" or not isinstance(lengths, list) or not lengths:
        return None, None, None
    lengths = [length for length in lengths if isinstance(length, dict)]
    distances_m = {length.get("mDistance") for length in lengths}
    pool_length_m = distances_m.pop() if len(distances_m) == 1 else None
    if not isinstance(pool_length_m, (int, float)) or not pool_length_m > 0:
        pool_length_m = None
    strokes = sum(length.get("mPullTimes") or 0 for length in lengths
                  if isinstance(length.get("mPullTimes"), (int, float)))
    return pool_length_m, len(lengths), strokes or None


def build_fit(rec, summ, sport):
    start_ms, end_ms = rec["startTime"], rec["endTime"]
    start_time, end_time = fit_timestamp(start_ms), fit_timestamp(end_ms)
    segments, total_m = build_track(rec, summ)
    points = [point for segment in segments for point in segment.points]
    if not points:
        points = [Point(start_ms, distance_m=0), Point(end_ms, distance_m=total_m)]
    positions = [(semicircles(point.lat), semicircles(point.lon)) for point in points
                 if point.lat is not None]
    start_lat, start_long = positions[0] if positions else (None, None)
    end_lat, end_long = positions[-1] if positions else (None, None)

    elapsed_ms = end_ms - start_ms
    timer_ms = min(summ.get("totalTime") or elapsed_ms, elapsed_ms)
    avg_hr = max_hr = min_hr = None
    if summ.get("avgHeartRate", 0) > 0:
        avg_hr = summ["avgHeartRate"]
        max_hr = summ.get("maxHeartRate", avg_hr)
        min_hr = summ.get("minHeartRate") if summ.get("minHeartRate", 0) > 0 else None
    pool_length_m, num_lengths, strokes = swim_info(summ, sport)
    utc_offset = tz_offset_seconds(rec.get("timeZone"))
    repeatable_serial = (start_ms // 1000) & 0xFFFFFFFF

    w = FitWriter()
    w.write("file_id", type=FIT_FILE_ACTIVITY, manufacturer=FIT_MANUFACTURER_DEVELOPMENT,
            product=FIT_PRODUCT, serial_number=repeatable_serial, time_created=start_time,
            product_name=FIT_PRODUCT_NAME)
    w.write("device_info", timestamp=start_time, device_index=FIT_DEVICE_INDEX_CREATOR,
            manufacturer=FIT_MANUFACTURER_DEVELOPMENT, product=FIT_PRODUCT,
            serial_number=repeatable_serial, software_version=FIT_SOFTWARE_VERSION_1_00, product_name=FIT_PRODUCT_NAME)

    def write_timer_event(ms, event_type):
        w.write("event", timestamp=fit_timestamp(ms), event=FIT_EVENT_TIMER, event_type=event_type,
                event_group=0)

    write_timer_event(start_ms, FIT_EVENT_TYPE_START)
    timer_changes = []
    for segment in segments[1:]:
        if segment.pause_before_ms is not None:
            timer_changes += [(segment.pause_before_ms, FIT_EVENT_TYPE_STOP_ALL),
                              (segment.points[0].time_ms, FIT_EVENT_TYPE_START)]
    for point in points:
        while timer_changes and timer_changes[0][0] <= point.time_ms:
            write_timer_event(*timer_changes.pop(0))
        w.write("record", timestamp=fit_timestamp(point.time_ms),
                position_lat=semicircles(point.lat), position_long=semicircles(point.lon),
                altitude=fit_altitude(point.alt), enhanced_altitude=fit_altitude(point.alt),
                heart_rate=point.hr, distance=centimetres(point.distance_m))
    write_timer_event(end_ms, FIT_EVENT_TYPE_STOP_ALL)

    totals = dict(start_time=start_time, start_position_lat=start_lat, start_position_long=start_long,
                  total_elapsed_time=elapsed_ms, total_timer_time=timer_ms,
                  total_distance=centimetres(total_m), total_calories=total_kcal(summ))
    sport_codes = dict(sport=FIT_SPORT[sport.fit_sport], sub_sport=FIT_SUB_SPORT[sport.fit_sub_sport])
    w.write("lap", message_index=0, timestamp=end_time, **totals,
            end_position_lat=end_lat, end_position_long=end_long,
            avg_heart_rate=avg_hr, max_heart_rate=max_hr,
            lap_trigger=FIT_LAP_TRIGGER_SESSION_END, **sport_codes)
    w.write("session", message_index=0, timestamp=end_time, **totals, **sport_codes,
            avg_heart_rate=avg_hr, max_heart_rate=max_hr, min_heart_rate=min_hr,
            first_lap_index=0, num_laps=1, trigger=FIT_SESSION_TRIGGER_ACTIVITY_END,
            total_cycles=strokes, pool_length=centimetres(pool_length_m),
            pool_length_unit=FIT_DISPLAY_MEASURE_METRIC if pool_length_m else None,
            num_active_lengths=num_lengths)
    w.write("activity", timestamp=end_time, total_timer_time=timer_ms, num_sessions=1,
            type=FIT_ACTIVITY_MANUAL, event=FIT_EVENT_ACTIVITY, event_type=FIT_EVENT_TYPE_STOP,
            local_timestamp=end_time + utc_offset if utc_offset is not None else None)
    return w.to_bytes()


# ------------------------------------------------------------------- steps

@dataclasses.dataclass
class DayTotal:
    steps: float = 0
    distance_m: float = 0


def daily_steps(src):
    days = collections.defaultdict(DayTotal)
    for f, entries in load_json_files(src, STEPS_DIR):
        for entry in entries:
            try:
                digits = str(entry["recordDay"])
                day = dt.date.fromisoformat(
                    "%s-%s-%s" % (digits[:4], digits[4:6], digits[6:8])).isoformat()
                for group in entry.get("sportDataUserData") or []:
                    for info in group.get("sportBasicInfos") or []:
                        try:
                            steps = as_number(info.get("steps", 0) or 0)
                            distance_m = as_number(info.get("distance", 0) or 0)
                            days[day].steps += steps
                            days[day].distance_m += distance_m
                        except (TypeError, ValueError, AttributeError, OverflowError) as e:
                            log("skipping malformed steps entry in %s: %s"
                                % (os.path.basename(f), e))
            except (KeyError, TypeError, ValueError, AttributeError) as e:
                log("skipping malformed steps entry in %s: %s" % (os.path.basename(f), e))
    return dict(sorted(days.items()))


def without_zero_days(days):
    # Garmin's importer never finishes a file that contains a day with 0 steps.
    return {day: total for day, total in days.items() if int(total.steps) != 0}


def last_day_of_file(first_day, chunk_days):
    if not chunk_days:
        return first_day[:7] + "-31"
    try:
        return (dt.date.fromisoformat(first_day) + dt.timedelta(days=chunk_days - 1)).isoformat()
    except OverflowError:
        return dt.date.max.isoformat()


def split_into_files(days, chunk_days):
    file_days, last_day = [], ""
    for day in days:
        if day > last_day:
            if file_days:
                yield file_days
            file_days, last_day = [], last_day_of_file(day, chunk_days)
        file_days.append(day)
    if file_days:
        yield file_days


def fitbit_row(day, total, units):
    distance = total.distance_m / (1000 if units == "km" else METRES_PER_MILE)
    return '"%s","0","%s","%s","0","0","0","0","0","0"' % (
        day, format(int(total.steps), ","), format(distance, ",.2f"))


# ---------------------------------------------------------------- commands

def cmd_workouts(args, outdir=None):
    fmt = args.format
    out = outdir or args.output or "huawei_%s" % fmt
    build = build_fit if fmt == "fit" else build_tcx
    os.makedirs(out, exist_ok=True)
    counts, used_names, seen_digests = collections.Counter(), set(), set()
    for rec, summ, start, digest in iter_workouts(args.input, counts):
        day = start.strftime("%Y-%m-%d")
        if (args.date_from and day < args.date_from) or (args.date_to and day > args.date_to):
            continue
        if digest in seen_digests:
            counts["repeated"] += 1
            continue
        seen_digests.add(digest)
        sport = find_sport(rec, summ)
        try:
            data = build(rec, summ, sport)
        except Exception as e:
            reason = str(e) if isinstance(e, SkipWorkout) else "error: %s" % e
            log("skipping workout %s (%s): %s" % (start.strftime("%Y-%m-%d %H:%M"), sport.name, reason))
            counts["skipped"] += 1
            continue
        base_name = "%s_%s" % (start.strftime("%Y-%m-%d_%H%M"), sport.slug)
        name, n = base_name, 2
        while name in used_names:
            name = "%s_%d" % (base_name, n)
            n += 1
        used_names.add(name)
        if fmt == "fit":
            with open(os.path.join(out, name + ".fit"), "wb") as fh:
                fh.write(data)
        else:
            with open(os.path.join(out, name + ".tcx"), "w", encoding="utf-8") as fh:
                fh.write(data)
    print("workouts: wrote %d %s files to %s, skipped %d"
          % (len(used_names), fmt.upper(), out, counts["skipped"]))
    if counts["repeated"]:
        print("          left out %d repeated workout(s) (exact copies of another workout in the export)"
              % counts["repeated"])


def cmd_steps(args, outdir=None):
    out = outdir or args.output
    selected = {day: total for day, total in daily_steps(args.input).items()
                if (not args.date_from or day >= args.date_from)
                and (not args.date_to or day <= args.date_to)
                and (not args.exclude_from or day < args.exclude_from)}
    days = without_zero_days(selected)
    if not days:
        print("steps: no days with steps in the selected range, nothing written")
        return
    os.makedirs(out, exist_ok=True)
    file_count = 0
    for file_days in split_into_files(days, args.chunk_days):
        lines = FITBIT_HEADER + [fitbit_row(day, days[day], args.units) for day in file_days]
        path = os.path.join(out, "steps_%s_to_%s.csv" % (file_days[0], file_days[-1]))
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write("\n".join(lines) + "\n")
        file_count += 1
    total_steps = sum(total.steps for total in days.values())
    total_km = sum(total.distance_m for total in days.values()) / 1000
    print("steps: wrote %d days (%s .. %s) in %d CSV file(s) to %s; total %s steps, %.2f km"
          % (len(days), min(days), max(days), file_count, out, format(total_steps, ","), total_km))
    zero_days = len(selected) - len(days)
    if zero_days:
        print("       left out %d day(s) with 0 steps (Garmin's importer stalls on them)" % zero_days)
    print("       In Garmin's 'Import Fitbit Data' dialog choose Length Units=%s, "
          "Date Format=2026-12-31, Number Format=1,234.56"
          % ("Kilometers" if args.units == "km" else "Miles"))


def cmd_summary(args):
    workouts_by_sport = collections.Counter()
    no_detail = 0
    dates = []
    for rec, summ, start, _ in iter_workouts(args.input, collections.Counter()):
        dates.append(start.strftime("%Y-%m-%d"))
        workouts_by_sport[find_sport(rec, summ).name] += 1
        samples_by_ms, _ = parse_detail(rec.get("detailData"))
        if not samples_by_ms:
            no_detail += 1
    print("Workouts: %d" % len(dates), end="")
    if dates:
        print(" (%s .. %s), %d without usable detail data (summary-only in FIT, skipped in TCX)"
              % (min(dates), max(dates), no_detail))
        for name, count in workouts_by_sport.most_common():
            print("  %-22s %d" % (name, count))
    else:
        print()
    all_days = daily_steps(args.input)
    days = without_zero_days(all_days)
    zero_days = len(all_days) - len(days)
    if not days:
        print("Daily steps: none found" + (" (%d day(s) with 0 steps)" % zero_days if zero_days else ""))
        return
    print("Daily steps: %d days with steps (%s .. %s), %s steps total"
          % (len(days), min(days), max(days), format(sum(total.steps for total in days.values()), ",")))
    if zero_days:
        print("  plus %d day(s) with 0 steps, which the steps command leaves out" % zero_days)
    steps_by_month = collections.defaultdict(list)
    for day, total in days.items():
        steps_by_month[day[:7]].append(total.steps)
    print("  month    days  avg steps/day")
    for month, steps in sorted(steps_by_month.items()):
        print("  %s  %4d  %13s" % (month, len(steps), format(round(sum(steps) / len(steps)), ",")))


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
        epilog="Run '%(prog)s <command> -h' for command options. Import instructions: " + README_URL)
    sub = p.add_subparsers(dest="command", metavar="command")
    sub.required = True

    def add_input(sp):
        sp.add_argument("input", help="the Huawei Health export: the HUAWEI_HEALTH_....zip file "
                                      "or its extracted folder")
        sp.add_argument("--password-file", metavar="FILE",
                        help="read the zip password from the first line of FILE instead of "
                             "asking for it (or set %s)" % PASSWORD_ENV)

    def add_input_output_dates(sp, default_output, output_help="output folder (default: %(default)s)"):
        add_input(sp)
        sp.add_argument("-o", "--output", default=default_output, help=output_help)
        sp.add_argument("--from", dest="date_from", type=date_arg, metavar="YYYY-MM-DD",
                        help="first day to include")
        sp.add_argument("--to", dest="date_to", type=date_arg, metavar="YYYY-MM-DD",
                        help="last day to include")

    def add_steps_options(sp):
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

    def add_format(sp):
        sp.add_argument("--format", choices=("fit", "tcx"), default="fit",
                        help="workout file format (default: %(default)s)")

    sp = sub.add_parser("summary", help="print counts, date ranges and monthly average steps")
    add_input(sp)
    sp.set_defaults(func=cmd_summary)

    sp = sub.add_parser("workouts", help="write one FIT (or TCX) file per workout",
                        description=workouts_note)
    add_input_output_dates(sp, None, "output folder (default: huawei_fit, or huawei_tcx with --format tcx)")
    add_format(sp)
    sp.set_defaults(func=cmd_workouts)

    sp = sub.add_parser("steps", help="write daily steps as Fitbit-format CSV", description=steps_note)
    add_input_output_dates(sp, "huawei_steps")
    add_steps_options(sp)
    sp.set_defaults(func=cmd_steps)

    sp = sub.add_parser("all", help="workouts and steps (into OUTPUT/workouts_fit or "
                                    "OUTPUT/workouts_tcx, and OUTPUT/steps_csv)",
                        description=workouts_note + " " + steps_note + " --from/--to apply to both.")
    add_input_output_dates(sp, "huawei_garmin_import")
    add_format(sp)
    add_steps_options(sp)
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
    except OSError as e:
        log("error: cannot write the output: %s" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
