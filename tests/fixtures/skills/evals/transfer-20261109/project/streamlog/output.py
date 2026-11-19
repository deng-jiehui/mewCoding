import hashlib
import json


def render(records):
    canonical = json.dumps(records, ensure_ascii=False, sort_keys=True)
    return json.dumps({
        "records": records,
        "count": len(records),
        "digest": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    }, ensure_ascii=True, sort_keys=True)
