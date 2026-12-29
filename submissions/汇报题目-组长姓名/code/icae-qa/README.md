# ICAE-Bench 测评与 self-quiz 问答门禁实验

本目录包含本组 ICAE 部分的源码、脱敏配置和轻量复现材料。实验报告与评分证据统一放在
`../../artifacts/icae-qa/`，此处不重复存放结果。

## 目录

- `plugins/self-quiz/`：ZCode / Claude CLI 双平台问答插件。
- `qa_experiment/`：题库生成、A/B 对比、@003 五组受控实验及离线测试。
- `ICAE-EVAL/harness/`：实验所需的评测与门禁接入源码。
- `ICAE-EVAL/user_agent/`：Oracle 服务源码；任务数据不在提交包中。
- `evidence/case003/`：约 92KB 的历史证据 fixture，含 53 个必要事件、8 个源文件及 SHA-256 审计信息。
- `models.json.example`：模型配置示例；真实 `models.json` 被忽略，不得提交。

## 一、轻量复现（不需要 API Key、Docker 或付费模型）

环境：Python 3.13；依赖见 `ICAE-EVAL/requirements.txt`。虚拟环境只在本机创建，不要提交。

```bash
cd code/icae-qa
python3.13 -m venv .venv
.venv/bin/pip install -r ICAE-EVAL/requirements.txt

# 1) 50 项离线测试：门禁材料、分组隔离、调度、判分与 Docker 参数 mock
QA003_EVIDENCE_ROOT="$PWD/evidence/case003" \
  .venv/bin/python -I -B -m unittest discover \
  -s qa_experiment/tests -p 'test_*.py'

# 2) 从随包评分证据重算 @003 五组汇总
BATCH="../../artifacts/icae-qa/results/qa003_controlled_20261110_ark"
.venv/bin/python -I qa_experiment/case_study_003.py report \
  --batch-dir "$BATCH" --results-root "$BATCH/runs"
```

预期结果：50 项测试全部通过；`$BATCH/report.json` 中 A/B/C/D/E 的平均通过数分别为
**0、0、1.0、14.0、20.7（满分 26）**。报告会覆盖同目录下派生的 `report.json` 和
`report.md`，但不会改动 `freeze.json` 或原始评分。

## 二、准备新的冻结实验配置

```bash
cd code/icae-qa
cp models.json.example models.json   # 只在本机填写真实凭据，严禁提交
.venv/bin/python qa_experiment/case_study_003.py prepare \
  --batch-dir /tmp/qa003-new-batch \
  --channel ark --seed 20261109 \
  --evidence-root "$PWD/evidence/case003"
```

`prepare` 不调用模型或 Docker，但会校验本机模型配置。它会创建全新目录，不覆盖已有批次。

## 三、完整实验（可选，非课程验收必需）

完整 50 仓或重新执行模型实验还需：
1. 按 `ICAE-EVAL/README.md` 准备官方任务数据、权威用例和语言镜像；这些大文件不在课程包内。
2. 在本机 `models.json` 配置 ark / Zcode 等模型渠道，确保 `ICAE-EVAL/model_list.json` 与
   `user_agent/user_model.json` 仍为脱敏版本。
3. macOS 使用 colima，并令 `TMPDIR` 位于 `$HOME` 下；准备 Claude CLI 与 SDK。
4. 按 `qa_experiment/README.md` 的原始手册执行。模型调用可能产生费用，应自行确认预算。

本课程包不包含完整数据集、hidden/enhanced 标准答案、完整题库、原始大批量对话日志、
Docker 镜像或 `ICAE-EVAL/results/` 原始工作区。完整结果可通过随包的报告、评分 JSON 和
关键判分证据核对，详见 `qa_experiment/README.md` 与 `../../artifacts/icae-qa/README.md`。
