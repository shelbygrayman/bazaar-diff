"""Compare a documented HTTP contract with a captured x402 v2 discovery contract."""
import argparse
import base64
import binascii
import json
import re
import sys
from functools import partial
from pathlib import Path
from urllib.parse import unquote, urlsplit


class InputError(ValueError):
    """The contract cannot be compared within the supported profile."""


def obj(value, where):
    if not isinstance(value, dict):
        raise InputError(f"{where}: expected an object")
    return value


def strings(value, where):
    if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
        raise InputError(f"{where}: expected a list of strings")
    return value


def resolve(value, root):
    seen = set()
    value = obj(value, "schema or reference")
    while "$ref" in value:
        ref = value["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/") or ref in seen:
            raise InputError(f"unsupported or circular reference: {ref}")
        if set(value) != {"$ref"}:
            raise InputError(f"reference with siblings: {ref}")
        seen.add(ref)
        value = root
        for token in unquote(ref[2:]).split("/"):
            key = token.replace("~1", "/").replace("~0", "~")
            if not isinstance(value, dict) or key not in value:
                raise InputError(f"unresolved reference: {ref}")
            value = value[key]
        value = obj(value, ref)
    return value


def parameters(item, operation, root, skipped=None):
    merged = {}
    for source in (item, operation):
        entries = source.get("parameters", [])
        if not isinstance(entries, list):
            raise InputError("parameters must be an array")
        local = set()
        for entry in entries:
            param = resolve(entry, root)
            name, location = param.get("name"), param.get("in")
            if not isinstance(name, str) or not isinstance(location, str):
                raise InputError("invalid parameter identity")
            key = (location, name)
            if key in local:
                raise InputError(f"duplicate parameter: {name}")
            local.add(key)
            # The x402 payment proof is protocol metadata outside the API input schema.
            if location == "header" and name.lower() == "payment-signature":
                continue
            if location != "query" and not (location == "header" and skipped is not None):
                raise InputError(f"unsupported {location} parameter: {name}")
            if type(param.get("required", False)) is not bool:
                raise InputError(f"invalid required flag: {name}")
            if "schema" not in param:
                raise InputError(f"missing parameter schema: {name}")
            merged[key] = param
    query = {}
    for (location, name), param in merged.items():
        if location == "header":
            skipped.append(dict(path=pointer("/headers", name), side="openapi",
                                reason="unsupported_header"))
        else:
            query[name] = param
    return {"type": "object", "properties": {k: v["schema"] for k, v in query.items()},
            "required": [k for k, v in query.items() if v.get("required")]}


TYPES = {"string", "boolean", "integer", "number", "object", "array", "null"}
COMPOSITION = {"allOf", "oneOf", "anyOf", "not", "if", "then", "else",
               "patternProperties", "dependentSchemas", "prefixItems", "$dynamicRef"}


class SkippedType:
    """A schema whose value shape cannot be compared."""

    def __init__(self, reason):
        self.reason = reason


def shape(schema, root, path, trail=(), *, allow_partial=False):
    """Project explicit field names, required flags, array items and single types."""
    schema = resolve(schema, root)
    if id(schema) in trail or len(trail) >= 64:
        raise InputError(f"{path}: recursive or excessively nested schema")
    if COMPOSITION.intersection(schema) or schema.get("nullable"):
        raise InputError(f"{path}: schema composition or nullable type is unsupported")
    if allow_partial and "type" not in schema:
        return SkippedType("missing_type")
    kind = schema.get("type")
    if (allow_partial and isinstance(kind, list) and kind
            and all(isinstance(t, str) and t in TYPES for t in kind)
            and len(set(kind)) == len(kind)):
        return SkippedType("type_array")
    if not isinstance(kind, str) or kind not in TYPES:
        raise InputError(f"{path}: expected a single explicit JSON type")
    result = {"type": kind}
    if kind == "string" and "enum" in schema:
        values = schema["enum"]
        if not isinstance(values, list):
            raise InputError(f"{path}: enum must be an array")
        # Other JSON values cannot satisfy the explicit string type.
        result["enum"] = sorted({value for value in values if isinstance(value, str)})
    trail = (*trail, id(schema))
    if kind == "object":
        props = obj(schema.get("properties", {}), path)
        required = strings(schema.get("required", []), path)
        if set(required) - props.keys():
            raise InputError(f"{path}: required field has no declared property")
        result["properties"] = {
            key: shape(value, root, pointer(path, key), trail, allow_partial=allow_partial)
            for key, value in props.items()
        }
        result["required"] = set(required)
    if kind == "array":
        result["items"] = shape(schema.get("items"), root, path + "/items", trail, allow_partial=allow_partial)
    return result


