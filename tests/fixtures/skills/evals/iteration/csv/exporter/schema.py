"""导出字段检查。"""

FIELDS = {"id", "name", "note"}


def validate(columns):
    if not columns or any(column not in FIELDS for column in columns):
        raise ValueError("invalid columns")
