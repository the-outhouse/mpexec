"""The PyPI wheel and sdist hold the library and nothing else.

Builds both with `python -m build --no-isolation` (needs `build` and
`hatchling` from requirements.txt; skipped without them) and checks their file
lists, so a new file in the repo can't ship by accident.
"""
import glob
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
LIB = os.path.join(ROOT, "src", "lib", "mpexec")

try:
    import build  # noqa: F401
    import hatchling  # noqa: F401
    HAVE_BUILD = True
except ImportError:
    HAVE_BUILD = False


def version():
    with open(os.path.join(LIB, "__init__.py")) as f:
        return re.search(r'^__version__ = "([^"]+)"', f.read(), re.M).group(1)


def modules():
    return sorted(n for n in os.listdir(LIB) if n.endswith(".py"))


@unittest.skipUnless(HAVE_BUILD, "needs build and hatchling (requirements.txt)")
class PackageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        subprocess.run(
            [sys.executable, "-m", "build", "--no-isolation", "--outdir", cls.tmp.name, ROOT],
            check=True, capture_output=True,
        )
        cls.version = version()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def only(self, pattern):
        found = glob.glob(os.path.join(self.tmp.name, pattern))
        self.assertEqual(len(found), 1, found)
        return found[0]

    def test_wheel_holds_only_the_package(self):
        whl = self.only("mpexec-%s-py3-none-any.whl" % self.version)
        with zipfile.ZipFile(whl) as z:
            names = sorted(z.namelist())
        info = "mpexec-%s.dist-info/" % self.version
        expected = sorted(
            ["mpexec/" + m for m in modules()]
            + [info + n for n in ("METADATA", "WHEEL", "RECORD", "licenses/LICENSE")]
        )
        self.assertEqual(names, expected)

    def test_sdist_holds_only_the_package_readme_and_licence(self):
        sdist = self.only("mpexec-%s.tar.gz" % self.version)
        top = "mpexec-%s/" % self.version
        with tarfile.open(sdist) as t:
            names = sorted(m.name[len(top):] for m in t.getmembers() if m.isfile())
        expected = sorted(
            ["src/lib/mpexec/" + m for m in modules()]
            # hatchling always adds .gitignore, so a build from the sdist
            # ignores what the repo does
            + ["README.md", "LICENSE", "pyproject.toml", "PKG-INFO", ".gitignore"]
        )
        self.assertEqual(names, expected)

    def test_version_matches_the_package(self):
        whl = self.only("mpexec-*.whl")
        with zipfile.ZipFile(whl) as z:
            meta = z.read("mpexec-%s.dist-info/METADATA" % self.version).decode()
        self.assertIn("\nVersion: %s\n" % self.version, meta)
        import mpexec
        self.assertEqual(mpexec.__version__, self.version)


if __name__ == "__main__":
    unittest.main()
