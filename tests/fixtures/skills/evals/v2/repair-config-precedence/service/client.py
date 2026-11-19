"""本地假传输，不连接网络。"""


def send(options):
    return {"timeout": options["timeout"], "transport": "local"}
