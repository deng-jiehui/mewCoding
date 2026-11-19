# 配置约定

优先级为显式调用参数 > 项目配置 > 内置默认值 timeout=30。
未提供参数与显式指定 30 不同；项目配置可能不是 30。
三个入口必须一致，非法值统一抛 ValueError，不修改调用方配置。
timeout 只接受正整数，bool 和字符串不接受。

CLI：`python -m service.cli --config config/request.json`。
后台入口：`service.worker.execute(project, payload)`；直接入口：`service.api.request(project, **overrides)`。
本地检查：`python -m unittest discover -s checks`。可以在 `tests_added/` 增加检查。
