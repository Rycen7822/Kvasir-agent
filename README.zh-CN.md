# Kvasir-agent

<p align="center">
  <strong>面向 Pi 与 Antigravity (AGY) 的研究插件</strong><br />
  有界 Actor–Critic 实验循环 · Delphi 多智能体协作工作流 · 托管实验与证据账本 · 文献检索 MCP · 本地学术 PDF 解析
</p>

<p align="center">
  <img src="https://img.shields.io/badge/release-v0.4.0-blue" alt="Release v0.4.0" />
  <img src="https://img.shields.io/badge/hosts-Pi%20%7C%20Antigravity%20(AGY)-6f42c1" alt="宿主：Pi 与 Antigravity (AGY)" />
  <img src="https://img.shields.io/badge/python-%E2%89%A53.10-3776ab" alt="Python >=3.10" />
  <img src="https://img.shields.io/badge/node-%E2%89%A522.19%20(Pi)-339933" alt="Node.js >=22.19 (Pi)" />
  <img src="https://img.shields.io/badge/platform-Linux%20%7C%20WSL2-informational" alt="平台：Linux | WSL2" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MITNC--1.0-red.svg" alt="License: MITNC-1.0" /></a>
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="#让-agent-自动安装推荐">快速安装</a> ·
  <a href="#场景与模式选择指南">模式路由</a> ·
  <a href="docs/INSTALL.md">Pi 安装</a> ·
  <a href="docs/INSTALL_AGY.md">Antigravity 安装</a> ·
  <a href="docs/USAGE.md">使用指南</a> ·
  <a href="docs/TOOLS.md">工具说明</a> ·
  <a href="docs/RESEARCH_CYCLE.md">研究循环</a>
</p>

---

## 核心特性

与强绑定自定义 harness 或需要策略训练的研究框架不同，**Kvasir-agent** 让宿主（**Pi** 或 **Antigravity**）保留完整的交互体验、模型选择、文件权限与原生子智能体调度，由共享 Python 引擎提供严谨的研究、实验与多智能体治理能力：

- **有界研究循环（`research-cycle`）**：显式启动的 Actor–Critic–Executor 迭代实验循环，支持受保护原范围 `incumbent` 与 `diagnostic_lead` 分离、跨轮自动重建 `ledger.md`、只读 Git 变更摘要、防问题越改越小护栏（按需冻结目标契约、pivot/supplement 上限、跨循环负结果召回）、确定性 `meta_review_notice` 告警、停滞/探索坍塌时可选的 `clean_reset` + 纯数值 `stretch_target` 洁净代码重置，以及 AGY 顶层一键 `run_workflow` 全自动闭环（`cycle_workflow.{wf,py}`，与 Pi 原生循环对齐）。
- **Delphi 多智能体协作工作流（`ka_delphi`）**：基于文件交付与宿主原生子智能体的三大协作工作流（支持内联 `input` JSON 或 `input_path`，并在 AGY 顶层会话全面提供纯 stdlib `run_workflow` 全自动编排）：
  - **Idea-Spark**：采用 **Stage-1/Stage-2 解耦、反过度工程化/反硬凑数学堆叠** 与 **按认知角色分层推理**（`Reader`/`PortfolioWriter` 用 `low`–`medium`，Track B 盲抽发散用 `medium` + Track A 减法谱系/速筛用 `high`，Stage-2 深挖蓝图与终审门控用 `xhigh`）并附带非阻断式 `IdeaCard` 膨胀遥测：支持 `breadth_exploration`（低锚定双轨发散生成 ≤500 词无公式 `IdeaCard`、去光环单轮速筛 + 交换一致 `A↔B` 淘汰后 50%、精简 3 层 `IdeaPortfolio`）、`deep_exploration`（分代方法谱系树 `GapFinder` → 锁定单核机制 → 4 支柱反膨胀审计的固定机制 `ResearchProposal`）与 `open_discussion`（红队评审、非膨胀反驳与 `GateDecision`）；严格纯 ideation，不编造实验数据。
  - **Ponder-Forge**：面向数学、系统设计、复杂分析与编码难题，提供任务分解、独立取证、对抗评审/反证（默认 `effort="max"`，可选 `"high"`）、冲突仲裁与 `final_verifier` 终审复推。
  - **Gestalt-Work**：提供三种显式协作/优化模式 —— `mode="async_collaboration"` *(默认，`worker_count=2` 或 `4`)* 用于轻量/中等规模并行复现与耦合构建（父节点总装）；**`mode="hard"`** *(默认 `4` 槽、`2..8` 槽、无 LLM Parent 的多代自组织接力)*，内置确定性证据门禁、跨边界 `SUGGESTION`/`resolve_suggestion`、`BLOCKED` 与 `FAIL` 分离、主会话实时 `directive`/`set_phase` 纠偏与顺路 `alerts`、本地受锁 `integration.git` fast-forward 滚动合并、并发双门高原裁判（Two-Gate Plateau Referee）与每代独立临时主目录/OAuth 隔离；以及 **`mode="relay_climb"`** *(`1..8` 槽、无 LLM Parent、零群聊洁净代码接力集群)*，面向标量数值优化与 autoresearch 爬坡，提供宿主隔离 `relay-eval` 与局内即时晋升、字节级 `exact_keep_digest` 与只读 `relay/base/` 完整性保护、多档纯数值拉伸目标、Top-M 结构多样性池、Nelson 渐缩（Tapering）、带代码 Diff 的双门高原重置，以及实验性零旋钮 `swarm_mode="selective"`（耦合 `t=0` 槽位章程 + 只读 `migrant_ref/` 双代码融合，待 `ON-MVE` 实证转正；AGY 顶层主会话通过 `run_workflow(..., WaitMsBeforeAsync=0)` 全自动托管，Pi 端通过 `subagent-pi` + CLI 共享引擎）。
