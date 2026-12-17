#!/usr/bin/env python3
"""Unified CLI for Shadow Fight 2 save editing and APK re-signing."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import load_dotenv

from apk_catalog import EQUIPPABLE_SLOTS, find_local_base_apk, load_catalog
from apk_sign import apk_signed_by_keystore
from capture_device_value import (
  ANDROID_ID_RE,
  SCOPED_ANDROID_ID_SDK,
  capture_device_value,
  check_adb_available,
  device_sdk,
  read_via_settings_provider,
  verify_against_phone_hash,
  write_env,
)
from hash_users_xml import DEFAULT_APP_ID, DEFAULT_SALT_SUFFIX, build_salt
from pull_users_xml import DEFAULT_PACKAGE, SAVE_FILES, adb_path, pull_save
from push_users_xml import new_snapshot_dir, push_save, require_game_created_save_dir, restore_backup, write_hash
from resign_install import (
  KEYSTORE,
  KEYSTORE_PASS,
  confirm_replacement,
  install_signed,
  installed_apk_paths,
  resign_installed_package,
  run,
)
from save_editor import (
  DEFAULT_MAX_COINS,
  DEFAULT_MAX_GEMS,
  DEFAULT_MAX_ORBS,
  DEFAULT_MAX_SET,
  apply_max_save_file,
  inspect_save_file,
  patch_users_xml_file,
)

REPO_ROOT = Path(__file__).resolve().parent


def ensure_catalog(
  *,
  apk_path: Path | None = None,
  work_dir: Path = Path(".local/apk"),
  package: str = DEFAULT_PACKAGE,
  allow_adb_pull: bool = True,
  force_refresh: bool = False,
) -> dict[str, object]:
  """Load the APK catalog from local base.apk, pulling base.apk via ADB if needed."""
  try:
    return load_catalog(apk_path, work_dir=work_dir, force_refresh=force_refresh)
  except FileNotFoundError:
    if apk_path is not None or not allow_adb_pull:
      raise

  check_adb_available()
  stock_dir = (work_dir / "stock").resolve()
  stock_dir.mkdir(parents=True, exist_ok=True)
  remote_paths = installed_apk_paths(package)
  remote_base = next((p for p in remote_paths if Path(p).name == "base.apk"), remote_paths[0])
  local_base = stock_dir / "base.apk"
  run(["adb", "pull", remote_base, str(local_base)])
  return load_catalog(local_base, work_dir=work_dir, force_refresh=force_refresh)


def _list_backups(backup_dir: Path) -> list[dict[str, object]]:
  root = backup_dir.resolve()
  if not root.is_dir():
    return []
  entries: list[dict[str, object]] = []
  for child in sorted(root.iterdir(), reverse=True):
    if child.is_dir() and (child / "users.xml").is_file() and (child / "users.xml.hash").is_file():
      files = sorted(p.name for p in child.iterdir() if p.is_file())
      entries.append({"name": child.name, "path": str(child), "files": files})
  return entries


def _parse_enchant_arg(raw: str) -> tuple[str, str]:
  if "=" not in raw:
    raise SystemExit(f"Invalid --enchant value {raw!r}. Use SLOT=ENCHANTMENT (e.g. Weapon=Bleeding or all=Tempest).")
  target, perk = raw.split("=", 1)
  if not target.strip() or not perk.strip():
    raise SystemExit(f"Invalid --enchant value {raw!r}. Use SLOT=ENCHANTMENT.")
  return target.strip(), perk.strip()


def wait_for_initial_save(package: str) -> None:
  result = subprocess.run(
    [
      "adb",
      "shell",
      "cmd",
      "package",
      "resolve-activity",
      "--brief",
      "-a",
      "android.intent.action.MAIN",
      "-c",
      "android.intent.category.LAUNCHER",
      package,
    ],
    check=False,
    text=True,
    capture_output=True,
  )
  component = result.stdout.strip().rpartition("\n")[2]
  if component.startswith(f"{package}/"):
    subprocess.run(["adb", "shell", "am", "start", "-n", component], check=False)
  print("Open the game if needed and dismiss any startup prompts so it can create a save.", flush=True)
  for _ in range(120):
    result = subprocess.run(
      ["adb", "shell", "test", "-f", adb_path(package, "users.xml.hash")],
      check=False,
      text=True,
      capture_output=True,
    )
    if result.returncode == 0:
      return
    if result.stderr.strip():
      raise SystemExit(f"Could not check for the initial save: {result.stderr.strip()}")
    time.sleep(1)
  raise SystemExit("The game hasn't written a save yet. Finish startup, then rerun `uv run sf2mod setup`.")


def _file_sha256(path: Path) -> str:
  digest = hashlib.sha256()
  with path.open("rb") as stream:
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
      digest.update(chunk)
  return digest.hexdigest()


def _device_fingerprint() -> str:
  """Return a stable SHA-256 fingerprint of the connected device's shell ANDROID_ID.

  Omits ADB transport serial so wireless ADB reconnects and emulator port
  changes still resume on the same device without leaking the raw ID.
  """
  identity = read_via_settings_provider(quiet_cmd=True)
  if not ANDROID_ID_RE.fullmatch(identity):
    raise SystemExit("Cannot identify the connected device safely.")
  return hashlib.sha256(identity.encode("ascii")).hexdigest()


def _installed_apk_digests(package: str) -> list[str]:
  packages = run(["adb", "shell", "pm", "list", "packages", package], quiet=True)
  if f"package:{package}" not in packages.splitlines():
    if any(not line.startswith("package:") for line in packages.splitlines()):
      raise SystemExit("Could not establish whether the game is installed.")
    return []
  digests: list[str] = []
  for remote_apk in installed_apk_paths(package):
    output = run(["adb", "shell", "sha256sum", remote_apk], quiet=True)
    if not re.match(r"^[0-9a-f]{64}\s", output):
      raise SystemExit("Cannot hash the installed APKs on the device.")
    digests.append(output[:64])
  return sorted(digests)


def _save_journal(journal_path: Path, state: dict[str, object], phase: str) -> None:
  state["phase"] = phase
  pending = journal_path.with_suffix(".tmp")
  with pending.open("w", encoding="utf-8") as stream:
    json.dump(state, stream, indent=2)
    stream.flush()
    os.fsync(stream.fileno())
  pending.replace(journal_path)


def _pull_file_digests(package: str, directory: Path) -> dict[str, str]:
  return {name: _file_sha256(directory / name) for name in pull_save(package, directory, required=False)}


def _write_durable_backup(saves_dir: Path, backup_dir: Path, filenames: list[str] | dict[str, str]) -> Path:
  backup_path = new_snapshot_dir(backup_dir)
  for filename in filenames:
    with (saves_dir / filename).open("rb") as source, (backup_path / filename).open("xb") as dest:
      shutil.copyfileobj(source, dest)
      dest.flush()
      os.fsync(dest.fileno())
  return backup_path


def _is_valid_device_value(value: str | None) -> bool:
  return bool(value and value.startswith("and_") and ANDROID_ID_RE.fullmatch(value[4:]))


def _stock_already_signed(
  stock_dir: Path, prepared: list[Path], stock_digests: list[str], signed_digests: dict[str, str]
) -> bool:
  if stock_digests == sorted(signed_digests.values()):
    return True
  if not KEYSTORE.exists():
    return False
  return all(apk_signed_by_keystore(stock_dir / apk.name, KEYSTORE, password=KEYSTORE_PASS) for apk in prepared)


def _abort_with_journal_hint(message: str, journal_path: Path) -> None:
  raise SystemExit(
    f"{message}\n"
    f"Pending setup journal kept at {journal_path}. "
    "Fix the issue and rerun, or pass `uv run sf2mod setup --reset` to discard the pending journal "
    "(backups under .local/backups/ are never deleted)."
  )


def _restore_setup(journal_path: Path, state: dict[str, object], device_value: str, working: Path) -> None:
  package = str(state["package"])
  backup_dir = Path(str(state["backup"]))
  original_files: dict[str, str] = state["files"]  # type: ignore[assignment]
  initial_files: dict[str, str] = state["initial"]  # type: ignore[assignment]

  salt = build_salt(
    full_salt=None,
    device_value=device_value,
    app_id=os.environ.get("USER_XML_HASH_APP_ID", DEFAULT_APP_ID),
    salt_suffix=os.environ.get("USER_XML_HASH_SALT_SUFFIX", DEFAULT_SALT_SUFFIX),
  )
  for slot_xml in ("users.xml", "users_backup.xml"):
    staged_xml = working / slot_xml
    source_name = slot_xml if slot_xml in original_files else "users.xml"
    shutil.copyfile(backup_dir / source_name, staged_xml)
    write_hash(staged_xml, salt)

  desired = {filename: _file_sha256(working / filename) for filename in SAVE_FILES}
  if state["phase"] == "verify":
    state["desired"] = desired
    _save_journal(journal_path, state, "restore")
  elif desired != state.get("desired"):
    _abort_with_journal_hint("Restore inputs changed (original backup or hash settings).", journal_path)

  # Each rename publishes one complete file, so even if ADB drops mid-restore
  # only a prefix of SAVE_FILES can have landed.
  current = _pull_file_digests(package, working / "current")
  expected = initial_files.copy()
  resume_index = 0 if current == expected else None
  for index, filename in enumerate(SAVE_FILES, 1):
    expected[filename] = desired[filename]
    if current == expected:
      resume_index = index
  if resume_index is None:
    _abort_with_journal_hint("The device save changed outside setup. Refusing to overwrite it.", journal_path)

  require_game_created_save_dir(package)
  for filename in SAVE_FILES[resume_index:]:
    remote = adb_path(package, filename)
    staged_remote = remote + ".sf2mod"
    run(["adb", "push", str(working / filename), staged_remote])
    run(["adb", "shell", "mv", staged_remote, remote])

  if _pull_file_digests(package, working / "result") != desired:
    raise SystemExit("Restore readback failed. Reconnect and rerun `uv run sf2mod setup`.")


def _finish_setup(args: argparse.Namespace, journal_path: Path, state: dict[str, object], device_value: str) -> None:
  package = args.package
  original_files: dict[str, str] = state["files"]  # type: ignore[assignment]
  signed_map: dict[str, str] = state["signed"]  # type: ignore[assignment]
  stock_digests: list[str] = state["stock"]  # type: ignore[assignment]
  expected_target = str(state["target"])

  if original_files:
    backup_dir = Path(str(state["backup"]))
    for filename, expected_digest in original_files.items():
      backup_file = backup_dir / filename
      if not backup_file.is_file() or _file_sha256(backup_file) != expected_digest:
        _abort_with_journal_hint(f"Original backup file {backup_file} is missing or changed.", journal_path)

  installed = _installed_apk_digests(package)
  expected_signed = sorted(signed_map.values())
  if installed != expected_signed:
    if state["phase"] not in ("replace", "install"):
      _abort_with_journal_hint("The verified game installation changed unexpectedly.", journal_path)

    signed_paths = [journal_path.parent / "signed" / name for name in signed_map]
    for apk_path in signed_paths:
      if not apk_path.is_file() or _file_sha256(apk_path) != signed_map[apk_path.name]:
        _abort_with_journal_hint(f"Prepared APK {apk_path} is missing or changed.", journal_path)

    if installed:
      if state["phase"] != "replace" or installed != stock_digests:
        _abort_with_journal_hint(
          "Installed APKs do not match the original stock APKs. Refusing to uninstall.", journal_path
        )
      run(["adb", "shell", "am", "force-stop", package])
      with TemporaryDirectory() as tmp:
        if _pull_file_digests(package, Path(tmp)) != original_files:
          _abort_with_journal_hint(
            "The original save changed on the device since backup. Refusing to uninstall.", journal_path
          )
      if _device_fingerprint() != expected_target:
        _abort_with_journal_hint("Connected device changed before uninstall.", journal_path)
      run(["adb", "uninstall", package])

    _save_journal(journal_path, state, "install")
    if _device_fingerprint() != expected_target:
      _abort_with_journal_hint("Connected device changed before installation.", journal_path)
    install_signed(signed_paths)
    if _installed_apk_digests(package) != expected_signed:
      raise SystemExit("The installed APKs do not match the prepared signed APKs.")

  if state["phase"] in ("replace", "install"):
    _save_journal(journal_path, state, "verify")

  with TemporaryDirectory() as tmp:
    working = Path(tmp)
    if state["phase"] == "verify":
      wait_for_initial_save(package)
    run(["adb", "shell", "am", "force-stop", package])
    if state["phase"] == "verify":
      initial_dir = working / "initial"
      state["initial"] = _pull_file_digests(package, initial_dir)
      if verify_against_phone_hash(device_value, initial_dir) is not True:
        raise SystemExit("The game-written save did not verify. Stopping before restoration.")
    if state["restore"]:
      if _device_fingerprint() != expected_target:
        _abort_with_journal_hint("Connected device changed before restoring progress.", journal_path)
      _restore_setup(journal_path, state, device_value, working)


def cmd_setup(args: argparse.Namespace) -> int:
  try:
    return _setup(args)
  except subprocess.CalledProcessError as error:
    raise SystemExit("ADB command failed. Check the device connection and rerun the same setup command.") from error


def _setup(args: argparse.Namespace) -> int:
  journal_path = args.work_dir.resolve() / "setup.json"
  if args.reset and journal_path.exists():
    journal_path.unlink()
    print(f"Cleared pending setup journal at {journal_path} (backups under {args.backup_dir} were kept).")

  check_adb_available()
  sdk = device_sdk()
  saves_dir = args.saves_dir.resolve()
  env_path = args.env_path.resolve()

  state: dict[str, object] | None = None
  target: str | None = _device_fingerprint() if sdk >= SCOPED_ANDROID_ID_SDK else None
  if journal_path.exists():
    try:
      state = json.loads(journal_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
      _abort_with_journal_hint("Setup journal is unreadable.", journal_path)
    assert state is not None
    if state.get("package") != args.package or target is None or state.get("target") != target:
      _abort_with_journal_hint(
        "Pending setup belongs to another device or package. Reconnect the original device.",
        journal_path,
      )
    if state.get("phase") not in ("replace", "install", "verify", "restore"):
      _abort_with_journal_hint("Unknown setup phase in journal.", journal_path)
    print(f"Resuming setup ({state['phase']}).")

  # Fast path: when no setup is pending and .env already holds a device value
  # that verifies against the current save, avoid reinstalling the reader APK.
  files: dict[str, str] | None = None
  env_value = os.environ.get("USER_XML_HASH_DEVICE_VALUE", "").strip()
  if state is None and _is_valid_device_value(env_value):
    files = _pull_file_digests(args.package, saves_dir)
    if files and not {"users.xml", "users.xml.hash"}.issubset(files):
      raise SystemExit(f"Incomplete main save pair. Review the files pulled to {saves_dir}.")
    if files and verify_against_phone_hash(env_value, saves_dir) is True:
      print("Ready. Save hash verified.")
      return 0

  device_value, _ = capture_device_value(assume_yes=args.yes)
  ready = False
  if state is None:
    if files is None:
      files = _pull_file_digests(args.package, saves_dir)
      if files and not {"users.xml", "users.xml.hash"}.issubset(files):
        raise SystemExit(f"Incomplete main save pair. Review the files pulled to {saves_dir}.")

    verdict = verify_against_phone_hash(device_value, saves_dir) if files else None
    ready = verdict is True

    if sdk < SCOPED_ANDROID_ID_SDK:
      print(f"API level {sdk} (< 26): skipping re-signing.")
      if verdict is False:
        raise SystemExit(
          f"Save hash did not match this device's ANDROID_ID. Check the files pulled to {saves_dir} before editing."
        )
    elif not ready:
      prepared = resign_installed_package(
        package=args.package,
        work_dir=args.work_dir,
        saves_dir=saves_dir,
        assume_yes=args.yes,
        allow_no_save=not files,
        prepare_only=True,
      )
      stock_dir = journal_path.parent / "stock"
      stock_digests = sorted(_file_sha256(stock_dir / apk.name) for apk in prepared)
      signed_digests = {apk.name: _file_sha256(apk) for apk in prepared}
      already_signed = _stock_already_signed(stock_dir, prepared, stock_digests, signed_digests)

      if already_signed and files:
        raise SystemExit("Already signed with this key, but the save failed verification. Refusing to uninstall.")

      if not already_signed:
        confirm_replacement(args.package, assume_yes=args.yes)

      restore = bool(files) and (
        args.yes or input("Restore this progress after replacement? [Y/n] ").strip().lower() in ("", "y", "yes")
      )
      backup_path: Path | None = None
      if files:
        backup_path = _write_durable_backup(saves_dir, args.backup_dir, files)
        print(f"Backed up existing save to {backup_path}")

      state = {
        "package": args.package,
        "target": target,
        "files": files,
        "backup": str(backup_path) if backup_path else None,
        "restore": restore,
        "signed": signed_digests,
        "stock": stock_digests,
      }
      _save_journal(journal_path, state, "replace")

  if state is not None:
    _finish_setup(args, journal_path, state, device_value)
    ready = True

  write_env(device_value, env_path)
  os.environ["USER_XML_HASH_DEVICE_VALUE"] = device_value
  if state is not None and journal_path.exists():
    journal_path.unlink()

  if ready:
    print("Ready. Save hash verified.")
  else:
    print("Device value saved. Launch the game and run `uv run sf2mod verify` before editing.")
  return 0


def cmd_max(args: argparse.Namespace) -> int:
  if args.file is not None:
    target_xml = args.file.resolve()
    if not target_xml.exists():
      raise SystemExit(f"XML file does not exist: {target_xml}")
  else:
    saves_dir = args.saves_dir.resolve()
    if not args.no_pull:
      pull_save(args.package, saves_dir, required=True)
    target_xml = saves_dir / "users.xml"
    if not target_xml.exists():
      raise SystemExit(f"Local save not found at {target_xml}. Drop --no-pull or run `uv run sf2mod pull`.")

  catalog = ensure_catalog(
    apk_path=args.apk,
    work_dir=args.work_dir,
    package=args.package,
    allow_adb_pull=args.file is None and not args.no_pull,
  )
  changes = apply_max_save_file(
    target_xml,
    catalog,
    coins=args.coins,
    gems=args.gems,
    orbs=args.orbs,
    equip_set=args.set,
  )
  print(f"Synthesized maxed save in {target_xml}: {', '.join(changes)}")

  if args.no_push:
    print("Skipped pushing (--no-push).")
    return 0

  push_save(
    target_xml,
    package=args.package,
    full_salt=args.salt,
    device_value=args.device_value,
    backup_dir=args.backup_dir,
    no_pre_push_snapshot=args.no_pre_push_snapshot,
    mirror_main_to_backup=True,
  )
  print("Pushed maxed save (level 52, coins, gems, all gear, Titan unlocked). Launch the game manually.")
  return 0


def cmd_edit(args: argparse.Namespace) -> int:
  green = args.green_orbs if args.green_orbs is not None else args.orbs
  red = args.red_orbs if args.red_orbs is not None else args.orbs
  purple = args.purple_orbs if args.purple_orbs is not None else args.orbs
  eclipse_val = None if args.eclipse is None else (args.eclipse == "on")
  enchant_pairs = [_parse_enchant_arg(raw) for raw in (args.enchant or [])]
  unlimited_val = True if args.unlimited_energy else None

  has_edit = any(
    [
      args.coins is not None,
      args.raw_money is not None,
      args.gems is not None,
      args.level is not None,
      green is not None,
      red is not None,
      purple is not None,
      unlimited_val is not None,
      eclipse_val is not None,
      bool(args.add_item),
      bool(args.remove_item),
      bool(args.add_set),
      bool(args.equip),
      bool(args.unequip),
      bool(args.upgrade_equipped),
      bool(enchant_pairs),
    ]
  )
  if not has_edit:
    raise SystemExit(
      "Nothing to edit. Pass at least one of --coins, --raw-money, --gems, --level, --orbs, "
      "--unlimited-energy, --eclipse, --add-item, --remove-item, --add-set, --equip, --unequip, "
      "--upgrade-equipped, or --enchant."
    )

  if args.file is not None:
    xml_path = args.file.resolve()
    if not xml_path.exists():
      raise SystemExit(f"XML file does not exist: {xml_path}")
  else:
    saves_dir = args.saves_dir.resolve()
    if not args.no_pull:
      pull_save(args.package, saves_dir, required=True)
    xml_path = saves_dir / "users.xml"
    if not xml_path.exists():
      raise SystemExit(f"Local save not found at {xml_path}. Drop --no-pull or run `uv run sf2mod pull`.")

  needs_catalog = bool(
    args.add_set or args.equip or enchant_pairs or args.add_item or args.remove_item or args.level is not None
  )
  catalog: dict[str, object] | None = None
  if needs_catalog:
    try:
      catalog = ensure_catalog(
        apk_path=args.apk,
        work_dir=args.work_dir,
        package=args.package,
        allow_adb_pull=args.file is None and not args.no_pull,
      )
    except (FileNotFoundError, SystemExit):
      if args.add_set or args.equip or enchant_pairs:
        raise

  try:
    changes = patch_users_xml_file(
      xml_path,
      coins=args.coins,
      raw_money=args.raw_money,
      gems=args.gems,
      level=args.level,
      green_orbs=green,
      red_orbs=red,
      purple_orbs=purple,
      unlimited_energy=unlimited_val,
      eclipse_mode=eclipse_val,
      add_items=args.add_item,
      remove_items=args.remove_item,
      add_sets=args.add_set,
      equip_items=args.equip,
      unequip_slots=args.unequip,
      upgrade_equipped=args.upgrade_equipped,
      enchantments=enchant_pairs,
      catalog=catalog,
    )
  except ValueError as error:
    raise SystemExit(str(error)) from error

  print(f"Patched {xml_path}: {', '.join(changes)}")

  if args.no_push:
    print("Skipped pushing (--no-push).")
    return 0

  push_save(
    xml_path,
    package=args.package,
    full_salt=args.salt,
    device_value=args.device_value,
    backup_dir=args.backup_dir,
    no_pre_push_snapshot=args.no_pre_push_snapshot,
    mirror_main_to_backup=True,
  )
  print("Done. Launch the game manually.")
  return 0


def cmd_status(args: argparse.Namespace) -> int:
  saves_dir = args.saves_dir.resolve()
  xml_path = args.file.resolve() if args.file is not None else (saves_dir / "users.xml")

  adb_connected = False
  if args.file is None and not args.no_pull:
    try:
      pull_save(args.package, saves_dir, required=False)
      adb_connected = True
    except SystemExit:
      adb_connected = False

  catalog: dict[str, object] | None = None
  try:
    catalog = load_catalog(args.apk, work_dir=args.work_dir)
  except FileNotFoundError:
    catalog = None

  device_value = os.environ.get("USER_XML_HASH_DEVICE_VALUE", "").strip()
  env_configured = _is_valid_device_value(device_value)
  verified: bool | None = None
  if env_configured and xml_path.parent.is_dir() and xml_path.name == "users.xml":
    verified = verify_against_phone_hash(device_value, xml_path.parent)

  save_summary = inspect_save_file(xml_path, catalog=catalog) if xml_path.is_file() else None
  backups = _list_backups(args.backup_dir)
  journal_exists = (args.work_dir.resolve() / "setup.json").is_file()

  payload = {
    "adb_connected": adb_connected,
    "env_configured": env_configured,
    "hash_verified": verified,
    "pending_setup": journal_exists,
    "catalog_loaded": catalog is not None,
    "catalog_apk": str(find_local_base_apk(args.work_dir)) if find_local_base_apk(args.work_dir) else None,
    "save_path": str(xml_path) if xml_path.is_file() else None,
    "save": save_summary,
    "backups": backups,
  }

  if args.json:
    print(json.dumps(payload, indent=2))
    return 0

  print(f"Device value (.env): {'configured' if env_configured else 'missing'}")
  if verified is True:
    print("Save hash:           Match (Ready)")
  elif verified is False:
    print("Save hash:           Mismatch (run `uv run sf2mod setup`)")
  else:
    print("Save hash:           Not verified")
  if journal_exists:
    print(f"Pending setup:       Yes ({args.work_dir.resolve() / 'setup.json'})")
  if catalog is not None:
    print(
      f"APK catalog:         {len(catalog['items'])} items, {len(catalog['sets'])} sets, "
      f"{len(catalog['enchantments'])} enchantments"
    )
  else:
    print("APK catalog:         Not loaded (no local base.apk)")

  if save_summary is not None:
    orbs = save_summary["orbs"]
    print(f"\nSave ({xml_path}):")
    print(f"  Level:             {save_summary['level']} (XP {save_summary['experience']:,})")
    print(f"  Coins:             {save_summary['coins']:,} (DenominationDigits={save_summary['denomination_digits']})")
    print(f"  Gems:              {save_summary['gems']:,}")
    print(f"  Orbs (G/R/P):      {orbs['green']:,} / {orbs['red']:,} / {orbs['purple']:,}")
    print(f"  Unlimited Energy:  {'On' if save_summary['unlimited_energy'] else 'Off'}")
    print(
      f"  Eclipse Mode:      {'On' if save_summary['eclipse_mode'] else 'Off'} (Zone: {save_summary['current_zone']})"
    )
    print(f"  Owned items:       {save_summary['owned_count']}")
    print("  Loadout:")
    for slot in EQUIPPABLE_SLOTS:
      entry = save_summary["loadout"][slot]
      ench_names = ", ".join(
        f"{e['name']} ({e['aspect']})" if e["aspect"] is not None else f"{e['name']} (Mythical)"
        for e in entry["enchantments"]
      )
      ench_suffix = f" [{ench_names}]" if ench_names else ""
      print(f"    {slot:7s}: {entry['name']} ({entry['id']}, upg {entry['upgrade_level']}){ench_suffix}")
  else:
    print(f"\nSave:                Not found at {xml_path}")

  print(f"\nBackups:             {len(backups)} in {args.backup_dir}")
  for b in backups[:5]:
    print(f"  {b['name']} ({len(b['files'])} files)")
  return 0


def cmd_catalog(args: argparse.Namespace) -> int:
  catalog = ensure_catalog(
    apk_path=args.apk,
    work_dir=args.work_dir,
    package=args.package,
    force_refresh=args.refresh,
  )
  query = (args.search or "").strip().lower()

  if args.sets:
    sets = [s for s in catalog["sets"] if not query or query in s["id"].lower() or query in s["name"].lower()]
    if args.json:
      print(json.dumps(sets, indent=2))
      return 0
    for s in sets:
      print(f"{s['id']:22s}  {s['name']:24s}  perk={s['combo_perk_name']} ({len(s['items'])} pieces)")
    return 0

  if args.enchantments:
    slot_filter = args.slot.capitalize() if args.slot else None
    enchs = [
      e
      for e in catalog["enchantments"]
      if (not slot_filter or slot_filter in e["slots"])
      and (not query or query in e["id"].lower() or query in e["name"].lower())
    ]
    if args.json:
      print(json.dumps(enchs, indent=2))
      return 0
    for e in enchs:
      slots = ",".join(e["slots"])
      print(f"[{e['tier']:7s}] {e['name']:24s}  {e['id']:44s}  slots={slots}")
    return 0

  slot_filter = args.slot.capitalize() if args.slot else None
  items = [
    i
    for i in catalog["items"]
    if (not slot_filter or i["slot"] == slot_filter)
    and (args.include_hidden or not i["hidden"])
    and (not query or query in i["id"].lower() or query in i["name"].lower())
  ]
  if args.json:
    print(json.dumps(items, indent=2))
    return 0
  for i in items:
    set_tag = f"  [{i['set_id']}]" if i["set_id"] else ""
    print(f"[{i['slot']:6s}] L{i['level']:<2d}  {i['name']:30s}  {i['id']}{set_tag}")
  print(f"\nShowing {len(items)} item(s).")
  return 0


def cmd_ui(args: argparse.Namespace) -> int:
  from web_ui import serve_ui

  return serve_ui(
    host=args.host,
    port=args.port,
    package=args.package,
    saves_dir=args.saves_dir,
    work_dir=args.work_dir,
    backup_dir=args.backup_dir,
    apk_path=args.apk,
    file_path=args.file,
    open_browser=not args.no_open,
  )


def cmd_verify(args: argparse.Namespace) -> int:
  saves_dir = args.saves_dir.resolve()
  if not args.no_pull:
    pulled = pull_save(args.package, saves_dir, required=True)
    if "users.xml.hash" not in pulled:
      raise SystemExit("The phone has no users.xml.hash. Launch the game once and retry.")

  device_value = args.device_value or os.environ.get("USER_XML_HASH_DEVICE_VALUE")
  if not device_value:
    device_value, _ = capture_device_value(assume_yes=args.yes)

  verdict = verify_against_phone_hash(device_value, saves_dir)
  if verdict is True:
    print("Match: this device value reproduces the hash the game wrote.")
    return 0
  if verdict is False:
    print(
      "Mismatch. Expected if the pulled save was written by an install signed with a\n"
      "different key (a Play Store copy, or an older re-sign). Run `uv run sf2mod setup`,\n"
      "launch the game once, and re-run `uv run sf2mod verify`.",
      file=sys.stderr,
    )
    return 1
  print(f"Missing users.xml or users.xml.hash in {saves_dir}. Launch the game once and retry.", file=sys.stderr)
  return 1


def cmd_pull(args: argparse.Namespace) -> int:
  out_dir = args.out_dir.resolve()
  pulled = pull_save(args.package, out_dir, required=True)
  print(f"Pulled save files into {out_dir}: {', '.join(pulled)}")
  return 0


def cmd_push(args: argparse.Namespace) -> int:
  push_save(
    args.xml,
    package=args.package,
    full_salt=args.salt,
    device_value=args.device_value,
    backup_dir=args.backup_dir,
    no_pre_push_snapshot=args.no_pre_push_snapshot,
    no_backup_slot=args.no_backup_slot,
    mirror_main_to_backup=args.mirror_main_to_backup,
  )
  print("Done. Launch the game manually.")
  return 0


def cmd_restore(args: argparse.Namespace) -> int:
  return restore_backup(args.package, args.backup)


def _add_salt_args(parser: argparse.ArgumentParser) -> None:
  parser.add_argument("--device-value", default=None, help="Override USER_XML_HASH_DEVICE_VALUE.")
  parser.add_argument("--salt", default=None, help="Override USER_XML_HASH_SALT.")


def main(argv: list[str] | None = None) -> int:
  load_dotenv()

  parser = argparse.ArgumentParser(
    prog="sf2mod",
    description="Shadow Fight 2 save editor and APK re-signer (Android, offline-only).",
  )
  sub = parser.add_subparsers(dest="command", required=True)

  p_setup = sub.add_parser("setup", help="One-time setup: back up save, re-sign APK, capture device value into .env.")
  p_setup.add_argument("--package", default=DEFAULT_PACKAGE)
  p_setup.add_argument("--saves-dir", type=Path, default=Path(".local/saves"))
  p_setup.add_argument("--work-dir", type=Path, default=Path(".local/apk"))
  p_setup.add_argument("--backup-dir", type=Path, default=Path(".local/backups"))
  p_setup.add_argument("--env-path", type=Path, default=Path(".env"))
  p_setup.add_argument(
    "--yes", action="store_true", help="Approve installation, replacement and restoration of existing progress."
  )
  p_setup.add_argument(
    "--reset", action="store_true", help="Clear a stale setup.json journal before starting (keeps all backups)."
  )
  p_setup.set_defaults(func=cmd_setup)

  p_status = sub.add_parser("status", help="Show device verification state, current save stats, loadout, and backups.")
  p_status.add_argument("--package", default=DEFAULT_PACKAGE)
  p_status.add_argument("--saves-dir", type=Path, default=Path(".local/saves"))
  p_status.add_argument("--work-dir", type=Path, default=Path(".local/apk"))
  p_status.add_argument("--backup-dir", type=Path, default=Path(".local/backups"))
  p_status.add_argument("--apk", type=Path, default=None, help="Path to base.apk or XAPK bundle.")
  p_status.add_argument("--file", type=Path, default=None, help="Inspect a specific local users.xml file.")
  p_status.add_argument(
    "--no-pull", action="store_true", help="Inspect the local .local/saves/users.xml without pulling."
  )
  p_status.add_argument("--json", action="store_true", help="Output JSON.")
  p_status.set_defaults(func=cmd_status)

  p_catalog = sub.add_parser("catalog", help="Browse items, sets, and enchantments extracted from your base.apk.")
  p_catalog.add_argument("--search", default="", help="Filter by ID or display name.")
  p_catalog.add_argument("--slot", choices=list(EQUIPPABLE_SLOTS), default=None, help="Filter by equipment slot.")
  p_catalog.add_argument("--sets", action="store_true", help="List item sets (Monk, Sentinel, Time Shifter, ...).")
  p_catalog.add_argument("--enchantments", action="store_true", help="List legal forge enchantments.")
  p_catalog.add_argument("--include-hidden", action="store_true", help="Include hidden internal items.")
  p_catalog.add_argument("--apk", type=Path, default=None, help="Path to base.apk or XAPK bundle.")
  p_catalog.add_argument("--work-dir", type=Path, default=Path(".local/apk"))
  p_catalog.add_argument("--package", default=DEFAULT_PACKAGE)
  p_catalog.add_argument(
    "--refresh", action="store_true", help="Ignore cached catalog.json and re-extract from base.apk."
  )
  p_catalog.add_argument("--json", action="store_true", help="Output JSON.")
  p_catalog.set_defaults(func=cmd_catalog)

  p_max = sub.add_parser(
    "max", help="Synthesize a maxed save (level 52, coins, gems, all gear, Titan unlocked) from your APK."
  )
  p_max.add_argument("--coins", type=int, default=DEFAULT_MAX_COINS)
  p_max.add_argument("--gems", type=int, default=DEFAULT_MAX_GEMS)
  p_max.add_argument("--orbs", type=int, default=DEFAULT_MAX_ORBS)
  p_max.add_argument("--set", default=DEFAULT_MAX_SET, help=f"Set to equip and enchant (default: {DEFAULT_MAX_SET}).")
  p_max.add_argument("--apk", type=Path, default=None, help="Path to base.apk or XAPK bundle.")
  p_max.add_argument(
    "--file", type=Path, default=None, help="Patch a specific local users.xml file instead of pulling."
  )
  p_max.add_argument("--no-pull", action="store_true")
  p_max.add_argument("--no-push", action="store_true")
  p_max.add_argument("--package", default=DEFAULT_PACKAGE)
  p_max.add_argument("--saves-dir", type=Path, default=Path(".local/saves"))
  p_max.add_argument("--work-dir", type=Path, default=Path(".local/apk"))
  p_max.add_argument("--backup-dir", type=Path, default=Path(".local/backups"))
  p_max.add_argument("--no-pre-push-snapshot", action="store_true")
  _add_salt_args(p_max)
  p_max.set_defaults(func=cmd_max)

  p_edit = sub.add_parser("edit", help="Pull your save, patch selected fields, and push it back.")
  p_edit.add_argument("--coins", type=int, help="Displayed coins (scaled by DenominationDigits if set on the save).")
  p_edit.add_argument("--raw-money", type=int, help="Exact Money attribute value (no DenominationDigits scaling).")
  p_edit.add_argument("--gems", type=int, help="Gems (Bonus attribute).")
  p_edit.add_argument("--level", type=int, help="Player level (1-52).")
  p_edit.add_argument("--orbs", type=int, help="Set all three enchantment orb counts (green, red, purple).")
  p_edit.add_argument("--green-orbs", type=int, help="Green enchantment orbs (ForgeMaterial1).")
  p_edit.add_argument("--red-orbs", type=int, help="Red enchantment orbs (ForgeMaterial2).")
  p_edit.add_argument("--purple-orbs", type=int, help="Purple enchantment orbs (ForgeMaterial3).")
  p_edit.add_argument("--unlimited-energy", action="store_true", help="Unlock unlimited energy.")
  p_edit.add_argument("--eclipse", choices=("on", "off"), default=None, help="Enable or disable Eclipse mode.")
  p_edit.add_argument("--add-item", action="append", default=[], help="Grant an item by ID or name (repeatable).")
  p_edit.add_argument(
    "--remove-item", action="append", default=[], help="Remove an owned item by ID or name (repeatable)."
  )
  p_edit.add_argument(
    "--add-set",
    action="append",
    default=[],
    help="Grant all pieces of an item set with its mythical perk (repeatable).",
  )
  p_edit.add_argument("--equip", action="append", default=[], help="Grant and equip an item in its slot (repeatable).")
  p_edit.add_argument(
    "--unequip", action="append", default=[], help="Unequip a slot (Weapon, Armor, Helm, Ranged, Magic; repeatable)."
  )
  p_edit.add_argument(
    "--upgrade-equipped", action="store_true", help="Upgrade all equipped gear to the current player level."
  )
  p_edit.add_argument(
    "--enchant", action="append", default=[], help="Apply enchantment as SLOT=NAME or all=NAME (repeatable)."
  )
  p_edit.add_argument("--apk", type=Path, default=None, help="Path to base.apk or XAPK bundle.")
  p_edit.add_argument("--file", type=Path, help="Edit a specific local XML file instead of pulling from the phone.")
  p_edit.add_argument(
    "--no-pull", action="store_true", help="Edit the existing .local/saves/users.xml without pulling."
  )
  p_edit.add_argument("--no-push", action="store_true", help="Patch the local file without pushing to the phone.")
  p_edit.add_argument("--package", default=DEFAULT_PACKAGE)
  p_edit.add_argument("--saves-dir", type=Path, default=Path(".local/saves"))
  p_edit.add_argument("--work-dir", type=Path, default=Path(".local/apk"))
  p_edit.add_argument("--backup-dir", type=Path, default=Path(".local/backups"))
  p_edit.add_argument("--no-pre-push-snapshot", action="store_true")
  _add_salt_args(p_edit)
  p_edit.set_defaults(func=cmd_edit)

  p_ui = sub.add_parser("ui", help="Launch the local web save editor (zero-dependency single-page UI).")
  p_ui.add_argument("--host", default="127.0.0.1")
  p_ui.add_argument("--port", type=int, default=0, help="Port to bind (0 picks an available port).")
  p_ui.add_argument("--no-open", action="store_true", help="Do not open a browser tab automatically.")
  p_ui.add_argument("--apk", type=Path, default=None, help="Path to base.apk or XAPK bundle.")
  p_ui.add_argument("--file", type=Path, default=None, help="Edit a specific local users.xml file (no ADB pull/push).")
  p_ui.add_argument("--package", default=DEFAULT_PACKAGE)
  p_ui.add_argument("--saves-dir", type=Path, default=Path(".local/saves"))
  p_ui.add_argument("--work-dir", type=Path, default=Path(".local/apk"))
  p_ui.add_argument("--backup-dir", type=Path, default=Path(".local/backups"))
  p_ui.set_defaults(func=cmd_ui)

  p_verify = sub.add_parser("verify", help="Pull the current phone save and verify .env reproduces its hash.")
  p_verify.add_argument("--package", default=DEFAULT_PACKAGE)
  p_verify.add_argument("--saves-dir", type=Path, default=Path(".local/saves"))
  p_verify.add_argument("--no-pull", action="store_true")
  p_verify.add_argument("--device-value", default=None)
  p_verify.add_argument("--yes", action="store_true")
  p_verify.set_defaults(func=cmd_verify)

  p_pull = sub.add_parser("pull", help="Pull save files into .local/saves/ for manual editing.")
  p_pull.add_argument("--package", default=DEFAULT_PACKAGE)
  p_pull.add_argument("--out-dir", type=Path, default=Path(".local/saves"))
  p_pull.set_defaults(func=cmd_pull)

  p_push = sub.add_parser("push", help="Hash and push a local users.xml back to the phone.")
  p_push.add_argument("xml", nargs="?", type=Path, default=Path(".local/saves/users.xml"))
  p_push.add_argument("--package", default=DEFAULT_PACKAGE)
  p_push.add_argument("--backup-dir", type=Path, default=Path(".local/backups"))
  p_push.add_argument("--no-pre-push-snapshot", action="store_true")
  p_push.add_argument("--no-backup-slot", action="store_true")
  p_push.add_argument("--mirror-main-to-backup", action="store_true")
  _add_salt_args(p_push)
  p_push.set_defaults(func=cmd_push)

  p_restore = sub.add_parser("restore", help="Restore a timestamped backup from .local/backups/<timestamp>.")
  p_restore.add_argument("backup", type=Path)
  p_restore.add_argument("--package", default=DEFAULT_PACKAGE)
  p_restore.set_defaults(func=cmd_restore)

  args = parser.parse_args(argv)
  return args.func(args)


if __name__ == "__main__":
  raise SystemExit(main())
