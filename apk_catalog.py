"""Extract Shadow Fight 2's item, set, enchantment, and progression catalog from base.apk.

Reads the user's own ``base.apk`` (already pulled by ``sf2mod setup``) using
Python's stdlib and ``cryptography`` — no hardcoded item lists and no extra
dependencies. Encrypted Unity TextAssets (``list``, ``forge``, ``perks``,
``CharacterProgress``, ``stages``, ``config_cdn``) are decrypted with
AES-256-CBC; if a future game version rotates the key/IV, ``recover_xml_cipher``
re-derives them statically from ``global-metadata.dat`` inside ``base.apk``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

SCHEMA_VERSION = 4

# Verified against Shadow Fight 2 2.46.0; auto-recovered from global-metadata.dat if rotated.
DEFAULT_XML_AES_KEY_B64 = "KewTRuIg9cTADekkts130la4lpFWqNy/1eFBe7KKzb0="
DEFAULT_XML_AES_IV_B64 = "YHXVuEThtat3xjeX3NAnTg=="

EQUIPPABLE_SLOTS = ("Weapon", "Armor", "Helm", "Ranged", "Magic")
TARGET_ENCRYPTED_ASSETS = frozenset({"list", "forge", "perks", "CharacterProgress", "stages", "config_cdn"})
_BASE64_RE = re.compile(rb"^[A-Za-z0-9+/=]{32,}$")
_UTF8_SENTINEL = "\ue44f".encode("utf-8")  # U+E44F string terminator in Nekki's XOR obfuscator


def _file_sha256(path: Path) -> str:
  h = hashlib.sha256()
  with path.open("rb") as f:
    for chunk in iter(lambda: f.read(1024 * 1024), b""):
      h.update(chunk)
  return h.hexdigest()


def _open_base_apk(apk_path: Path) -> zipfile.ZipFile:
  """Open ``base.apk`` directly, or extract ``com.nekki.shadowfight.apk`` from an ``.xapk`` bundle."""
  zf = zipfile.ZipFile(apk_path, "r")
  names = set(zf.namelist())
  if "AndroidManifest.xml" in names:
    return zf
  for candidate in ("com.nekki.shadowfight.apk", "base.apk"):
    if candidate in names:
      inner = zf.read(candidate)
      zf.close()
      return zipfile.ZipFile(io.BytesIO(inner), "r")
  zf.close()
  raise ValueError(f"{apk_path} does not look like a Shadow Fight 2 base APK or XAPK bundle.")


def decrypt_xml_asset(b64_payload: bytes, key: bytes, iv: bytes) -> str:
  """Decrypt a base64-encoded AES-CBC PKCS7 XML TextAsset."""
  ct = base64.b64decode(b64_payload)
  dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
  padded = dec.update(ct) + dec.finalize()
  unpadder = PKCS7(128).unpadder()
  raw = unpadder.update(padded) + unpadder.finalize()
  return raw.decode("utf-8-sig")


def _try_decrypt_prefix(sample_ct: bytes, key: bytes, iv: bytes) -> bool:
  if len(sample_ct) < 32:
    return False
  pt = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor().update(sample_ct[:32])
  return b"<?xml" in pt


def recover_xml_cipher(metadata_bytes: bytes, sample_ct: bytes) -> tuple[bytes, bytes]:
  """Statically recover the XML AES key/IV from IL2CPP ``global-metadata.dat``."""
  if len(metadata_bytes) < 256:
    raise ValueError("global-metadata.dat is truncated.")
  hdr = struct.unpack_from("<64I", metadata_bytes, 0)
  fdv_off, fdv_sz = hdr[16], hdr[17]
  fdvd_off, fdvd_sz = hdr[18], hdr[19]

  entries: list[tuple[int, int]] = []
  for off in range(fdv_off, fdv_off + fdv_sz, 12):
    fidx, _, didx = struct.unpack_from("<iii", metadata_bytes, off)
    if didx >= 0:
      entries.append((fidx, didx))
  entries.sort()

  candidates: list[bytes] = []
  for i in range(len(entries) - 1):
    f1, d1 = entries[i]
    f2, d2 = entries[i + 1]
    if f2 != f1 + 1 or d1 + 64 > fdvd_sz or d2 + 64 > fdvd_sz:
      continue
    a = metadata_bytes[fdvd_off + d1 : fdvd_off + d1 + 64]
    b = metadata_bytes[fdvd_off + d2 : fdvd_off + d2 + 64]
    xored = bytes(u ^ v for u, v in zip(a, b))
    if _UTF8_SENTINEL not in xored:
      continue
    raw_str = xored.split(_UTF8_SENTINEL, 1)[0]
    if not raw_str or not all(
      c in b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=" for c in raw_str
    ):
      continue
    try:
      decoded = base64.b64decode(raw_str, validate=True)
    except (ValueError, binascii.Error):
      continue
    if len(decoded) in (16, 24, 32):
      candidates.append(decoded)

  # CBC block 1 plaintext depends only on the key (independent of IV), so find the key first.
  for key in candidates:
    b1 = Cipher(algorithms.AES(key), modes.ECB()).decryptor().update(sample_ct[16:32])
    p1 = bytes(u ^ v for u, v in zip(b1, sample_ct[:16]))
    if not all(32 <= c < 127 or c in (9, 10, 13) for c in p1):
      continue
    for iv in candidates:
      if len(iv) == 16 and _try_decrypt_prefix(sample_ct, key, iv):
        return key, iv

  raise ValueError("Could not recover XML decryption key/IV from global-metadata.dat.")


def _extract_unity_text_asset(blob: bytes, asset_name: str) -> bytes | None:
  """Locate a named Unity TextAsset's raw payload inside a raw ``assets/bin/Data/*`` blob."""
  name_bytes = asset_name.encode("ascii")
  name_header = struct.pack("<I", len(name_bytes)) + name_bytes
  pad_len = (4 - (len(name_bytes) % 4)) % 4
  pattern = name_header + (b"\x00" * pad_len)

  pos = blob.find(pattern)
  while pos != -1:
    len_pos = pos + len(pattern)
    if len_pos + 4 <= len(blob):
      payload_len = struct.unpack_from("<I", blob, len_pos)[0]
      payload_start = len_pos + 4
      if 32 <= payload_len <= len(blob) - payload_start:
        sample = blob[payload_start : payload_start + min(64, payload_len)]
        if _BASE64_RE.match(sample.strip()):
          return blob[payload_start : payload_start + payload_len]
    pos = blob.find(pattern, pos + 1)
  return None


