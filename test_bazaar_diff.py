import base64
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from bazaar_diff import InputError, audit, load_capture

ROOT = Path(__file__).resolve().parent


def fixtures():
    return tuple(json.loads((ROOT / name).read_text()) for name in ("openapi.json", "challenge.json"))


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.spec, self.capture = fixtures()
        self.ext = self.capture["extensions"]["bazaar"]
        self.top = self.ext["schema"]["properties"]
        self.query = self.top["input"]["properties"]["queryParams"]
        self.output = self.top["output"]["properties"]["example"]
        self.item = self.spec["paths"]["/assets"]
        self.params = self.item["get"]["parameters"]

    def check(self):
        return audit(self.spec, self.capture, "/assets")

    def codes(self):
        return [(r["code"], r["path"]) for r in self.check()]

    def test_matching_fixture(self):
        self.assertEqual(self.check(), [])

    def test_missing_extension(self):
        del self.capture["extensions"]
        self.assertEqual(self.codes(), [("bazaar_missing", "/extensions/bazaar")])

    def test_advertised_example_does_not_prove_schema(self):
        del self.query["properties"]["asset"]
        self.query["required"].remove("asset")
        self.assertEqual(self.codes(), [("field_missing", "/query/asset")])

    def test_changed_required(self):
        self.query["required"].remove("window")
        self.assertEqual(self.codes(), [("required_changed", "/query/window")])

    def test_nested_array_member(self):
        self.output["properties"]["assets"]["items"]["properties"]["decimals"]["type"] = "string"
        self.assertEqual(self.codes(), [("type_changed", "/output/assets/items/decimals")])

    def test_extra_field_and_pointer_escape(self):
        self.query["properties"]["scope/a~b"] = {"type":"string"}
        self.assertEqual(self.codes(), [("field_extra", "/query/scope~1a~0b")])

    def test_missing_query_output(self):
        del self.top["input"]["properties"]["queryParams"]
        del self.top["output"]
        self.assertEqual(self.codes(), [("query_schema_missing", "/query"), ("output_schema_missing", "/output")])

    def test_wrong_method(self):
        self.ext["info"]["input"]["method"] = "POST"
        self.assertEqual(self.codes(), [("input_method", "/info/input/method")])

    def test_inherit_and_override(self):
        self.item["parameters"] = [dict(self.params[0], required=False), self.params.pop()]
        self.assertEqual(self.check(), [])

    def test_payment_proof_header_leaves_application_inputs_visible(self):
        self.spec["components"]["parameters"] = {
            "Payment": {"in": "header", "name": "Payment-Signature", "schema": {"type": "string"}}
        }
        self.item["parameters"] = [{"$ref": "#/components/parameters/Payment"}]
        self.assertEqual(self.check(), [])
        self.query["required"].remove("window")
        self.assertEqual(self.codes(), [("required_changed", "/query/window")])
        self.spec["components"]["parameters"]["Payment"]["name"] = "X-Account-ID"
        with self.assertRaisesRegex(InputError, "unsupported header parameter"):
            self.check()

    def test_bazaar_local_reference(self):
        root = self.ext["schema"]
        root["$defs"] = {"asset/fields": self.output}
        self.top["output"]["properties"]["example"] = {"$ref":"#/$defs/asset~1fields"}
        self.assertEqual(self.check(), [])

    def test_recursive_schema(self):
        self.spec["components"]["schemas"]["Result"]["properties"]["more"] = {"$ref":"#/components/schemas/Result"}
        with self.assertRaisesRegex(InputError, "recursive"):
            self.check()

    def test_unsupported_contracts(self):
        for schema in ({"$ref":"https://example.org/s.json"}, {"oneOf":[]}, {"type":["string","null"]}):
            with self.subTest(schema=schema), self.assertRaises(InputError):
                self.params[0]["schema"] = schema
                self.check()

    def test_route_prefix(self):
        self.capture["resource"]["url"] = "https://example.org/api/assets?limit=1"
        with self.assertRaisesRegex(InputError, "route"):
            self.check()
        self.assertEqual(audit(self.spec, self.capture, "/assets", "/api"), [])

    def test_invalid_required(self):
        self.query["required"] = ["typo"]
        with self.assertRaisesRegex(InputError, "no declared property"):
            self.check()

    def test_curl_dump_and_stdin(self):
        wire = base64.b64encode(json.dumps(self.capture).encode()).decode()
        for version in ("1.1", "2", "3"):
            for ending in ("\n", "\r\n"):
                lines = ["HTTP/1.1 200 Connection established", "",
                         "HTTP/1.1 302 Found", "PAYMENT-REQUIRED: stale", "",
                         "HTTP/1.1 103 Early Hints", "", f"HTTP/{version} 402",
                         "X-Label: café", "pAyMeNt-ReQuIrEd: " + wire, "", ""]
                dump = ending.join(lines)
                with self.subTest(version=version, ending=ending):
                    self.assertEqual(load_capture(dump), self.capture)
                    run = subprocess.run([sys.executable, str(ROOT / "bazaar_diff.py"),
                                          str(ROOT / "openapi.json"), "-", "--path", "/assets"],
                                         input=dump.encode("latin-1"), capture_output=True)
                    self.assertEqual(run.returncode, 0, run.stderr)
                    self.assertEqual(json.loads(run.stdout)["status"], "match")

    def test_curl_dump_rejects_ambiguous_or_incomplete_responses(self):
        wire = base64.b64encode(json.dumps(self.capture).encode()).decode()
        field = "Payment-Required: " + wire
        cases = [
            f"HTTP/2 402\n{field}\n\nHTTP/2 200\nContent-Length: 0",
            f"HTTP/2 302\n{field}\n\nHTTP/2 402",
            f"HTTP/2 402\n{field}\n{field}",
            f"HTTP/2 402\n{field}\n continuation",
            f"HTTP/2 402\n{field}\n\nresponse body",
            "HTTP/2 402\nPayment-Required: ",
            "HTTP/2 402\nPayment-Required: {}",
        ]
        for index, dump in enumerate(cases):
            with self.subTest(index=index), self.assertRaises(InputError):
                load_capture(dump)

    def test_header_formats(self):
        wire = base64.b64encode(json.dumps(self.capture).encode()).decode()
        for form in (wire, f"Payment-Required: {wire}\r\n"):
            self.assertEqual(load_capture(form), self.capture)
        with self.assertRaises(InputError):
            load_capture("Payment-Required: @@")

    def body_route(self):
        operation = self.item.pop("get")
        self.item["post"] = operation
        operation["requestBody"] = {"$ref": "#/components/requestBodies/Quote"}
        self.spec["components"]["requestBodies"] = {
            "Quote": {"required": True, "content": {"application/json": {
                "schema": {"$ref": "#/components/schemas/Result"}}}}
        }
        self.ext["info"]["input"].update(method="POST", bodyType="json")
        advertised = self.top["input"]
        advertised["properties"]["body"] = self.output
        advertised["required"].append("body")
        return advertised

    def test_body_and_query_compared_together(self):
        self.body_route()
        self.assertEqual(audit(self.spec, self.capture, "/assets", method="POST"), [])
        del self.query["properties"]["asset"]
        self.query["required"].remove("asset")
        self.top["input"]["properties"]["body"] = {"type": "integer"}
        findings = audit(self.spec, self.capture, "/assets", method="POST")
        self.assertEqual([f["path"] for f in findings], ["/body", "/query/asset"])

    def test_optional_body_and_missing_entire_body_schema(self):
        advertised = self.body_route()
        self.spec["components"]["requestBodies"]["Quote"].pop("required")
        findings = audit(self.spec, self.capture, "/assets", method="POST")
        self.assertEqual(findings, [dict(code="required_changed", path="/body",
                                        expected=False, actual=True)])
        advertised["required"].remove("body")
        self.assertEqual(audit(self.spec, self.capture, "/assets", method="POST"), [])
        del advertised["properties"]["body"]
        self.assertEqual(audit(self.spec, self.capture, "/assets", method="POST")[0]["code"],
                         "body_schema_missing")

    def test_advertised_body_format_and_unsupported_document(self):
        self.body_route()
        self.ext["info"]["input"]["bodyType"] = "text"
        findings = audit(self.spec, self.capture, "/assets", method="POST")
        self.assertEqual(findings[0]["path"], "/info/input/bodyType")
        self.spec["components"]["requestBodies"]["Quote"]["content"] = {"text/plain": {}}
        with self.assertRaisesRegex(InputError, "application/json"):
            audit(self.spec, self.capture, "/assets", method="POST")

    def test_cli_exit_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = Path(tmp) / "capture"
            for value, code, status in [(self.capture, 0, "match"),
                                        (dict(self.capture, extensions={}), 1, "drift"),
                                        ({"x402Version": 1}, 2, "error")]:
                cap.write_text(json.dumps(value))
                result = subprocess.run([sys.executable, str(ROOT / "bazaar_diff.py"),
                                         str(ROOT / "openapi.json"), str(cap), "--path", "/assets"],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, code)
                self.assertEqual(json.loads(result.stdout or result.stderr)["status"], status)


if __name__ == "__main__":
    unittest.main()
