#!/usr/bin/env python3
"""Re-sign the installed Shadow Fight 2 APKs with tools/sf2mod.keystore.

Why this exists: the save hash needs the game install's ANDROID_ID, which
Android derives from the app's signing certificate and a per-user secret that
only the system can read. A Play Store install's value is therefore not
obtainable and not computable from outside the app. Re-signing the same,
unmodified APKs with a keystore you hold moves the install onto a certificate
whose ANDROID_ID you *can* read with capture_device_value.py, from any other
app signed with that keystore.

Nothing here is decompiled or patched. The APK bytes are unchanged apart from
alignment and the signature blocks, so this does not depend on the game version
and needs no Android SDK or Java.

Destructive: installing a differently signed copy requires uninstalling the
current one, and uninstalling deletes /sdcard/Android/data/<package>/, save
included. This script refuses to run until it sees a pulled save locally
(unless --allow-no-save is passed for a brand-new install).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

from apk_sign import align_and_sign_apk
from capture_device_value import check_adb_available

REPO_ROOT = Path(__file__).resolve().parent
DEFAULT_PACKAGE = "com.nekki.shadowfight"
KEYSTORE = REPO_ROOT / "tools" / "sf2mod.keystore"
KEYSTORE_PASS = "sf2mod"


def run(command: list[str], *, check: bool = True, quiet: bool = False) -> str:
  if not quiet:
    print("+", " ".join(command))
  result = subprocess.run(command, check=check, text=True, capture_output=True)
  if result.stdout and not quiet:
    print(result.stdout.rstrip())
  if result.returncode != 0 and result.stderr:
    print(result.stderr.rstrip(), file=sys.stderr)
  return result.stdout.strip()


def confirm(prompt: str, *, assume_yes: bool) -> None:
  if assume_yes:
    print(f"{prompt} [auto-yes]")
    return
  if input(f"{prompt} [y/N] ").strip().lower() not in {"y", "yes"}:
    print("Aborted.")
    sys.exit(1)


def installed_apk_paths(package: str) -> list[str]:
  out = run(["adb", "shell", "pm", "path", package])
  paths = [line.split("package:", 1)[1].strip() for line in out.splitlines() if line.startswith("package:")]
  if not paths:
    print(f"{package} does not appear to be installed.", file=sys.stderr)
    sys.exit(1)
  return paths


def require_local_save(saves_dir: Path) -> None:
  xml_path = saves_dir / "users.xml"
  if not xml_path.exists():
    print(
      f"{xml_path} is missing. Uninstalling the game deletes the phone-side save, so\n"
      "run `uv run pull_users_xml.py` first and confirm the files are there\n"
      "(or pass --allow-no-save if this is a brand-new install with no progress).",
      file=sys.stderr,
    )
    sys.exit(1)
  print(f"Found a local save at {xml_path}.")


def resign_installed_package(
  *,
  package: str = DEFAULT_PACKAGE,
  work_dir: Path = Path(".local/apk"),
  saves_dir: Path = Path(".local/saves"),
  assume_yes: bool = False,
  prepare_only: bool = False,
  allow_no_save: bool = False,
) -> list[Path]:
  """Pull, align, v2-sign, and optionally reinstall ``package`` with tools/sf2mod.keystore."""
  check_adb_available()
  if not KEYSTORE.exists():
    print(f"{KEYSTORE} is missing. It defines the ANDROID_ID, so use the one committed to the repo.", file=sys.stderr)
    sys.exit(1)

  if not allow_no_save:
    require_local_save(saves_dir.resolve())

  stock_dir = (work_dir / "stock").resolve()
  signed_dir = (work_dir / "signed").resolve()
  stock_dir.mkdir(parents=True, exist_ok=True)
  signed_dir.mkdir(parents=True, exist_ok=True)

  signed: list[Path] = []
  for remote in installed_apk_paths(package):
    name = Path(remote).name
    local = stock_dir / name
    run(["adb", "pull", remote, str(local)])
    out = signed_dir / name
    print(f"+ align and v2-sign {local.name} -> {out}")
    align_and_sign_apk(local, out, KEYSTORE, password=KEYSTORE_PASS)
    signed.append(out)

  print(f"Re-signed {len(signed)} APK(s) into {signed_dir}")
  if prepare_only:
    print("Stopping before touching the install (--prepare-only).")
    return signed

  confirm_replacement(package, assume_yes=assume_yes)
  run(["adb", "uninstall", package])
  install_signed(signed)
  return signed


def confirm_replacement(package: str, *, assume_yes: bool) -> None:
  print(
    "\nNext step uninstalls the current copy of the game. That deletes\n"
    f"/sdcard/Android/data/{package}/, including the phone-side save, and it also\n"
    "means the install stops being the Play Store build: online features and\n"
    "in-app purchases will not work, and a modified client is against the game's\n"
    "terms of service."
  )
  confirm(f"Uninstall {package} and install the re-signed copy?", assume_yes=assume_yes)


def install_signed(signed: list[Path]) -> None:
  if len(signed) == 1:
    run(["adb", "install", "--no-incremental", str(signed[0])])
  else:
    run(["adb", "install-multiple", "--no-incremental", *[str(p) for p in signed]])


def main() -> int:
  load_dotenv()

  parser = argparse.ArgumentParser(description="Re-sign and reinstall the game's own APKs with a keystore you hold.")
  parser.add_argument("--package", default=DEFAULT_PACKAGE)
  parser.add_argument("--work-dir", type=Path, default=Path(".local/apk"))
  parser.add_argument("--saves-dir", type=Path, default=Path(".local/saves"))
  parser.add_argument("--yes", action="store_true", help="Do not prompt before uninstalling and installing.")
  parser.add_argument(
    "--prepare-only", action="store_true", help="Pull and re-sign the APKs, then stop without touching the install."
  )
  parser.add_argument(
    "--allow-no-save", action="store_true", help="Proceed without a pulled local save (brand-new install)."
  )
  args = parser.parse_args()

  resign_installed_package(
    package=args.package,
    work_dir=args.work_dir,
    saves_dir=args.saves_dir,
    assume_yes=args.yes,
    prepare_only=args.prepare_only,
    allow_no_save=args.allow_no_save,
  )

  if not args.prepare_only:
    print(
      "\nInstalled. Now:\n"
      "  1. uv run capture_device_value.py --write-env\n"
      "  2. Launch the game once so it writes a save with the new ANDROID_ID.\n"
      "  3. uv run pull_users_xml.py && uv run capture_device_value.py   (hash should match)\n"
      "  4. Edit .local/saves/users.xml, then uv run push_users_xml.py\n"
    )
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
