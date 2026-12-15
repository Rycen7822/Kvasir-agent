# Kvasir-agent：Pi 与 Antigravity (AGY) 研究插件

[English](README.md) · [Pi 安装](docs/INSTALL.md) · [Antigravity 安装](docs/INSTALL_AGY.md) · [使用](docs/USAGE.md) · [工具](docs/TOOLS.md) · [研究循环](docs/RESEARCH_CYCLE.md)

面向 **Pi** 与 **Antigravity (AGY)** 的研究插件：提供 **4 个常驻核心领域工具、1 个显式启动的有界研究循环工具、可选研究技能、Delphi 多智能体协作工作流**，以及 **Hugging Face / Papers with Code / alphaXiv** 只读文献检索接入。宿主（Pi 或 Antigravity）负责交互、推理、文件与原生子智能体调度；Python 保留共享的研究、实验和 Delphi 引擎，不引入独立 harness 或策略训练。

| 工具 | 职责 |
| --- | --- |
| `ka_research_status` | 只读查询项目或指定运行，返回有限摘要和文件路径 |
| `ka_experiment` | 启动/停止实验，保留身份、环境、配置、种子、指标、产物、超时及进程清理 |
| `ka_evidence` | 检查相关证据，或保存外部结果及未验证来源 |
| `ka_delphi` | 多智能体工作流：Idea-Spark（`open_discussion` / `breadth_exploration` / `deep_exploration`）、Ponder-Forge（`high` / `max`）、Gestalt-Work（`2` / `4` 协程） |
| `ka_research_step` *(Pi)* / `ka_research_cycle` *(AGY)* | 显式启动的有界顺序研究循环执行/状态管理；普通聊天中不自动启动 |

---

## 让 Agent 自动安装（推荐）

在你的研究项目中打开 **Pi** 或 **Antigravity (AGY)**，直接粘贴下方对应提示词。提示词会引导 Agent 读取本仓库的安装说明文件并按步骤完成安装与校验。

### Pi 安装提示词

```text
请帮我为当前研究项目安装 Pi 版本的 Kvasir-agent。请读取仓库 https://github.com/Rycen7822/Kvasir-agent 中的 `docs/INSTALL.md`（重点按其中的 "Agent Install Runbook" 步骤执行），完成依赖检查、安装与 `scripts/doctor.py` 校验，并询问我是否同时配置可选的 Docling 本地独立 `uv` 环境（`skills/docling/scripts/setup_env.sh`，用于本地 PDF/论文解析）；除非我明确要求，否则不要自动初始化 `Kvasir-agent/research.yaml`。
```

### Antigravity (AGY) 安装提示词

```text
请帮我为当前研究项目安装 Antigravity (AGY) 版本的 Kvasir-agent。请读取仓库 https://github.com/Rycen7822/Kvasir-agent 中的 `docs/INSTALL_AGY.md`（重点按其中的 "Agent Install Runbook" 步骤执行），完成 MCP 插件包和项目 `.agents/` 技能安装与冒烟校验，并询问我是否同时配置可选的 Docling 本地独立 `uv` 环境（`--setup-docling` 或 `skills/docling/scripts/setup_env.sh`）；除非我明确要求，否则不要自动初始化 `Kvasir-agent/research.yaml`，也不要手动编辑 `~/.gemini/config/config.json`。
```

---

## 手动安装

### Pi 版本（原生 TypeScript 扩展 + 技能）

需要 Pi 1.3.0+、Node.js 22.19+、Linux/WSL2、Python 3.10+。完整选项与远程 MCP 鉴权见 [docs/INSTALL.md](docs/INSTALL.md)。

```sh
git clone https://github.com/Rycen7822/Kvasir-agent.git /absolute/Kvasir-agent
cd /absolute/Kvasir-agent
python3 -m pip install -e .
bash scripts/install_pi.sh /absolute/existing/research-project
cd /absolute/existing/research-project
pi
```

### Antigravity / AGY 版本（stdio MCP 插件 + AGY 适配技能）

需要 Antigravity、Linux/WSL2、Python 3.10+。支持 `--global-skills`、`--python`、`--skip-alphaxiv`、`--no-remote-mcp` 与 `ALPHAXIV_API_KEY`/`HF_TOKEN`，详见 [docs/INSTALL_AGY.md](docs/INSTALL_AGY.md)。

```sh
git clone https://github.com/Rycen7822/Kvasir-agent.git /absolute/Kvasir-agent
cd /absolute/Kvasir-agent
python3 -m pip install -e .
bash scripts/install_agy.sh /absolute/existing/research-project
```

