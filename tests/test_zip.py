import contextlib
import io
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile

from tests.helpers import (PASSWORD, export_files, h2g, read_tree, write_aes_zip,
                           write_export_folder)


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
        self.pwfile = os.path.join(self.tmp, "pw.txt")
        with open(self.pwfile, "w", encoding="utf-8") as fh:
            fh.write(PASSWORD + "\n")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def open(self, path, password=PASSWORD):
        return h2g.ZipExport(path, lambda: password.encode("utf-8"))

    def test_ae1_and_ae2_decrypt(self):
        for ae, strength, deflate in [(1, 1, True), (2, 3, True), (2, 2, False)]:
            with self.subTest(ae=ae, strength=strength, deflate=deflate):
                path = write_aes_zip(os.path.join(self.tmp, "x.zip"), export_files(),
                                     ae=ae, strength=strength, deflate=deflate)
                self.assertEqual(self.open(path).data, dict(export_files()))

    def test_wrong_password(self):
        path = write_aes_zip(os.path.join(self.tmp, "x.zip"), export_files())
        with self.assertRaisesRegex(h2g.ExportError, "wrong password") as cm:
            self.open(path, "not the password")
        self.assertNotIn("not the password", str(cm.exception))

    def test_tampered_byte(self):
        path = write_aes_zip(os.path.join(self.tmp, "x.zip"), export_files(), tamper_at=40)
        with self.assertRaisesRegex(h2g.ExportError, "integrity check"):
            self.open(path)

    def test_unsupported_method_is_not_a_password_error(self):
        path = os.path.join(self.tmp, "x.zip")
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr(h2g.WORKOUT_DIR + "/a.json", "[]")
        with open(path, "r+b") as fh:  # set the method to 97 (WavPack) in both headers
            data = bytearray(fh.read())
            data[8:10] = (97).to_bytes(2, "little")
            cd = data.index(b"PK\x01\x02")
            data[cd + 10:cd + 12] = (97).to_bytes(2, "little")
            fh.seek(0)
            fh.write(data)
        with self.assertRaisesRegex(h2g.ExportError, "unsupported compression method"):
            self.open(path)

    def test_truncated_zip(self):
        path = write_aes_zip(os.path.join(self.tmp, "x.zip"), export_files())
        with open(path, "r+b") as fh:
            fh.truncate(os.path.getsize(path) // 2)
        code, err = run("summary", path, "--password-file", self.pwfile)
        self.assertEqual(code, 1)
        self.assertIn("damaged or incomplete zip", err)

    def test_zip_and_folder_give_the_same_output(self):
        folder = write_export_folder(os.path.join(self.tmp, "export"))
        path = write_aes_zip(os.path.join(self.tmp, "export.zip"), export_files())
        outputs = []
        for fmt in ("fit", "tcx"):
            for src in (folder, path, self.tmp):  # self.tmp: export one level down
                out = os.path.join(self.tmp, "out%d" % len(outputs))
                code, _ = run("all", src, "-o", out, "--format", fmt,
                              "--password-file", self.pwfile)
                self.assertEqual(code, 0)
                outputs.append(read_tree(out))
            self.assertTrue(outputs[-1])
            self.assertEqual(outputs[-3], outputs[-2])
            self.assertEqual(outputs[-3], outputs[-1])

    @unittest.skipUnless(os.path.exists("/usr/bin/7z"), "needs /usr/bin/7z")
    def test_7z_made_zip(self):
        folder = write_export_folder(os.path.join(self.tmp, "export"))
        path = os.path.join(self.tmp, "7z.zip")
        subprocess.run(["/usr/bin/7z", "a", "-tzip", "-mem=AES256", "-pseven zip", path,
                        h2g.WORKOUT_DIR, h2g.STEPS_DIR], cwd=folder, check=True,
                       stdout=subprocess.DEVNULL)
        self.assertEqual(self.open(path, "seven zip").data, dict(export_files()))


if __name__ == "__main__":
    unittest.main()
