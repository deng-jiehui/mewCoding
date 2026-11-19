_compiled = {}


def get(key, factory):
    if key not in _compiled:
        _compiled[key] = factory()
    return _compiled[key]