def pointer(path, key):
    return path + "/" + key.replace("~", "~0").replace("/", "~1")


def compare(expected, actual, path, report, skipped=None):
    if isinstance(expected, SkippedType) or isinstance(actual, SkippedType):
        for side, node in (("openapi", expected), ("bazaar", actual)):
            if isinstance(node, SkippedType):
                skipped.append(dict(path=path, side=side, reason=node.reason))
        return
    if expected["type"] != actual["type"]:
        report("type_changed", path, expected["type"], actual["type"])
        return
    if expected.get("enum") != actual.get("enum"):
        report("enum_changed", path, expected.get("enum"), actual.get("enum"))
    if expected["type"] == "array":
        compare(expected["items"], actual["items"], path + "/items", report, skipped)
    if expected["type"] != "object":
        return
    for key in sorted(expected["properties"].keys() | actual["properties"].keys()):
        field = pointer(path, key)
        if key not in actual["properties"]:
            report("field_missing", field, "declared", "absent")
        elif key not in expected["properties"]:
            report("field_extra", field, "absent", "declared")
        else:
            left, right = key in expected["required"], key in actual["required"]
            if left != right:
                report("required_changed", field, left, right)
            compare(expected["properties"][key], actual["properties"][key], field, report, skipped)


HTTP_METHODS = ("GET", "POST", "PUT", "PATCH")


def audit(spec, capture, path, base_path="", *, method="GET", skipped=None):
    """Supply a list for skipped paths to opt into partial comparison."""
    project = partial(shape, allow_partial=skipped is not None)
    if method not in HTTP_METHODS:
        raise InputError(f"unsupported HTTP method: {method}")
    if not re.fullmatch(r"3\.[01]\.\d+", str(obj(spec, "OpenAPI").get("openapi", ""))):
        raise InputError("expected an OpenAPI 3.0 or 3.1 JSON document")
    if not path.startswith("/") or any(c in path for c in "{}?#"):
        raise InputError("select a literal OpenAPI path")
    if base_path and (not base_path.startswith("/") or base_path.endswith("/")):
        raise InputError("--base-path must start with / and have no trailing slash")
    item = resolve(obj(spec.get("paths"), "paths").get(path), spec)
    operation = obj(item.get(method.lower()), f"{method} operation")
    body = None
    if method != "GET":
        request = resolve(operation.get("requestBody"), spec)
        content = obj(request.get("content"), "requestBody.content")
        media = obj(content.get("application/json"), "requestBody application/json")
        body = project(media.get("schema"), spec, "/body")
        body_required = request.get("required", False)
        if type(body_required) is not bool:
            raise InputError("requestBody.required must be a boolean")
    elif "requestBody" in operation:
        raise InputError("GET request bodies are unsupported")
    query = project(parameters(item, operation, spec, skipped), spec, "/query")
    response = resolve(obj(operation.get("responses"), "responses").get("200"), spec)
    media = obj(obj(response.get("content"), "response content").get("application/json"), "200 application/json")
    output = project(media.get("schema"), spec, "/output")

    if obj(capture, "challenge").get("x402Version") != 2:
        raise InputError("expected x402Version 2")
    url = obj(capture.get("resource"), "resource").get("url")
    if not isinstance(url, str):
        raise InputError("missing resource URL")
    target = urlsplit(url)
    if target.scheme not in ("http", "https") or not target.hostname or target.path != base_path + path:
        raise InputError(f"capture URL must match the selected route {base_path}{path}")
    findings = []

    def report(code, field, expected, actual):
        findings.append(dict(code=code, path=field, expected=expected, actual=actual))

    ext = obj(capture.get("extensions", {}), "extensions").get("bazaar")
    if ext is None:
        report("bazaar_missing", "/extensions/bazaar", "declared", "absent")
        return findings
    ext = obj(ext, "bazaar")
    info = obj(ext.get("info", {}), "bazaar.info")
    input_info = obj(info.get("input", {}), "bazaar.info.input")
    expected_input = {"type": "http", "method": method}
    if body is not None:
        expected_input["bodyType"] = "json"
    for key, expected in expected_input.items():
        if input_info.get(key) != expected:
            report("input_" + key, "/info/input/" + key, expected, input_info.get(key))
    if obj(info.get("output", {}), "info.output").get("type") != "json":
        report("output_format", "/info/output/type", "json", info.get("output", {}).get("type"))
    root = obj(ext.get("schema", {}), "bazaar.schema")

    def properties(node):
        node = resolve(node, root)
        if COMPOSITION.intersection(node):
            raise InputError("unsupported composition in Bazaar wrapper")
        return obj(node.get("properties", {}), "Bazaar schema properties")

    top = properties(root)
    if "input" not in top:
        report("input_schema_missing", "/input", "declared", "absent")
    else:
        input_schema = resolve(top["input"], root)
        fields = properties(input_schema)
        if body is not None:
            if "body" not in fields:
                report("body_schema_missing", "/body", "declared", "absent")
            else:
                required = strings(input_schema.get("required", []), "/input/required")
                advertised_required = "body" in required
                if body_required != advertised_required:
                    report("required_changed", "/body", body_required, advertised_required)
                compare(body, project(fields["body"], root, "/body"), "/body", report, skipped)
        actual = fields.get("queryParams")
        if actual is None and query["properties"]:
            report("query_schema_missing", "/query", "declared", "absent")
        elif actual is not None:
            compare(query, project(actual, root, "/query"), "/query", report, skipped)
    actual = properties(top.get("output", {})).get("example")
    if actual is None:
        report("output_schema_missing", "/output", "declared", "absent")
    else:
        compare(output, project(actual, root, "/output"), "/output", report, skipped)
    return findings


