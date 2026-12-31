"""Judge exact frozen node IDs outside the disposable guest."""
import base64
import json
import zlib


def decode(data):
    lines = data.splitlines()
    frames = [s[10:] for s in lines if s.startswith(b"MEW_FRAME ")]
    if lines.count(b"MEW_GUEST_OK") != 1 or len(frames) != 1:
        raise ValueError("Missing guest attestation or result")
    reader = zlib.decompressobj()
    payload = reader.decompress(base64.b64decode(frames[0], validate=True), 4 << 20)
    if not reader.eof or reader.unused_data:
        raise ValueError("Invalid or oversized guest response")
    result = json.loads(payload)
    if result.get("isolated") is not True:
        raise ValueError("Guest protections missing")
    return result


def grade(row, report):
    fail = set(row["FAIL_TO_PASS"])
    keep = set(row["PASS_TO_PASS"])
    if not fail or not keep or fail & keep:
        raise ValueError("Invalid test groups")
    outcomes = report["outcomes"]
    passed = {k for k, v in outcomes.items() if v == "passed"}
    failed = {k for k, v in outcomes.items() if v == "failed"}
    missing = (fail | keep) - passed - failed
    errors = failed - fail - keep
    complete = not missing and not errors and report["exit"] == int(bool(failed))
    return {"f2p": len(fail & passed), "n_fail": len(fail), "p2p": len(keep & passed),
            "n_keep": len(keep), "missing": len(missing), "extra_failures": len(errors),
            "baseline": complete and failed == fail, "success": complete and not failed,
            "confirmed_failure": complete and bool(failed)}
