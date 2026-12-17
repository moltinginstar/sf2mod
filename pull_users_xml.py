#!/usr/bin/env python3
"""Pull Shadow Fight 2 save files from a connected Android device."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import load_dotenv

from capture_device_value import check_adb_available

DEFAULT_PACKAGE = "com.nekki.shadowfight"
SAVE_FILES = [
  "users.xml",
  "users.xml.hash",
  "users_backup.xml",
  "users_backup.xml.hash",
]


def adb_userdata_dir(package: str) -> str:
  return f"/sdcard/Android/data/{package}/files/userdata"


def adb_path(package: str, filename: str) -> str:
  return f"{adb_userdata_dir(package)}/{filename}"


def pull_save(package: str, out_dir: Path, *, required: bool = True) -> list[str]:
  """Pull Shadow Fight 2 save files into ``out_dir`` and return filenames pulled."""
  check_adb_available()

  out_dir = out_dir.resolve()
  out_dir.mkdir(parents=True, exist_ok=True)

  # A save the game has only just created has no backup pair yet, so a missing
  # backup file is normal. Other ADB errors must stop setup before uninstall.
  pulled: list[str] = []
  with TemporaryDirectory(dir=out_dir) as staging:
    for filename in SAVE_FILES:
      remote_path = adb_path(package, filename)
      command = ["adb", "pull", remote_path, str(Path(staging) / filename)]
      print("+", " ".join(command))
      result = subprocess.run(command, check=False, text=True, stderr=subprocess.PIPE)
      missing_errors = (
        f"remote object '{remote_path}' does not exist",
        f"failed to stat remote object '{remote_path}': No such file or directory",
      )
      if result.returncode == 0:
        pulled.append(filename)
      elif any(error in result.stderr for error in missing_errors):
        print(f"Skipped {filename}: not present on the device.")
      else:
        reason = result.stderr.strip() or f"ADB exited with code {result.returncode}"
        raise SystemExit(f"Could not pull {filename}: {reason}")

    if required and "users.xml" not in pulled:
      sys.exit("Could not pull users.xml. Launch the game once so it writes a save, then retry.")

    existing = [name for name in pulled if (out_dir / name).exists()]
    if existing:
      print(f"Warning: overwriting local files: {', '.join(existing)}")
    for filename in pulled:
      (Path(staging) / filename).replace(out_dir / filename)

  return pulled


def main() -> int:
  load_dotenv()

  parser = argparse.ArgumentParser(description="Pull Shadow Fight 2 users.xml save files for manual editing.")
  parser.add_argument("--package", default=DEFAULT_PACKAGE)
  parser.add_argument("--out-dir", type=Path, default=Path(".local/saves"))
  args = parser.parse_args()

  out_dir = args.out_dir.resolve()
  pulled = pull_save(args.package, out_dir, required=True)
  print(f"Pulled save files into {out_dir}: {', '.join(pulled)}")
  print("Edit users.xml, then run: uv run push_users_xml.py")
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
