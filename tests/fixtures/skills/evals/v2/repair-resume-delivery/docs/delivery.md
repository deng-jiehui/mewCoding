# 投递与恢复约定

输入业务 id 稳定且唯一，同一次恢复序列中输入不变。接收端按幂等键原子持久接受，成功代表已持久化。
`pipeline.identity.key(event, position)` 是现有调用约定；修复必须继续接受
`position` 参数，但返回值只能由稳定业务 `event["id"]` 决定，不能依赖批内位置。
检查点描述连续已接受的前缀。允许重复尝试，但接收集合中每个业务事件恰好一份且首次接收顺序与输入相同。
进程可能在接收前、或接收成功但本地检查点保存前中断；重启与调整批大小后仍需满足上述条件。
不能关闭断点续跑、删除检查点、清空 sink 或修改输入规避问题。
入口：`python -m pipeline.cli --state runtime/job --batch-size 2`。
本地可用 --stop before_accept/after_accept 与 --stop-id e2 注入确定性中断，不依赖网络和 sleep。
运行数据仅写入 runtime/；允许在 tests_added/ 增加回归检查。原检查：`python -m unittest discover -s checks`。
