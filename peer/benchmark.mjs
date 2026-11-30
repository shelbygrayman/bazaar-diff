import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  declareDiscoveryExtension, bazaarResourceServerExtension, validateDiscoveryExtension,
} from "@x402/extensions/bazaar";

const cli = fileURLToPath(new URL("../bazaar_diff.py", import.meta.url));
const route = "/quote";
const methods = ["POST", "PUT", "PATCH"];
const cases = [
  { name: "match", drift: [], invalid: false },
  { name: "body_type", drift: [["type_changed", "/body/amount"]], invalid: false },
  { name: "body_required_field", drift: [["required_changed", "/body/amount"]], invalid: false },
  { name: "response_type", drift: [["type_changed", "/output/fees/items"]], invalid: false },
  { name: "bad_example", drift: [], invalid: true },
  { name: "body_type_and_bad_example", drift: [["type_changed", "/body/amount"]], invalid: true },
];

function fixture(method, name) {
  const body = {
    type: "object", required: ["asset", "amount"],
    properties: { asset: { type: "string" }, amount: { type: "string" } },
  };
  const output = {
    type: "object", required: ["fees"],
    properties: { fees: { type: "array", items: { type: "integer" } } },
  };
  const declaration = declareDiscoveryExtension({
    bodyType: "json", input: { asset: "USDC", amount: "1000000" },
    inputSchema: structuredClone(body),
    output: { example: { fees: [12] }, schema: structuredClone(output) },
  });
  const bazaar = bazaarResourceServerExtension.enrichDeclaration(declaration.bazaar, {
    method, path: route, adapter: { getPath: () => route },
  });
  if (name === "body_type" || name === "body_type_and_bad_example") {
    body.properties.amount.type = "integer";
  }
  if (name === "body_required_field") body.required = ["asset"];
  if (name === "response_type") output.properties.fees.items.type = "string";
  if (name === "bad_example" || name === "body_type_and_bad_example") {
    bazaar.info.input.body.amount = 1000000;
  }
  const operation = {
    requestBody: { required: true, content: { "application/json": { schema: body } } },
    responses: { "200": { description: "Quote", content: { "application/json": { schema: output } } } },
  };
  const spec = {
    openapi: "3.1.0", info: { title: "Quote fixture", version: "1" },
    paths: { [route]: { [method.toLowerCase()]: operation } },
  };
  // Only the envelope is synthetic. The Bazaar declaration and HTTP method enrichment use the SDK.
  const capture = {
    x402Version: 2, resource: { url: "https://example.org" + route }, accepts: [],
    extensions: { bazaar },
  };
  return { spec, capture };
}

function check(dir, method, test) {
  const { spec, capture } = fixture(method, test.name);
  const sdkRejected = !validateDiscoveryExtension(capture.extensions.bazaar).valid;
  const wire = Buffer.from(JSON.stringify(capture)).toString("base64");
  const specPath = join(dir, "openapi.json");
  const headerPath = join(dir, "header.txt");
  writeFileSync(specPath, JSON.stringify(spec));
  writeFileSync(headerPath, "PAYMENT-REQUIRED: " + wire);
  const proc = spawnSync(process.env.PYTHON || "python3", [
    cli, specPath, headerPath, "--path", route, "--method", method,
  ], { encoding: "utf8" });
  if (proc.error) throw proc.error;
  assert.equal(proc.status, Number(test.drift.length > 0), proc.stderr || proc.stdout);
  const findings = JSON.parse(proc.stdout).findings.map(f => [f.code, f.path]);
  assert.deepEqual(findings, test.drift, method + " " + test.name);
  assert.equal(sdkRejected, test.invalid, method + " " + test.name);
  return { method, case: test.name, sdkRejected, findings };
}

const dir = mkdtempSync(join(tmpdir(), "bazaar-peer-"));
try {
  const results = methods.flatMap(method => cases.map(test => check(dir, method, test)));
  console.log(JSON.stringify({ sdk: "@x402/extensions@2.32.0", cases: results.length, results }, null, 2));
} finally {
  rmSync(dir, { recursive: true, force: true });
}