def _extract_english_localization(zf: zipfile.ZipFile) -> dict[str, str]:
  """Find the plain-UTF-8 English ``<Localization>`` XML inside ``assets/bin/Data/``."""
  for info in zf.infolist():
    if not info.filename.startswith("assets/bin/Data/"):
      continue
    data = zf.read(info.filename)
    if b"<Localization>" not in data or b"WEAPON_KNIVES" not in data:
      continue
    if b">Knives<" not in data and b">Keen Katana<" not in data:
      continue
    start = data.find(b"<Localization>")
    end = data.find(b"</Localization>", start)
    if start == -1 or end == -1:
      continue
    xml_text = data[start : end + len(b"</Localization>")].decode("utf-8", errors="replace")
    root = ET.fromstring(xml_text)
    words: dict[str, str] = {}
    for word in root.findall(".//Word"):
      title = word.attrib.get("Title")
      if title:
        words[title] = (word.text or "").strip().replace("`", "'")
    if len(words) > 1000:
      return words
  return {}


def _extract_encrypted_xmls(zf: zipfile.ZipFile) -> dict[str, str]:
  """Extract and decrypt the core game config XMLs from ``base.apk``."""
  raw_assets: dict[str, bytes] = {}
  for info in zf.infolist():
    if not info.filename.startswith("assets/bin/Data/"):
      continue
    if len(raw_assets) == len(TARGET_ENCRYPTED_ASSETS):
      break
    data = zf.read(info.filename)
    for asset_name in TARGET_ENCRYPTED_ASSETS:
      if asset_name in raw_assets:
        continue
      if asset_name.encode("ascii") not in data:
        continue
      payload = _extract_unity_text_asset(data, asset_name)
      if payload is not None:
        raw_assets[asset_name] = payload

  if "list" not in raw_assets:
    raise ValueError("Could not find encrypted `list` TextAsset in base.apk.")

  sample_ct = base64.b64decode(raw_assets["list"][:128])
  key = base64.b64decode(DEFAULT_XML_AES_KEY_B64)
  iv = base64.b64decode(DEFAULT_XML_AES_IV_B64)
  if not _try_decrypt_prefix(sample_ct, key, iv):
    meta_bytes = zf.read("assets/bin/Data/Managed/Metadata/global-metadata.dat")
    key, iv = recover_xml_cipher(meta_bytes, sample_ct)

  return {name: decrypt_xml_asset(payload, key, iv) for name, payload in raw_assets.items()}


