#!/usr/bin/env python3
"""Re-sign the installed Shadow Fight 2 APKs with tools/sf2mod.keystore.

Why this exists: the save hash needs the game install's ANDROID_ID, which
Android derives from the app's signing certificate and a per-user secret that
only the system can read. A Play Store install's value is therefore not
obtainable and not computable from outside the app. Re-signing the same,
unmodified APKs with a keystore you hold moves the install onto a certificate
whose ANDROID_ID you *can* read with capture_device_value.py, from any other
app signed with the same keystore.

Nothing here is decompiled or patched. The APK bytes are unchanged apart from
the signature blocks, so this does not depend on the game version.

Destructive: installing a differently signed copy requires uninstalling the
current one, and uninstalling deletes /sdcard/Android/data/<package>/, save
included. This script refuses to run until it sees a pulled save locally.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

from capture_device_value import check_adb_available

DEFAULT_PACKAGE = "com.nekki.shadowfight"
KEYSTORE = Path("tools/sf2mod.keystore")
KEYSTORE_PASS = "sf2mod"
KEYSTORE_ALIAS = "sf2mod"


def run(command: list[str], *, check: bool = True, quiet: bool = False) -> str:
  if not quiet:
    print("+", " ".join(command))
  result = subprocess.run(command, check=check, text=True, capture_output=True)
  if result.stdout and not quiet:
    print(result.stdout.rstrip())
  if result.returncode != 0 and result.stderr:
    print(result.stderr.rstrip(), file=sys.stderr)
  return result.stdout.strip()


def find_build_tools() -> Path:
  """Locate an Android build-tools directory holding zipalign and apksigner."""
  for tool in ("apksigner", "zipalign"):
    found = shutil.which(tool)
    if found:
      return Path(found).parent

  sdk_candidates = [
    os.environ.get("ANDROID_HOME"),
    os.environ.get("ANDROID_SDK_ROOT"),
    str(Path.home() / "Library/Android/sdk"),
    str(Path.home() / "Android/Sdk"),
  ]
  for sdk in filter(None, sdk_candidates):
    build_tools = Path(sdk) / "build-tools"
    if build_tools.is_dir():
      versions = sorted((d for d in build_tools.iterdir() if d.is_dir()), key=lambda d: d.name)
      for version in reversed(versions):
        if (version / "apksigner").exists() and (version / "zipalign").exists():
          return version

  print(
    "Could not find Android build-tools (needs zipalign and apksigner).\n"
    "Install them via Android Studio's SDK Manager or `sdkmanager 'build-tools;36.0.0'`,\n"
    "or set ANDROID_HOME.",
    file=sys.stderr,
  )
  sys.exit(1)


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
      "run `uv run pull_users_xml.py` first and confirm the files are there.",
      file=sys.stderr,
    )
    sys.exit(1)
  print(f"Found a local save at {xml_path}.")


def main() -> int:
  load_dotenv()

  parser = argparse.ArgumentParser(description="Re-sign and reinstall the game's own APKs with a keystore you hold.")
  parser.add_argument("--package", default=DEFAULT_PACKAGE)
  parser.add_argument("--work-dir", type=Path, default=Path(".local/apk"))
  parser.add_argument("--saves-dir", type=Path, default=Path(".local/saves"))
  parser.add_argument("--yes", action="store_true", help="Do not prompt before uninstalling and installing.")
  parser.add_argument("--prepare-only", action="store_true", help="Pull and re-sign the APKs, then stop without touching the install.")
  args = parser.parse_args()

  check_adb_available()
  if not KEYSTORE.exists():
    print(f"{KEYSTORE} is missing. It defines the ANDROID_ID, so use the one committed to the repo.", file=sys.stderr)
    return 1

  build_tools = find_build_tools()
  require_local_save(args.saves_dir.resolve())

  stock_dir = (args.work_dir / "stock").resolve()
  signed_dir = (args.work_dir / "signed").resolve()
  stock_dir.mkdir(parents=True, exist_ok=True)
  signed_dir.mkdir(parents=True, exist_ok=True)

  signed: list[Path] = []
  for remote in installed_apk_paths(args.package):
    name = Path(remote).name
    local = stock_dir / name
    run(["adb", "pull", remote, str(local)])
    aligned = signed_dir / f"aligned-{name}"
    out = signed_dir / name
    run([str(build_tools / "zipalign"), "-f", "-p", "4", str(local), str(aligned)])
    run(
      [
        str(build_tools / "apksigner"),
        "sign",
        "--ks",
        str(KEYSTORE.resolve()),
        "--ks-pass",
        f"pass:{KEYSTORE_PASS}",
        "--key-pass",
        f"pass:{KEYSTORE_PASS}",
        "--ks-key-alias",
        KEYSTORE_ALIAS,
        "--v4-signing-enabled",
        "false",
        "--out",
        str(out),
        str(aligned),
      ]
    )
    aligned.unlink(missing_ok=True)
    signed.append(out)

  print(f"Re-signed {len(signed)} APK(s) into {signed_dir}")
  if args.prepare_only:
    print("Stopping before touching the install (--prepare-only).")
    return 0

  print(
    "\nNext step uninstalls the current copy of the game. That deletes\n"
    f"/sdcard/Android/data/{args.package}/, including the phone-side save, and it also\n"
    "means the install stops being the Play Store build: a modified client is against\n"
    "the game's terms of service."
  )
  confirm(f"Uninstall {args.package} and install the re-signed copy?", assume_yes=args.yes)

  run(["adb", "uninstall", args.package])
  if len(signed) == 1:
    run(["adb", "install", "--no-incremental", str(signed[0])])
  else:
    run(["adb", "install-multiple", "--no-incremental", *[str(p) for p in signed]])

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
