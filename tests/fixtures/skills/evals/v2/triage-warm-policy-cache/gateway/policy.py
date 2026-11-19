from gateway.cache import get


def compile_policy(tenant, version, operation, settings):
    return get(operation, lambda: dict(settings))
