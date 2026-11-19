from catalog.pagination import after, encode, key
from catalog.repository import candidates


def page(rows, tenant, size=2, cursor=None):
    if type(size) is not int or not 1 <= size <= 100:
        raise ValueError("size 必须为 1 至 100")
    if cursor is not None:
        from catalog.pagination import decode
        decode(cursor)
    ordered = sorted(rows, key=key)
    remaining = [row for row in ordered
                 if cursor is None or after(row, cursor)]
    selected = candidates(remaining, tenant, size + 1)
    items = selected[:size]
    next_cursor = encode(items[-1]) if len(selected) > size else None
    return {"items": items, "next_cursor": next_cursor}