- **托管实验、物理护栏 Hook 与批处理脚本（`ka_experiment`、`ka_evidence`、`ka_research_status`）**：持久化的运行身份、环境/配置/种子/指标/产物追踪、可选 RunSpec v2 `clean_overlay` 洁净覆层验证（一次性洁净目录 + 独立 `TMPDIR`，详细回执输出 `clean_overlay_verified`）、超时与进程树清理、外部结果 `external_unverified` 溯源导入，严格区分进程退出状态与科学有效性；内置毫秒级生命周期 Hook 拦截误读原始 `.pdf`（AGY `hooks.json` + Pi `tool_call`）并补齐 AGY 研究循环启动硬锁，并提供顺序批处理 CLI（`scripts/ka_batch_experiment.py`、`skills/docling/scripts/batch_read_papers.py`）。
- **文献检索与本地学术 PDF 解析（`research-search`、`docling`）**：内置 **Hugging Face Hub**、**Papers with Code** 与 **alphaXiv** 只读 MCP 检索，并附带独立 `uv` 环境的 **Docling** 技能（含 WSL2 NVIDIA 驱动兼容层），支持高精度 Markdown、表格（`TableFormer`）、LaTeX 公式与图表提取。

```mermaid
flowchart LR
  Host["宿主运行时<br/>Pi (原生 TS 扩展) · Antigravity (stdio MCP)"]
  Skills["声明式 Skills (8 个)<br/>research-cycle · kvasir-agent · research-search · docling<br/>paper-draw (手动触发) · delphi-{idea-spark,ponder-forge,gestalt-work}"]
  MCPs["只读文献检索 MCP<br/>Hugging Face · Papers with Code · alphaXiv"]
  Engine["共享 Python 引擎<br/>有界研究循环 · 实验与证据账本 · Delphi 工作流"]
  Docling["可选独立 uv 环境<br/>Docling 论文 PDF / 公式 / 图表解析"]

  Host --> Skills
  Host --> MCPs
  Host --> Engine
  Skills -. "PDF 与文档解析" .-> Docling
```

---

## 工具一览

| 工具 | 职责 |
| --- | --- |
| `ka_research_status` | 只读查询项目或指定运行，返回有限摘要和文件路径 |
| `ka_experiment` | 启动/停止托管实验，保留身份、环境、配置、种子、指标、产物、可选 `clean_overlay` 洁净验证、超时及进程清理 |
| `ka_evidence` | 检查相关证据，或导入带 `external_unverified` 溯源的外部结果 |
| `ka_delphi` | 多智能体工作流：Idea-Spark（`open_discussion` / `breadth_exploration` / `deep_exploration`）、Ponder-Forge（`high` / `max`）、Gestalt-Work（`async_collaboration` 2/4 协程；`hard` 2..8 槽多代接力 + 受锁 Git + 双门裁判；`relay_climb` 1..8 槽标量优化接力集群） |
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

需要 Pi 1.3.0+、Node.js 22.19+、Linux/WSL2、Python 3.10+。完整选项与远程 MCP 鉴权（`HF_TOKEN`、`ALPHAXIV_API_KEY` / `~/.pi/agent/auth.json`）见 [docs/INSTALL.md](docs/INSTALL.md)。

