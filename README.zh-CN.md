# Kvasir-agent：Pi 与 Antigravity (AGY) 研究插件

[English](README.md) · [Pi 安装](docs/INSTALL.md) · [Antigravity 安装](docs/INSTALL_AGY.md) · [使用](docs/USAGE.md) · [工具](docs/TOOLS.md) · [研究循环](docs/RESEARCH_CYCLE.md)

面向 **Pi** 与 **Antigravity (AGY)** 的研究插件：提供 **4 个常驻核心领域工具、1 个显式启动的有界研究循环工具、可选研究技能、Delphi 多智能体协作工作流**，以及 **Hugging Face / Papers with Code / alphaXiv** 只读文献检索接入。宿主（Pi 或 Antigravity）负责交互、推理、文件与原生子智能体调度；Python 保留共享的研究、实验和 Delphi 引擎，不引入独立 harness 或策略训练。

| 工具 | 职责 |
| --- | --- |
| `ka_research_status` | 只读查询项目或指定运行，返回有限摘要和文件路径 |
| `ka_experiment` | 启动/停止实验，保留身份、环境、配置、种子、指标、产物、超时及进程清理 |
| `ka_evidence` | 检查相关证据，或保存外部结果及未验证来源 |
| `ka_delphi` | Idea-Spark 三种模式、Ponder-Forge 完整 high/max 策略、Gestalt-Work 异步协作 |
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

## 日常研究循环

- **Pi**：显式执行 `/research start --rounds 4 --minutes 60 --launches 8 研究目标`。主 Pi 充当 Actor；独立只读 Critic 基于跨轮账本（`ledger.md`）、受保护 `incumbent` 与只读 Git 变更摘要给出一次建议与显式 `Selected Evidence` 清单；Executor 每项调查使用新 Pi SDK 会话，写完整文件交付。`/research status` 查询，`pause` 在当前调查后暂停，`stop` 取消模型并请求清理本循环实验，`resume ID` 在原预算内显式恢复。
- **Antigravity (AGY)**：通过 `research-cycle` 技能与 `kvasir-agent_core` 的 `ka_research_cycle` 工具管理同构的 v1 循环状态（含自动重建的 `observation.md`、`ledger.md`、`incumbent` 保护与停滞告警），将 Actor（主 Agent）、只读 Critic（`research` 子智能体）与每轮新 Executor（`self` 或自定义子智能体）映射到 AGY 原生子智能体与响应式唤醒机制。

MIRA 提供分层循环、跨轮方向/最优候选账本、结构化选材、上下文重建以及反局部停滞/防代理捷径/防 OOD 过拟合护栏；AI-Scientist-v3 提供工作单、执行/假设/改进三类结果、有限确认、固定候选解释和负结果记录等单路实验方法。Actor–Critic 使用选定模型，不做训练。没有强制科学批准、反复 evidence 修复、内容 hash 或通用记忆注入。研究循环独立于 Delphi。

文件保存在 `<project>/Kvasir-agent/research/cycles/`；恢复先查已有请求/运行身份，不自动重跑中断实验。停止请求不等于进程已终止，仍以实际运行收据为准。

## 初始化与使用

安装不会启动研究、自动 init、修改 `AGENTS.md` 或全局宿主说明。需要托管实验或研究循环时，显式执行[维护 CLI](docs/ADMIN_CLI.md)（`bash scripts/init_project.sh /absolute/project`）创建最小研究状态。init 手册位于默认技能发现目录外。Delphi 的 `open` 操作可在 `<project>/.kvasir/delphi` 下独立创建工作流账本。

- **Pi**：使用 `/skill:kvasir-agent`、`/skill:research-cycle`、`/skill:research-search`、`/skill:docling`、`/skill:delphi-idea-spark`、`/skill:delphi-ponder-forge` 或 `/skill:delphi-gestalt-work`。
- **Antigravity (AGY)**：使用 `.agents/skills/` 中的 `kvasir-agent`、`research-cycle`、`research-search`、`docling`、`delphi-idea-spark`、`delphi-ponder-forge`、`delphi-gestalt-work` 技能。

Delphi 保留完整文件交付和宿主原生 agent 调度；研究循环不借用 Delphi。研究资料、想法、历史检索、版本、实验身份及已有数据均保留。详见[文件规范](docs/EVIDENCE_SPECS.md)、[研究记录](docs/RESEARCH_RECORDS.md)和[迁移说明](docs/TOOL_MIGRATION.md)。

## 项目来源

本项目基于 [DeepScientist](https://github.com/ResearAI/DeepScientist) 二次开发；Pi 包结构参考 [metis-pi](https://github.com/Rycen7822/metis-pi)。研究方法参考 [MIRA](https://arxiv.org/abs/2610.02525) 与 [AI-Scientist-v3](https://github.com/SakanaAI/AI-Scientist-v3)。其他来源见[英文 README](README.md#foundation-and-references)。
