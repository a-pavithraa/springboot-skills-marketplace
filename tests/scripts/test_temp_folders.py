"""Tests for temp_folders.py, which removes the folders the script tests make.

Run from the repository root:
    python3 -m unittest discover -s tests/scripts -v
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
LEAVES_FOLDERS = """
import os, stat, subprocess, sys, tempfile
sys.path.insert(0, sys.argv[1])
import temp_folders
kept = os.path.join(tempfile.mkdtemp(), "read-only")
open(kept, "w").close()
os.chmod(kept, stat.S_IREAD)
subprocess.run([sys.executable, "-c", "import tempfile; tempfile.mkdtemp()"], check=True)
"""


class TempFoldersTests(unittest.TestCase):

    def test_a_process_leaves_nothing_behind_not_even_read_only_files_or_its_childrens_folders(self):
        with tempfile.TemporaryDirectory() as folder:
            subprocess.run([sys.executable, "-c", LEAVES_FOLDERS, str(HERE)], check=True,
                           env={**os.environ, "TMPDIR": folder, "TEMP": folder, "TMP": folder})
            self.assertEqual([], os.listdir(folder))

    def test_every_test_file_that_calls_mkdtemp_imports_it(self):
        forgot = [path.name for path in HERE.glob("test_*.py") if path != Path(__file__).resolve()
                  and "mkdtemp(" in (text := path.read_text(encoding="utf-8")) and "import temp_folders" not in text]
        self.assertEqual([], forgot)
