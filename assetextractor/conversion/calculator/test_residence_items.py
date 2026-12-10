"""Acceptance checks for the residence-item data of params.js (docs/handoff-residence-items.md).

Run:
    uv run python -m assetextractor.conversion.calculator.test_residence_items [path/to/params.js]

Defaults to ../anno-117-calculator/js/params.js. Exits with code 1 on failure.
The expected values are those of the playtest-independent release data the hand-off was written
against; a new game version can legitimately change them.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

PREFIX = "if(window.params == null)window.params="
DEFAULT_PATH = Path(__file__).resolve().parents[3].parent / "anno-117-calculator" / "js" / "params.js"

# item GUID -> GUID of its island-wide (heroic) effect (hand-off section 1)
HEROIC_PAIRS = {
    160048: 166439, 160051: 166441, 160054: 166443, 160057: 166445, 160060: 166447, 160063: 166449,
    160066: 166451, 160072: 166453, 160075: 166455, 160078: 166457, 160081: 166459, 160084: 166461,
    160087: 166463, 160090: 166465, 160093: 166467, 160488: 166415, 160491: 166471, 160494: 166473,
    160497: 166475, 160500: 166477, 160507: 166479, 160510: 166481, 160513: 166483, 160516: 166485,
    160519: 166487, 160522: 166489, 160525: 166491, 160531: 166495, 160534: 166497, 185142: 185149,
    185162: 185132, 185129: 185132, 185136: 185139, 185170: 185173,
}
# Heroic effects whose buffs are AreaBuff assets without building effect (trade-reward items; no target listed).
# They are not exported: items naming them carry no heroicEffect, which the calculator treats as no island-wide effect.
AREA_BUFF_ONLY = {160063, 160084, 160494, 185142, 185136}
QUALIFYING_ITEMS = [
    51829, 51835, 149292, 155327, 159054, 160066, 160072, 160084, 160093, 160507, 160516, 160519,
    160522, 160534, 175090, 180653,
]
AREA_ITEMS = [51366, 51635, 51607, 51446, 44084, 51639]
WONDER_EFFECTS = [95709, 137876, 153864, 166463]
# Factories flagged isRiverEmbankment (docs/handoff-river-embarkment-factories.md): Building.TerrainType2 = Embankment
RIVER_EMBANKMENT_FACTORIES = {
    151998, 152064, 151999, 152000, 151997, 155404, 155405, 155406, 155409, 155408, 155407,
}


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")[len(PREFIX):])


def check(params: dict) -> list[str]:
    errors: list[str] = []
    items = {i["guid"]: i for i in params["items"]}
    effects = {e["guid"]: e for e in params["effects"]}
    buffs = {b["guid"]: b for b in params["buildingBuffs"]}

    for guid, item in items.items():
        if "allocation" not in item:
            errors.append(f"item {guid} has no allocation")

    heroic = {guid: i["heroicEffect"] for guid, i in items.items() if "heroicEffect" in i}
    for item_guid, effect_guid in HEROIC_PAIRS.items():
        if item_guid not in items:
            errors.append(f"heroic item {item_guid} missing from items")
        elif item_guid in AREA_BUFF_ONLY:
            if item_guid in heroic:
                errors.append(f"item {item_guid} names a heroic effect that has no building buff")
        elif heroic.get(item_guid) != effect_guid:
            errors.append(f"item {item_guid}: heroicEffect {heroic.get(item_guid)} != {effect_guid}")
    for item_guid in set(heroic) - set(HEROIC_PAIRS):
        errors.append(f"item {item_guid} has unexpected heroicEffect {heroic[item_guid]}")

    for effect_guid in sorted(set(heroic.values())):
        effect = effects.get(effect_guid)
        if effect is None:
            errors.append(f"heroic effect {effect_guid} missing from effects")
            continue
        if effect.get("source") != "mythical-item":
            errors.append(f"heroic effect {effect_guid} has source {effect.get('source')}")

    for effect_guid in sorted(set(heroic.values()) | set(WONDER_EFFECTS)):
        effect = effects.get(effect_guid)
        if effect is None:
            errors.append(f"effect {effect_guid} missing")
        else:
            if not effect["buffs"]:
                errors.append(f"effect {effect_guid} has no buffs")
            errors.extend(
                f"effect {effect_guid}: buff {b} missing from buildingBuffs" for b in effect["buffs"] if b not in buffs
            )

    for guid in QUALIFYING_ITEMS + AREA_ITEMS:
        if guid not in items:
            errors.append(f"item {guid} missing")

    for guid in QUALIFYING_ITEMS:
        item = items.get(guid)
        if item is None:
            continue
        all_buffs = [buffs[b] for b in item["buffs"] + item.get("boostBuffs", []) if b in buffs]
        all_buffs += [
            buffs[nested]
            for buff in all_buffs
            if buff.get("functionalEffect") in effects
            for nested in effects[buff["functionalEffect"]]["buffs"]
            if nested in buffs
        ]
        if heroic.get(guid) in effects:
            all_buffs += [buffs[b] for b in effects[heroic[guid]]["buffs"] if b in buffs]

        def residence_relevant(buff: dict) -> bool:
            return bool(
                buff.get("consumptionModifierInPercent")
                or any(g.get("amountInPercent") and g.get("product") for g in buff.get("goodConsumptionUpgrade", []))
                or buff.get("population")
                or buff.get("attributes", {}).get("Population")
                or any("Population" in n["attributes"] for n in buff.get("needAttributes", []))
            )

        if not any(residence_relevant(b) for b in all_buffs):
            errors.append(f"item {guid} has no consumption/residents buff")

    for buff in buffs.values():
        if "needAttributes" not in buff or "functionalEffect" not in buff:
            errors.append(f"buff {buff['guid']} lacks needAttributes/functionalEffect")
            break

    flagged = {f["guid"] for f in params["factories"] if f.get("isRiverEmbankment")}
    if flagged != RIVER_EMBANKMENT_FACTORIES:
        errors.append(
            f"isRiverEmbankment factories differ: missing {sorted(RIVER_EMBANKMENT_FACTORIES - flagged)}, "
            f"unexpected {sorted(flagged - RIVER_EMBANKMENT_FACTORIES)}"
        )
    print(f"isRiverEmbankment factories ({len(flagged)}): {sorted(flagged)}")
    return errors


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PATH
    errors = check(load(path))
    for error in errors:
        print("FAIL", error)
    print(f"{len(errors)} violation(s) in {path}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
