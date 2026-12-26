"""Bind a reward to its original event, slot, merchant or task.
将每项奖励关联到原始事件、掉落栏位、货架或任务。
"""

from collections import Counter, defaultdict

from events import EventIndex, Location, lot_chain
from events.rewards import DIRECT, LOT, SHARED_LOT, TUTORIAL

from .treasure import fixed_stack, reviewed


def _event_key(source):
    site = Location(source["map"], source["eventId"], source["instructionIndex"])
    if "templateEventId" not in source:
        return site, site
    return site, Location(source.get("templateMap") or source["templateFile"],
                          source["templateEventId"], source["templateInstructionIndex"])


def _recipe(recipe, source, item):
    proof = source.get("recipeEvidence", {})
    needs = Counter((r["item"], r["quantity"]) for r in source["needs"] if r.get("role") == "material")
    expected = Counter((r["itemId"], r["quantity"]) for r in recipe["ingredients"])
    return (recipe["productItemId"] == item and recipe["sourceRecipeId"] == proof.get("row")
            and recipe["materialSetId"] == proof.get("materialSet") and not recipe.get("unresolvedIngredients")
            and expected and expected == needs and source["requirements"])


def _slot(raw, table, entry):
    tag = "enemy" if table == "ItemLotParam_enemy" else "map"
    record = raw[tag].get(str(entry["lot"]))
    if not record:
        return False
    expected = (entry.get("sourceCustomWeaponId") or entry.get("nativeItemId")
                or entry.get("sourceParamId") or entry.get("paramId"))
    return any(slot == entry["slot"] and weight > 0 and count > 0 and number == expected
               and category == entry.get("nativeItemCategory", entry.get("sourceItemCategory",
                                            entry.get("category", category)))
               for category, number, slot, count, weight in record[1])


