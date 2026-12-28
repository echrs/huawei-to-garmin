import contextlib
import io
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from unittest import mock

from tests.helpers import (
    PASSWORD,
    STEPS_DIR,
    WORKOUT_DIR,
    export_files,
    h2g,
    read_tree,
    write_aes_zip,
    write_export_folder,
)


def run(*argv):
    """Run the CLI quietly; return its exit code and stderr."""
    err = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        code = h2g.main(list(argv))
    return code, err.getvalue()


class AesTest(unittest.TestCase):
    # FIPS-197 appendix C: one block of plaintext under 128, 192 and 256-bit keys.
    PLAIN = bytes.fromhex("00112233445566778899aabbccddeeff")
    VECTORS = [
        (16, "69c4e0d86a7b0430d8cdb78070b4c55a"),
        (24, "dda97ca4864cdfe06eaf70a0ec0d7191"),
        (32, "8ea2b7ca516745bfeafc49904b496089"),
    ]

    def test_fips197(self):
        # aes_ctr_keystream encrypts the counter as a little-endian block, so
        # pick the counter whose block is the plaintext.
        counter = int.from_bytes(self.PLAIN, "little")
        for keylen, expected in self.VECTORS:
            with self.subTest(bits=keylen * 8):
                key = bytes(range(keylen))
                self.assertEqual(h2g.aes_ctr_keystream(key, 1, counter).hex(), expected)


class ZipTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.zip = os.path.join(self.tmp, "x.zip")
        self.folder = write_export_folder(os.path.join(self.tmp, "export"))

    def run_with_password(self, *argv, password=PASSWORD):
        pwfile = os.path.join(self.tmp, "pw.txt")
        with open(pwfile, "w", encoding="utf-8") as fh:
            fh.write(password + "\n")
        return run(*argv, "--password-file", pwfile)

    def output(self, src, fmt="fit", password=PASSWORD):
        """{path: contents} of everything the all command writes for src."""
        out = tempfile.mkdtemp(dir=self.tmp)
        code, err = self.run_with_password("all", src, "-o", out, "--format", fmt, password=password)
        self.assertEqual(code, 0, err)
        return read_tree(out)

    def assert_error(self, message, password=PASSWORD):
        """Check that the zip is refused with this message; return stderr."""
        code, err = self.run_with_password("summary", self.zip, password=password)
        self.assertEqual(code, 1)
        self.assertRegex(err, "^error: .*" + message)
        return err

    def test_zip_and_folder_give_the_same_output(self):
        for fmt in ("fit", "tcx"):
            expected = self.output(self.folder, fmt)
            self.assertEqual(len([name for name in expected if name.endswith(".csv")]), 2)
            with self.subTest(fmt=fmt, src="export one level down"):
                self.assertEqual(self.output(self.tmp, fmt), expected)
            for ae, strength, deflate in [(1, 1, True), (2, 3, True), (2, 2, False)]:
                with self.subTest(fmt=fmt, ae=ae, strength=strength, deflate=deflate):
                    write_aes_zip(self.zip, export_files(), ae=ae, strength=strength, deflate=deflate)
                    self.assertEqual(self.output(self.zip, fmt), expected)

    @unittest.skipUnless(os.path.exists("/usr/bin/7z"), "needs /usr/bin/7z")
    def test_7z_made_zip(self):
        subprocess.run(["/usr/bin/7z", "a", "-tzip", "-mem=AES256", "-pseven zip", self.zip,
                        WORKOUT_DIR, STEPS_DIR], cwd=self.folder, check=True,
                       stdout=subprocess.DEVNULL)
        self.assertEqual(self.output(self.zip, password="seven zip"), self.output(self.folder))

    def test_password_from_the_environment(self):
        write_aes_zip(self.zip, export_files())
        # If the variable were ignored, fail instead of waiting for someone to type.
        prompt = mock.patch("getpass.getpass", side_effect=EOFError)
        prompt.start()
        self.addCleanup(prompt.stop)
        with mock.patch.dict(os.environ, HUAWEI_ZIP_PASSWORD=PASSWORD):
            self.assertEqual(run("summary", self.zip)[0], 0)
        with mock.patch.dict(os.environ, HUAWEI_ZIP_PASSWORD="other"):
            code, err = run("summary", self.zip)
        self.assertEqual(code, 1)
        self.assertIn("wrong password", err)

    def test_wrong_password(self):
        write_aes_zip(self.zip, export_files())
        err = self.assert_error("wrong password", password="not the password")
        self.assertNotIn("not the password", err)

    def test_tampered_byte(self):
        write_aes_zip(self.zip, export_files(), tamper_at=40)
        self.assert_error("integrity check")

    def test_wrong_crc(self):
        write_aes_zip(self.zip, export_files(), ae=1, bad_crc=True)
        self.assert_error("failed its CRC check")

    def test_unsupported_method_is_not_a_password_error(self):
        with zipfile.ZipFile(self.zip, "w") as zf:
            zf.writestr(WORKOUT_DIR + "/a.json", "[]")
        with open(self.zip, "r+b") as fh:  # set the method to 97 (WavPack) in both headers
            data = bytearray(fh.read())
            data[8:10] = (97).to_bytes(2, "little")
            cd = data.index(b"PK\x01\x02")
            data[cd + 10:cd + 12] = (97).to_bytes(2, "little")
            fh.seek(0)
            fh.write(data)
        self.assertNotIn("password", self.assert_error("unsupported compression method"))

    def test_truncated_zip(self):
        write_aes_zip(self.zip, export_files())
        with open(self.zip, "r+b") as fh:
            fh.truncate(os.path.getsize(self.zip) // 2)
        self.assert_error("damaged or incomplete zip")

    def test_duplicate_member_is_reported(self):
        write_aes_zip(self.zip, export_files() + export_files()[:1])
        self.assert_error("motion path detail data0.json more than once")


if __name__ == "__main__":
    unittest.main()
