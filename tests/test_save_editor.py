"""Tests for rich in-place save editing, inspection, and template-free max synthesis."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

import apk_catalog as cat
import save_editor as ed
import sf2mod as cli

XAPK_PATH = Path(__file__).resolve().parent.parent / ".local" / "apk" / "shadow-fight-2-2.46.0-arm64.xapk"

MINIMAL_FRESH_SAVE = (
  '<?xml version="1.0" encoding="utf-8"?>\n'
  "<Root>\n"
  "  <Warriors>\n"
  '    <Warrior ID="1" Money="100" Bonus="5" Level="1" Experience="0" '
  'Weapon="Fists" Armor="Body" Helm="Head" Ranged="NoRanged" Magic="NoMagic" '
  'CurrentZone="ZONE_1" Tutorial="START" EclipseMode="Off" DenominationDigits="0">\n'
  "      <Items>\n"
  '        <Item Name="Body" Equipped="1" Count="1" UpgradeLevel="0" DeliveryTime="0" DeliveryUpgradeLevel="-1" AcquireType="Item" />\n'
  '        <Item Name="Head" Equipped="1" Count="1" UpgradeLevel="0" DeliveryTime="0" DeliveryUpgradeLevel="-1" AcquireType="Item" />\n'
  '        <Item Name="Fists" Equipped="1" Count="1" UpgradeLevel="0" DeliveryTime="0" DeliveryUpgradeLevel="-1" AcquireType="Item" />\n'
  '        <Item Name="NoRanged" Equipped="1" Count="1" UpgradeLevel="0" DeliveryTime="0" DeliveryUpgradeLevel="-1" AcquireType="Item" />\n'
  '        <Item Name="NoMagic" Equipped="1" Count="1" UpgradeLevel="0" DeliveryTime="0" DeliveryUpgradeLevel="-1" AcquireType="Item" />\n'
  "      </Items>\n"
  "      <Battles />\n"
  "      <Fights />\n"
  "      <Perks />\n"
  "    </Warrior>\n"
  "  </Warriors>\n"
  "</Root>\n"
)


@pytest.fixture(scope="module")
def real_catalog(tmp_path_factory: pytest.TempPathFactory) -> dict[str, object]:
  if not XAPK_PATH.is_file():
    pytest.skip("Local Shadow Fight 2 XAPK bundle not present")
  return cat.load_catalog(XAPK_PATH, cache_path=tmp_path_factory.mktemp("cat") / "catalog.json")


def test_add_equip_enchant_and_inspect(real_catalog: dict[str, object]) -> None:
  patched, changes = ed.patch_users_xml_text(
    MINIMAL_FRESH_SAVE,
    coins=250_000,
    gems=10_000,
    level=52,
    green_orbs=5000,
    unlimited_energy=True,
    eclipse_mode=True,
    add_sets=["monk"],
    equip_items=["Keen Katana"],
    enchantments=[("Weapon", "Bleeding"), ("Weapon", "Tempest")],
    catalog=real_catalog,
  )
  ET.fromstring(patched)
  summary = ed.inspect_save_text(patched, catalog=real_catalog)

  assert summary["level"] == 52
  assert summary["experience"] == 92_500_000
  assert summary["coins"] == 250_000
  assert summary["gems"] == 10_000
  assert summary["orbs"]["green"] == 5000
  assert summary["unlimited_energy"] is True
  assert summary["eclipse_mode"] is True
  assert summary["loadout"]["Weapon"]["id"] == "WEAPON_KEEN_KATANA"
  assert summary["loadout"]["Weapon"]["upgrade_level"] == 5240

  weapon_enchs = {e["id"]: e["aspect"] for e in summary["loadout"]["Weapon"]["enchantments"]}
  assert weapon_enchs == {
    "PERK_ITEM_SPECIAL_BLEEDING_WEAPON": 1897,
    "PERK_MONK_SET_WHIRL": None,
  }

  # Re-applying a different regular enchantment replaces Bleeding while keeping the mythical perk.
  patched2, _ = ed.patch_users_xml_text(
    patched,
    enchantments=[("Weapon", "Lifesteal")],
    catalog=real_catalog,
  )
  ET.fromstring(patched2)
  summary2 = ed.inspect_save_text(patched2, catalog=real_catalog)
  weapon_enchs2 = {e["id"]: e["aspect"] for e in summary2["loadout"]["Weapon"]["enchantments"]}
  assert weapon_enchs2 == {
    "PERK_ITEM_SPECIAL_LIFESTEAL_WEAPON": 1897,
    "PERK_MONK_SET_WHIRL": None,
  }
  assert changes


def test_template_free_max_synthesis(real_catalog: dict[str, object]) -> None:
  patched, changes = ed.build_max_save_text(MINIMAL_FRESH_SAVE, real_catalog)
  root = ET.fromstring(patched)
  summary = ed.inspect_save_text(patched, catalog=real_catalog)

  assert summary["level"] == 52
  assert summary["current_zone"] == "ZONE_7"
  assert summary["eclipse_mode"] is True
  assert summary["unlimited_energy"] is True
  assert summary["owned_count"] >= 500
  assert summary["loadout"]["Weapon"]["id"] == "WEAPON_C2_Z2_MONK_KATAR"
  assert summary["loadout"]["Weapon"]["upgrade_level"] == 5240
  assert len(summary["loadout"]["Weapon"]["enchantments"]) == 2
  assert len(root.findall(".//Battles/Battle")) >= 50
  assert len(root.findall(".//Fights/Fight")) >= 200
  assert len(root.findall(".//Perks/Perk")) >= 15
  assert changes


def test_cli_status_catalog_edit_and_max_local_file(
  real_catalog: dict[str, object],
  tmp_path: Path,
  capsys: pytest.CaptureFixture[str],
) -> None:
  save_file = tmp_path / "users.xml"
  save_file.write_text(MINIMAL_FRESH_SAVE, encoding="utf-8")

  assert (
    cli.main(["max", "--file", str(save_file), "--no-push", "--apk", str(XAPK_PATH), "--work-dir", str(tmp_path)]) == 0
  )
  assert (
    cli.main(["status", "--file", str(save_file), "--apk", str(XAPK_PATH), "--work-dir", str(tmp_path), "--json"]) == 0
  )
  status_out = capsys.readouterr().out
  payload = json.loads(status_out[status_out.index("{") :])
  assert payload["save"]["level"] == 52
  assert payload["save"]["current_zone"] == "ZONE_7"

  assert cli.main(["catalog", "--sets", "--apk", str(XAPK_PATH), "--work-dir", str(tmp_path), "--json"]) == 0
  sets_payload = json.loads(capsys.readouterr().out)
  assert any(s["id"] == "MONK_SET" for s in sets_payload)
