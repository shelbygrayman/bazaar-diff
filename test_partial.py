"""Regression checks for opt-in partial comparison through the public CLI."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_bazaar_diff import ROOT, fixtures


class PartialTests(unittest.TestCase):
    def setUp(self):
        self.spec, self.capture = fixtures()
        self.operation = self.spec["paths"]["/assets"]["get"]
        self.params = self.operation["parameters"]
        props = self.capture["extensions"]["bazaar"]["schema"]["properties"]
        self.query = props["input"]["properties"]["queryParams"]

    def run_cli(self, *flags):
        with tempfile.TemporaryDirectory() as directory:
            spec, cap = (Path(directory) / name for name in ("spec.json", "capture.json"))
            spec.write_text(json.dumps(self.spec))
            cap.write_text(json.dumps(self.capture))
            proc = subprocess.run([sys.executable, str(ROOT / "bazaar_diff.py"),
                                   str(spec), str(cap), "--path", "/assets", *flags],
                                  capture_output=True, text=True)
        self.assertFalse(proc.stdout and proc.stderr)
        return proc.returncode, json.loads(proc.stdout or proc.stderr)

    def test_strict_default_and_partial_sibling_drift(self):
        self.params[0]["schema"] = {}
        self.params[1]["schema"]["enum"] = ["USDC"]
        self.assertEqual(self.run_cli()[0], 2)
        code, result = self.run_cli("--partial")
        self.assertEqual((code, result["status"]), (3, "partial"))
        self.assertEqual(result["skipped"], [
            dict(path="/query/chain", side="openapi", reason="missing_type")])
        self.assertEqual(result["findings"], [
            dict(code="enum_changed", path="/query/asset", expected=["USDC"], actual=None)])

    def test_partial_without_drift_both_sides_and_escaped_path(self):
        name = "window/a~b"
        self.params[2]["name"] = name
        self.params[2]["schema"] = {"type": ["integer", "null"]}
        del self.query["properties"]["window"]
        self.query["properties"][name] = {}
        self.query["required"][2] = name
        code, result = self.run_cli("--partial")
        self.assertEqual((code, result["status"], result["findings"]), (3, "partial", []))
        self.assertEqual(result["skipped"], [
            dict(path="/query/window~1a~0b", side="openapi", reason="type_array"),
            dict(path="/query/window~1a~0b", side="bazaar", reason="missing_type")])

    def test_overridden_header_preserves_query_with_same_name(self):
        header = dict(name="asset", **{"in": "header"}, schema={"type": "string"})
        self.spec["paths"]["/assets"]["parameters"] = [header]
        self.params.append(dict(header, required=True))
        self.query["properties"]["asset"]["type"] = "integer"
        code, result = self.run_cli("--partial")
        self.assertEqual(code, 3)
        self.assertEqual(result["skipped"], [
            dict(path="/headers/asset", side="openapi", reason="unsupported_header")])
        self.assertEqual(result["findings"][0]["path"], "/query/asset")

    def test_supported_inputs_retain_exit_and_output(self):
        self.assertEqual(self.run_cli("--partial"), self.run_cli())
        self.query["properties"]["chain"]["type"] = "number"
        self.assertEqual(self.run_cli("--partial"), self.run_cli())

    def test_fatal_errors_stay_fatal(self):
        for schema in ({"type": None}, {"type": ["string", "typo"]},
                       {"$ref": "#/missing"}, {"allOf": []}):
            with self.subTest(schema=schema):
                self.params[0]["schema"] = schema
                code, result = self.run_cli("--partial")
                self.assertEqual((code, result["status"]), (2, "error"))
        self.params[0]["schema"] = {}
        self.capture["resource"]["url"] = "https://example.org/wrong"
        self.assertEqual(self.run_cli("--partial")[0], 2)
