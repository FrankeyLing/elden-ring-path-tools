"""Check the physical handoff from route declarations to the query database.
核对路线声明中的实物与查询库中取得端点的对应关系。
"""

from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cartography.acquisition.database import build
from data_maintenance.routing_bridge import endpoint_physical_key
from player_entity_read_model import connect_read_only


def endpoint(part):
    return {"map": "m60_50_56_00.msb.dcx", "part": part, "position": {"x": 1, "y": 2, "z": 3}}


def relation(item, *parts):
    return {
        "id": "imps", "method": "drop", "from": "imp", "items": [{"item": item}],
        "endpointInstances": [endpoint(part) for part in parts],
    }


def access(item):
    return {"relationId": "imps", "entityId": item, "endpointIndex": 0,
            "routeNodeId": item, "routeId": f"route-{item}"}


class AccessEndpoints(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.out = root / "catalog.sqlite3"
        self.data = root / "v1"
        self.entities = self.data / "entities"
        self.entities.mkdir(parents=True)
        items = ("hood", "axe")
        records = [{"id": name, "name": {"en": name}, "kind": "item", "acquisitions": []} for name in items]
        self.write("entity-registry", entities=records)
        self.write("player-entity-index", entities=records, entityAliases={})
        self.write("formal-composable-acquisition-routes-v5", routes=[])
        self.write("formal-occurrence-route-evidence", routes=[
            {"routeId": f"route-{name}", "pathEdgeIds": [f"path-{name}"]} for name in items
        ])
        graph = {"edges": [
            {"id": f"path-{name}", "to": name, "requires": [f"gate-{name}"]} for name in items
        ]}
        (self.data / "graph-v1.json").write_text(json.dumps(graph), encoding="utf-8")

    def write(self, name, **payload):
        (self.entities / f"{name}.json").write_text(json.dumps(payload), encoding="utf-8")

    def produce(self, rows, *bindings):
        self.write("acquisition-registry", relations=rows)
        self.write("formal-acquisition-access-bindings", records=bindings)
        build(self.out, data=self.data)
        with closing(connect_read_only(self.out)) as db:
            sql = "SELECT endpoint_json FROM relation_endpoints WHERE relation_id=? ORDER BY endpoint_index"
            return [json.loads(row[0]) for row in db.execute(sql, ("imps",))]

    def test_source_order_survives_the_database_build(self):
        rows = self.produce([relation("hood", "z", "a")], access("hood"))
        self.assertEqual([r["part"] for r in rows], ["z", "a"])
        self.assertEqual(rows[0]["topologyBinding"]["routeNodeIds"], ["hood"])
        self.assertNotIn("topologyBinding", rows[1])

    def test_two_variants_use_their_own_first_endpoint_and_conditions(self):
        hood = relation("hood", "z")
        axe = relation("axe", "a")
        bindings = (access("hood"), access("axe"))
        first = self.produce([hood, axe], *bindings)
        self.assertEqual(first, self.produce([axe, hood], *bindings))
        by_part = {r["part"]: r["topologyBinding"] for r in first}
        self.assertEqual(set(by_part), {"z", "a"})
        for part, item in (("z", "hood"), ("a", "axe")):
            self.assertEqual(by_part[part]["routeNodeIds"], [item])
            self.assertEqual(by_part[part]["routeConditionIdsByNode"], {item: [f"gate-{item}"]})

    def test_unresolved_access_preserves_the_last_complete_database(self):
        hood, binding = relation("hood", "z"), access("hood")
        self.produce([hood], binding)
        original = self.out.read_bytes()
        mismatched = dict(binding, endpointPhysicalKey=endpoint_physical_key(endpoint("a")))
        duplicate = dict(hood, endpointInstances=[dict(endpoint("z"), label="another description")])
        for rows, entry, message in (
            ([hood], mismatched, "Conflicting physical"),
            ([hood], dict(binding, endpointIndex=2), "Missing access"),
            ([hood], dict(binding, endpointIndex=False), "invalid endpoint key"),
            ([hood], access("axe"), "Expected one physical"),
            ([hood, relation("hood", "a")], binding, "Expected one physical"),
            ([hood, duplicate], binding, "Ambiguous merged"),
        ):
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    self.produce(rows, entry)
                self.assertEqual(self.out.read_bytes(), original)
