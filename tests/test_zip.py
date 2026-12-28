import contextlib
import io
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
import zipfile
import zlib
from unittest import mock

from tests.helpers import STEPS_DIR, WORKOUT_DIR, export_files, h2g, read_tree, write_export_folder
from tests.stored_zips import AES_PASSWORD, AES_ZIPS, EXPORT_FILES, ZIPCRYPTO_PASSWORD, ZIPCRYPTO_ZIP

LOCAL_HEADER, CENTRAL_HEADER, ZIP64_LOCATOR = b"PK\x03\x04", b"PK\x01\x02", b"PK\x06\x07"


def run(*argv):
    err = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        code = h2g.main(list(argv))
    return code, err.getvalue()


def patch(data, header, offset, new):
    start = data.index(header) + offset
    return data[:start] + new + data[start + len(new):]


def as_ae1(ae2_zip, crc_error=0):
    data = bytearray(ae2_zip.replace(b"\x02\x00AE", b"\x01\x00AE"))
    local = central = 0
    for _, content in EXPORT_FILES:
        crc = struct.pack("<I", zlib.crc32(content) ^ crc_error)
        local = data.index(LOCAL_HEADER, local) + 14
        central = data.index(CENTRAL_HEADER, central) + 16
        data[local:local + 4] = data[central:central + 4] = crc
    return bytes(data)


