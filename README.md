# Bazaar Diff

Can an agent reading your x402 payment challenge see the same inputs and response fields as a developer reading your OpenAPI docs?

Bazaar Diff compares one documented GET, POST, PUT or PATCH operation with the Bazaar extension in a saved x402 v2 challenge. It reports exactly where the two disagree. Run it on a response captured by your integration tests, before deploying a paid API. Python 3.10+ and the standard library are sufficient.

## Try it

```sh
git clone https://github.com/shelbygrayman/bazaar-diff
cd bazaar-diff
python3 bazaar_diff.py openapi.json challenge.json --path /assets
```

The example returns `match`. Now simulate middleware accidentally dropping the requirement for the query parameter `window`.

```sh
python3 - <<'PY'
import json
from pathlib import Path
challenge = json.loads(Path("challenge.json").read_text())
schema = challenge["extensions"]["bazaar"]["schema"]
schema["properties"]["input"]["properties"]["queryParams"]["required"].remove("window")
Path("changed.json").write_text(json.dumps(challenge))
PY
python3 bazaar_diff.py openapi.json changed.json --path /assets
```

The second command exits 1 and identifies the field an agent could omit.

```json
{
  "status": "drift",
  "findings": [
    {"code": "required_changed", "path": "/query/window", "expected": true, "actual": false}
  ]
}
```

## Use your own challenge

Save your service’s OpenAPI JSON and either its decoded x402 challenge, its base64 header value, one complete `PAYMENT-REQUIRED: …` header line, or a curl response header dump. Use `-` as the challenge argument to read stdin. Supply the OpenAPI route with `--path`. If your deployment adds a prefix, use `--base-path /api/v1`. The tool checks the resource URL path. You select which service and environment the capture came from.

```sh
python3 bazaar_diff.py service-openapi.json payment-required.txt --path /quote
```

| Exit | Meaning | Output |
| --- | --- | --- |
| 0 | The checked fields match | JSON on stdout |
| 1 | Discovery metadata differs | JSON findings on stdout |
| 2 | Invalid input or unsupported contract | Diagnostic on stderr |

## Keep findings from a partial comparison

Use `--partial` when one field with an unsupported type would otherwise stop the check. A partial report exits **3**, including when the known differences list is empty. Existing scripts can keep their strict exit codes by omitting the flag. Fully comparable inputs produce the same output in both modes.

```sh
curl -fsS https://x402.api.nodely.io/openapi.json -o nodely-openapi.json
curl -sS -D - -o /dev/null https://x402.api.nodely.io/v1/search \
  -H 'Content-Type: application/json' -d '{"query":"x402"}' |
  python3 bazaar_diff.py nodely-openapi.json - --path /v1/search --method POST --partial
```

For a replayable file, use `curl -D headers.txt -o /dev/null` and pass `headers.txt` in place of `-`. The last HTTP response must be a 402 with exactly one payment challenge header.

Read `findings` for established differences and `skipped` for the schema side, field path and reason. A field with no explicit type or an array of types can be skipped during value comparison. The tool still checks whether its parent declares and requires that field. Header parameters outside the application query schema are listed separately. Invalid type names, unresolved references, schema composition and route mismatches still exit 2.

### Two-provider benchmark

On 2 December 2026, four unpaid calls returned HTTP 402. For each route, both CLI versions received the same OpenAPI document and challenge. The SDK column records example validation using `@x402/extensions@2.32.0`. The CLI columns count differences between the documentation and discovery schema.

| Route | Strict at `bc39bfb` | With `--partial` | SDK example |
| --- | --- | --- | --- |
| Nodely POST `/v1/search` | Stopped at `safesearch` | 9 differences, 2 skips | Passed |
| Nodely POST `/v1/scrape` | 5 differences | Same 5 | Passed |
| Nodely GET `/v1/prices/pairs` | 6 differences | Same 6 | Passed |
| WeatherXM GET `/api/current` | 7 differences | Same 7 | Rejected latitude and longitude types |

On search, OpenAPI listed six values for `/body/engines/items`. The challenge omitted that enum. The other eight findings were documented response fields absent from the discovery schema. The report also identified the untyped OpenAPI `/body/safesearch` and the unsupported `Accept` header. These findings describe one set of captures. The CLI ran offline after capture.

## Check a paid JSON endpoint

Save the response's PAYMENT-REQUIRED header and the OpenAPI document for the same service. Select the method explicitly for a body route. GET remains the default.

```sh
python3 bazaar_diff.py service-openapi.json payment-required.txt --path /quote --method POST
```

A quote endpoint can advertise `amount` as a string even though its OpenAPI contract expects an integer. That prints `type_changed` at `/body/amount` and exits 1. The check also covers whether the body itself is mandatory, required fields within it, nested objects, arrays and query parameters. Body methods require an OpenAPI requestBody with an application/json schema. Only the JSON representation and the documented HTTP 200 JSON response are compared.

## What gets compared

