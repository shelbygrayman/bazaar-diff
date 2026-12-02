"""Labeled string-enum regression corpus. Run directly to print its score."""
import json
import unittest

from bazaar_diff import InputError, audit
from test_bazaar_diff import fixtures


# None omits the keyword. Labels are independent of the comparison algorithm.
SCENARIOS = (
    ("unconstrained", None, None, False),
    ("reordered", ["base", "solana"], ["solana", "base"], False),
    ("mixed types", ["base", None, 1], [True, "base"], False),
    ("empty string", [""], [""], False),
    ("no strings", [False], [1], False),
    ("narrowed", ["base", "solana"], ["base"], True),
    ("widened", ["base"], ["base", "solana"], True),
    ("case changed", ["base"], ["Base"], True),
    ("enum removed", ["base"], None, True),
    ("enum added", None, ["base"], True),
    ("no strings vs unrestricted", [False], None, True),
)


def cases():
    for name, expected, actual, changed in SCENARIOS:
        for location in ("query", "body", "output"):
            spec, capture = fixtures()
            operation = spec["paths"]["/assets"]["get"]
            ext = capture["extensions"]["bazaar"]
            fields = ext["schema"]["properties"]
            inputs = fields["input"]["properties"]
            method = "GET"
            if location == "query":
                left = operation["parameters"][0]["schema"]
                right = inputs["queryParams"]["properties"]["chain"]
                path = "/query/chain"
            elif location == "output":
                model = spec["components"]["schemas"]["Result"]
                left = model["properties"]["assets"]["items"]["properties"]["symbol"]
                output = fields["output"]["properties"]["example"]
                right = output["properties"]["assets"]["items"]["properties"]["symbol"]
                path = "/output/assets/items/symbol"
            else:
                method = "POST"
                route = spec["paths"]["/assets"]
                route["post"] = route.pop("get")
                left = {"type": "string"}
                right = {"type": "string"}
                operation["requestBody"] = {"content": {"application/json": {"schema": {
                    "type": "array", "items": left}}}}
                inputs["body"] = {"type": "array", "items": right}
                ext["info"]["input"].update(method=method, bodyType="json")
                path = "/body/items"
            if expected is not None:
                left["enum"] = expected
            if actual is not None:
                right["enum"] = actual
            findings = audit(spec, capture, "/assets", method=method)
            yield name, path, changed, findings


class StringEnumTests(unittest.TestCase):
    def test_labeled_corpus(self):
        for name, path, changed, findings in cases():
            with self.subTest(name=name, path=path):
                self.assertEqual([(f["code"], f["path"]) for f in findings],
                                 [("enum_changed", path)] if changed else [])

    def test_report_values_and_invalid_input(self):
        spec, capture = fixtures()
        node = spec["paths"]["/assets"]["get"]["parameters"][0]["schema"]
        node["enum"] = ["solana", "base"]
        self.assertEqual(audit(spec, capture, "/assets"), [
            dict(code="enum_changed", path="/query/chain",
                 expected=["base", "solana"], actual=None)])
        node["enum"] = "base"
        with self.assertRaisesRegex(InputError, "enum must be an array"):
            audit(spec, capture, "/assets")


if __name__ == "__main__":
    counts = dict(TP=0, TN=0, FP=0, FN=0)
    for _, _, changed, findings in cases():
        detected = bool(findings)
        counts[("T" if detected == changed else "F") + ("P" if detected else "N")] += 1
    print(json.dumps(counts))