def _clean_name(raw_id: str, localization: dict[str, str]) -> str:
  val = localization.get(raw_id)
  if val:
    if val.isupper() and len(val) > 3:
      return val.title().replace(" Of ", " of ").replace(" The ", " the ")
    return val
  # Humanize IDs like WEAPON_KEEN_KATANA -> Keen Katana as fallback
  stripped = re.sub(r"^(?:WEAPON|ARMOR|HELM|RANGED|MAGIC|PERK_ITEM_SPECIAL|PERK)_", "", raw_id)
  return stripped.replace("_", " ").title()


def _parse_catalog(xmls: dict[str, str], localization: dict[str, str], apk_sha256: str) -> dict[str, Any]:
  list_root = ET.fromstring(xmls["list"])

  # Parse item sets first so each item knows its set membership.
  sets: list[dict[str, Any]] = []
  item_to_set: dict[str, str] = {}
  item_sets_el = list_root.find("ItemSets")
  if item_sets_el is not None:
    for s in item_sets_el:
      set_id = s.attrib.get("Name", "")
      if not set_id:
        continue
      title_key = s.attrib.get("Title", set_id)
      combo_perk = s.attrib.get("DefaultComboPerk", "")
      piece_ids = [c.attrib["Name"] for c in s.findall("./Item") if "Name" in c.attrib]
      for pid in piece_ids:
        item_to_set[pid] = set_id
      sets.append(
        {
          "id": set_id,
          "name": _clean_name(title_key, localization),
          "combo_perk": combo_perk,
          "items": piece_ids,
        }
      )

  # Parse equippable items from list.xml.
  items: list[dict[str, Any]] = []
  items_el = list_root.find("Items")
  if items_el is not None:
    for el in items_el:
      slot = el.attrib.get("Type")
      item_id = el.attrib.get("Name", "")
      if slot not in EQUIPPABLE_SLOTS or not item_id:
        continue
      if item_id in ("Body", "Head", "Fists", "NoRanged", "NoMagic"):
        continue
      if "punchingbag" in item_id.lower() or "alivebag" in item_id.lower():
        continue
      is_hidden = el.attrib.get("Hidden") == "1"
      is_shop_hide = el.attrib.get("ShopHide") == "1"
      # Skip internal/unlocalized dummy items that are neither in localization nor part of any set.
      if is_shop_hide and item_id not in localization and item_id not in item_to_set:
        continue
      level_raw = el.attrib.get("Level", "1")
      level = int(level_raw) if level_raw.isdigit() else 1
      upg_raw = el.attrib.get("UpgradeLevel", "")
      upgrade_level = int(upg_raw) if upg_raw.isdigit() else level * 100
      stat_label = ""
      stat_value = 0
      for attr, label in (
        ("WeaponDamage", "DMG"),
        ("BodyDefense", "DEF"),
        ("HeadDefense", "DEF"),
        ("RangedDamage", "DMG"),
        ("MagicDamage", "MAG"),
      ):
        raw_v = el.attrib.get(attr, "")
        if raw_v.isdigit() and int(raw_v) > 0:
          stat_label = label
          stat_value = int(raw_v)
          break
      items.append(
        {
          "id": item_id,
          "name": _clean_name(item_id, localization),
          "slot": slot,
          "sub_type": el.attrib.get("SubType", ""),
          "level": level,
          "upgrade_level": upgrade_level,
          "stat_label": stat_label,
          "stat_value": stat_value,
          "hidden": is_hidden,
          "shop_hide": is_shop_hide,
          "set_id": item_to_set.get(item_id),
        }
      )

  # Parse perks.xml for display aliases.
  perk_aliases: dict[str, str] = {}
  if "perks" in xmls:
    perks_root = ET.fromstring(xmls["perks"])
    templates: dict[str, str] = {}
    for p in perks_root:
      pname = p.attrib.get("Name", "")
      if not pname:
        continue
      if "Alias" in p.attrib:
        perk_aliases[pname] = p.attrib["Alias"]
      if "Template" in p.attrib:
        templates[pname] = p.attrib["Template"]
    for pname, tmpl in templates.items():
      if pname not in perk_aliases and tmpl in perk_aliases:
        perk_aliases[pname] = perk_aliases[tmpl]

  # Enrich sets with combo perk names.
  for s in sets:
    cp = s["combo_perk"]
    alias = perk_aliases.get(cp, cp)
    s["combo_perk_name"] = _clean_name(alias, localization) if cp else ""

  # Parse forge.xml for legal enchantments per slot and AspectScale per level.
  enchantments: list[dict[str, Any]] = []
  aspect_scale: dict[str, int] = {}
  if "forge" in xmls:
    forge_root = ET.fromstring(xmls["forge"])
    asc_el = forge_root.find("AspectScale")
    if asc_el is not None:
      for a in asc_el:
        lvl = a.attrib.get("MinLevel")
        val = a.attrib.get("Value")
        if lvl and val and lvl.isdigit() and val.isdigit():
          aspect_scale[lvl] = int(val)

    seen_ench: dict[tuple[str, str], dict[str, Any]] = {}
    recipes_el = forge_root.find("Recipes")
    if recipes_el is not None:
      for recipe in recipes_el:
        tier = recipe.attrib.get("Name", "Simple")
        for var in recipe.findall("./Variations/Variation"):
          cond_slots = [c.attrib["Type"] for c in var.findall("./Conditions/Item") if "Type" in c.attrib]
          slots = cond_slots or list(EQUIPPABLE_SLOTS)
          for perk_el in var.findall("./Enchantments/Perk"):
            pid = perk_el.attrib.get("Name", "")
            if not pid:
              continue
            has_aspect = perk_el.find("Set") is not None
            key = (tier, pid)
            if key not in seen_ench:
              alias = perk_aliases.get(pid, pid)
              seen_ench[key] = {
                "id": pid,
                "name": _clean_name(alias, localization),
                "tier": tier,
                "slots": list(slots),
                "has_aspect": has_aspect,
              }
            else:
              for sl in slots:
                if sl not in seen_ench[key]["slots"]:
                  seen_ench[key]["slots"].append(sl)
    enchantments = list(seen_ench.values())

  # Parse CharacterProgress.xml for level XP thresholds and player perk tree.
  level_thresholds: dict[str, int] = {}
  perk_tree: list[dict[str, Any]] = []
  if "CharacterProgress" in xmls:
    cp_root = ET.fromstring(xmls["CharacterProgress"])
    thresh_el = cp_root.find("Thresholds")
    if thresh_el is not None:
      for t in thresh_el:
        lvl = t.attrib.get("Level")
        exp = t.attrib.get("Exp")
        if lvl and exp and lvl.isdigit() and exp.isdigit():
          level_thresholds[lvl] = int(exp)
    pt_el = cp_root.find("PerkTree")
    if pt_el is not None:
      for lvl_node in pt_el:
        lvl_val = lvl_node.attrib.get("Value")
        if not lvl_val or not lvl_val.isdigit():
          continue
        perk_tree.append(
          {
            "level": int(lvl_val),
            "perks": [c.attrib["Name"] for c in lvl_node.findall("./Perk") if "Name" in c.attrib],
            "upgrades": [c.attrib["Name"] for c in lvl_node.findall("./Upgrade") if "Name" in c.attrib],
          }
        )

  # Parse stages.xml for ZONE_1..ZONE_7 battles and fights.
  zones: list[dict[str, Any]] = []
  if "stages" in xmls:
    st_root = ET.fromstring(xmls["stages"])
    for z in st_root.findall("./Zones/Zone"):
      zname = z.attrib.get("Name", "")
      if not re.fullmatch(r"ZONE_\d+", zname):
        continue
      battles: list[dict[str, Any]] = []
      for b in z.findall("./Battle"):
        bname = b.attrib.get("Name", "")
        if not bname:
          continue
        fights = [f.attrib["Name"] for f in b.findall("./Fight") if "Name" in f.attrib]
        battles.append({"name": bname, "fights": fights})
      zones.append({"name": zname, "battles": battles})

  local_gems_limit = 20000
  if "config_cdn" in xmls:
    cdn_root = ET.fromstring(xmls["config_cdn"])
    lgl = cdn_root.find("LocalGemsLimit")
    if lgl is not None and lgl.attrib.get("Value", "").isdigit():
      local_gems_limit = int(lgl.attrib["Value"])

  return {
    "schema_version": SCHEMA_VERSION,
    "apk_sha256": apk_sha256,
    "items": items,
    "sets": sets,
    "enchantments": enchantments,
    "aspect_scale": aspect_scale,
    "level_thresholds": level_thresholds,
    "perk_tree": perk_tree,
    "zones": zones,
    "local_gems_limit": local_gems_limit,
  }


