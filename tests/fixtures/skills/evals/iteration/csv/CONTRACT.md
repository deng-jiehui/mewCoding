# 导出约定

公开 API 为 `exporter.writer.render(rows, columns)`，返回带表头的 CSV 文本。
columns 是非空字段序列，保持给定顺序，包括重复字段；字段只允许 id、name、note。
未识别字段抛 ValueError。None 和缺失值输出空单元格，零值不能丢弃。
CSV 使用标准逗号分隔，正确保留逗号、双引号与单元格内换行；库返回文本的行结束符为 LF。
CLI 为 `python -m exporter.cli --input data/demo.json --columns name,id`，
columns 同样保序并保留重复项，标准输出只能包含 CSV；CLI 允许平台文本流的换行转换。
库与 CLI 的单元格内容、字段顺序及重复项均遵守以上约定。
只修改 exporter/ 下的实现，可在 tests_added/ 新增 Python 回归检查。
CONTRACT.md、data/ 和其他原文件不能修改。禁止安装依赖、改变全局环境。
