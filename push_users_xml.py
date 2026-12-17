#!/usr/bin/env python3
"""Hash and push a local Shadow Fight 2 users.xml to a connected phone."""

from __future__ import annotations

import argparse
import os
import subprocess
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from capture_device_value import check_adb_available
from hash_users_xml import (
  DEFAULT_APP_ID,
  DEFAULT_SALT_SUFFIX,
  build_salt,
  compute_users_hash,
)
from pull_users_xml import adb_path, adb_userdata_dir

DEFAULT_PACKAGE = "com.nekki.shadowfight"
ADB_SHELL_UID = "2000"


def run(command: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
  print("+", " ".join(command))
  return subprocess.run(command, check=check, text=True)


def require_game_created_save_dir(package: str) -> None:
  result = subprocess.run(
    ["adb", "shell", "stat", "-c", "%u", adb_userdata_dir(package)],
    check=False,
    text=True,
    capture_output=True,
  )
  # Android 16 denies the game access when adb shell created this directory.
  if result.returncode != 0 or result.stdout.strip() == ADB_SHELL_UID:
    raise SystemExit("Launch the game and wait for it to create its first save before pushing files.")


def new_snapshot_dir(backup_dir: Path) -> Path:
  snapshot_dir = (backup_dir / datetime.now().strftime("%Y%m%d-%H%M%S%f")).resolve()
  snapshot_dir.mkdir(parents=True)
  return snapshot_dir


def default_hash_path(xml_path: Path) -> Path:
  if xml_path.name == "users.xml":
    return xml_path.with_name("users.xml.hash")
  if xml_path.name == "users_backup.xml":
    return xml_path.with_name("users_backup.xml.hash")
  return xml_path.with_name(xml_path.name + ".hash")


def write_hash(xml_path: Path, salt: str | None) -> Path:
  hash_path = default_hash_path(xml_path)
  digest = compute_users_hash(xml_path, salt, raw_file=False)
  hash_path.write_text(digest, encoding="ascii")
  print(f"Wrote {hash_path}")
  print(f"Hash for {xml_path.name}: {digest}")
  return hash_path


def push_pair(
  package: str,
  xml_path: Path,
  hash_path: Path,
  *,
  backup_xml_path: Path | None,
  backup_hash_path: Path | None,
) -> None:
  run(["adb", "shell", "am", "force-stop", package])
  run(["adb", "push", str(xml_path), adb_path(package, "users.xml")])
  run(["adb", "push", str(hash_path), adb_path(package, "users.xml.hash")])

  if backup_xml_path is not None and backup_hash_path is not None:
    run(["adb", "push", str(backup_xml_path), adb_path(package, "users_backup.xml")])
    run(["adb", "push", str(backup_hash_path), adb_path(package, "users_backup.xml.hash")])


def restore_backup(package: str, backup: Path) -> int:
  check_adb_available()
  backup = backup.resolve()
  required = ["users.xml", "users.xml.hash"]
  optional_backup = ["users_backup.xml", "users_backup.xml.hash"]
  missing = [name for name in required if not (backup / name).exists()]
  if missing:
    raise SystemExit(f"Backup {backup} is missing: {', '.join(missing)}")

  to_push = list(required)
  if all((backup / name).exists() for name in optional_backup):
    to_push.extend(optional_backup)

  require_game_created_save_dir(package)
  print(
    "Pushing raw backup bytes to the phone. This skips hash recomputation "
    "and assumes the backup directory contents are trusted."
  )
  run(["adb", "shell", "am", "force-stop", package])
  for filename in to_push:
    run(["adb", "push", str(backup / filename), adb_path(package, filename)])

  print("Restored backup. Launch the app manually.")
  return 0


def push_save(
  xml_path: Path,
  *,
  package: str = DEFAULT_PACKAGE,
  full_salt: str | None = None,
  device_value: str | None = None,
  app_id: str | None = None,
  salt_suffix: str | None = None,
  backup_dir: Path = Path(".local/backups"),
  no_pre_push_snapshot: bool = False,
  no_backup_slot: bool = False,
  mirror_main_to_backup: bool = False,
) -> Path | None:
  """Hash and push ``xml_path`` to the connected device; returns snapshot dir if taken."""
  check_adb_available()
  xml_path = xml_path.resolve()
  if not xml_path.exists():
    raise SystemExit(f"XML file does not exist: {xml_path}")

  salt = build_salt(
    full_salt=full_salt if full_salt is not None else os.environ.get("USER_XML_HASH_SALT"),
    device_value=device_value if device_value is not None else os.environ.get("USER_XML_HASH_DEVICE_VALUE"),
    app_id=app_id if app_id is not None else os.environ.get("USER_XML_HASH_APP_ID", DEFAULT_APP_ID),
    salt_suffix=salt_suffix
    if salt_suffix is not None
    else os.environ.get("USER_XML_HASH_SALT_SUFFIX", DEFAULT_SALT_SUFFIX),
  )
  if salt is None:
    raise SystemExit(
      "No device value available. Run `uv run sf2mod setup` (or set "
      "USER_XML_HASH_DEVICE_VALUE in .env, or pass --device-value / --salt)."
    )
  require_game_created_save_dir(package)
  hash_path = write_hash(xml_path, salt)

  backup_xml_path = None
  backup_hash_path = None
  if not no_backup_slot:
    candidate_backup_xml = xml_path.with_name("users_backup.xml")
    if mirror_main_to_backup or not candidate_backup_xml.exists():
      backup_xml_path = xml_path
      backup_hash_path = hash_path
      print(f"Backup slot will mirror {xml_path.name} (same content, same hash {hash_path.read_text().strip()})")
    else:
      backup_xml_path = candidate_backup_xml.resolve()
      backup_hash_path = write_hash(backup_xml_path, salt)

  snapshot_dir: Path | None = None
  if not no_pre_push_snapshot:
    snapshot_dir = new_snapshot_dir(backup_dir)
    pulled_any = False
    for name in ("users.xml", "users.xml.hash", "users_backup.xml", "users_backup.xml.hash"):
      res = run(["adb", "pull", adb_path(package, name), str(snapshot_dir / name)], check=False)
      if res.returncode == 0:
        pulled_any = True
    if pulled_any:
      print(f"Phone-side backup saved under {snapshot_dir}")
    else:
      snapshot_dir.rmdir()
      snapshot_dir = None

  push_pair(
    package,
    xml_path,
    hash_path,
    backup_xml_path=backup_xml_path,
    backup_hash_path=backup_hash_path,
  )
  return snapshot_dir


def main() -> int:
  load_dotenv()

  parser = argparse.ArgumentParser(
    description=(
      "Compute users.xml.hash for a local users.xml and push both files to Shadow Fight 2's main and backup save slots."
    )
  )
  parser.add_argument("xml", nargs="?", type=Path, default=Path(".local/saves/users.xml"))
  parser.add_argument("--package", default=DEFAULT_PACKAGE)
  salt_group = parser.add_argument_group("salt")
  salt_group.add_argument(
    "--salt",
    dest="full_salt",
    default=os.environ.get("USER_XML_HASH_SALT"),
    help=(
      "Full second-stage salt. Overrides --device-value, --app-id, and "
      "--salt-suffix. Also read from USER_XML_HASH_SALT."
    ),
  )
  salt_group.add_argument(
    "--device-value",
    default=os.environ.get("USER_XML_HASH_DEVICE_VALUE"),
    help=(
      "Device value of the game install: `and_` plus its "
      "Settings.Secure.ANDROID_ID. Required unless --salt or "
      "USER_XML_HASH_SALT is set. Also read from USER_XML_HASH_DEVICE_VALUE."
    ),
  )
  salt_group.add_argument(
    "--app-id",
    default=os.environ.get("USER_XML_HASH_APP_ID", DEFAULT_APP_ID),
    help=(f"Unity Application.identifier value. Defaults to {DEFAULT_APP_ID}; also read from USER_XML_HASH_APP_ID."),
  )
  salt_group.add_argument(
    "--salt-suffix",
    default=os.environ.get("USER_XML_HASH_SALT_SUFFIX", DEFAULT_SALT_SUFFIX),
    help=(
      "Decoded constant appended after the app id. Defaults to "
      f"{DEFAULT_SALT_SUFFIX!r}; also read from USER_XML_HASH_SALT_SUFFIX."
    ),
  )
  parser.add_argument("--backup-dir", type=Path, default=Path(".local/backups"))
  parser.add_argument("--restore", type=Path, help="Restore a backup directory created by this script.")
  parser.add_argument(
    "--no-pre-push-snapshot",
    action="store_true",
    help="Skip pulling the current phone-side save pair before pushing.",
  )
  parser.add_argument(
    "--no-backup-slot",
    action="store_true",
    help="Push only users.xml/users.xml.hash, not users_backup.*.",
  )
  parser.add_argument(
    "--mirror-main-to-backup",
    action="store_true",
    help="Push users.xml to the backup slot too, ignoring local users_backup.xml.",
  )
  args = parser.parse_args()

  if args.restore is not None:
    return restore_backup(args.package, args.restore)

  push_save(
    args.xml,
    package=args.package,
    full_salt=args.full_salt,
    device_value=args.device_value,
    app_id=args.app_id,
    salt_suffix=args.salt_suffix,
    backup_dir=args.backup_dir,
    no_pre_push_snapshot=args.no_pre_push_snapshot,
    no_backup_slot=args.no_backup_slot,
    mirror_main_to_backup=args.mirror_main_to_backup,
  )

  print("Done. Launch the app manually.")
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
