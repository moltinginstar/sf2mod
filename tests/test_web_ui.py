"""Tests for the zero-dependency sf2mod local web UI API and HTML rendering."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from save_editor import patch_users_xml_text
from tests.test_save_editor import MINIMAL_FRESH_SAVE, XAPK_PATH
from web_ui import UIContext, dispatch_request


def _make_ctx(tmp_path: Path, *, save_file: Path | None, apk_path: Path | None = None) -> UIContext:
  return UIContext(
    package="com.nekki.shadowfight",
    saves_dir=tmp_path,
    work_dir=tmp_path,
    backup_dir=tmp_path / "backups",
    apk_path=apk_path,
    file_path=save_file,
    csrf_token="test-token-123",
  )


@pytest.mark.skipif(not XAPK_PATH.is_file(), reason="Local Shadow Fight 2 XAPK bundle not present")
def test_web_ui_state_csrf_apply_and_max(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
  monkeypatch.setenv("USER_XML_HASH_DEVICE_VALUE", "and_deadbeef12345678")
  save_file = tmp_path / "users.xml"
  save_file.write_text(MINIMAL_FRESH_SAVE, encoding="utf-8")

  ctx = _make_ctx(tmp_path, save_file=save_file, apk_path=XAPK_PATH)

  status, ctype, raw_html = dispatch_request(ctx, "GET", "/?v=1", {})
  assert status == 200 and "text/html" in ctype
  html = raw_html.decode("utf-8")
  assert "test-token-123" in html
  assert "deadbeef12345678" not in html
  assert "function esc(" in html
  assert "__ICONS__" not in html
  assert "__ICON_CLASS__" not in html
  assert "color-scheme: dark;" in html

  # Local font assets are served with an allowlist; unknown/traversal paths 404.
  status, ctype, raw_font = dispatch_request(ctx, "GET", "/assets/fonts/Geist-Variable.woff2", {})
  assert status == 200 and ctype == "font/woff2" and len(raw_font) > 10000
  status, _, _ = dispatch_request(ctx, "GET", "/assets/fonts/../web_ui.py", {})
  assert status == 404

  status, _, raw_state = dispatch_request(ctx, "GET", "/api/state", {})
  assert status == 200
  state_text = raw_state.decode("utf-8")
  assert "deadbeef12345678" not in state_text
  state = json.loads(state_text)
  assert state["local_only"] is True
  assert state["save"]["level"] == 1
  assert len(state["catalog"]["sets"]) >= 10
  assert all("hidden" in item for item in state["catalog"]["items"])

  # POST without CSRF token must be rejected.
  status, _, _ = dispatch_request(ctx, "POST", "/api/apply", {}, json.dumps({"coins": 12345}).encode())
  assert status == 403

  # POST with CSRF token patches the local file and returns updated state.
  auth = {"X-SF2MOD-Token": "test-token-123"}
  status, _, raw_apply = dispatch_request(
    ctx,
    "POST",
    "/api/apply",
    auth,
    json.dumps(
      {"coins": 77777, "gems": 8888, "equip_items": ["Keen Katana"], "enchantments": [["Weapon", "Bleeding"]]}
    ).encode(),
  )
  assert status == 200
  applied = json.loads(raw_apply.decode("utf-8"))
  assert applied["state"]["save"]["coins"] == 77777
  assert applied["state"]["save"]["gems"] == 8888
  assert applied["state"]["save"]["loadout"]["Weapon"]["id"] == "WEAPON_KEEN_KATANA"
  assert "WEAPON_KEEN_KATANA" in applied["state"]["save"]["owned_items"]

  # Adding + removing an unequipped item succeeds.
  status, _, raw_add = dispatch_request(
    ctx, "POST", "/api/apply", auth, json.dumps({"add_items": ["WEAPON_KNIVES"]}).encode()
  )
  assert status == 200 and "WEAPON_KNIVES" in json.loads(raw_add.decode("utf-8"))["state"]["save"]["owned_ids"]
  status, _, raw_rem = dispatch_request(
    ctx, "POST", "/api/apply", auth, json.dumps({"remove_items": ["WEAPON_KNIVES"]}).encode()
  )
  assert status == 200 and "WEAPON_KNIVES" not in json.loads(raw_rem.decode("utf-8"))["state"]["save"]["owned_ids"]

  # Explicit unequip resets Weapon to Fists while keeping the item owned.
  status, _, raw_unequip = dispatch_request(
    ctx, "POST", "/api/apply", auth, json.dumps({"unequip_slots": ["Weapon"]}).encode()
  )
  assert status == 200
  unequipped = json.loads(raw_unequip.decode("utf-8"))
  assert unequipped["state"]["save"]["loadout"]["Weapon"]["id"] == "Fists"
  assert "WEAPON_KEEN_KATANA" in unequipped["state"]["save"]["owned_ids"]

  # Removing a currently equipped item auto-unequips it (resets to Fists) and deletes it.
  status, _, _ = dispatch_request(
    ctx, "POST", "/api/apply", auth, json.dumps({"equip_items": ["Keen Katana"]}).encode()
  )
  assert status == 200
  status, _, raw_rem_eq = dispatch_request(
    ctx, "POST", "/api/apply", auth, json.dumps({"remove_items": ["WEAPON_KEEN_KATANA"]}).encode()
  )
  assert status == 200
  rem_eq = json.loads(raw_rem_eq.decode("utf-8"))
  assert rem_eq["state"]["save"]["loadout"]["Weapon"]["id"] == "Fists"
  assert "WEAPON_KEEN_KATANA" not in rem_eq["state"]["save"]["owned_ids"]

  # Re-equip Keen Katana so the no-op upgrade check below has an equipped weapon.
  status, _, _ = dispatch_request(
    ctx, "POST", "/api/apply", auth, json.dumps({"equip_items": ["Keen Katana"]}).encode()
  )
  assert status == 200

  # No-op upgrade when equipped gear is already at level*100+40 produces zero changes.
  status, _, raw_upg = dispatch_request(
    ctx, "POST", "/api/apply", auth, json.dumps({"upgrade_equipped": True}).encode()
  )
  assert status == 200
  assert json.loads(raw_upg.decode("utf-8"))["changes"] == []

  # Template-free max synthesis via /api/max with custom set and balances.
  status, _, raw_max = dispatch_request(
    ctx,
    "POST",
    "/api/max",
    auth,
    json.dumps({"set": "MONK_SET", "coins": 900000000, "gems": 1200000, "orbs": 9000000}).encode(),
  )
  assert status == 200
  maxed = json.loads(raw_max.decode("utf-8"))
  assert maxed["state"]["save"]["level"] == 52
  assert maxed["state"]["save"]["coins"] == 900000000
  assert maxed["state"]["save"]["current_zone"] == "ZONE_7"
  assert maxed["state"]["save"]["owned_count"] >= 500


def test_web_ui_rejects_invalid_numbers_and_corrupt_xml(tmp_path: Path) -> None:
  save_file = tmp_path / "users.xml"
  save_file.write_text(MINIMAL_FRESH_SAVE, encoding="utf-8")
  ctx = _make_ctx(tmp_path, save_file=save_file)
  auth = {"X-SF2MOD-Token": "test-token-123"}

  for bad_payload in (
    {"coins": -5},
    {"coins": 1.5},
    {"coins": True},
    {"coins": ""},
    {"gems": -1},
    {"green_orbs": 2.7},
    {"level": 0},
    {"level": 53},
    {"level": 1.2},
  ):
    status, _, raw = dispatch_request(ctx, "POST", "/api/apply", auth, json.dumps(bad_payload).encode())
    assert status == 400, f"Expected 400 for {bad_payload}, got {status}"
    assert "error" in json.loads(raw.decode("utf-8"))

  # Direct save_editor guard rejects floats/negatives too.
  with pytest.raises(ValueError):
    patch_users_xml_text(MINIMAL_FRESH_SAVE, coins=-1)
  with pytest.raises(ValueError):
    patch_users_xml_text(MINIMAL_FRESH_SAVE, gems=1.5)  # type: ignore[arg-type]

  # Corrupt XML does not crash GET /api/state with 500; it reports save_error cleanly.
  save_file.write_text("<Broken><XML", encoding="utf-8")
  status, _, raw_state = dispatch_request(ctx, "GET", "/api/state", {})
  assert status == 200
  state = json.loads(raw_state.decode("utf-8"))
  assert state["save"] is None
  assert state["save_error"]


def test_web_ui_backup_summaries_local_restore_and_adb_errors(
  tmp_path: Path,
  monkeypatch: pytest.MonkeyPatch,
) -> None:
  monkeypatch.delenv("USER_XML_HASH_DEVICE_VALUE", raising=False)
  monkeypatch.setenv("USER_XML_HASH_SALT", "custom-salt-for-test")

  save_file = tmp_path / "users.xml"
  save_file.write_text(MINIMAL_FRESH_SAVE, encoding="utf-8")

  backup_entry = tmp_path / "backups" / "20261216-200000"
  backup_entry.mkdir(parents=True)
  patched_backup, _ = patch_users_xml_text(MINIMAL_FRESH_SAVE, coins=424242, level=5)
  (backup_entry / "users.xml").write_text(patched_backup, encoding="utf-8")
  (backup_entry / "users.xml.hash").write_text("0" * 32, encoding="ascii")

  ctx = _make_ctx(tmp_path, save_file=save_file)
  auth = {"X-SF2MOD-Token": "test-token-123"}

  status, _, raw_state = dispatch_request(ctx, "GET", "/api/state", {})
  assert status == 200
  state = json.loads(raw_state.decode("utf-8"))
  assert state["env_configured"] is True
  assert len(state["backups"]) == 1
  assert state["backups"][0]["summary"]["level"] == 5
  assert state["backups"][0]["summary"]["coins"] == 424242

  # Restore works in local --file mode by loading backup users.xml into target_xml.
  status, _, raw_restore = dispatch_request(
    ctx,
    "POST",
    "/api/restore",
    auth,
    json.dumps({"backup": "20261216-200000"}).encode(),
  )
  assert status == 200
  restored = json.loads(raw_restore.decode("utf-8"))
  assert restored["state"]["save"]["coins"] == 424242
  assert restored["state"]["save"]["level"] == 5

  # Subprocess / ADB failures return JSON 400 rather than unhandled 500s.
  device_ctx = _make_ctx(tmp_path, save_file=None)

  def _boom(*args: object, **kwargs: object) -> None:
    raise subprocess.CalledProcessError(1, ["adb", "pull"], stderr="device offline")

  monkeypatch.setattr("web_ui.pull_save", _boom)
  status, _, raw_err = dispatch_request(device_ctx, "POST", "/api/pull", auth, b"{}")
  assert status == 400
  assert "device offline" in json.loads(raw_err.decode("utf-8"))["error"]
