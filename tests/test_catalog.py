"""Run from the hub root with python -m unittest discover -s tests."""

import unittest
from unittest.mock import patch

import install


class DirectoryLayoutTests(unittest.TestCase):
    def test_registered_directories(self):
        catalog = install.load_catalog()
        paths = [install.ROOT / spec["path"] for spec in catalog.values()]
        self.assertEqual(len({str(p).casefold() for p in paths}), len(paths))
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(path.parent, install.ROOT / "MCP")
                self.assertTrue((path / "pyproject.toml").is_file())

    def test_reject_shared_or_nested_directories(self):
        spec = {"repo": "example/repo", "revision": "a" * 40}
        first = "MCP/Example-MCP"
        for other, error in (
            (first, "share"),
            (first.replace("Example", "EXAMPLE"), "share"),
            (first + "/Other-MCP", "Invalid bundled directory"),
        ):
            catalog = {
                "one": dict(spec, path=first),
                "two": dict(spec, path=other),
            }
            with (
                self.subTest(path=other),
                patch.object(install.tomllib, "load", return_value=catalog),
                self.assertRaisesRegex(ValueError, error),
            ):
                install.load_catalog()


if __name__ == "__main__":
    unittest.main()
