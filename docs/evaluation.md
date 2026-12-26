# 评测反馈与经验提炼

连续三轮的功能迭代、独立隐藏检查、模型对照和 Django 公开仓库任务，见[长任务代码评测](long-horizon-evaluation.md)。

## 从固定提交执行回归

使用可信来源提供的 JSON 清单。每个用例包含唯一的 `case_id`、完整提交 SHA `revision`、`prompt`、操作员授权的 `allow_tools`，以及至少一条确定性验收命令 `checks`。

```json
{
  "cases": [
    {
      "case_id": "build-check",
      "revision": "将这里替换为目标仓库完整提交 SHA",
      "prompt": "按任务说明修复代码。",
      "allow_tools": ["read_file", "search_code", "edit_file"],
      "checks": ["python -m pytest"]
    }
  ]
}
```

```bash
mewcode-regression cases.json --repo /path/to/repo --config /path/to/config.yaml --output /path/to/new-archive
mewcode-eval --import /path/to/new-archive
```

每项任务从独立临时检出开始。Agent 正常结束且全部检查通过后，评测才会标记通过。归档分别记录 Agent 退出状态和检查结果，也保留工具事件、用量及逐文件差异。设定检查时应使用与被测代码独立的验收条件。

## 导入和复核已有评测

安装控制台的可选依赖，然后导入一个已有评测批次。

```powershell
python -m pip install -e ".[evaluation]"
mewcode-eval --import "D:/path/to/evaluation-archive"
```

在浏览器打开 [本地控制台](http://127.0.0.1:8765)。也可以先启动控制台，再通过「评测记录」中的「导入历史目录」添加批次。归档包含 `results.json` 或 `comparison.json`，其中每条运行提供 `case_id` 和 `group`。有运行日志时，`artifact_path` 指向归档内的运行目录。导入保留原文件和原评价。

1. 在「待复核」补充评价。新评价追加为一个修订。
2. 在「学习反馈」登记用途。只有 `development` 和 `regression` 可用于学习。默认用途为 `unassigned`，保留验证批次可标记为 `held_out`。
3. 在「学习任务」查看队列，选择任务预览学习材料并复制任务 ID。预览只整理现有记录。

也可以在命令行预览材料。

```powershell
python -m mewcode.evolution.cli --job-id "learn-你的任务ID"
```

使用已配置的模型提炼一次经验需要同时指定 `--real` 和 `--max-calls 1`。

```powershell
python -m mewcode.evolution.cli --job-id "learn-你的任务ID" --real --max-calls 1 --config mewcode.yaml
```

控制台和提炼命令默认共用 `.mewcode/evaluation`。如果启动控制台时指定了 `--root`，提炼命令也应使用同一路径。分析详情保留模型用量与来源片段，模型提出的经验需要人工验证。
