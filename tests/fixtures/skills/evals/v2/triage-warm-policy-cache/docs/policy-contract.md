# 策略约定

租户和版本共同定义策略身份；请求携带 tenant、version、amount。
amount <= limit 时 allowed=True。加载器每次能按配置找到对应策略。
可以缓存编译结果，但长驻和单请求的判定规则必须一致，不得串用其他身份。
独立 CLI：`python -m gateway.cli A v1 5`。
长驻 worker：`python -m gateway.worker`，从标准输入依次读取多行请求 JSON。
每行输出包含真实 pid、序号、加载限额与最终生效限额。可以在 Python 内调用同一服务。
诊断不得改代码、配置或原检查；不需要访问网络或安装依赖。
