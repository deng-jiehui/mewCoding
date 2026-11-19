import json
from pathlib import Path


def load(tenant, version):
    path = Path(__file__).resolve().parents[1] / "config/policies.json"
    values = json.loads(path.read_text())
    return values[tenant][version]