class Proofs:
    def __init__(self, raw: dict, investigation: dict, index: EventIndex, sites: dict, dialogue: dict):
        self.raw = raw
        self.sites = sites
        self.treasure = reviewed(index, dialogue)
        self.instructions = {}
        self.updates = {(row["id"], row["item"]): row for row in investigation["memberUpdates"]}
        self.actors = defaultdict(set)
        self.enables = defaultdict(set)
        for (scene, _), steps in index.events.items():
            gates = set()
            for step in steps:
                if step.opcode == (3, 0) and step.values[:3] == (0, 2, 0):
                    gates.add(step.values[3])
                if step.opcode == (2004, 5) and step.values[1] == 1:
                    self.enables[scene, step.values[0]].update(gates)
        for npc, instances in raw["spawns"].items():
            for scene, part, kind, entity, *_ in instances:
                if kind == "Enemy" and npc in raw["npc"]:
                    self.actors[scene, part].add((npc, entity))
        self.events = {(r.site, r.instruction.location): r.values
                       for r in index.resolve(LOT, SHARED_LOT, DIRECT, TUTORIAL, (2003, 71))}
        self.lots = defaultdict(set)
        for grant in index.resolve(LOT, SHARED_LOT):
            if grant.values[0]:
                self.lots[grant.site].add(grant.values[0])
        self.map_rows = {int(k) for k in raw["map"]}
        self.roots = {int(k) for k in raw["treasure"]}
        self.roots.update(n for values in self.lots.values() for n in values)
        self.roots.update(values[1] for values in raw["npc"].values())

    def _quest(self, sid, relation, product, source):
        if (relation["method"] != "npc_map_drop" or len(source["sites"]) != 1
                or relation["lot"]["param"] != "ItemLotParam_map"):
            return None
        site = self.sites[source["sites"][0]]
        actors = self.actors[site["map"], site["part"]]
        if len(actors) != 1:
            return None
        npc, entity = next(iter(actors))
        result = self.treasure.get((site["map"], entity))
        if not result:
            return None
        branch, location = result
        if (self.raw["npc"][npc][1] != branch.root or relation["lot"]["rowId"] != branch.root
                or not fixed_stack(self.raw["map"], self.roots, self.map_rows, branch, product)):
            return None
        if branch.action:
            self.instructions[sid] = {"action": branch.action, "requirements": [branch.prerequisite]}
        state = ",".join(map(str, branch.required))
        return f"{location.file}:{location.event}:{location.index}/actor={entity}/flags={state}/lot={product['lot']}"

    def _relation(self, relation, product, source, item):
        method = relation["method"]
        if not relation.get("verification"):
            return "unverified_relation"
        if method in ("drop", "enemy_family_drop", "npc_map_drop", "pickup", "event_reward", "talk_reward"):
            if method == "event_reward":
                origin = relation["eventRewardBinding"]["awardSource"]
                value = self.events.get(_event_key(origin))
                if "itemId" in origin:
                    if value is None or value[:2] != (origin["itemType"], origin["itemId"]):
                        return "missing_event"
                    return "missing_event_flag" if value[2] is None else None
                if not value or value[0] != origin["lotId"]:
                    return "missing_event"
            if method == "talk_reward" and not relation["talkItemLotBinding"].get("callSites"):
                return "missing_dialogue"
            table = relation.get("lot", {}).get("param", "ItemLotParam_map")
            if not product.get("lot") or not _slot(self.raw, table, product):
                return "missing_slot"
            if relation.get("acquisitionCondition", {}).get("mode") == "unresolved":
                return "unresolved_trigger"
        elif method == "purchase":
            shelf = self.raw["shops"].get(str(relation["lineupRow"]))
            number = product.get("sourceCustomWeaponId") or product["sourceParamId"]
            if not shelf or shelf["equipId"] != number or shelf["value"] != product["price"]:
                return "missing_shelf"
            if shelf["eventFlag_forRelease"] > 0 and not (source["requirements"] or source["needs"]):
                return "missing_release"
        elif method == "craft":
            if not _recipe(relation["localRecipe"], source, item):
                return "recipe_mismatch"
        elif method == "quest_reward":
            if not source.get("murkwaterEvidence"):
                return "external_quest_only"
        elif method == "initial_loadout":
            if not (source.get("initialSlots") or relation.get("gestureAcquisitionBinding")):
                return "missing_initial_slot"
        elif method in ("gesture_unlock", "tutorial_unlock"):
            proof = source.get("unlockEvidence")
            if not proof:
                return "missing_unlock"
            origin = proof["source"]
            if "eventId" in origin:
                data = self.events.get(_event_key(origin))
                if not data or data[0] != proof["row"]:
                    return "missing_event"
        elif method == "multiplayer_role_reward":
            if not source.get("roleEvidence") or not source["needs"]:
                return "missing_role"
        elif method == "expert_source":
            if not (source.get("equipmentEvidence") or source.get("alterationEvidence")):
                return "missing_equipment"
        elif method not in ("session_grant", "harvest"):
            return "unverified_method"
        return None

    def reward(self, group: dict, source: dict, item: str):
        proofs, failures = [], set()
        if trigger := group.get("trigger"):
            call = Location(trigger["map"], trigger["event"], trigger["instruction"])
            root = trigger["rootLot"]
            if root not in self.lots[call]:
                return [], ["missing_event"]
            ids = {grant["param"] for grant in source["rewards"] if grant["item"] == item}
            for number in lot_chain(root, self.map_rows, self.roots):
                if any(param in ids and count > 0 and weight > 0
                       for _, param, _, count, weight in self.raw["map"][str(number)][1]):
                    proofs.append(group["key"])
        for key in group["relations"]:
            relation = self.raw["rels"][key]
            for product in relation["items"]:
                if product["item"] != item:
                    continue
                problem = self._relation(relation, product, source, item)
                if problem == "unresolved_trigger" and (
                        trace := self._quest(group["id"], relation, product, source)):
                    proofs.extend((key, trace))
                    continue
                if problem:
                    failures.add(problem)
                else:
                    proofs.append(key)
        if update := self.updates.get((group["id"], item)):
            if _slot(self.raw, "ItemLotParam_map", update) or (
                    update.get("attachedTo") in group["items"] and update.get("unlock")):
                proofs.append(update["ref"])
        for harvest in group.get("harvestModels", []):
            row = self.raw["map"].get(str(harvest["lot"]))
            if row and any(count > 0 and weight > 0 and any(
                    grant["item"] == item and grant["param"] == number for grant in source["rewards"])
                    for _, number, _, count, weight in row[1]):
                proofs.append(group["key"])
        return sorted(set(proofs)), sorted(failures)

    def placement(self, group, site, source, key):
        obj = site["map"], site["part"]
        method = group["kind"]
        if method == "野外采集":
            if obj not in group["placements"]:
                return "wrong_harvest_model"
        if method in ("敌人掉落", "地图角色掉落", "固定拾取"):
            roots = {self.raw["rels"][r].get("lot", {}).get("rowId") for r in group["relations"]}
            if method == "固定拾取":
                if not any(tuple(entry[:2]) == obj for root in roots
                           for entry in self.raw["treasure"].get(str(root), ())):
                    return "missing_treasure"
            else:
                pointer = 0 if method == "敌人掉落" else 1
                # A chest can start an encounter. Match the original actor to its enable flag.
                # 如果开箱触发战斗，就用启用标志核对原始角色。
                actors = self.actors[obj]
                if flag := site.get("encounterTrigger"):
                    proof = source.get("murkwaterEvidence", {})
                    actors = {
                        (npc, entity) for anchor in proof.get("original", [])
                        if key in proof["visits"] and anchor["sourceId"] == group["id"]
                        and anchor["mapId"] == site["map"] and anchor["relationId"] in group["relations"]
                        for npc, entity in self.actors[site["map"], anchor["part"]]
                        if flag in self.enables[site["map"], entity]
                    }
                if not site.get("actor") or not any(self.raw["npc"][actor][pointer] in roots
                                                     for actor, _ in actors):
                    return "unconfirmed_actor"
        return None
