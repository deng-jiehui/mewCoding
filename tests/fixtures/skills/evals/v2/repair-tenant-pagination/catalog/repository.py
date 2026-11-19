"""本地固定数据查询。"""


def candidates(rows, tenant, limit):
    return [row for row in rows[:limit] if row["tenant"] == tenant]
