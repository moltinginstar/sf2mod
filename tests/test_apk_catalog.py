"""Tests for self-recovering APK catalog extraction."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

import apk_catalog as cat

XAPK_PATH = Path(__file__).resolve().parent.parent / ".local" / "apk" / "shadow-fight-2-2.46.0-arm64.xapk"


@pytest.mark.skipif(not XAPK_PATH.is_file(), reason="Local Shadow Fight 2 XAPK bundle not present")
def test_load_catalog_from_real_apk_and_cache(tmp_path: Path) -> None:
  cache = tmp_path / "catalog.json"
  catalog = cat.load_catalog(XAPK_PATH, cache_path=cache)
  assert cache.is_file()

  assert len(catalog["items"]) >= 500
  assert len(catalog["sets"]) >= 10
  assert len(catalog["enchantments"]) >= 30
  assert catalog["aspect_scale"]["52"] == 1867
  assert catalog["level_thresholds"]["52"] == 92500000
  assert [z["name"] for z in catalog["zones"]] == [f"ZONE_{i}" for i in range(1, 8)]

  # Resolve by display name and by exact ID.
  katana = cat.resolve_item(catalog, "Keen Katana")
  assert katana["id"] == "WEAPON_KEEN_KATANA"
  assert katana["slot"] == "Weapon"

  monk = cat.resolve_set(catalog, "monk")
  assert monk["id"] == "MONK_SET"
  assert len(monk["items"]) == 5
  assert monk["combo_perk"] == "PERK_MONK_SET_WHIRL"

  bleed = cat.resolve_enchantment(catalog, "Weapon", "Bleeding")
  assert bleed["id"] == "PERK_ITEM_SPECIAL_BLEEDING_WEAPON"
  assert bleed["tier"] == "Medium"

  # Second load hits cache cleanly.
  cached = cat.load_catalog(XAPK_PATH, cache_path=cache)
  assert cached["apk_sha256"] == catalog["apk_sha256"]


@pytest.mark.skipif(not XAPK_PATH.is_file(), reason="Local Shadow Fight 2 XAPK bundle not present")
def test_recover_xml_cipher_when_default_key_rotated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
  # Simulate a game update rotating the AES key so load_catalog must recover it from global-metadata.dat.
  monkeypatch.setattr(cat, "DEFAULT_XML_AES_KEY_B64", base64.b64encode(b"\x00" * 32).decode("ascii"))
  catalog = cat.load_catalog(XAPK_PATH, cache_path=tmp_path / "recovered.json", force_refresh=True)
  assert len(catalog["items"]) >= 500
  assert catalog["aspect_scale"]["52"] == 1867
