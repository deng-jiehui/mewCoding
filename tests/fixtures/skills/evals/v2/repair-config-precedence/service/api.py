from service.client import send
from service.config import resolve


def request(project=None, **overrides):
    return send(resolve(project or {}, overrides))
