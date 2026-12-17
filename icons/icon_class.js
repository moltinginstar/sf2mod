// Item -> icon class. Rules match on the catalog's sub_type (and name for magic),
// so items added in future game versions still land on a sensible icon; anything
// unmatched falls back to its slot's default.
const ICON_RULES = {
  Weapon: [
    ["chain", /nunchaku|kusarigama|chain|flail/],
    ["gun", /rifle|musket|gun|pistol/],
    ["claws", /claw|knuckle|fist|gauntlet/],
    ["fan", /fan/],
    ["scythe", /scythe|sickle|shuanggou|hook/],
    ["axe", /axe/],
    ["hammer", /hammer|blunt|cudgel|knobstick|mace|club/],
    ["spear", /spear|glaive|naginata|yari|trident|halberd|lance|pike/],
    ["staff", /staff|baton|tonfa|pole|stick|bo$/],
    ["dagger", /dagger|knife|knives|sai$|katar|keris|kris|tanto/],
    ["katana", /katana|saber|sabre|machete|scimitar/],
  ],
  Ranged: [
    ["chakram", /chakram|saw|ring|disc|wheel/],
    ["kunai", /kunai|needle|dart|arrow|senbon/],
    ["bomb", /mine|bomb|skull|grenade|explosive/],
    ["blaster", /blaster|gun|pistol|laser/],
  ],
  Magic: [
    ["fire", /fire|volcano|sun|helios|flame|lava|burn/],
    ["ice", /ice|snow|cold|frost|freez/],
    ["wind", /wind|storm|tornado|gust|cyclone/],
    ["dark", /dark|revenant|vodoo|voodoo|hunger|death|shadow|curse/],
    ["water", /water|tide|wave|bubble/],
    ["lightning", /lightning|energy|ray|electr|thunder|shock|volt/],
    ["nature", /root|flower|thorn|mushroom|seed|leaf|vine|spore/],
    ["earth", /ground|asteroid|kick|bomb|rock|stone|punch|quake/],
  ],
};
const ICON_FALLBACK = {
  Weapon: "sword",
  Ranged: "shuriken",
  Magic: "arcane",
  Armor: "armor",
  Helm: "helm",
};

function iconClass(item) {
  const slot = item.slot || "Weapon";
  const text =
    `${item.sub_type || ""} ${slot === "Magic" ? item.name || "" : ""}`.toLowerCase();
  for (const [cls, re] of ICON_RULES[slot] || []) if (re.test(text)) return cls;
  return ICON_FALLBACK[slot] || "sword";
}