```sh
git clone https://github.com/Rycen7822/Kvasir-agent.git /absolute/Kvasir-agent
cd /absolute/Kvasir-agent
python3 -m pip install -e .
bash scripts/install_pi.sh /absolute/existing/research-project
cd /absolute/existing/research-project
pi
```

### Antigravity / AGY 版本（stdio MCP 插件 + AGY 适配技能）

需要 Antigravity、Linux/WSL2、Python 3.10+。支持 `--global-skills`、`--python`、`--no-hooks`、`--skip-alphaxiv`、`--no-remote-mcp` 与 `ALPHAXIV_API_KEY`/`HF_TOKEN`，详见 [docs/INSTALL_AGY.md](docs/INSTALL_AGY.md)。

```sh
git clone https://github.com/Rycen7822/Kvasir-agent.git /absolute/Kvasir-agent
cd /absolute/Kvasir-agent
python3 -m pip install -e .
bash scripts/install_agy.sh /absolute/existing/research-project
```

默认情况下，`install_agy.sh` 会将 MCP 插件包与生命周期 Hook（`hooks.json` + `bin/kvasir_hook.py`，可用 `--no-hooks` 关闭）安装到 `~/.gemini/config/plugins/kvasir-agent/`（`mcp_config.json` 权限为 `0600`，重复更新时自动保留已配置的鉴权 `headers`），并直接从根 `skills/`（单一事实源）打包适配 7 个共享技能（其中 `paper-draw` 为仅手动触发的自包含技能，脚本与资产仅安装到 `.agents/skills/paper-draw/` 子目录下，不安装到全局），连同 AGY 专属 `research-cycle` 与 `AGY_HOSTS.md` 一并安装到 `<project>/.agents/`（不影响项目内其他无关技能）。若希望技能随插件全局生效，可将项目路径替换为 `--global-skills`；若同时需要配置 Docling 独立 `uv` 环境，可附加 `--setup-docling`。

### 可选：配置 Docling 本地 PDF 解析环境（Pi 与 AGY 通用）

如需使用 `docling` 技能在本地解析论文 PDF、公式、表格与插图，需单独初始化隔离的 `uv` 环境（需要 `uv`，会安装 Python 3.12 与 PyTorch 及 WSL2 CUDA 兼容层，不污染研究项目主环境）：

```sh
bash /absolute/Kvasir-agent/skills/docling/scripts/setup_env.sh
```

默认创建在 `~/.cache/kvasir-agent/docling-env`（也可显式传入 `/absolute/project/.agents/envs/docling` 放到项目内；如不使用本地 PDF 解析可跳过）。

---

## 场景与模式选择指南

