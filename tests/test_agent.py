import hashlib
import tempfile
from pathlib import Path
import unittest

from configure import install
from offline_cpp_agent import corecode as cc, coresearch as search


class TestAgent(unittest.TestCase):
    def test_integrity(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "stub.gguf"
            source.write_bytes(b"GGUF" + bytes(range(10)))
            with self.assertRaises(ValueError):
                install(source, "0"*64, runtime=root)
            self.assertFalse((root / "qwen.gguf").exists())
            expected = hashlib.sha256(source.read_bytes()).hexdigest()
            self.assertEqual(install(source, expected, runtime=root), expected)
            with self.assertRaises(FileExistsError):
                install(source, runtime=root)

    def test_forbidden_expression(self):
        with self.assertRaises(ValueError):
            cc.Program({**cc.BASE, "file": "abs(stem)"})

    def test_regression(self):
        self.assertFalse(search.improves(dict(good=[1], passed=1, total=3),
                                         dict(good=[2,3], passed=2, total=3)))

    def test_activation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            result = search.run(root, notify=lambda _: None)
            self.assertTrue(result["eligible"])
            self.assertEqual(cc.snapshot(root)[1], "builtin")
            key = search.activate(root, result["id"])
            self.assertEqual(cc.snapshot(root)[1], key)
            self.assertEqual(search.rollback(root), "builtin")
            (cc.folder(root, key) / "history.json").write_text("[]", encoding="utf8")
            with self.assertRaises(ValueError):
                search.activate(root, key)


if __name__ == "__main__":
    unittest.main()