- Literal GET, POST, PUT and PATCH paths in OpenAPI 3.0 and 3.1 JSON documents.
- Operation and path-level query parameters, including operation overrides.
- The declared query fields and the shape of the HTTP 200 `application/json` response. The latter is compared with the schema of `output.example` in Bazaar.
- Explicit field names, required flags, single JSON types, nested objects and array items. Local JSON Pointer references resolve against their respective schema documents.
- Allowed `enum` strings on fields with an explicit `type: string`, including array items. The check ignores member order and filters out members excluded by the string type.
- The declared HTTP method, input transport and JSON output format in the Bazaar example metadata.

A match applies only to these structural checks. Price, recipient, payment validity, example values, enums on other types, `const`, value bounds, parameter serialization and additional-property policies are outside their scope. The tool works offline. The x402 PAYMENT-SIGNATURE header is excluded from application input comparison. Templated routes, other header parameters, non-JSON request bodies, recursive types, schema composition and external references fall outside this release’s supported profile.

## Benchmark

The corpus contains 40 generated route variants with six cases each. Every group has one matching contract and five mutations. The mutations remove the extension, remove a query field, change a required field to optional, change a nested output type, or add an undocumented output field. Labels come from the generator. A simple baseline flags a capture when its Bazaar extension is absent.

| Check | Detected out of 200 changed | False positives out of 40 matching | Median time for 240 cases |
| --- | ---: | ---: | ---: |
| Extension presence | 40 | 0 | 3.40 ms |
| Bazaar Diff | 200 | 0 | 16.47 ms |

Linux, CPython 3.12.14, nine timed passes following one warmup. Timing includes header decoding, parsing and checks performed by each implementation. It excludes process startup, file I/O and fixture generation. These measurements describe a synthetic corpus derived from one contract shape. They establish regression coverage for those five mutations. [Raw timings](benchmark-results.json)

```sh
python3 -m unittest -v
python3 benchmark.py
```

### String enum regression benchmark

A paid API might document both `base` and `solana` for its `chain` parameter while its discovery schema advertises only `base`. Both schemas still say `string`. Bazaar Diff reports the difference and exits 1.

```json
{"code": "enum_changed", "path": "/query/chain", "expected": ["base", "solana"], "actual": ["base"]}
```

The finding uses `null` for an omitted enum and `[]` when an enum admits no strings. Other constraints can further restrict a field.

The synthetic corpus applies 11 scenarios to a query parameter, a request body array item and a nested response field. Run `python3 test_string_enum.py` to print the counts or `python3 -m unittest` to verify each finding's code and path.

| Version | Enum changes detected | Matching cases flagged |
| --- | ---: | ---: |
| Previous main (`73a60a4`) | 0 of 18 | 0 of 15 |
| With string enum checks | 18 of 18 | 0 of 15 |

## Check an independently deployed route

Nodely publishes an OpenAPI document and an unpaid POST example. These commands retrieve the public contract and capture the payment challenge for the scrape route. They send no payment credentials.

```sh
curl -fsS https://x402.api.nodely.io/openapi.json -o nodely-openapi.json
curl -sS -o /dev/null -D nodely-headers.txt https://x402.api.nodely.io/v1/scrape \
  -H 'Content-Type: application/json' -d '{"url":"https://example.org/"}'
python3 bazaar_diff.py nodely-openapi.json nodely-headers.txt --path /v1/scrape --method POST
```

On 30 November 2026 the endpoint returned HTTP 402. The challenge declared the response example as a generic object. The OpenAPI response declared five fields (`data`, `request_id`, `response_time`, `url` and `warnings`). The CLI reported those five as absent from the advertised schema. This describes discovery metadata from one capture. Results can change as the provider updates its service.

[Nodely's discovery documentation](https://nodely.io/docs/x402/discovery/)

## Official x402 SDK comparison

The peer benchmark runs the published `@x402/extensions@2.32.0` TypeScript package to generate Bazaar declarations, enrich them with the HTTP method and validate each example. It runs this project's Python CLI on the corresponding base64 header and OpenAPI document. The envelope and contracts are synthetic. No network or wallet is used during the benchmark after installation.

| Scenario | Cases | SDK rejected the example | Bazaar Diff reported contract drift |
| --- | ---: | ---: | ---: |
| Matching contract and valid example | 3 | 0 | 0 |
| Only the OpenAPI contract differs | 9 | 0 | 9 |
| Only the example violates its schema | 3 | 3 | 0 |
| Both defects | 3 | 3 | 3 |

Each scenario is run across POST, PUT and PATCH. The contract mutations cover a body field type, a required field and an array item in the response. The assertions verify the exact finding code and field path. Run both checks to cover both failure modes. These 18 cases measure correctness on one quote shape, not latency or live payment behavior.

```sh
cd peer
npm ci --ignore-scripts
npm run --silent benchmark
```

[Per-case results](peer/results.json) · [Official Bazaar SDK](https://github.com/x402-foundation/x402/tree/main/typescript/packages/extensions/src/bazaar)

## Why this exists

A Solana Pay integration reported that a payable route documented three required query parameters in OpenAPI while the payment challenge omitted its discovery schema. This project turns that failure pattern and several subtler variations into offline regression checks. The bundled asset endpoint is a synthetic example. [Solana Pay issue 428](https://github.com/solana-foundation/pay/issues/428) · [x402 Bazaar wire format](https://github.com/x402-foundation/x402/blob/main/specs/extensions/bazaar.md)

MIT licensed.