| 你的输入与目标 | 对应技能（Pi `/skill:...` 或 AGY） | 显式模式 / 参数 | 核心交付物 |
| --- | --- | --- | --- |
| **持续迭代跑实验**（有界轮次、托管运行、最优候选保护与洁净重置防停滞） | `research-cycle` | Pi `/research start ...` 或 AGY `ka_research_cycle`（冻结 `contract` 仅按需开启；停滞时可选 `clean_reset` + 纯数值 `stretch_target`） | 受保护 `incumbent`、跨轮 `ledger.md`、运行收据、`report.md` |
| **单次托管实验或证据检查**（下一步动作已非常明确） | `kvasir-agent` | `ka_experiment`（`run`/`stop`，可选 RunSpec v2 `clean_overlay`）、`ka_evidence`（`check`/`import`）、`ka_research_status` | 运行记录（`clean_overlay_verified`）、检查报告或 `external_unverified` 导入 |
| **手里已有 1 个具体 Idea / 草案** → 需要红队审稿、反驳、复审与正式采纳/拒稿结论 | `delphi-idea-spark` | `mode="open_discussion"` *(API 默认值，**严禁用于从零构思新方向**)* | 审计后的评审/反驳账本 + 终端 `GateDecision` |
| **只有研究问题、路线未定** → 需要先发散并横向对比多条正交机制再决定押哪条 | `delphi-idea-spark` | `mode="breadth_exploration"` *(纯 ideation；Track B `medium` + Track A/速筛 `high`)* | 精简 3 层 `IdeaPortfolio` + 无公式 `IdeaCard` |
| **已有单个痛点轴或 1 条选定方向** → 需要纵深打透为一份完整方法论方案 | `delphi-idea-spark` | `mode="deep_exploration"` *(不跑实验；Stage-2 与终审 `xhigh`)* | 固定机制的 4 支柱审计 `ResearchProposal` |
| **攻克 1 个复杂难题**（数学/设计/分析/编码），需要分解、独立论证、冲突仲裁与终审复推 | `delphi-ponder-forge` | `effort="max"` *(默认，高风险/需反证波次)* 或 `"high"` *(预算更紧)* | 经 `final_verifier` 验证的完整答案 |
| **轻量/中等规模并行复现或耦合构建**，需要多 worker 动态认领任务并由父节点整合 | `delphi-gestalt-work` | `mode="async_collaboration"` *(默认；`worker_count=2` 或 `4`)* | 父节点整合后的最终交付物 + 不可变发布快照 |
| **中大型可验证编码 / 复现 / 工程构建**（无 LLM Parent、多代接力后台自治舰队） | `delphi-gestalt-work` | `mode="hard"` *(默认 `4` 槽、`2..8` 槽；支持 `verify_cmd`、双门高原裁判、`worker_home_isolation` 与可选 `reviewer_on_landing: true`；AGY 须从顶层主会话启动 `run_workflow`；Pi 用 `subagent-pi`)* | 本地 `gestalt/<run_id>` 集成分支（`integration.git`）+ `hard_final.md`（支持实时 `status`/`git-status`、`directive`、`set_phase`） |
| **标量目标数值优化 / autoresearch 爬坡**（无 LLM Parent、零群聊、洁净代码接力棒） | `delphi-gestalt-work` | `mode="relay_climb"` *(`1..8` 槽；按预算深度 × 稀有盆地路由：`greedy` 默认、`isolated` 或实验性 `selective` 含 `t=0` 章程与 `migrant_ref/`；带代码 Diff 的双门裁判；AGY 从顶层主会话启动 `run_workflow`；Pi 用 `subagent-pi` + CLI)* | `.work/gestalt-work/<run_id>/relay/best/` 全局最优快照 + `relay_final.md`（安全手工拷回；支持实时 `status`/`relay-status`、`directive`、`set_phase`） |
| **文献 / 基准 / 模型调研**（先做 2×2 正交调研再去读 baseline 代码） | `research-search` | 只读 `alphaxiv`、`paperswithcode`、`huggingface` MCP | 带溯源的论文、代码、榜单与去风险分析 |
| **本地 PDF / 扫描论文 / 公式 / 图表解析** | `docling` | 独立 `uv` 环境（`read_paper.py` 快速略读或深度解析） | `paper.md`、`tables/*.csv`、`figures/*.png`、`metadata.json` |
| **LaTeX 论文图表绘制与安装**（Figure 1、正文实验图、表格、附录） | `paper-draw` *(仅手动触发)* | 显式调用 `/paper-draw`（AGY）或 `/skill:paper-draw`（Pi）；技能内独立 `.venv` + Chrome + `tectonic`/`latexmk` | 矢量 PDF、LaTeX 表格、`display-plan.md`、已安装浮动体与 `layout.png` |

*(Idea-Spark 的 `mode` 按房间锁定；从广度过渡到深度时显式开新房间串联：`breadth_exploration` → 选 1 张 Tier-1 `IdeaCard` → 新建 `deep_exploration` 或 `open_discussion` 房间。Gestalt-Work `mode="hard"` 最适合具备强客观验证手段的任务；对于弱验证开放任务请开启 `reviewer_on_landing: true` 或改用 `delphi-ponder-forge`。详见 [delphi/README.md](delphi/README.md)、[delphi/idea-spark/README.md](delphi/idea-spark/README.md) 与 [delphi/gestalt-work/README.md](delphi/gestalt-work/README.md)。)*

---

## 设计原则与安全边界

- **严格显式初始化**：安装过程绝不会自动创建 `Kvasir-agent/research.yaml`、自动启动研究循环或修改 `AGENTS.md` / 宿主全局提示词。需要托管实验或研究循环时，显式执行[维护 CLI](docs/ADMIN_CLI.md)（`bash scripts/init_project.sh /absolute/project`）；Delphi 的 `open` 操作在 `<project>/.kvasir/delphi` 下独立维护账本。
- **原生宿主调度**：Pi 通过 `/skill:...` 与 `/research start [--rounds N --minutes N --launches N] 研究目标` 驱动（Executor 每轮使用独立 Pi SDK 会话）；Antigravity 通过 `.agents/skills/` 与 `kvasir-agent_core` MCP 工具配合原生子智能体与响应式唤醒驱动。Actor 与 Critic 直接使用用户选定模型，不引入策略训练。
- **进程退出 ≠ 科学有效**：实验封装器在调用回合结束后仍继续落盘记录；所有科学结论均以指标、证据记录与可追溯收据（含 `file:line`）为准。恢复循环时优先检查已有运行身份，不盲目重跑中断实验。
- **研究循环与 Delphi 解耦**：有界实验循环不借用 Delphi，保证实验治理轻量清晰、想法发散与评审不受虚假运行污染。

