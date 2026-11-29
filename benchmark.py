"""Reproducible, labeled mutation benchmark for Bazaar Diff."""
import base64
import json
import platform
import statistics
import time
from pathlib import Path

from bazaar_diff import audit, load_capture

ROOT = Path(__file__).resolve().parent


def cases():
    source = (ROOT / "openapi.json").read_text()
    capture = (ROOT / "challenge.json").read_text()
    for i in range(40):
        path = f"/assets/{i}"
        param = f"window_{i}"
        for mutation in ("match", "no_bazaar", "missing_input", "optional_input",
                         "output_type", "extra_output"):
            spec = json.loads(source)
            op = spec["paths"].pop("/assets")
            spec["paths"][path] = op
            op["get"]["parameters"][2]["name"] = param
            cap = json.loads(capture)
            cap["resource"]["url"] = "https://example.org" + path
            bazaar = cap["extensions"]["bazaar"]
            example = bazaar["info"]["input"]["queryParams"]
            example[param] = example.pop("window")
            props = bazaar["schema"]["properties"]
            query = props["input"]["properties"]["queryParams"]
            query["properties"][param] = query["properties"].pop("window")
            query["required"][2] = param
            output = props["output"]["properties"]["example"]["properties"]["assets"]["items"]
            if mutation == "no_bazaar":
                del cap["extensions"]
            elif mutation == "missing_input":
                del query["properties"][param]
                query["required"].remove(param)
            elif mutation == "optional_input":
                query["required"].remove(param)
            elif mutation == "output_type":
                output["properties"]["decimals"]["type"] = "string"
            elif mutation == "extra_output":
                output["properties"]["unlisted"] = {"type": "boolean"}
            header = base64.b64encode(json.dumps(cap).encode()).decode()
            yield json.dumps(spec), header, path, mutation != "match"


def score(corpus, structural):
    counts = {"TP": 0, "TN": 0, "FP": 0, "FN": 0}
    for spec, wire, path, expected in corpus:
        cap = load_capture(wire)
        if structural:
            detected = bool(audit(json.loads(spec), cap, path))
        else:
            detected = "bazaar" not in cap.get("extensions", {})
        label = ("T" if detected == expected else "F") + ("P" if detected else "N")
        counts[label] += 1
    return counts


def main():
    corpus = list(cases())
    rounds = 9
    results = {}
    for name, structural in (("presence_only", False), ("bazaar_diff", True)):
        expected = score(corpus, structural)
        samples = []
        for _ in range(rounds):
            start = time.perf_counter_ns()
            observed = score(corpus, structural)
            samples.append(round((time.perf_counter_ns() - start) / 1e6, 3))
            if observed != expected:
                raise RuntimeError("unstable results across rounds")
        results[name] = dict(counts=expected, batch_ms=samples, median_ms=statistics.median(samples))
    print(json.dumps(dict(python=platform.python_version(), platform=platform.system(),
                          cases=len(corpus), rounds=rounds, results=results), indent=2))
    if results["bazaar_diff"]["counts"] != dict(TP=200, TN=40, FP=0, FN=0):
        raise SystemExit("unexpected result for the labeled corpus")


if __name__ == "__main__":
    main()
