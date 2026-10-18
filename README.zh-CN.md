# Kvasir-agent：Pi 原生研究插件

[English](README.md) · [安装](docs/INSTALL.md) · [使用](docs/USAGE.md) · [工具](docs/TOOLS.md) · [研究循环](docs/RESEARCH_CYCLE.md)

提供 **4 个常驻原生工具、1 个仅研究循环期间激活的决策工具、5 个可选技能**。整个项目作为 Pi 包加载，移除 Codex 插件和 MCP 服务入口，保留必要 CLI。Pi 负责交互、推理、文件与宿主 agent 调度；Python 保留已有研究、实验和 Delphi 引擎。

| 工具 | 职责 |
| --- | --- |
| `ka_research_status` | 只读查询项目或指定运行，返回有限摘要和文件路径 |
| `ka_experiment` | 启动/停止实验，保留身份、环境、配置、种子、指标、产物、超时及进程清理 |
| `ka_evidence` | 检查相关证据，或保存外部结果及未验证来源 |
| `ka_delphi` | Idea-Spark 三种模式、Ponder 完整 high/max 策略、Gestalt-Work 异步协作 |
| `ka_research_step` | 一次 fresh 调查或完成研究；普通聊天中不激活 |

## 日常研究循环

显式执行 `/research start --rounds 4 --minutes 60 --launches 8 研究目标`。主 Pi 充当 Actor；独立只读 Critic 每轮选材并给出一次建议；Executor 每项调查使用新 Pi SDK 会话，写完整文件交付。开始与每轮边界重建决策上下文，用户约束、实际实验记录和文件路径持续保留，旧完整对话不反复进入下一轮请求。

MIRA 提供循环、选材和上下文机制；AI-Scientist-v3 提供工作单、执行/假设/改进三类结果、有限确认、固定候选解释和负结果记录等单路实验方法。Actor–Critic 使用选定模型，不做训练。没有强制科学批准、反复 evidence 修复、内容 hash 或通用记忆注入。研究循环独立于 Delphi。

`/research status` 查询，`pause` 在当前调查后暂停，`stop` 取消模型并请求清理本循环实验，`resume ID` 在原预算内显式恢复。文件保存在 `<project>/Kvasir-agent/research/cycles/`；恢复先查已有请求/运行身份，不自动重跑中断实验。停止请求不等于进程已终止，仍以实际运行收据为准。

## 安装与使用

按[安装说明](docs/INSTALL.md)把包注册到研究项目，显式执行[维护 CLI](docs/ADMIN_CLI.md)创建最小研究状态，再打开新的 Pi 进程。安装不会启动研究、自动 init、修改 AGENTS.md 或全局宿主说明。init 手册位于默认技能发现目录外。

使用 `/skill:kvasir-agent`、`/skill:research-cycle`、`/skill:delphi-idea-spark`、`/skill:delphi-ponder-forge` 或 `/skill:delphi-gestalt-work`。Delphi 保留完整文件交付和宿主原生 agent 调度；新研究循环不借用 Delphi。研究资料、想法、历史检索、版本、实验身份及已有数据均保留。详见[文件规范](docs/EVIDENCE_SPECS.md)、[研究记录](docs/RESEARCH_RECORDS.md)和[迁移说明](docs/TOOL_MIGRATION.md)。

## 项目来源

本项目基于 [DeepScientist](https://github.com/ResearAI/DeepScientist) 二次开发；包结构参考 [metis-pi](https://github.com/Rycen7822/metis-pi)。研究方法参考 [MIRA](https://arxiv.org/abs/2610.02525) 与 [AI-Scientist-v3](https://github.com/SakanaAI/AI-Scientist-v3)。其他来源见[英文 README](README.md#foundation-and-references)。
