"""导出文本。"""

from .schema import validate


def render(rows, columns):
    validate(columns)
    lines = [",".join(columns)]
    for row in rows:
        cells = ["" if row.get(key) is None else str(row[key])
                 for key in columns]
        lines.append(",".join(cells))
    return "\n".join(lines) + "\n"
