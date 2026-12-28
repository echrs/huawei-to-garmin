"""Test helpers: a synthetic Huawei export, a runner for the command, readers for
its output files and a small WinZip AES zip writer.

All data here is made up. Nothing comes from a real export.
"""

import contextlib
import datetime as dt
import hashlib
import hmac
import io
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import huawei_to_garmin as h2g  # noqa: E402

WORKOUT_DIR = "Motion path detail data & description"
STEPS_DIR = "Sport per minute merged data & description"
PASSWORD = "test pw ü"
T0 = 1703930400000  # 2023-12-30T10:00:00Z


def _gps_detail(start_ms, seconds, pause_at=None):
    lines, lat, lon = [], 45.0, 15.0
    for s in range(0, seconds, 5):
        t = start_ms // 1000 + s
        lat += 0.0001
        lon += 0.0001
        lines.append("tp=lbs;k=0;lat=%.7f;lon=%.7f;alt=0;t=%d.0;" % (lat, lon, t))
        lines.append("tp=h-r;k=%d;v=%d;" % (t * 1000, 120 + s % 30))
        lines.append("tp=alti;k=%d;v=%.1f;" % (t * 1000, 100 + s / 10))
    if pause_at is not None:
        lines.append("tp=lbs;k=0;lat=90.0;lon=-80.0;alt=0;t=%d.0;" % (start_ms // 1000 + pause_at))
    return "\n".join(lines)


def workout_records():
    """Three workouts: a run with GPS, heart rate and a pause; a pool swim
    without detail data; one with an unknown sport code."""
    run = dict(startTime=T0, endTime=T0 + 600000, timeZone="+0100", subType=4,
               detailData=_gps_detail(T0, 600, pause_at=300),
               summaryData=json.dumps(dict(sportType=258, totalTime=590000, totalDistance=1500,
                                           totalCalories=90000, avgHeartRate=135,
                                           maxHeartRate=150, totalSteps=1600)))
    swim_start = T0 + 86400000
    swim = dict(startTime=swim_start, endTime=swim_start + 900000, timeZone="+01:00",
                subType=102, detailData="DETAIL_NULL",
                summaryData=json.dumps(dict(sportType=262, totalTime=900000, totalDistance=500,
                                            totalCalories=120000,
                                            mSwimSegments=[{"mDistance": 25, "mPullTimes": 18}] * 20)))
    odd_start = T0 + 2 * 86400000
    odd = dict(startTime=str(odd_start), endTime=odd_start + 1200000, timeZone="-0500",
               subType=9998, detailData=_gps_detail(odd_start, 300),
               summaryData=json.dumps(dict(sportType=9997, totalTime=1200000)))
    return [run, swim, odd]


# A small FIT reader for the tests. Types, message and field numbers and scales
# are written down from the FIT profile, not taken from the converter.
FIT_TYPES = {0x00: "B", 0x02: "B", 0x84: "H", 0x85: "i", 0x86: "I", 0x8C: "I"}  # 0x07: string


def decode_fit(data):
    """[(message number, {field number: raw value})] of a little-endian FIT file."""
    messages, defs, i = [], {}, data[0]  # the first byte is the header size
    while i < len(data) - 2:
        local, i = data[i] & 0x0F, i + 1
        if data[i - 1] & 0x40:  # definition message
            mesg_num, count = struct.unpack("<HB", data[i + 2:i + 5])
            i += 5
            defs[local] = mesg_num, [tuple(data[i + 3 * n:i + 3 * n + 3]) for n in range(count)]
            i += 3 * count
            continue
        mesg_num, fields = defs[local]
        values = {}
        for num, size, code in fields:
            raw, i = data[i:i + size], i + size
            values[num] = raw if code == 0x07 else struct.unpack("<" + FIT_TYPES[code], raw)[0]
        messages.append((mesg_num, values))
    return messages


def crc16(data):
    """CRC-16/ARC, the checksum FIT uses."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = crc >> 1 ^ (0xA001 if crc & 1 else 0)
    return crc


def _fit_time(v):
    return (dt.datetime(1989, 12, 31) + dt.timedelta(seconds=v)).strftime("%Y-%m-%d %H:%M:%S")


def _scale(divisor, offset=0):
    return lambda v: v / divisor - offset


_degrees = _scale(2 ** 31 / 180)
FIT_FIELDS = {
    20: ("record", {
        253: ("timestamp", _fit_time), 0: ("position_lat", _degrees),
        1: ("position_long", _degrees), 2: ("altitude", _scale(5, 500)),
        78: ("enhanced_altitude", _scale(5, 500)), 3: ("heart_rate", int),
        5: ("distance", _scale(100))}),
    21: ("event", {253: ("timestamp", _fit_time), 0: ("event", int), 1: ("event_type", int)}),
    19: ("lap", {
        253: ("timestamp", _fit_time), 2: ("start_time", _fit_time),
        3: ("start_position_lat", _degrees), 4: ("start_position_long", _degrees),
        5: ("end_position_lat", _degrees), 6: ("end_position_long", _degrees),
        7: ("total_elapsed_time", _scale(1000)), 8: ("total_timer_time", _scale(1000)),
        9: ("total_distance", _scale(100)), 11: ("total_calories", int),
        15: ("avg_heart_rate", int), 16: ("max_heart_rate", int),
        25: ("sport", int), 39: ("sub_sport", int)}),
    18: ("session", {
        253: ("timestamp", _fit_time), 2: ("start_time", _fit_time),
        3: ("start_position_lat", _degrees), 4: ("start_position_long", _degrees),
        5: ("sport", int), 6: ("sub_sport", int),
        7: ("total_elapsed_time", _scale(1000)), 8: ("total_timer_time", _scale(1000)),
        9: ("total_distance", _scale(100)), 10: ("total_cycles", int),
        11: ("total_calories", int), 16: ("avg_heart_rate", int), 17: ("max_heart_rate", int),
        64: ("min_heart_rate", int), 26: ("num_laps", int), 44: ("pool_length", _scale(100)),
        46: ("pool_length_unit", int), 47: ("num_active_lengths", int)}),
    34: ("activity", {
        253: ("timestamp", _fit_time), 0: ("total_timer_time", _scale(1000)),
        5: ("local_timestamp", _fit_time)}),
}


def read_fit(path):
    """{message name: [{field name: value}]} of a FIT file, in metres, seconds,
    degrees, beats per minute and kcal, with times as "YYYY-MM-DD HH:MM:SS".
    Checks the header and both checksums first."""
    with open(path, "rb") as fh:
        data = fh.read()
    size, protocol, _, data_size, magic, header_crc = struct.unpack("<BBHI4sH", data[:14])
    assert (size, protocol, data_size, magic) == (14, 0x20, len(data) - 16, b".FIT"), "bad header"
    assert header_crc == crc16(data[:12]), "bad header checksum"
    assert data[-2:] == struct.pack("<H", crc16(data[:-2])), "bad file checksum"
    messages = decode_fit(data)
    out = {}
    for mesg_num, values in messages:
        if mesg_num in FIT_FIELDS:
            name, fields = FIT_FIELDS[mesg_num]
            out.setdefault(name, []).append({fields[n][0]: fields[n][1](v)
                                             for n, v in values.items() if n in fields})
    return out


def tcx_texts(root, path):
    """The texts of all elements at a path such as "Lap/Calories"."""
    ns = "{http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2}"
    return [e.text for e in root.findall(".//" + "/".join(ns + part for part in path.split("/")))]


class CommandTest(unittest.TestCase):
    """Runs the command on an export folder made by the test."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.out = os.path.join(self.tmp, "out")

    def write_export(self, folder, text):
        os.makedirs(os.path.join(self.tmp, folder), exist_ok=True)
        with open(os.path.join(self.tmp, folder, "data.json"), "w") as fh:
            fh.write(text)

    def write_workouts(self, *records):
        self.write_export(WORKOUT_DIR, json.dumps(records))

    def write_steps(self, *entries):
        self.write_export(STEPS_DIR, json.dumps(entries))

    def run_command(self, command, *options, out=None):
        """Run into an empty output folder; return (exit code, stdout, stderr)."""
        shutil.rmtree(self.out, ignore_errors=True)
        argv = [command, self.tmp] + list(options)
        if command != "summary":
            argv += ["-o", out or self.out]
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = h2g.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def convert(self, *records, fmt="fit"):
        """{file name: contents} of the converted workouts: read_fit's dict or
        the root element of the TCX file."""
        self.write_workouts(*records)
        self.assertEqual(self.run_command("workouts", "--format", fmt)[0], 0)
        return self.read_output(fmt)

    def read_output(self, fmt="fit"):
        read = read_fit if fmt == "fit" else lambda path: ET.parse(path).getroot()
        return {name: read(os.path.join(self.out, name)) for name in sorted(os.listdir(self.out))}


def steps_entries():
    """2023-12-30 to 2024-01-03; 2024-01-01 has 0 steps."""
    days = [(20231230, 5000), (20231231, 7000), (20240101, 0), (20240102, 3000),
            (20240103, 4000)]
    out = []
    for day, steps in days:
        infos = [{"steps": steps // 2, "distance": steps // 3, "calorie": 1000}] * 2
        out.append({"recordDay": day, "sportDataUserData": [{"sportBasicInfos": infos}]})
    return out


def export_files():
    """[(zip member name, bytes)] of a synthetic export."""
    return [
        (WORKOUT_DIR + "/motion path detail data0.json",
         json.dumps(workout_records()).encode("utf-8")),
        (STEPS_DIR + "/sport per minute merged data1.json",
         json.dumps(steps_entries()).encode("utf-8")),
    ]


def write_export_folder(root):
    for name, data in export_files():
        path = os.path.join(root, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
    return root


def winzip_aes_encrypt(plain, password, strength, salt):
    keylen = {1: 16, 2: 24, 3: 32}[strength]
    keys = hashlib.pbkdf2_hmac("sha1", password, salt, 1000, 2 * keylen + 2)
    stream = h2g.aes_ctr_keystream(keys[:keylen], (len(plain) + 15) // 16)[:len(plain)]
    enc = bytes(a ^ b for a, b in zip(plain, stream))
    mac = hmac.new(keys[keylen:2 * keylen], enc, hashlib.sha1).digest()[:10]
    return salt + keys[-2:] + enc + mac


def write_aes_zip(path, files, password=PASSWORD, ae=2, strength=3, deflate=True,
                  tamper_at=None, bad_crc=False):
    """Write files ([(name, bytes)]) as a WinZip AES zip (AE-1 or AE-2).
    tamper_at flips one byte of the first member's encrypted data; bad_crc
    stores a wrong CRC (AE-1 only)."""
    out, cd = bytearray(), bytearray()
    for n, (name, data) in enumerate(files):
        nb = name.encode("utf-8")
        method = 8 if deflate else 0
        comp = zlib.compress(data, 9)[2:-4] if deflate else data
        salt = bytes((n * 7 + i) & 0xFF for i in range(4 * strength + 4))
        payload = bytearray(winzip_aes_encrypt(comp, password.encode("utf-8"), strength, salt))
        if tamper_at is not None and n == 0:
            payload[tamper_at] ^= 1
        extra = struct.pack("<HHH2sBH", 0x9901, 7, ae, b"AE", strength, method)
        crc = zlib.crc32(data) ^ bad_crc if ae == 1 else 0
        flags = 0x801  # encrypted, UTF-8 names
        fields = (99, 0, 0x21, crc, len(payload), len(data), len(nb), len(extra))
        offset = len(out)
        out += struct.pack("<IHH", 0x04034B50, 51, flags) + struct.pack("<HHHIIIHH", *fields)
        out += nb + extra + payload
        cd += struct.pack("<IHHH", 0x02014B50, 0x033F, 51, flags)
        cd += struct.pack("<HHHIIIHH", *fields) + struct.pack("<HHHII", 0, 0, 0, 0, offset)
        cd += nb + extra
    cd_offset = len(out)
    out += cd + struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(files), len(files), len(cd),
                            cd_offset, 0)
    with open(path, "wb") as fh:
        fh.write(out)
    return path


def read_tree(root):
    """{relative path: bytes} for every file under root."""
    tree = {}
    for d, _, names in os.walk(root):
        for n in names:
            p = os.path.join(d, n)
            with open(p, "rb") as fh:
                tree[os.path.relpath(p, root)] = fh.read()
    return tree
