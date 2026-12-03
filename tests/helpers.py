"""Test helpers: a synthetic Huawei export and a small WinZip AES zip writer.

All data here is made up. Nothing comes from a real export.
"""

import hashlib
import hmac
import json
import os
import struct
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import huawei_to_garmin as h2g  # noqa: E402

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
        (h2g.WORKOUT_DIR + "/motion path detail data0.json",
         json.dumps(workout_records()).encode("utf-8")),
        (h2g.STEPS_DIR + "/sport per minute merged data1.json",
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
                  tamper_at=None):
    """Write files ([(name, bytes)]) as a WinZip AES zip (AE-1 or AE-2).
    tamper_at flips one byte of the first member's encrypted data."""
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
        crc = zlib.crc32(data) if ae == 1 else 0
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
