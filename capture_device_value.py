#!/usr/bin/env python3
"""Read the device value for the save hash off a connected phone.

Android's ``Settings.Secure.ANDROID_ID`` is
``HmacSHA256(<per-user secret>, <length-prefixed signing certs>)`` truncated to
its first 64 bits and rendered as 16 lowercase hex digits. The package name is
not an input, so every app signed with the same certificate on the same device
and user reads the same value.

That is what this script exploits. ``tools/deviceid-reader.apk`` is an 8 KB app
signed with ``tools/sf2mod.keystore``; install it and it reports the ANDROID_ID
that any app signed with that keystore sees, including a Shadow Fight 2 whose
APKs have been re-signed with it by ``resign_install.py``.

The value belongs to the signing key, not to the app, so the order does not
matter: read it before or after re-signing the game. It does not work for a
Play Store install, whose ANDROID_ID is derived from Nekki's certificate and
lives only inside the system's settings database.

On Android 7 and older ANDROID_ID is a single device-wide value, so the read is
a plain ``adb shell settings get secure android_id`` and no re-signing is
needed at all.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

from hash_users_xml import (
  DEFAULT_APP_ID,
  DEFAULT_SALT_SUFFIX,
  build_salt,
  compute_users_hash,
)

REPO_ROOT = Path(__file__).resolve().parent
READER_APK = REPO_ROOT / "tools" / "deviceid-reader.apk"
READER_PACKAGE = "dev.sf2mod.deviceid"
READER_ACTIVITY = f"{READER_PACKAGE}/.ReaderActivity"
READER_LOG_TAG = "SF2MOD_DEVICE_ID"
SCOPED_ANDROID_ID_SDK = 26  # Android 8.0, where ANDROID_ID became per signing key.
ANDROID_ID_RE = re.compile(r"^[0-9a-f]{16}$")


def run(command: list[str], *, check: bool = True, quiet: bool = False, quiet_cmd: bool = False) -> str:
  """Run a command, echoing it and its output.

  ``quiet`` suppresses the output only, for the reads that return the
  device value itself, which stays out of the terminal and out of scrollback.
  ``quiet_cmd`` suppresses the command echo as well.
  """
  if not quiet_cmd:
    print("+", " ".join(command))
  result = subprocess.run(command, check=check, text=True, capture_output=True)
  if result.stdout and not quiet:
    print(result.stdout.rstrip())
  if result.returncode != 0 and result.stderr:
    print(result.stderr.rstrip(), file=sys.stderr)
  return result.stdout.strip()


def check_adb_available() -> None:
  if shutil.which("adb") is None:
    print(
      "adb not found in PATH. Install Android platform-tools:\n"
      "  Windows: winget install Google.PlatformTools\n"
      "  macOS:   brew install android-platform-tools\n"
      "  Linux:   sudo apt install adb",
      file=sys.stderr,
    )
    sys.exit(1)
  devices = [
    line.split("\t")[0]
    for line in subprocess.run(["adb", "devices"], check=True, text=True, capture_output=True).stdout.splitlines()[1:]
    if line.strip().endswith("\tdevice")
  ]
  if not devices:
    print("No device in state 'device'. Plug the phone in and accept the USB debugging prompt.", file=sys.stderr)
    sys.exit(1)
  serial = os.environ.get("ANDROID_SERIAL")
  if len(devices) > 1:
    if serial and serial in devices:
      return
    print(
      f"More than one device attached ({', '.join(devices)}). Detach the others or set ANDROID_SERIAL.",
      file=sys.stderr,
    )
    sys.exit(1)


def device_sdk() -> int:
  raw = run(["adb", "shell", "getprop", "ro.build.version.sdk"])
  try:
    return int(raw)
  except ValueError:
    print(f"Could not read the device API level (got {raw!r}).", file=sys.stderr)
    sys.exit(1)


def confirm(prompt: str, *, assume_yes: bool) -> bool:
  if assume_yes:
    print(f"{prompt} [auto-yes]")
    return True
  return input(f"{prompt} [y/N] ").strip().lower() in {"y", "yes"}


def read_via_settings_provider(*, quiet_cmd: bool = False) -> str:
  return run(["adb", "shell", "settings", "get", "secure", "android_id"], quiet=True, quiet_cmd=quiet_cmd)


def read_via_reader_apk(*, assume_yes: bool, keep_reader: bool) -> str:
  apk = READER_APK.resolve()
  if not apk.exists():
    print(f"{READER_APK} is missing. Rebuild it with tools/deviceid-reader/build.sh.", file=sys.stderr)
    sys.exit(1)
  if not confirm(f"Install {READER_APK} ({apk.stat().st_size} bytes) on the device?", assume_yes=assume_yes):
    print("Aborted before installing anything.")
    sys.exit(1)

  run(["adb", "install", "-r", str(apk)])
  run(["adb", "logcat", "-c"], check=False)
  run(["adb", "shell", "am", "start", "-n", READER_ACTIVITY])

  value = ""
  for _ in range(10):
    time.sleep(0.5)
    value = run(
      ["adb", "shell", "cat", f"/sdcard/Android/data/{READER_PACKAGE}/files/android_id.txt"],
      check=False,
      quiet=True,
    )
    if ANDROID_ID_RE.match(value):
      break
    logged = run(["adb", "logcat", "-d", "-s", f"{READER_LOG_TAG}:I"], check=False, quiet=True)
    match = re.search(r"ANDROID_ID=([0-9a-f]+)", logged)
    if match:
      value = match.group(1)
      break

  if not keep_reader:
    run(["adb", "uninstall", READER_PACKAGE], check=False)
  return value


def verify_against_phone_hash(device_value: str, saves_dir: Path) -> bool | None:
  """Recompute a pulled save's hash and compare it with the pulled .hash file.

  Returns True/False when both files exist, and None when there is nothing to
  check against. A pulled pair only proves the device value when the pair was
  written by an install signed with tools/sf2mod.keystore.
  """
  xml_path = saves_dir / "users.xml"
  hash_path = saves_dir / "users.xml.hash"
  if not xml_path.exists() or not hash_path.exists():
    return None

  salt = build_salt(
    full_salt=None,
    device_value=device_value,
    app_id=os.environ.get("USER_XML_HASH_APP_ID", DEFAULT_APP_ID),
    salt_suffix=os.environ.get("USER_XML_HASH_SALT_SUFFIX", DEFAULT_SALT_SUFFIX),
  )
  computed = compute_users_hash(xml_path, salt, raw_file=False)
  on_phone = hash_path.read_text(encoding="ascii", errors="ignore").strip().upper()
  print(f"Recomputed {xml_path}: {computed}")
  print(f"Pulled     {hash_path}: {on_phone}")
  return computed == on_phone


def write_env(device_value: str, env_path: Path) -> None:
  line = f"USER_XML_HASH_DEVICE_VALUE={device_value}\n"
  if env_path.exists():
    text = env_path.read_text(encoding="utf-8")
    if "USER_XML_HASH_DEVICE_VALUE=" in text:
      text = re.sub(r"(?m)^USER_XML_HASH_DEVICE_VALUE=.*$", line.rstrip(), text)
    else:
      text = text.rstrip("\n") + "\n" + line
    env_path.write_text(text, encoding="utf-8")
  else:
    env_path.write_text(line, encoding="utf-8")
  print(f"Wrote USER_XML_HASH_DEVICE_VALUE to {env_path}")


def capture_device_value(*, assume_yes: bool = False, keep_reader: bool = False) -> tuple[str, int]:
  """Read the device value (`and_<16 hex>`) and SDK level from the connected device."""
  check_adb_available()
  sdk = device_sdk()

  if sdk < SCOPED_ANDROID_ID_SDK:
    print(f"API level {sdk}: ANDROID_ID is device-wide, reading it directly.")
    android_id = read_via_settings_provider()
  else:
    print(f"API level {sdk}: ANDROID_ID is scoped per signing key, reading it via the reader APK.")
    android_id = read_via_reader_apk(assume_yes=assume_yes, keep_reader=keep_reader)

  if not ANDROID_ID_RE.match(android_id):
    print("Did not get a valid ANDROID_ID.", file=sys.stderr)
    sys.exit(1)

  return f"and_{android_id}", sdk


def main() -> int:
  load_dotenv()

  parser = argparse.ArgumentParser(description="Read the save-hash device value from a connected phone.")
  parser.add_argument(
    "--write-env", type=Path, nargs="?", const=Path(".env"), help="Write the value to .env (default path: .env)."
  )
  parser.add_argument(
    "--keep-reader", action="store_true", help="Leave the reader APK installed instead of uninstalling it."
  )
  parser.add_argument(
    "--saves-dir",
    type=Path,
    default=Path(".local/saves"),
    help="Where to look for a pulled save pair to verify against.",
  )
  parser.add_argument("--yes", action="store_true", help="Do not prompt before installing the reader APK.")
  args = parser.parse_args()

  device_value, _ = capture_device_value(assume_yes=args.yes, keep_reader=args.keep_reader)
  print("Device value captured (16 hex digits, not printed here).")

  verdict = verify_against_phone_hash(device_value, args.saves_dir.resolve())
  if verdict is True:
    print("Match: this device value reproduces the hash the game wrote.")
  elif verdict is False:
    print(
      "Mismatch. Expected if the pulled save was written by an install signed with a\n"
      "different key (a Play Store copy, or an older re-sign). Re-sign the game with\n"
      "tools/sf2mod.keystore via resign_install.py, let it write a save, pull again, re-run."
    )
  else:
    print(f"No {args.saves_dir}/users.xml + users.xml.hash pair to verify against; run pull_users_xml.py first.")

  if args.write_env:
    write_env(device_value, args.write_env.resolve())
  else:
    print("Re-run with --write-env to store it in .env.")
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
