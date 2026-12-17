"""In-place XML inspection and patching for Shadow Fight 2 ``users.xml`` saves.

All edits patch raw XML text rather than re-serializing via ElementTree so
attribute order, indentation, BOM, and ``<Tag />`` self-closing spacing stay
exact (required so ``hash_users_xml.normalized_xml_text`` matches .NET
``XmlDocument.OuterXml``).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from apk_catalog import (
  EQUIPPABLE_SLOTS,
  aspect_for_level,
  resolve_enchantment,
  resolve_item,
  resolve_set,
)

UTF8_BOM = b"\xef\xbb\xbf"

_WARRIOR_TAG_RE = re.compile(r"<Warrior\b[^>]*>")
_CURRENCIES_TAG_RE = re.compile(r"<Currencies\b[^>]*>")
_UNLIMITED_ENERGY_RE = re.compile(r'<Item\b[^>]*\bName="Unlimited_Energy"[^>]*/>')
_ITEMS_OPEN_RE = re.compile(r"([ \t]*)<Items>")

DEFAULT_MAX_COINS = 500_000_000
DEFAULT_MAX_GEMS = 500_000
DEFAULT_MAX_ORBS = 999_999
DEFAULT_MAX_SET = "MONK_SET"

SLOT_PLACEHOLDERS = {
  "Weapon": "Fists",
  "Armor": "Body",
  "Helm": "Head",
  "Ranged": "NoRanged",
  "Magic": "NoMagic",
}

_DEFAULT_SLOT_ENCHANTMENTS = {
  "Weapon": "PERK_ITEM_SPECIAL_BLEEDING_WEAPON",
  "Armor": "PERK_ITEM_SPECIAL_SHIELDING_ARMOR",
  "Helm": "PERK_ITEM_SPECIAL_DAMAGE_RETURN_HELM",
  "Ranged": "PERK_ITEM_SPECIAL_FRENZY_RANGED",
  "Magic": "PERK_ITEM_SPECIAL_LIFESTEAL_MAGIC",
}


def _get_attr(tag: str, name: str) -> str | None:
  match = re.search(rf'\b{re.escape(name)}="([^"]*)"', tag)
  return match.group(1) if match else None


def _set_attr(tag: str, name: str, value: str) -> str:
  pattern = re.compile(rf'(\b{re.escape(name)}=")([^"]*)(")')
  if pattern.search(tag):
    return pattern.sub(lambda m: f"{m.group(1)}{value}{m.group(3)}", tag, count=1)
  if tag.endswith(" />"):
    return f'{tag[:-3]} {name}="{value}" />'
  if tag.endswith("/>"):
    return f'{tag[:-2]} {name}="{value}" />'
  return f'{tag[:-1]} {name}="{value}">'


def _detect_newline(text: str) -> str:
  return "\r\n" if "\r\n" in text else "\n"


def _item_element_regex(item_id: str) -> re.Pattern[str]:
  escaped = re.escape(item_id)
  return re.compile(rf'(<Item\b[^>]*?\bName="{escaped}"[^>]*?)(?:/>|>(.*?)</Item>)', re.DOTALL)


def _find_item_match(text: str, item_id: str) -> re.Match[str] | None:
  items_start = text.find("<Items>")
  items_end = text.find("</Items>", items_start) if items_start != -1 else -1
  if items_start == -1 or items_end == -1:
    return None
  return _item_element_regex(item_id).search(text, items_start, items_end)


def _ensure_item(
  text: str,
  item_id: str,
  *,
  upgrade_level: int,
  equipped: bool | None = None,
) -> tuple[str, bool]:
  """Ensure ``<Item Name="item_id" ...>`` exists inside ``<Items>``; returns (text, created)."""
  match = _find_item_match(text, item_id)
  if match is not None:
    open_head = match.group(1)
    body = match.group(2)
    is_self_closing = body is None
    open_tag = (open_head + "/>") if is_self_closing else (open_head + ">")
    open_tag = _set_attr(open_tag, "Count", "1")
    open_tag = _set_attr(open_tag, "UpgradeLevel", str(upgrade_level))
    open_tag = _set_attr(open_tag, "DeliveryTime", "-1")
    open_tag = _set_attr(open_tag, "DeliveryUpgradeLevel", "-1")
    if equipped is not None:
      open_tag = _set_attr(open_tag, "Equipped", "1" if equipped else "0")
    replacement = open_tag if is_self_closing else f"{open_tag}{body}</Item>"
    return text[: match.start()] + replacement + text[match.end() :], False

  items_match = _ITEMS_OPEN_RE.search(text)
  if not items_match:
    raise ValueError("Could not find <Items> section in users.xml.")
  indent = items_match.group(1) + "  "
  nl = _detect_newline(text)
  eq_val = "1" if equipped else "0"
  line = (
    f'{nl}{indent}<Item Name="{item_id}" Equipped="{eq_val}" Count="1" '
    f'UpgradeLevel="{upgrade_level}" DeliveryTime="-1" DeliveryUpgradeLevel="-1" AcquireType="Upgrade" />'
  )
  return text[: items_match.end()] + line + text[items_match.end() :], True


def _set_item_equipped_flag(text: str, item_id: str, equipped: bool) -> str:
  match = _find_item_match(text, item_id)
  if match is None:
    return text
  open_head = match.group(1)
  body = match.group(2)
  is_self_closing = body is None
  open_tag = (open_head + "/>") if is_self_closing else (open_head + ">")
  open_tag = _set_attr(open_tag, "Equipped", "1" if equipped else "0")
  replacement = open_tag if is_self_closing else f"{open_tag}{body}</Item>"
  return text[: match.start()] + replacement + text[match.end() :]


def _remove_item(text: str, item_id: str) -> tuple[str, bool]:
  """Remove ``<Item Name="item_id" ...>`` from ``<Items>``; returns (text, removed)."""
  match = _find_item_match(text, item_id)
  if match is None:
    return text, False
  start = match.start()
  end = match.end()
  # Strip leading whitespace on the same line and the preceding newline if the element owns the line.
  line_start = text.rfind("\n", 0, start)
  if line_start != -1 and text[line_start + 1 : start].strip() == "":
    start = line_start - 1 if line_start > 0 and text[line_start - 1] == "\r" else line_start
  return text[:start] + text[end:], True


def _apply_enchantment_to_item(
  text: str,
  item_id: str,
  perk_id: str,
  *,
  aspect: int | None,
) -> str:
  """Apply a regular (aspect != None) or mythical (aspect is None) enchantment to ``item_id``.

  Keeps at most one regular enchantment and one mythical enchantment per item
  so the game's integrity check never flags excess enchantments.
  """
  match = _find_item_match(text, item_id)
  if match is None:
    raise ValueError(f"Item {item_id!r} is not in <Items>; add it before enchanting.")

  nl = _detect_newline(text)
  line_start = text.rfind("\n", 0, match.start()) + 1
  indent_match = re.match(r"[ \t]*", text[line_start : match.start()])
  item_indent = indent_match.group(0) if indent_match else "        "

  open_head = match.group(1).rstrip()
  body = match.group(2)

  existing_perks: list[tuple[str, int | None]] = []
  if body:
    try:
      wrapped = ET.fromstring(f"<Item>{body}</Item>")
      ench_el = wrapped.find("Enchantments")
      if ench_el is not None:
        for p in ench_el.findall("Perk"):
          pname = p.attrib.get("Name", "")
          if not pname:
            continue
          set_el = p.find("Set")
          p_aspect = (
            int(set_el.attrib["Aspect"]) if (set_el is not None and set_el.attrib.get("Aspect", "").isdigit()) else None
          )
          existing_perks.append((pname, p_aspect))
    except ET.ParseError:
      existing_perks = []

  # Replace same kind (regular replaces regular; mythical replaces mythical).
  kept = [
    (pname, p_aspect)
    for pname, p_aspect in existing_perks
    if (p_aspect is None) != (aspect is None) and pname != perk_id
  ]
  kept.append((perk_id, aspect))

  lines = [f"{open_head}>", f"{item_indent}  <Enchantments>"]
  for pname, p_aspect in kept:
    if p_aspect is not None:
      lines.append(f'{item_indent}    <Perk Name="{pname}">')
      lines.append(f'{item_indent}      <Set Aspect="{p_aspect}" />')
      lines.append(f"{item_indent}    </Perk>")
    else:
      lines.append(f'{item_indent}    <Perk Name="{pname}" />')
  lines.append(f"{item_indent}  </Enchantments>")
  lines.append(f"{item_indent}</Item>")
  replacement = nl.join(lines)
  return text[: match.start()] + replacement + text[match.end() :]


def _upsert_section(text: str, section_tag: str, inner_lines: list[str]) -> str:
  """Replace ``<section_tag>...</section_tag>`` or ``<section_tag />``, or insert before ``</Warrior>``."""
  nl = _detect_newline(text)
  pattern = re.compile(
    rf"([ \t]*)<{section_tag}\b[^>]*>(?:.*?)</{section_tag}>|([ \t]*)<{section_tag}\b[^>]*/>", re.DOTALL
  )
  match = pattern.search(text)
  indent = (match.group(1) or match.group(2) or "      ") if match else "      "
  if inner_lines:
    body = nl.join(f"{indent}  {line}" for line in inner_lines)
    block = f"{indent}<{section_tag}>{nl}{body}{nl}{indent}</{section_tag}>"
  else:
    block = f"{indent}<{section_tag} />"

  if match is not None:
    return text[: match.start()] + block + text[match.end() :]
  close_idx = text.find("</Warrior>")
  if close_idx == -1:
    raise ValueError("Could not find </Warrior> closing tag in users.xml.")
  return text[:close_idx] + nl + block + nl + text[close_idx:]


def inspect_save_text(text: str, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
  """Parse key stats, equipped loadout, and owned items from ``users.xml`` text."""
  root = ET.fromstring(text.lstrip("\ufeff"))
  warrior = root.find(".//Warrior")
  if warrior is None:
    raise ValueError("Could not find <Warrior> element in users.xml.")

  item_meta = {i["id"]: i for i in catalog.get("items", [])} if catalog else {}
  ench_meta = {e["id"]: e for e in catalog.get("enchantments", [])} if catalog else {}
  set_meta = {s["combo_perk"]: s for s in catalog.get("sets", []) if s.get("combo_perk")} if catalog else {}

  denom_raw = warrior.attrib.get("DenominationDigits", "0")
  denom = int(denom_raw) if denom_raw.isdigit() else 0
  money_raw = int(warrior.attrib.get("Money", "0") or "0")
  coins = money_raw // (10**denom) if denom else money_raw
  gems = int(warrior.attrib.get("Bonus", "0") or "0")
  level = int(warrior.attrib.get("Level", "1") or "1")
  experience = int(warrior.attrib.get("Experience", "0") or "0")

  curr = warrior.find("Currencies")
  orbs = {
    "green": int(curr.attrib.get("ForgeMaterial1", "0") or "0") if curr is not None else 0,
    "red": int(curr.attrib.get("ForgeMaterial2", "0") or "0") if curr is not None else 0,
    "purple": int(curr.attrib.get("ForgeMaterial3", "0") or "0") if curr is not None else 0,
  }

  owned_items: dict[str, dict[str, Any]] = {}
  unlimited_energy = False
  items_el = warrior.find("Items")
  if items_el is not None:
    for item_el in items_el.findall("Item"):
      name = item_el.attrib.get("Name", "")
      if not name:
        continue
      if name == "Unlimited_Energy" and item_el.attrib.get("Equipped") == "1":
        unlimited_energy = True
      enchs: list[dict[str, Any]] = []
      ench_el = item_el.find("Enchantments")
      if ench_el is not None:
        for p in ench_el.findall("Perk"):
          pid = p.attrib.get("Name", "")
          if not pid:
            continue
          set_el = p.find("Set")
          asp = (
            int(set_el.attrib["Aspect"]) if (set_el is not None and set_el.attrib.get("Aspect", "").isdigit()) else None
          )
          display = (
            ench_meta[pid]["name"]
            if pid in ench_meta
            else (set_meta[pid]["combo_perk_name"] if pid in set_meta else pid)
          )
          enchs.append({"id": pid, "name": display, "aspect": asp})
      upg_raw = item_el.attrib.get("UpgradeLevel", "0")
      meta = item_meta.get(name, {})
      owned_items[name] = {
        "id": name,
        "name": meta.get("name", name),
        "slot": meta.get("slot"),
        "equipped": item_el.attrib.get("Equipped") == "1",
        "upgrade_level": int(upg_raw) if upg_raw.isdigit() else 0,
        "enchantments": enchs,
      }

  loadout: dict[str, dict[str, Any]] = {}
  for slot in EQUIPPABLE_SLOTS:
    item_id = warrior.attrib.get(slot, "")
    owned = owned_items.get(item_id)
    meta = item_meta.get(item_id, {})
    loadout[slot] = {
      "id": item_id,
      "name": (owned["name"] if owned else meta.get("name", item_id)) or item_id,
      "upgrade_level": owned["upgrade_level"] if owned else 0,
      "enchantments": owned["enchantments"] if owned else [],
    }

  return {
    "level": level,
    "experience": experience,
    "coins": coins,
    "raw_money": money_raw,
    "denomination_digits": denom,
    "gems": gems,
    "orbs": orbs,
    "unlimited_energy": unlimited_energy,
    "eclipse_mode": warrior.attrib.get("EclipseMode", "Off") == "On",
    "current_zone": warrior.attrib.get("CurrentZone", "ZONE_1"),
    "loadout": loadout,
    "owned_count": len(owned_items),
    "owned_ids": sorted(owned_items),
    "owned_items": {
      k: {"upgrade_level": v["upgrade_level"], "enchantments": v["enchantments"]} for k, v in owned_items.items()
    },
  }


def inspect_save_file(path: Path, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
  raw = path.read_bytes()
  text = raw.removeprefix(UTF8_BOM).decode("utf-8")
  return inspect_save_text(text, catalog=catalog)


def _unequip_slot_in_text(text: str, slot: str) -> tuple[str, str | None]:
  """Reset ``slot`` on ``<Warrior>`` to its SF2 placeholder item; returns ``(patched, prev_id)``."""
  if slot not in SLOT_PLACEHOLDERS:
    raise ValueError(f"Unknown equipment slot: {slot!r}.")
  placeholder = SLOT_PLACEHOLDERS[slot]
  wmatch = _WARRIOR_TAG_RE.search(text)
  if not wmatch:
    raise ValueError("Could not find <Warrior ...> tag in users.xml.")
  prev_id = _get_attr(wmatch.group(0), slot)
  if not prev_id or prev_id == placeholder:
    return text, None
  patched = _set_item_equipped_flag(text, prev_id, False)
  if _find_item_match(patched, placeholder) is not None:
    patched = _set_item_equipped_flag(patched, placeholder, True)
  else:
    items_match = _ITEMS_OPEN_RE.search(patched)
    if not items_match:
      raise ValueError("Could not find <Items> section in users.xml.")
    indent = items_match.group(1) + "  "
    nl = _detect_newline(patched)
    placeholder_line = (
      f'{nl}{indent}<Item Name="{placeholder}" Equipped="1" Count="1" '
      'UpgradeLevel="0" DeliveryTime="0" DeliveryUpgradeLevel="-1" AcquireType="Item" />'
    )
    patched = patched[: items_match.end()] + placeholder_line + patched[items_match.end() :]
  wmatch = _WARRIOR_TAG_RE.search(patched)
  assert wmatch is not None
  wtag = _set_attr(wmatch.group(0), slot, placeholder)
  patched = patched[: wmatch.start()] + wtag + patched[wmatch.end() :]
  return patched, prev_id


def _require_non_negative_int(value: Any, label: str) -> int:
  if isinstance(value, bool) or not isinstance(value, int) or value < 0:
    raise ValueError(f"{label} must be a non-negative integer (got {value!r}).")
  return value


def patch_users_xml_text(
  text: str,
  *,
  coins: int | None = None,
  raw_money: int | None = None,
  gems: int | None = None,
  level: int | None = None,
  green_orbs: int | None = None,
  red_orbs: int | None = None,
  purple_orbs: int | None = None,
  unlimited_energy: bool | None = None,
  eclipse_mode: bool | None = None,
  add_items: list[str] | None = None,
  remove_items: list[str] | None = None,
  add_sets: list[str] | None = None,
  equip_items: list[str] | None = None,
  unequip_slots: list[str] | None = None,
  upgrade_equipped: bool = False,
  enchantments: list[tuple[str, str]] | None = None,
  catalog: dict[str, Any] | None = None,
) -> tuple[str, list[str]]:
  """Patch selected fields in ``users.xml`` in-place without reserializing XML.

  Returns ``(patched_text, change_summary_lines)``.
  """
  if coins is not None and raw_money is not None:
    raise ValueError("Pass either coins or raw_money, not both.")

  warrior_match = _WARRIOR_TAG_RE.search(text)
  if not warrior_match:
    raise ValueError("Could not find <Warrior ...> tag in users.xml.")

  changes: list[str] = []
  warrior_tag = warrior_match.group(0)
  current_level_str = _get_attr(warrior_tag, "Level") or "1"
  effective_level = int(current_level_str) if current_level_str.isdigit() else 1

  if coins is not None:
    coins = _require_non_negative_int(coins, "Coins")
    denom_str = _get_attr(warrior_tag, "DenominationDigits")
    denom = int(denom_str) if denom_str and denom_str.isdigit() else 0
    scaled = coins * (10**denom)
    warrior_tag = _set_attr(warrior_tag, "Money", str(scaled))
    if denom:
      changes.append(f"Money={scaled} ({coins} coins with DenominationDigits={denom})")
    else:
      changes.append(f"Money={scaled}")
  elif raw_money is not None:
    raw_money = _require_non_negative_int(raw_money, "Raw money")
    warrior_tag = _set_attr(warrior_tag, "Money", str(raw_money))
    changes.append(f"Money={raw_money}")

  if gems is not None:
    gems = _require_non_negative_int(gems, "Gems")
    warrior_tag = _set_attr(warrior_tag, "Bonus", str(gems))
    changes.append(f"Bonus={gems} (gems)")

  if level is not None:
    if isinstance(level, bool) or not isinstance(level, int) or not 1 <= level <= 52:
      raise ValueError(f"Level must be an integer between 1 and 52 (got {level!r}).")
    effective_level = level
    warrior_tag = _set_attr(warrior_tag, "Level", str(level))
    if catalog and str(level) in catalog.get("level_thresholds", {}):
      exp = catalog["level_thresholds"][str(level)]
      warrior_tag = _set_attr(warrior_tag, "Experience", str(exp))
      changes.append(f"Level={level} (Experience={exp})")
    else:
      changes.append(f"Level={level}")

  if eclipse_mode is not None:
    warrior_tag = _set_attr(warrior_tag, "EclipseMode", "On" if eclipse_mode else "Off")
    if eclipse_mode:
      warrior_tag = _set_attr(warrior_tag, "ShowForge", "1")
    changes.append(f"EclipseMode={'On' if eclipse_mode else 'Off'}")

  patched = text[: warrior_match.start()] + warrior_tag + text[warrior_match.end() :]

  orb_updates = {
    "ForgeMaterial1": _require_non_negative_int(green_orbs, "Green orbs") if green_orbs is not None else None,
    "ForgeMaterial2": _require_non_negative_int(red_orbs, "Red orbs") if red_orbs is not None else None,
    "ForgeMaterial3": _require_non_negative_int(purple_orbs, "Purple orbs") if purple_orbs is not None else None,
  }
  active_orbs = {k: v for k, v in orb_updates.items() if v is not None}
  if active_orbs:
    curr_match = _CURRENCIES_TAG_RE.search(patched)
    if curr_match:
      curr_tag = curr_match.group(0)
      for attr, val in active_orbs.items():
        curr_tag = _set_attr(curr_tag, attr, str(val))
        changes.append(f"{attr}={val}")
      patched = patched[: curr_match.start()] + curr_tag + patched[curr_match.end() :]
    else:
      attrs = " ".join(f'{k}="{v}"' for k, v in active_orbs.items())
      for attr, val in active_orbs.items():
        changes.append(f"{attr}={val}")
      nl = _detect_newline(patched)
      insertion = f"{nl}      <Currencies {attrs} />"
      close_idx = patched.find("</Warrior>")
      if close_idx == -1:
        raise ValueError("Could not find </Warrior> closing tag in users.xml.")
      patched = patched[:close_idx] + insertion + nl + patched[close_idx:]

  if unlimited_energy is not None:
    ue_match = _UNLIMITED_ENERGY_RE.search(patched)
    if unlimited_energy:
      if ue_match:
        ue_tag = _set_attr(_set_attr(ue_match.group(0), "Equipped", "1"), "Count", "1")
        patched = patched[: ue_match.start()] + ue_tag + patched[ue_match.end() :]
        changes.append("Unlimited_Energy=enabled (updated)")
      else:
        items_match = _ITEMS_OPEN_RE.search(patched)
        if not items_match:
          raise ValueError("Could not find <Items> section in users.xml.")
        indent = items_match.group(1) + "  "
        nl = _detect_newline(patched)
        ue_line = (
          f'{nl}{indent}<Item Name="Unlimited_Energy" Equipped="1" Count="1" '
          'UpgradeLevel="0" DeliveryTime="0" DeliveryUpgradeLevel="-1" AcquireType="Item" />'
        )
        patched = patched[: items_match.end()] + ue_line + patched[items_match.end() :]
        changes.append("Unlimited_Energy=enabled (added)")
    elif ue_match:
      ue_tag = _set_attr(ue_match.group(0), "Equipped", "0")
      patched = patched[: ue_match.start()] + ue_tag + patched[ue_match.end() :]
      changes.append("Unlimited_Energy=disabled")

  target_upgrade = effective_level * 100 + 40

  # Add requested sets (all pieces + mythical combo perk).
  for set_query in add_sets or []:
    if catalog is None:
      raise ValueError("Adding item sets requires an APK catalog (base.apk).")
    item_set = resolve_set(catalog, set_query)
    for piece_id in item_set["items"]:
      patched, _ = _ensure_item(patched, piece_id, upgrade_level=target_upgrade)
      if item_set.get("combo_perk"):
        patched = _apply_enchantment_to_item(patched, piece_id, item_set["combo_perk"], aspect=None)
    changes.append(f"Set={item_set['id']} ({len(item_set['items'])} pieces)")

  # Add requested individual items.
  for item_query in add_items or []:
    if catalog is not None:
      resolved = resolve_item(catalog, item_query)
      item_id = resolved["id"]
    else:
      item_id = item_query.strip()
    patched, created = _ensure_item(patched, item_id, upgrade_level=target_upgrade)
    changes.append(f"Item={item_id} ({'added' if created else 'upgraded'} to {target_upgrade})")

  # Equip requested items (resolving slot from catalog).
  for equip_query in equip_items or []:
    if catalog is None:
      raise ValueError("Equipping items requires an APK catalog (base.apk) to determine item slots.")
    resolved = resolve_item(catalog, equip_query)
    item_id = resolved["id"]
    slot = resolved["slot"]
    wmatch = _WARRIOR_TAG_RE.search(patched)
    assert wmatch is not None
    wtag = wmatch.group(0)
    prev_id = _get_attr(wtag, slot)
    if prev_id and prev_id != item_id:
      patched = _set_item_equipped_flag(patched, prev_id, False)
    patched, _ = _ensure_item(patched, item_id, upgrade_level=target_upgrade, equipped=True)
    wmatch = _WARRIOR_TAG_RE.search(patched)
    assert wmatch is not None
    wtag = _set_attr(wmatch.group(0), slot, item_id)
    patched = patched[: wmatch.start()] + wtag + patched[wmatch.end() :]
    changes.append(f"Equip[{slot}]={item_id}")

  # Unequip requested slots back to their SF2 placeholder items (Fists/Body/Head/NoRanged/NoMagic).
  for raw_slot in unequip_slots or []:
    slot = str(raw_slot).strip().capitalize()
    patched, prev_id = _unequip_slot_in_text(patched, slot)
    if prev_id:
      changes.append(f"Unequip[{slot}]={prev_id}")

  # Remove requested items (auto-unequipping first if currently equipped).
  for item_query in remove_items or []:
    if catalog is not None:
      resolved = resolve_item(catalog, item_query)
      item_id = resolved["id"]
    else:
      item_id = item_query.strip()
    wmatch = _WARRIOR_TAG_RE.search(patched)
    assert wmatch is not None
    wtag = wmatch.group(0)
    for slot in EQUIPPABLE_SLOTS:
      if _get_attr(wtag, slot) == item_id:
        patched, prev_id = _unequip_slot_in_text(patched, slot)
        if prev_id:
          changes.append(f"Unequip[{slot}]={prev_id}")
        wmatch = _WARRIOR_TAG_RE.search(patched)
        assert wmatch is not None
        wtag = wmatch.group(0)
    patched, removed = _remove_item(patched, item_id)
    if removed:
      changes.append(f"Item={item_id} (removed)")

  # Upgrade all currently equipped items to current player level (only record actual changes).
  if upgrade_equipped:
    wmatch = _WARRIOR_TAG_RE.search(patched)
    assert wmatch is not None
    wtag = wmatch.group(0)
    upgraded_slots: list[str] = []
    for slot in EQUIPPABLE_SLOTS:
      eq_id = _get_attr(wtag, slot)
      if eq_id and eq_id not in ("Body", "Head", "Fists", "NoRanged", "NoMagic"):
        updated, _ = _ensure_item(patched, eq_id, upgrade_level=target_upgrade, equipped=True)
        if updated != patched:
          patched = updated
          upgraded_slots.append(f"{slot}={eq_id}")
    if upgraded_slots:
      changes.append(f"UpgradeEquipped({target_upgrade}): {', '.join(upgraded_slots)}")

  # Apply enchantments: (target, perk_query) where target is a slot name, "all", or an item ID.
  for target_spec, perk_query in enchantments or []:
    if catalog is None:
      raise ValueError("Applying enchantments requires an APK catalog (base.apk).")
    wmatch = _WARRIOR_TAG_RE.search(patched)
    assert wmatch is not None
    wtag = wmatch.group(0)

    slot_norm = target_spec.strip().capitalize()
    targets: list[tuple[str, str]] = []
    if target_spec.strip().lower() == "all":
      for slot in EQUIPPABLE_SLOTS:
        eq_id = _get_attr(wtag, slot)
        if eq_id and eq_id not in ("Body", "Head", "Fists", "NoRanged", "NoMagic"):
          targets.append((slot, eq_id))
    elif slot_norm in EQUIPPABLE_SLOTS:
      eq_id = _get_attr(wtag, slot_norm)
      if not eq_id or eq_id in ("Body", "Head", "Fists", "NoRanged", "NoMagic"):
        raise ValueError(f"No equippable item is currently equipped in slot {slot_norm}.")
      targets.append((slot_norm, eq_id))
    else:
      resolved = resolve_item(catalog, target_spec)
      targets.append((resolved["slot"], resolved["id"]))

    for slot, item_id in targets:
      ench = resolve_enchantment(catalog, slot, perk_query)
      aspect = aspect_for_level(catalog, effective_level) if ench.get("has_aspect") else None
      patched = _apply_enchantment_to_item(patched, item_id, ench["id"], aspect=aspect)
      if aspect is not None:
        changes.append(f"Enchant[{item_id}]={ench['id']} (Aspect={aspect})")
      else:
        changes.append(f"Enchant[{item_id}]={ench['id']} (Mythical)")

  return patched, changes


def build_max_save_text(
  base_text: str,
  catalog: dict[str, Any],
  *,
  coins: int = DEFAULT_MAX_COINS,
  gems: int = DEFAULT_MAX_GEMS,
  orbs: int = DEFAULT_MAX_ORBS,
  equip_set: str = DEFAULT_MAX_SET,
) -> tuple[str, list[str]]:
  """Synthesize a maxed level-52 Titan-unlocked save directly on top of the user's own ``users.xml``.

  Uses ``catalog`` extracted from the user's ``base.apk`` (no hardcoded save template).
  """
  chosen_set = resolve_set(catalog, equip_set)
  patched, changes = patch_users_xml_text(
    base_text,
    coins=coins,
    gems=gems,
    level=52,
    green_orbs=orbs,
    red_orbs=orbs,
    purple_orbs=orbs,
    unlimited_energy=True,
    eclipse_mode=True,
    catalog=catalog,
  )

  # Update Warrior progression attributes for Act VII / Titan unlock.
  wmatch = _WARRIOR_TAG_RE.search(patched)
  if not wmatch:
    raise ValueError("Could not find <Warrior ...> tag in users.xml.")
  wtag = wmatch.group(0)
  for attr, val in (
    ("Tutorial", "END"),
    ("ShowForge", "1"),
    ("ShowUpgrades", "1"),
    ("CurrentZone", "ZONE_7"),
    ("FightIDS", "ZONE_7|C3_FightWithMay|1"),
    ("MapFocus", "ZONE_7|C3_BOSS_TITAN"),
    ("EclipseMode", "On"),
  ):
    wtag = _set_attr(wtag, attr, val)
  patched = patched[: wmatch.start()] + wtag + patched[wmatch.end() :]

  # Grant all non-hidden equippable items + all item sets at level-52 max upgrade (5240).
  max_upgrade = 5240
  set_piece_ids = {pid for s in catalog.get("sets", []) for pid in s.get("items", [])}
  granted_ids: list[str] = []
  for item in catalog.get("items", []):
    if item["hidden"] and item["id"] not in set_piece_ids:
      continue
    patched, _ = _ensure_item(patched, item["id"], upgrade_level=max_upgrade)
    granted_ids.append(item["id"])

  # Equip the chosen set + apply both legal level-52 enchantments and its mythical combo perk.
  item_by_id = {i["id"]: i for i in catalog.get("items", [])}
  max_aspect = aspect_for_level(catalog, 52)
  for piece_id in chosen_set["items"]:
    item_info = item_by_id.get(piece_id)
    if not item_info:
      continue
    slot = item_info["slot"]
    wmatch = _WARRIOR_TAG_RE.search(patched)
    assert wmatch is not None
    prev_id = _get_attr(wmatch.group(0), slot)
    if prev_id and prev_id != piece_id:
      patched = _set_item_equipped_flag(patched, prev_id, False)
    patched, _ = _ensure_item(patched, piece_id, upgrade_level=max_upgrade, equipped=True)
    default_ench = _DEFAULT_SLOT_ENCHANTMENTS.get(slot)
    if default_ench:
      patched = _apply_enchantment_to_item(patched, piece_id, default_ench, aspect=max_aspect)
    if chosen_set.get("combo_perk"):
      patched = _apply_enchantment_to_item(patched, piece_id, chosen_set["combo_perk"], aspect=None)
    wmatch = _WARRIOR_TAG_RE.search(patched)
    assert wmatch is not None
    wtag = _set_attr(wmatch.group(0), slot, piece_id)
    patched = patched[: wmatch.start()] + wtag + patched[wmatch.end() :]

  # Unlock all story battles and mark pre-Titan fights complete from stages.xml.
  battle_lines: list[str] = []
  fight_lines: list[str] = []
  for zone in catalog.get("zones", []):
    zname = zone["name"]
    for battle in zone.get("battles", []):
      bname = battle["name"]
      if bname.endswith("_LOCKED") or bname.startswith("Ambush"):
        continue
      battle_lines.append(f'<Battle Name="{zname}|{bname}|" Locked="0" Hidden="0" ReplayCount="0" />')
      # Leave Titan's final fight (fight 6 of C3_BOSS_TITAN) playable, mark everything leading up to it complete.
      is_titan_boss = zname == "ZONE_7" and bname in ("C3_BOSS_TITAN", "C3_BOSS_TITAN_ECLIPSEMODE", "BOSS_TITAN")
      for fid in battle.get("fights", []):
        if is_titan_boss and fid == "6":
          continue
        if "Duel" in bname or "Survival" in bname:
          continue
        fight_lines.append(
          f'<Fight ID="-1" IDS="{zname}|{bname}|{fid}" CompletedCount="1" LossCount="0" '
          'EclipseCompletedCount="1" EclipseLossCount="0" StoryCount="1" CompletedTime="0" '
          'TimeLeft="0" RandomizeTimeLeft="0" Level="52" />'
        )
  if battle_lines:
    patched = _upsert_section(patched, "Battles", battle_lines)
  if fight_lines:
    patched = _upsert_section(patched, "Fights", fight_lines)

  # Unlock player skill-tree perks from CharacterProgress.xml.
  perk_lines: list[str] = []
  seen_perks: set[str] = set()
  for node in catalog.get("perk_tree", []):
    lvl = node["level"]
    perks = node.get("perks", [])
    if perks:
      choice = perks[0]
      if choice not in seen_perks:
        seen_perks.add(choice)
        if len(perks) > 1:
          perk_lines.append(f'<Perk Level="{lvl}" Name="{choice}" UpgradeLevel="5" />')
        else:
          perk_lines.append(f'<Perk Level="{lvl}" Name="{choice}" />')
  if perk_lines:
    patched = _upsert_section(patched, "Perks", perk_lines)

  changes.append(f"Granted {len(granted_ids)} items, equipped {chosen_set['id']}, unlocked Act VII / Titan")
  return patched, changes


def patch_users_xml_file(path: Path, **kwargs: Any) -> list[str]:
  """Patch a ``users.xml`` file in place, preserving any UTF-8 BOM."""
  raw = path.read_bytes()
  has_bom = raw.startswith(UTF8_BOM)
  text = (raw[len(UTF8_BOM) :] if has_bom else raw).decode("utf-8")
  patched, changes = patch_users_xml_text(text, **kwargs)
  out_bytes = (UTF8_BOM if has_bom else b"") + patched.encode("utf-8")
  path.write_bytes(out_bytes)
  return changes


def apply_max_save_file(path: Path, catalog: dict[str, Any], **kwargs: Any) -> list[str]:
  """Synthesize a maxed save in place over ``path``, preserving any UTF-8 BOM."""
  raw = path.read_bytes()
  has_bom = raw.startswith(UTF8_BOM)
  text = (raw[len(UTF8_BOM) :] if has_bom else raw).decode("utf-8")
  patched, changes = build_max_save_text(text, catalog, **kwargs)
  out_bytes = (UTF8_BOM if has_bom else b"") + patched.encode("utf-8")
  path.write_bytes(out_bytes)
  return changes