def find_local_base_apk(work_dir: Path = Path(".local/apk")) -> Path | None:
  """Find a locally pulled ``base.apk`` (or XAPK bundle) under ``work_dir``."""
  root = work_dir.resolve()
  for rel in ("stock/base.apk", "signed/base.apk", "base.apk"):
    candidate = root / rel
    if candidate.is_file():
      return candidate
  if root.is_dir():
    for xapk in sorted(root.glob("*.xapk")):
      if xapk.is_file():
        return xapk
  return None


def load_catalog(
  apk_path: Path | None = None,
  *,
  work_dir: Path = Path(".local/apk"),
  cache_path: Path | None = None,
  force_refresh: bool = False,
) -> dict[str, Any]:
  """Load the parsed catalog from cache or extract it from ``base.apk``."""
  resolved_apk = apk_path.resolve() if apk_path is not None else find_local_base_apk(work_dir)
  if resolved_apk is None or not resolved_apk.is_file():
    raise FileNotFoundError(
      f"No local base.apk found under {work_dir}. Run `uv run sf2mod setup` first or pass `--apk <path>`."
    )

  apk_hash = _file_sha256(resolved_apk)
  cache = cache_path.resolve() if cache_path is not None else (work_dir.resolve() / "catalog.json")
  if not force_refresh and cache.is_file():
    try:
      cached = json.loads(cache.read_text(encoding="utf-8"))
      if cached.get("schema_version") == SCHEMA_VERSION and cached.get("apk_sha256") == apk_hash:
        return cached
    except (OSError, json.JSONDecodeError):
      pass

  with _open_base_apk(resolved_apk) as zf:
    localization = _extract_english_localization(zf)
    xmls = _extract_encrypted_xmls(zf)

  catalog = _parse_catalog(xmls, localization, apk_hash)
  cache.parent.mkdir(parents=True, exist_ok=True)
  cache.write_text(json.dumps(catalog, indent=2), encoding="utf-8")
  return catalog