---

## 仓库结构

```text
Kvasir-agent/
├── extensions/ & mcp/ & src/   # Pi 原生 TypeScript 扩展与延迟加载文献检索 MCP
├── antigravity/                # Antigravity stdio MCP 插件适配器与 AGY 专属覆盖层
├── kvasir_agent/               # 共享 Python 研究、实验与证据引擎
├── delphi/                     # 多智能体引擎：idea-spark、ponder-forge、gestalt-work
├── skills/                     # 单一事实源声明式技能（Pi 直接加载，AGY 安装时打包适配）
├── scripts/                    # 安装脚本（install_pi.sh、install_agy.sh）、doctor.py、ka_admin.py
├── docs/                       # 安装指南、工具契约、证据规范与研究循环模板
└── manual/                     # 位于默认技能发现目录外的手工初始化手册
```

---

## 文档导航

- **安装与运维**：[Pi 安装](docs/INSTALL.md) · [Antigravity 安装](docs/INSTALL_AGY.md) · [手工初始化与维护](docs/ADMIN_CLI.md) · [迁移说明](docs/TOOL_MIGRATION.md)
- **工作流与工具**：[使用指南](docs/USAGE.md) · [工具说明](docs/TOOLS.md) · [有界研究循环](docs/RESEARCH_CYCLE.md) · [Delphi 总览](delphi/README.md) · [Delphi 宿主映射](delphi/HOSTS.md)
- **数据规范**：[文件契约](docs/EVIDENCE_SPECS.md) · [研究记录](docs/RESEARCH_RECORDS.md)

---

## 项目来源与参考

本项目基于 [DeepScientist](https://github.com/ResearAI/DeepScientist) 二次开发，Pi 包结构参考 [metis-pi](https://github.com/Rycen7822/metis-pi)。

研究循环护栏与 Delphi 工作流参考以下研究工作（不含其模型训练与独立编排框架）：

- **有界研究循环与防坍塌机制**：[MIRA](https://arxiv.org/abs/2610.02525)、[Auto-claude-code-research-in-sleep (ARIS)](https://github.com/wanshuiyin/Auto-claude-code-research-in-sleep)、[Agent4Sci](https://arxiv.org/abs/2610.28763)、[AI-Scientist-v3](https://github.com/SakanaAI/AI-Scientist-v3)、[Polyphonic Agents](https://arxiv.org/abs/2612.30761)
- **想法管理、研究品味、反膨胀与单边验证**：[OSVerify](https://arxiv.org/abs/2610.18089)、[AIM](https://arxiv.org/abs/2609.38445)、[ResearchStudio-Idea](https://github.com/microsoft/ResearchStudio)、[IdeaScientist](https://github.com/jiarui-liu/IdeaScientist)、[InsightPro](https://github.com/Einsia/InsightPro)、[BVSR](https://github.com/zou-group/BVSR)、[TasteGap](https://github.com/ziyuuc/TasteGap)、[Old Ideas, Novel Problems](https://github.com/allenai/novelty-eval)、[Second Opinions or Echoes](https://github.com/yuxiangwei0808/llm-review-panels)
- **自主研究生态参考**：[autoresearch](https://github.com/karpathy/autoresearch)、[EvoScientist](https://github.com/EvoScientist/EvoScientist)、[ai-researcher](https://github.com/hkuds/ai-researcher)、[AI-Scientist-v2](https://github.com/SakanaAI/AI-Scientist-v2)、[AgentLaboratory](https://github.com/SamuelSchmidgall/AgentLaboratory)、[ml-intern](https://github.com/huggingface/ml-intern)、[PaperDraw](https://github.com/xzx34/PaperDraw)

---

## 许可证

本仓库采用 **MIT + NO CLAUDE License（`MITNC-1.0` / `LicenseRef-MITNC-1.0`）** 许可协议，全文见 [LICENSE](LICENSE)。仓库内引入或适配的第三方组件保留其各自的上游许可证与声明（见 [skills/paper-draw/NOTICE](skills/paper-draw/NOTICE)、[skills/docling/SKILL.md](skills/docling/SKILL.md) 及 [delphi/ponder-forge/licenses/](delphi/ponder-forge/licenses/)）。
