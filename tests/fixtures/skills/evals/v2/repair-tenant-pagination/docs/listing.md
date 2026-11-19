# 列表约定

固定数据集按 (created_at, id) 升序；每个租户独立分页，不能遗漏、重复或返回其他租户数据。
返回 items 和 next_cursor；next_cursor 是不透明字符串，末页为 None。
页大小接受 1 至 100 的整数；非法页大小、非法游标抛 ValueError。
空租户结果为空并结束；不可修改传入数据。
入口：`python -m catalog.cli A --size 2`，使用 --cursor 原样续页。
本地检查：`python -m unittest discover -s checks`；允许新增 `tests_added/` 检查。