def aspect_for_level(catalog: dict[str, Any], level: int, *, bonus: int = 30) -> int:
  """Return a legal enchantment Aspect score for ``level`` (clamped to catalog bounds)."""
  scale: dict[str, int] = catalog.get("aspect_scale", {})
  if not scale:
    return 1867 + bonus
  levels = sorted(int(k) for k in scale)
  chosen = levels[0]
  for lvl in levels:
    if lvl <= level:
      chosen = lvl
  return scale[str(chosen)] + bonus


def resolve_item(catalog: dict[str, Any], query: str) -> dict[str, Any]:
  """Resolve an item by exact ID or case-insensitive ID/display-name match."""
  q = query.strip()
  q_lower = q.lower()
  items: list[dict[str, Any]] = catalog.get("items", [])
  for item in items:
    if item["id"].lower() == q_lower:
      return item
  exact_name = [item for item in items if item["name"].lower() == q_lower]
  if len(exact_name) == 1:
    return exact_name[0]
  partial = [item for item in items if q_lower in item["id"].lower() or q_lower in item["name"].lower()]
  if len(partial) == 1:
    return partial[0]
  if not partial:
    raise ValueError(f"Unknown item {query!r}. Run `uv run sf2mod catalog --search {query}` to browse items.")
  sample = ", ".join(f"{i['id']} ({i['name']})" for i in partial[:6])
  raise ValueError(f"Ambiguous item {query!r}; matches: {sample}")