def unencrypted_zip(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, data in files:
            zf.writestr(name, data)
    return buffer.getvalue()


class ZipTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.zip = os.path.join(self.tmp, "x.zip")

    def write_zip(self, data):
        with open(self.zip, "wb") as fh:
            fh.write(data)

    def run_with_password(self, *argv, password=AES_PASSWORD, encoding="utf-8"):
        pwfile = os.path.join(self.tmp, "pw.txt")
        with open(pwfile, "w", encoding=encoding) as fh:
            fh.write(password + "\n")
        return run(*argv, "--password-file", pwfile)

    def output(self, src, fmt="fit", password=AES_PASSWORD):
        out = tempfile.mkdtemp(dir=self.tmp)
        code, err = self.run_with_password("all", src, "-o", out, "--format", fmt, password=password)
        self.assertEqual(code, 0, err)
        return read_tree(out)

    def assert_error(self, message, password=AES_PASSWORD):
        code, err = self.run_with_password("summary", self.zip, password=password)
        self.assertEqual(code, 1)
        self.assertRegex(err, "^error: .*" + message)
        return err

    def test_every_kind_of_zip_gives_the_same_output_as_the_folder(self):
        folder = write_export_folder(os.path.join(self.tmp, "export"), EXPORT_FILES)
        zips = {
            "AES-128": (AES_ZIPS[128], AES_PASSWORD),
            "AES-192, not compressed": (AES_ZIPS[192], AES_PASSWORD),
            "AES-256": (AES_ZIPS[256], AES_PASSWORD),
            "AES-256 with a CRC (AE-1)": (as_ae1(AES_ZIPS[256]), AES_PASSWORD),
            "ZipCrypto, non-ASCII password": (ZIPCRYPTO_ZIP, ZIPCRYPTO_PASSWORD),
            "not encrypted": (unencrypted_zip(EXPORT_FILES), ""),
        }
        for fmt in ("fit", "tcx"):
            expected = self.output(folder, fmt)
            self.assertEqual(sorted(os.path.splitext(name)[1] for name in expected), [".csv", "." + fmt])
            with self.subTest(fmt=fmt, src="export one level down"):
                self.assertEqual(self.output(self.tmp, fmt), expected)
            for kind, (data, password) in zips.items():
                with self.subTest(fmt=fmt, zip=kind):
                    self.write_zip(data)
                    self.assertEqual(self.output(self.zip, fmt, password), expected)

    @unittest.skipUnless(os.path.exists("/usr/bin/7z"), "needs /usr/bin/7z")
    def test_larger_7zip_zip_gives_the_same_output_as_the_folder(self):
        folder = write_export_folder(os.path.join(self.tmp, "export"), export_files())
        subprocess.run(["/usr/bin/7z", "a", "-tzip", "-mem=AES256", "-mx=0", "-pseven zip", self.zip,
                        WORKOUT_DIR, STEPS_DIR], cwd=folder, check=True, stdout=subprocess.DEVNULL)
        self.assertEqual(self.output(self.zip, password="seven zip"), self.output(folder))

    def test_password_from_the_environment(self):
        self.write_zip(AES_ZIPS[256])
        fail_if_prompted = mock.patch("getpass.getpass", side_effect=EOFError)
        fail_if_prompted.start()
        self.addCleanup(fail_if_prompted.stop)
        with mock.patch.dict(os.environ, HUAWEI_ZIP_PASSWORD=AES_PASSWORD):
            self.assertEqual(run("summary", self.zip)[0], 0)
        with mock.patch.dict(os.environ, HUAWEI_ZIP_PASSWORD="other"):
            code, err = run("summary", self.zip)
        self.assertEqual(code, 1)
        self.assertIn("wrong password", err)

    def test_password_file_may_start_with_a_byte_order_mark(self):
        self.write_zip(AES_ZIPS[256])
        self.assertEqual(self.run_with_password("summary", self.zip, encoding="utf-8-sig"), (0, ""))

    def test_missing_password_is_reported(self):
        self.write_zip(AES_ZIPS[256])
        with self.subTest("empty password file"):
            self.assert_error("no password given", password="")
        for answer in ({"return_value": ""}, {"side_effect": EOFError}, {"side_effect": KeyboardInterrupt}):
            with self.subTest(prompt=answer), mock.patch("getpass.getpass", **answer), \
                    mock.patch.dict(os.environ, HUAWEI_ZIP_PASSWORD=""):
                self.assertEqual(run("summary", self.zip), (1, "error: no password given\n"))

    def test_wrong_password(self):
        self.write_zip(AES_ZIPS[256])
        err = self.assert_error("wrong password", password="not the password")
        self.assertNotIn("not the password", err)

    def test_tampered_zip_is_refused(self):
        data = bytearray(AES_ZIPS[256])
        second_member = data.index(LOCAL_HEADER, 1)
        data[second_member - 20] ^= 1
        self.write_zip(data)
        self.assert_error("integrity check")

    def test_wrong_crc_is_refused(self):
        self.write_zip(as_ae1(AES_ZIPS[256], crc_error=1))
        self.assert_error("failed its CRC check")

    def test_unsupported_method_is_not_a_password_error(self):
        wavpack_method = (97).to_bytes(2, "little")
        data = patch(unencrypted_zip(EXPORT_FILES), LOCAL_HEADER, 8, wavpack_method)
        self.write_zip(patch(data, CENTRAL_HEADER, 10, wavpack_method))
        self.assertNotIn("password", self.assert_error("unsupported compression method"))

    def test_truncated_zip_is_refused(self):
        self.write_zip(AES_ZIPS[256][:len(AES_ZIPS[256]) // 2])
        self.assert_error("damaged or incomplete zip")

    def test_zip_with_a_damaged_version_field_is_refused(self):
        self.write_zip(patch(AES_ZIPS[256], CENTRAL_HEADER, 6, b"\xff"))
        self.assert_error("damaged or incomplete zip")

    def test_zip64_with_a_damaged_disk_count_is_refused(self):
        with mock.patch.object(zipfile, "ZIP_FILECOUNT_LIMIT", 1):
            zip64 = unencrypted_zip(EXPORT_FILES)
        self.write_zip(patch(zip64, ZIP64_LOCATOR, 16, b"\x02"))
        self.assert_error("damaged or incomplete zip")

    def test_member_that_claims_to_be_huge_is_refused(self):
        over_512_mb = (512 * 1024 * 1024 + 1).to_bytes(4, "little")
        self.write_zip(patch(AES_ZIPS[256], CENTRAL_HEADER, 24, over_512_mb))
        self.assert_error("a.json in the zip is too large")

    def test_duplicate_member_is_reported(self):
        data = unencrypted_zip([(WORKOUT_DIR + "/a.json", b"[]"), (WORKOUT_DIR + "/b.json", b"[]")])
        self.write_zip(data.replace(b"b.json", b"a.json"))
        self.assert_error("a.json more than once")

    def test_input_that_is_not_a_health_export_is_explained(self):
        self.assert_error("input not found: .*x.zip")
        self.write_zip(b"not a zip")
        self.assert_error("damaged or incomplete zip")
        self.write_zip(unencrypted_zip([("HUAWEI_ID/account.json", b"[]")]))
        self.assert_error("use the HUAWEI_HEALTH_... one")
        empty_folder = os.path.join(self.tmp, "empty")
        os.mkdir(empty_folder)
        code, err = run("summary", empty_folder)
        self.assertEqual(code, 1)
        self.assertIn("use the HUAWEI_HEALTH_... one", err)
        code, err = run("summary", os.path.abspath(__file__))
        self.assertEqual(code, 1)
        self.assertIn("is neither a folder nor a zip file", err)


if __name__ == "__main__":
    unittest.main()
