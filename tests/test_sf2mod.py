"""Tests for sf2mod save editing, verification, and backup restore."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import pytest

from capture_device_value import verify_against_phone_hash
from hash_users_xml import DEFAULT_APP_ID, DEFAULT_SALT_SUFFIX, build_salt, compute_users_hash
from pull_users_xml import pull_save
from push_users_xml import require_game_created_save_dir, restore_backup
from save_editor import UTF8_BOM, patch_users_xml_file, patch_users_xml_text

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_SAVE = REPO_ROOT / "examples" / "users.xml"


@pytest.mark.parametrize(
  "missing_error",
  ["remote object '{}' does not exist", "failed to stat remote object '{}': No such file or directory", None],
)
def test_optional_pull_distinguishes_missing_save_from_adb_failure(tmp_path: Path, missing_error: str | None) -> None:
  existing = tmp_path / "users.xml"
  existing.write_text("<OldSave />")

  def adb_pull(command: list[str], **kwargs: object) -> CompletedProcess[str]:
    remote, local = command[2:]
    if missing_error:
      return CompletedProcess(command, 1, stderr=f"adb: error: {missing_error.format(remote)}")
    if remote.endswith("/users.xml"):
      Path(local).write_text("<NewSave />")
      return CompletedProcess(command, 0, stderr="")
    return CompletedProcess(command, 1, stderr="adb: error: device offline")

  with (
    patch("pull_users_xml.check_adb_available"),
    patch("pull_users_xml.subprocess.run", side_effect=adb_pull),
  ):
    if missing_error:
      assert pull_save(DEFAULT_APP_ID, tmp_path, required=False) == []
    else:
      with pytest.raises(SystemExit, match="device offline"):
        pull_save(DEFAULT_APP_ID, tmp_path, required=False)

  assert existing.read_text() == "<OldSave />"


def test_verify_against_phone_hash_matches_and_mismatches(tmp_path: Path) -> None:
  xml = tmp_path / "users.xml"
  xml.write_text("<Root>\n  <Tag />\n</Root>\n", encoding="utf-8-sig")
  device_value = "and_0123456789abcdef"
  salt = build_salt(
    full_salt=None,
    device_value=device_value,
    app_id=DEFAULT_APP_ID,
    salt_suffix=DEFAULT_SALT_SUFFIX,
  )
  expected = compute_users_hash(xml, salt, raw_file=False)
  (tmp_path / "users.xml.hash").write_text(expected, encoding="ascii")

  assert verify_against_phone_hash(device_value, tmp_path) is True
  assert verify_against_phone_hash("and_fedcba9876543210", tmp_path) is False


def test_verify_against_phone_hash_missing_files_returns_none(tmp_path: Path) -> None:
  assert verify_against_phone_hash("and_0123456789abcdef", tmp_path) is None


def test_patch_users_xml_respects_denomination_digits_and_preserves_formatting() -> None:
  sample = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    "<Root>\n"
    '  <Warrior ID="1" Money="100" Bonus="9" Level="3" DenominationDigits="7">\n'
    "    <Items>\n"
    '      <Item Name="Body" Equipped="0" Count="1" />\n'
    "    </Items>\n"
    '    <Currencies ForgeMaterial1="10" ForgeMaterial2="20" ForgeMaterial3="30" />\n'
    "  </Warrior>\n"
    "</Root>\n"
  )
  patched, changes = patch_users_xml_text(
    sample,
    coins=500,
    gems=9999,
    level=52,
    green_orbs=1000,
    red_orbs=2000,
    purple_orbs=3000,
    unlimited_energy=True,
  )
  assert 'Money="5000000000"' in patched
  assert 'Bonus="9999"' in patched
  assert 'Level="52"' in patched
  assert 'ForgeMaterial1="1000"' in patched
  assert 'ForgeMaterial2="2000"' in patched
  assert 'ForgeMaterial3="3000"' in patched
  assert 'Name="Unlimited_Energy" Equipped="1" Count="1"' in patched
  assert '<Item Name="Body" Equipped="0" Count="1" />' in patched  # preserved <Tag /> spacing
  assert len(changes) == 7
  ET.fromstring(patched)


def test_patch_users_xml_without_denomination_or_currencies_inserts_cleanly() -> None:
  sample = (
    "<Root>\n"
    '  <Warrior ID="1" Money="0" Bonus="5" Level="1">\n'
    "    <Items>\n"
    '      <Item Name="Fists" Equipped="1" Count="1" />\n'
    "    </Items>\n"
    "  </Warrior>\n"
    "</Root>\n"
  )
  patched, _ = patch_users_xml_text(sample, coins=500000, gems=50000, green_orbs=999, unlimited_energy=True)
  assert 'Money="500000"' in patched
  assert 'Bonus="50000"' in patched
  assert '<Currencies ForgeMaterial1="999" />' in patched
  assert 'Name="Unlimited_Energy"' in patched
  ET.fromstring(patched)


def test_patch_users_xml_file_preserves_bom_on_example_save(tmp_path: Path) -> None:
  copy = tmp_path / "users.xml"
  raw = EXAMPLE_SAVE.read_bytes()
  copy.write_bytes(UTF8_BOM + raw.lstrip(UTF8_BOM))

  patch_users_xml_file(copy, coins=1234, gems=5678, unlimited_energy=True)

  out = copy.read_bytes()
  assert out.startswith(UTF8_BOM)
  text = out[len(UTF8_BOM) :].decode("utf-8")
  assert 'Money="12340000000"' in text
  assert 'Bonus="5678"' in text
  assert text.count('Name="Unlimited_Energy"') == 1
  ET.fromstring(text)


def test_patch_users_xml_rejects_invalid_level() -> None:
  with pytest.raises(ValueError, match="between 1 and 52"):
    patch_users_xml_text('<Root><Warrior Money="0" Level="1"></Warrior></Root>', level=99)


def test_restore_backup_accepts_two_file_fresh_snapshot(tmp_path: Path) -> None:
  (tmp_path / "users.xml").write_text("<Root />")
  (tmp_path / "users.xml.hash").write_text("A" * 32)

  commands: list[list[str]] = []
  with (
    patch("push_users_xml.check_adb_available"),
    patch("push_users_xml.require_game_created_save_dir"),
    patch("push_users_xml.run", side_effect=lambda cmd, **kw: commands.append(cmd)),
  ):
    rc = restore_backup("com.nekki.shadowfight", tmp_path)

  assert rc == 0
  assert ["adb", "shell", "am", "force-stop", DEFAULT_APP_ID] in commands
  pushed_targets = [c[3] for c in commands if c[:2] == ["adb", "push"]]
  assert pushed_targets == [
    "/sdcard/Android/data/com.nekki.shadowfight/files/userdata/users.xml",
    "/sdcard/Android/data/com.nekki.shadowfight/files/userdata/users.xml.hash",
  ]


def test_push_rejects_save_directory_created_by_adb() -> None:
  with (
    patch("push_users_xml.subprocess.run", return_value=CompletedProcess([], 0, stdout="2000\n")),
    pytest.raises(SystemExit, match="Launch the game"),
  ):
    require_game_created_save_dir(DEFAULT_APP_ID)