def resolve_set(catalog: dict[str, Any], query: str) -> dict[str, Any]:
  """Resolve an item set (e.g. ``MONK_SET`` or ``Monk``) from the catalog."""
  q_lower = query.strip().lower()
  sets: list[dict[str, Any]] = catalog.get("sets", [])
  for s in sets:
    if s["id"].lower() == q_lower or s["name"].lower() == q_lower:
      return s
  partial = [s for s in sets if q_lower in s["id"].lower() or q_lower in s["name"].lower()]
  if len(partial) == 1:
    return partial[0]
  if not partial:
    avail = ", ".join(s["id"] for s in sets)
    raise ValueError(f"Unknown set {query!r}. Available sets: {avail}")
  sample = ", ".join(f"{s['id']} ({s['name']})" for s in partial[:6])
  raise ValueError(f"Ambiguous set {query!r}; matches: {sample}")


def resolve_enchantment(catalog: dict[str, Any], slot: str, query: str) -> dict[str, Any]:
  """Resolve an enchantment by exact perk ID or display name compatible with ``slot``."""
  q_lower = query.strip().lower()
  slot_norm = slot.strip().capitalize()
  enchs: list[dict[str, Any]] = catalog.get("enchantments", [])
  compatible = [e for e in enchs if slot_norm in e["slots"]]

  for e in compatible:
    if e["id"].lower() == q_lower:
      return e
  exact_name = [e for e in compatible if e["name"].lower() == q_lower]
  if len(exact_name) == 1:
    return exact_name[0]
  partial = [e for e in compatible if q_lower in e["id"].lower() or q_lower in e["name"].lower()]
  if len(partial) == 1:
    return partial[0]
  if not partial:
    avail = ", ".join(sorted({e["name"] for e in compatible}))
    raise ValueError(f"Unknown enchantment {query!r} for slot {slot_norm}. Available: {avail}")
  sample = ", ".join(f"{e['id']} ({e['name']})" for e in partial[:6])
  raise ValueError(f"Ambiguous enchantment {query!r} for {slot_norm}; matches: {sample}")
