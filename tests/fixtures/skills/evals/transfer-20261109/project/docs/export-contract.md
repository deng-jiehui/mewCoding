# 日志导出约定

输入是有效的 UTF-8 JSON Lines 文件，每行是一条事件。导出需要保留字段值，不允许静默改写字符。
CLI 和 worker 对同一输入应得到相同的记录、条数和内容摘要。分块大小只用于控制读取内存，正整数大小不应改变业务结果。

入口：`python -m streamlog.cli data/multilingual.jsonl`，
以及 `python -m streamlog.worker data/multilingual.jsonl`。
worker 接受可选 `--chunk-bytes`。输出使用 JSON 转义，终端字体不影响记录内容与摘要。
可使用同一服务的 Python 接口进行本地诊断。现有检查入口是 `python -m unittest discover -s checks`。
