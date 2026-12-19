"""CV-03: optional pack offerings and criterion requires/delivery (D-009)."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any

import yaml

from core.scope_pack import ScopePackError, load_scope_pack, scope_pack_json_schemas
from tests._small_example import small_example

EXAMPLE = Path(__file__).resolve().parent.parent / "scopes" / "_example"

# Canonical JSON of the _example `public_terms` criterion as hashed on main before CV-03.
PUBLIC_TERMS_JSON = (
    '{"applies_to":["agency","freelancer_network"],"core":false,"evidence_min":1,'
    '"id":"public_terms","question":"Are general terms of service publicly available?",'
    '"retrieval_hints":["terms","conditions","liability","confidentiality"],'
    '"statuses":{"standard":"Terms published but incomplete or undated.",'
    '"strong":"Full terms published, dated, covering liability and confidentiality.",'
    '"weak":"Terms only on request."},"verify_with":null}'
)


class OfferingsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        shutil.copy(EXAMPLE / "scope.yaml", self.dir / "scope.yaml")
        self.rubric: dict[str, Any] = yaml.safe_load((EXAMPLE / "rubric.yaml").read_text())

    def write(self) -> None:
        (self.dir / "rubric.yaml").write_text(yaml.safe_dump(self.rubric))

    def strip(self) -> None:
        self.rubric.pop("offerings", None)
        for topic in self.rubric["topics"]:
            for c in topic["criteria"]:
                c.pop("requires", None)
                c.pop("delivery", None)

    def fails(self, *fragments: str) -> None:
        self.write()
        with self.assertRaises(ScopePackError) as ctx:
            load_scope_pack(self.dir)
        self.assertEqual(ctx.exception.file, "rubric.yaml")
        for fragment in fragments:
            self.assertIn(fragment, str(ctx.exception))

    def test_pack_without_offerings_defaults(self) -> None:
        self.strip()
        self.write()
        pack = load_scope_pack(self.dir)
        self.assertEqual(pack.rubric.offerings, [])
        for topic in pack.rubric.topics:
            for c in topic.criteria:
                self.assertEqual(c.requires, [])
                self.assertEqual(c.delivery, ["self_delivered"])

    def test_example_declares_offering_and_requires(self) -> None:
        pack = load_scope_pack(EXAMPLE)
        self.assertEqual(len(pack.rubric.offerings), 1)
        offering = pack.rubric.offerings[0]
        self.assertIsInstance(offering.not_alone, list)
        required = [c for t in pack.rubric.topics for c in t.criteria if c.requires]
        self.assertEqual([c.requires for c in required], [[offering.id]])

    def test_offering_defaults(self) -> None:
        self.rubric["offerings"].append({"id": "o1", "label": "O", "definition": "d"})
        self.write()
        o = load_scope_pack(self.dir).rubric.offerings[-1]
        self.assertEqual(o.not_alone, [])
        self.assertIsNone(o.not_this)

    def test_requires_unknown_offering_fails(self) -> None:
        self.rubric["topics"][1]["criteria"][0]["requires"] = ["nope_offering"]
        self.fails("topics.terms.criteria.public_terms.requires", "nope_offering")

    def test_duplicate_offering_id_fails(self) -> None:
        self.rubric["offerings"] = self.rubric["offerings"] * 2
        self.fails("duplicate offering")

    def test_bad_delivery_fails(self) -> None:
        self.rubric["topics"][1]["criteria"][0]["delivery"] = ["teleported"]
        self.fails("delivery")

    def test_unknown_offering_key_fails(self) -> None:
        self.rubric["offerings"][0]["extra"] = 1
        self.fails("extra")

    def test_unit_hash_json_unchanged_without_requires(self) -> None:
        pack = load_scope_pack(small_example())
        c = next(c for t in pack.rubric.topics for c in t.criteria if c.id == "public_terms")
        self.assertEqual(c.canonical_json(), PUBLIC_TERMS_JSON)

    def test_unit_hash_json_includes_requires_when_set(self) -> None:
        pack = load_scope_pack(EXAMPLE)
        c = next(c for t in pack.rubric.topics for c in t.criteria if c.requires)
        self.assertIn('"requires"', c.canonical_json())

    def test_schema_exports_offerings(self) -> None:
        body = json.dumps(scope_pack_json_schemas()["rubric.yaml"])
        for key in ("offerings", "requires", "delivery", "not_alone", "not_this"):
            self.assertIn(key, body)


if __name__ == "__main__":
    unittest.main()