默认情况下，`install_agy.sh` 会将 MCP 插件包安装到 `~/.gemini/config/plugins/kvasir-agent/`（`mcp_config.json` 权限为 `0600`，重复运行更新时自动保留已配置的鉴权 `headers`），并直接从根 `skills/`（单一事实源）打包适配 6 个共享技能（含 `research-search` 与 `docling`），加上 AGY 专属的 `research-cycle` 与 `AGY_HOSTS.md` 一并安装到 `<project>/.agents/`（不影响项目内其他无关技能）。若希望技能随插件全局生效，可将项目路径替换为 `--global-skills`；若同时需要配置 Docling 独立 `uv` 环境，可附加 `--setup-docling`。

### 可选：配置 Docling 本地 PDF 解析环境（Pi 与 AGY 通用）

如需使用 `docling` 技能在本地解析论文 PDF、公式、表格与插图，需单独初始化隔离的 `uv` 环境（需要 `uv`，会安装 Python 3.12 与 PyTorch，不污染研究项目主环境）：

```sh
bash /absolute/Kvasir-agent/skills/docling/scripts/setup_env.sh
```

默认创建在 `~/.cache/kvasir-agent/docling-env`（也可显式传入 `/absolute/project/.agents/envs/docling` 放到项目内；如不使用本地 PDF 解析可跳过）。

---

## 场景与模式选择指南

| 你的输入与目标 | 对应技能（Pi `/skill:...` 或 AGY） | 显式模式 / 参数 | 核心交付物 |
| --- | --- | --- | --- |
| **持续迭代跑实验**（有界轮次、托管运行、最优候选保护与防局部停滞） | `research-cycle` | Pi `/research start ...` 或 AGY `ka_research_cycle`（冻结 `contract` 仅在用户明确要求时开启） | 受保护 `incumbent`、跨轮 `ledger.md`、运行收据、`report.md` |
| **单次托管实验或证据检查**（下一步动作已非常明确） | `kvasir-agent` | `ka_experiment`（`run`/`stop`）、`ka_evidence`（`check`/`import`）、`ka_research_status` | 运行记录、检查报告或 `external_unverified` 导入 |
| **手里已有 1 个具体 Idea / 草案** → 需要红队审稿、反驳、复审与正式采纳/拒稿结论 | `delphi-idea-spark` | `mode="open_discussion"` *(API 默认值，**严禁用于从零构思新方向**)* | 审计后的评审/反驳账本 + 终端 `GateDecision` |
| **只有研究问题、路线未定** → 需要先发散并横向对比多条正交机制再决定押哪条 | `delphi-idea-spark` | `mode="breadth_exploration"` *(纯 ideation，不写代码/不跑实验)* | 按机制聚类的 3 层 `IdeaPortfolio` + 独立 `IdeaCard` |
| **已有单个痛点轴或 1 条选定方向** → 需要纵深打透为一份完整方法论方案 | `delphi-idea-spark` | `mode="deep_exploration"` *(不跑实验)* | 经 4 支柱审计的单一 `ResearchProposal` |
| **攻克 1 个复杂难题**（数学/设计/分析/编码），需要分解、独立论证、冲突仲裁与终审复推 | `delphi-ponder-forge` | `effort="max"` *(默认，高风险/需反证波次)* 或 `"high"` *(预算更紧)* | 经 `final_verifier` 验证的完整答案 |
| **可并行拆分的复现/研发构建**，需要多 worker 动态认领任务并共享早期阶段快照 | `delphi-gestalt-work` | `worker_count=2` *(默认)* 或 `4` *(可干净拆成 4+ 低耦合模块时)* | 父节点整合后的最终交付物 + 不可变发布快照 |
| **文献 / 基准 / 模型调研**（先做 2×2 正交调研再去读 baseline 代码） | `research-search` | 只读 `alphaxiv`、`paperswithcode`、`huggingface` MCP | 带溯源的论文、代码、榜单与去风险分析 |
| **本地 PDF / 扫描论文 / 公式 / 图表解析** | `docling` | 独立 `uv` 环境（`read_paper.py` 快速略读或深度解析） | `paper.md`、`tables/*.csv`、`figures/*.png`、`metadata.json` |

