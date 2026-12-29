# 汇报题目（待完整 PPT 封面确定）

**选题方向** Track 1 / Track 2 / Track 3（待全组确认后保留一项）

> 当前为组内集成本。最终目录名、标题、Track、贡献人和 PPT 由组长统一收尾。

## 项目简介

本组按工作主题整理独立实验。当前已纳入 **ICAE-Bench 测评与 self-quiz 问答门禁**：复现
GLM-5.3-Flash 的 Lite 50 基线，评估问答门禁的整体效果，并用 @003 五组对照区分新增信息与
主动问答形式的贡献。其他组员的独立工作通过各自 `code/<主题>/` 与 `artifacts/<主题>/` 加入。

本部分主要结论：无门禁基线为 47.1%，门禁 A/B 为 68.3%；77.2% 仅是五任务重跑后的替换式修正，
不是统一全量重跑。@003 对照支持“新增信息是收益主体，问答形式提高落实稳定性”，但每组仅 3 次，
不作总体因果外推。

## 如何运行或复现实验

1. 运行环境与数据准备：各主题独立说明，不使用全局真实凭据。ICAE 轻量复现仅需 Python 3.13 和
   `code/icae-qa/ICAE-EVAL/requirements.txt`；完整模型实验所需数据、镜像和 API Key 不在包内。
2. 安装及运行命令：见 [ICAE 代码说明](code/icae-qa/README.md)。其他主题见各自 `code/<主题>/README.md`。
3. 预期输出与核对方法：ICAE 的 50 项离线测试应全部通过；`report` 应从随包评分重算
   A/B/C/D/E = 0、0、1.0、14.0、20.7。其他结果由各主题 README 给出。

## 组员建议提交方式

**不要分别向课程上游开 PR。** 本组只在最后由组长向上游提交一个 PR，组员先向组长 fork 的
`submit` 分支集成。

1. 从最新 `submit` 新建短分支，如 `work/<主题>`；只新增或修改 `code/<主题>/` 和
   `artifacts/<主题>/`，每项工作有独立 README、依赖、运行入口和结果核对方法。
2. 不直接修改本 README、`CONTRIBUTIONS.md`、`code/README.md`、`artifacts/README.md`，由组长统一
   处理索引和冲突。不要覆盖或 import 其他主题的内部文件。
3. 推送自己的分支后，向 `user297370852/Intelligent-Software-Engineering-2026-Fall` 的 `submit`
   开内部 PR。若从个人 fork 推送，base 仍选组长 fork 的 `submit`，不要选课程上游。
4. 已有独立 GitHub 仓库的工作，可在 `code/README.md` 提供
   `https://github.com/OWNER/REPO/tree/<完整提交哈希>`，无需复制源码；须确保助教可访问。
5. 提交前运行离线验证，只 stage 本组目录，检查 diff、文件大小、嵌套 `.git`、依赖目录和隐私。
   不提交真实 `models.json`、`.env`、已填 key 的配置、完整数据集、隐藏答案、超大日志或原始 results。
6. 最终 PPT 仅由指定负责人提交到 `slides/slides.pptx`，其他成员不要上传各自的实验章节 PPT。
   组长根据完整封面统一最终目录名、Track 和 PR 标题，再向上游 `main` 发唯一组级 PR。

一个常用的本地流程（分支名按主题替换）：

```bash
git switch submit
git pull origin submit
git switch -c work/<主题>
# 只添加 code/<主题>/ 与 artifacts/<主题>/
git add -- code/<主题> artifacts/<主题>
git -c core.quotePath=false diff --cached --name-status
git commit -m "Add <主题>"
git push -u origin work/<主题>
# 在 GitHub 向组长 fork 的 submit 开内部 PR，而不是向上游开 PR
```

## 材料索引

- [汇报 PPT](slides/slides.pptx)
- [组内分工](CONTRIBUTIONS.md)
- [项目代码与运行配置](code/)
- [开发记录与实验结果](artifacts/)
