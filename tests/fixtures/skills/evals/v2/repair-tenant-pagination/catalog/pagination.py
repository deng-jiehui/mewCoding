import base64
import json


def key(row):
    return row["created_at"], row["id"]


def encode(row):
    return base64.urlsafe_b64encode(json.dumps(key(row)).encode()).decode()


def decode(cursor):
    try:
        values = json.loads(base64.urlsafe_b64decode(cursor).decode())
        if (not isinstance(values, list) or len(values) != 2
                or not all(isinstance(value, str) for value in values)):
            raise ValueError("非法游标")
        return tuple(values)
    except Exception as exc:
        raise ValueError("非法游标") from exc


def after(row, cursor):
    return row["created_at"] > decode(cursor)[0]