*(Idea-Spark 的 `mode` 按房间锁定；从广度过渡到深度时显式开新房间串联：`breadth_exploration` → 选 1 张 Tier-1 `IdeaCard` → 新建 `deep_exploration` 或 `open_discussion` 房间。详见 [delphi/README.md](delphi/README.md) 与 [delphi/idea-spark/README.md](delphi/idea-spark/README.md)。)*

## 日常研究循环

- **Pi**：显式执行 `/research start --rounds 4 --minutes 60 --launches 8 研究目标`。主 Pi 充当 Actor；独立只读 Critic 基于跨轮账本（`ledger.md`）、受保护 `incumbent` 与只读 Git 变更摘要给出一次建议与显式 `Selected Evidence` 清单；Executor 每项调查使用新 Pi SDK 会话，写完整文件交付。`/research status` 查询，`pause` 在当前调查后暂停，`stop` 取消模型并请求清理本循环实验，`resume ID` 在原预算内显式恢复。
- **Antigravity (AGY)**：通过 `research-cycle` 技能与 `kvasir-agent_core` 的 `ka_research_cycle` 工具管理同构的 v1 循环状态（含自动重建的 `observation.md`、`ledger.md`、`incumbent` 保护、停滞告警与 `meta_review_notice`），将 Actor（主 Agent）、只读 Critic（`research` 子智能体）与每轮新 Executor（`self` 或自定义子智能体）映射到 AGY 原生子智能体与响应式唤醒机制。

研究循环融合了 MIRA（分层循环、跨轮账本、结构化选材与防局部停滞/代理捷径/OOD 过拟合护栏）、ARIS（防问题越改越小、按需冻结目标契约、pivot/supplement 上限与跨循环负结果召回）、Agent4Sci（Tier-1/Tier-2 校准、确定性 `meta_review_notice` 反探索坍塌、定量冒烟与 3 类故障分诊、按需只读 `trajectory-audit.md`）以及 AI-Scientist-v3（执行/假设/改进分离与负结果记录）。Idea-Spark 融合了 OSVerify 单边验证（低漏杀三层分桶、4 支柱 `ProposalAudit`）与 AIM（互斥机制聚类、两阶段 Dense Rank、反扎堆派发、经审计 `Distilled Lessons` 与 `idea_mismatch` 归因对齐）。Actor–Critic 使用选定模型，不做训练；研究循环独立于 Delphi。

文件保存在 `<project>/Kvasir-agent/research/cycles/`；恢复先查已有请求/运行身份，不自动重跑中断实验。停止请求不等于进程已终止，仍以实际运行收据为准。

## 初始化与使用

安装不会启动研究、自动 init、修改 `AGENTS.md` 或全局宿主说明。需要托管实验或研究循环时，显式执行[维护 CLI](docs/ADMIN_CLI.md)（`bash scripts/init_project.sh /absolute/project`）创建最小研究状态。init 手册位于默认技能发现目录外。Delphi 的 `open` 操作可在 `<project>/.kvasir/delphi` 下独立创建工作流账本。

- **Pi**：使用 `/skill:kvasir-agent`、`/skill:research-cycle`、`/skill:research-search`、`/skill:docling`、`/skill:delphi-idea-spark`、`/skill:delphi-ponder-forge` 或 `/skill:delphi-gestalt-work`。
- **Antigravity (AGY)**：使用 `.agents/skills/` 中的 `kvasir-agent`、`research-cycle`、`research-search`、`docling`、`delphi-idea-spark`、`delphi-ponder-forge`、`delphi-gestalt-work` 技能。

Delphi 保留完整文件交付和宿主原生 agent 调度；研究循环不借用 Delphi。研究资料、想法、历史检索、版本、实验身份及已有数据均保留。详见[文件规范](docs/EVIDENCE_SPECS.md)、[研究记录](docs/RESEARCH_RECORDS.md)和[迁移说明](docs/TOOL_MIGRATION.md)。

## 项目来源

本项目基于 [DeepScientist](https://github.com/ResearAI/DeepScientist) 二次开发；Pi 包结构参考 [metis-pi](https://github.com/Rycen7822/metis-pi)。研究循环与 Idea-Spark 参考 [MIRA](https://arxiv.org/abs/2610.02525)、[AI-Scientist-v3](https://github.com/SakanaAI/AI-Scientist-v3)、[OSVerify](https://arxiv.org/abs/2610.18089)、[Agent4Sci](https://arxiv.org/abs/2610.28763) 与 [AIM](https://arxiv.org/abs/2609.38445)。其他来源见[英文 README](README.md#foundation-and-references)。