def challenge_header(dump):
    """Read the challenge from the final response in a curl --dump-header stream."""
    blocks = re.split(r"\n{2,}", dump.replace("\r\n", "\n").rstrip("\n"))
    for block in blocks:
        status, *headers = block.split("\n")
        match = re.fullmatch(r"HTTP/(?:1\.[01]|[23](?:\.0)?) ([1-5][0-9]{2})(?:[ \t].*)?", status)
        if not match:
            raise InputError("expected a curl header dump without a response body")
        values = []
        for line in headers:
            name, sep, value = line.partition(":")
            if not sep or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name):
                raise InputError("malformed or folded response header")
            if name.lower() == "payment-required":
                values.append(value.strip(" \t"))
    if match[1] != "402":
        raise InputError(f"expected a final HTTP 402 response, got {match[1]}")
    if len(values) != 1 or not values[0]:
        raise InputError("final HTTP 402 must contain one nonempty PAYMENT-REQUIRED header")
    return values[0]


def load_capture(text):
    content = text.strip()
    if content.startswith("{"):
        return json.loads(content)
    if content.startswith("HTTP/"):
        content = challenge_header(content)
    elif content.lower().startswith("payment-required:"):
        content = content.split(":", 1)[1].strip()
    try:
        return json.loads(base64.b64decode(content, validate=True).decode("utf-8"))
    except (ValueError, binascii.Error) as exc:
        raise InputError("expected challenge JSON or one base64 PAYMENT-REQUIRED header") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("openapi", type=Path)
    parser.add_argument("challenge", type=Path, help="saved challenge or curl header dump; use - for stdin")
    parser.add_argument("--path", required=True, help="literal OpenAPI route")
    parser.add_argument("--method", type=str.upper, choices=HTTP_METHODS, default="GET")
    parser.add_argument("--base-path", default="", help="deployed path prefix, e.g. /api/v1")
    parser.add_argument("--partial", action="store_true",
                        help="report comparable fields and list unsupported types and header parameters")
    args = parser.parse_args()
    skipped = [] if args.partial else None
    try:
        raw = sys.stdin.buffer.read() if args.challenge == Path("-") else args.challenge.read_bytes()
        encoding = "latin-1" if raw.lstrip().startswith(b"HTTP/") else "utf-8"
        findings = audit(json.loads(args.openapi.read_text(encoding="utf-8")),
                         load_capture(raw.decode(encoding)), args.path, args.base_path,
                         method=args.method, skipped=skipped)
    except (ValueError, OSError, RecursionError) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}), file=sys.stderr)
        return 2
    if skipped:
        print(json.dumps({"status": "partial", "findings": findings, "skipped": skipped}, indent=2))
        return 3
    print(json.dumps({"status": "drift" if findings else "match", "findings": findings}, indent=2))
    return int(bool(findings))


if __name__ == "__main__":
    sys.exit(main())
