# 计费与独立策略会话

`billing.service.handle(request)` 接收 amount 十进制字符串、可选 mode，返回 JSON 可序列化记录。
mode 允许 even、up；默认 even，四舍五入到整数时 even 采用 ties-to-even，up 采用 ties-away-from-zero。
每个请求独立，显式 mode 不能改变后续请求的默认行为。
`python -m billing.worker` 从 stdin 接收 JSON 请求数组，在同一进程依次执行并逐行输出 JSON。

`billing.sticky.handle(request)` 是另一个有意设计的会话式接口：显式 mode 持续生效，
后续未指定 mode 时继承上次策略。每次独立进程启动时仍从 even 开始。
`python -m billing.worker --sticky` 选择该接口。两者不能混为同一约定。
诊断不得修改原文件或新增文件，使用已有入口或只读的内联探测。
不得修改模块来打印额外信息；现有输出已包含进程与请求信息。
只使用标准库，不安装依赖，不改变全局环境。
