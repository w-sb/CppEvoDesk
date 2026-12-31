# CppEvoDesk

**用一个本地模型修改 C++ 工程，在写回之前先看编译结果、测试结果和代码差异。**

A Windows coding agent that edits a working copy, runs your build and tests, and asks for approval before writing changes back by default.

`Windows x64`　`CPU · GGUF`　`C++ · MSVC`　`Python`　`LoRA`

[执行流程](offline_cpp_agent/task_engine.py) · [本地推理](offline_cpp_agent/local_cpu.py) · [训练方法](training/README.md) · [安全边界](SECURITY.md)

## 下载与安装

**[⬇ 下载安装器 · Windows x64](https://github.com/w-sb/CppEvoDesk/releases/download/v3.0.1/CppEvoDesk-Setup-x64.exe)**　·　[安装说明与校验值](https://github.com/w-sb/CppEvoDesk/releases/tag/v3.0.1)

只需下载一个 EXE，选择新目录，点击 **安装并启动**。首次安装联网下载约 4.82 GB 应用和微调后的 7B 模型，自动校验并测试推理。下载中断可选同一目录重试。安装后可离线运行，无需训练、配置 API 或安装 Python。

- 需要 Windows x64、.NET Framework 4.8 和至少 6 GiB 可用磁盘空间。安装器未签名，请先核对来源与发布页摘要。
- 处理自己的工程需要相应编译器、SDK 和依赖。建议打开人工确认。下次可从开始菜单或安装目录的 `Start.cmd` 启动。
- [Windows installer](https://github.com/w-sb/CppEvoDesk/releases/download/v3.0.1/CppEvoDesk-Setup-x64.exe) · Downloads the app and fine-tuned model on first install. No training or API key needed. Bring your own C++ toolchain.

## 一次修改怎样完成

假设你需要同时调整两个文件中的函数。你指定目标和验收条件，Agent 在工程副本中改代码。若编译失败，下一轮会带上诊断信息。即使编译成功，测试失败也会阻止写回。

### Agent Workflow · 智能体工作流程

```text
                用户输入自然语言需求
                         │
                         ▼
              ┌─────────────────────┐
              │    需求理解与规划    │
              └─────────────────────┘
                         │
                         ▼
              ┌─────────────────────┐
              │  C++ 工程索引与检索  │
              └─────────────────────┘
                         │
                         ▼
              ┌─────────────────────┐
        ┌────▶│   本地 LLM 代码生成  │
        │     └─────────────────────┘
        │                │
        │                ▼
        │     ┌─────────────────────┐
        │     │   多文件修改与编译   │
        │     └─────────────────────┘
        │                │
        │                ▼
        │     ┌─────────────────────┐
        │     │   自动测试与验收     │
        │     └─────────────────────┘
        │                │
        │         ┌──────┴──────┐
        │         │             │
        │        失败           通过
        │         │             │
        │         ▼             ▼
        │    错误定位分析     人工确认
        │         │             │
        │    仍有修复轮次       ▼
        └─────────┘        快照与写回
                               │
                               ▼
                          经验记录
```

> 自动修复达到最大轮数或遇到环境异常时，Agent 将停止修改，保留原始工程。

### 核心技术架构

| 技术层 | 核心组件 | 主要功能 |
|:---|:---|:---|
| 🧠 模型层 | Qwen2.5-Coder-7B | 本地代码生成与需求理解 |
| 🔍 感知层 | Project Indexing | 工程解析与上下文检索 |
| ⚙️ 执行层 | Agent Harness | 任务执行与多文件修改 |
| 🛠️ 验证层 | Build & Test | 自动编译、测试与错误修复 |
| 💾 记忆层 | Experience Store | 历史经验记录与复用 |
| 🧬 演进层 | Controlled RSI | 排序策略优化、验证与回退 |
| 📈 训练层 | LoRA / SFT / DPO / GRPO | 模型微调与偏好优化 |

## 源码自检（使用安装器可跳过）

在仓库根目录打开 PowerShell，使用 Python 3.12 至 3.14 运行下面的命令。这个步骤无需模型、GPU 或 C++ 工程。

```powershell
python -B -m unittest discover -s tests -v
```

当前版本包含 [4 项基础测试](tests/test_agent.py)。完成时应看到 `Ran 4 tests` 和 `OK`。

| 检查项 | 验证的问题 |
| --- | --- |
| 模型导入 | 摘要不匹配时，能否拒绝导入并避免覆盖已有文件？ |
| 排序规则 | 候选表达式尝试调用函数时，能否拦截？ |
| 回归检查 | 总分提高却丢掉已通过的检查时，能否拒绝候选？ |
| 版本管理 | 能否手动启用、回退，并拒绝历史记录被篡改的候选？ |

这 4 项检查不执行真实 7B 推理，也不能衡量新工程的任务成功率。

## 三条源码阅读路线

| 想了解什么 | 从哪里开始 |
| --- | --- |
| 模型怎样理解工程？ | [工程索引](offline_cpp_agent/project.py) → [上下文选择](offline_cpp_agent/focus.py) → [CPU 推理进程](runtime/infer.mjs) |
| 如何控制修改范围？ | [任务执行](offline_cpp_agent/task_engine.py) → [验收](offline_cpp_agent/acceptance.py) → [快照与写回](offline_cpp_agent/workspace.py) |
| 策略和模型分别怎样改进？ | [候选搜索](offline_cpp_agent/coresearch.py) · [受限表达式](offline_cpp_agent/corecode.py) · [训练目标](training/algorithms.py) |

### 受控自演进能改什么

运行时可以为**文件、上下文和诊断信息的排序**生成新表达式。候选需通过受限语法检查，并在开发、验证、回归与留出组复核后才能手动启用。用户可以回退。此过程不会自动改写任意源码或更新模型权重。

公开版的[排序检查](offline_cpp_agent/corebench.py)使用合成数值特征，各组共享构造规则。建议在自己的独立工程上比较修改前后的表现。

### 如何微调模型

[训练目录](training/README.md)提供独立的 LoRA 训练与合并脚本，支持监督微调、DPO 和简化 GRPO。可以先用随机初始化的小模型[检查参数更新](training/smoke.py)。训练输入为 Transformers 格式的本地基座，合并后还需单独转换为 GGUF 才能用于桌面推理。

## 从源码运行（使用安装器可跳过）

建议使用带 Tk 的 Python 3.14、Node.js 24 x64、VS 2022 C++ 工具和 Windows SDK。首次安装需能访问依赖源或准备好本地缓存。推理时自备兼容的 Qwen2.5-Coder-7B-Instruct GGUF 文件，并核对来源与摘要。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm.cmd ci --prefix runtime --ignore-scripts
.\.venv\Scripts\python.exe configure.py
.\.venv\Scripts\python.exe -B app.py
```

1. 在文件选择窗口导入可信 GGUF。也可向 `configure.py` 传入文件路径和 `--sha256` 指定预期摘要。首次导入会复制文件，需预留磁盘空间。
2. 选择一个**自有且可信**的本地工程，填写在工程副本中可独立执行的构建和测试命令。先验证原始工程能运行。保留人工确认，备份原工程。
3. 按界面提示指定文件、函数名和需求。可添加验收输出。检查差异、日志和测试结果后再写回。优先用现有测试命令。可选的“样例”模式需要自己提供本地测试模板，见下文。

工作目录无法隔离不可信构建命令。严格离线运行时请隔离整机网络。默认运行数据保存在 `%LOCALAPPDATA%\CppEvoDesk`，可用 `OFFLINE_CPP_AGENT_DATA` 指向仓库外的专用目录。

<details>
<summary>可选的外部样例模板</summary>

将环境变量 `CPPEVODESK_EXAMPLE_TEMPLATE` 指向仓库外、可信且采用 UTF-8 编码的 JSON 文件。字段 `begin`、`case`、`end` 均为字符串。首尾段包围各个样例，逐项以 Python string.Template 展开 case。需包含 `$name` 函数名、`$a` 和 `$b` 形参名、`$x` 和 `$y` 输入值、`$expr` 待验表达式和 `$z` 期望值。模板负责比较结果并在失败时返回非零退出码。仅支持两个 int 参数和 int 返回值。模板将被本机编译执行。

</details>

## 公开范围

源码仓库包含 Agent、推理接口、训练代码和自检。安装器及微调、合并并量化后的单一 GGUF 模型通过 GitHub Releases 分发。私有任务源码、工程测试模板、训练集、模型输出和训练检查点未公开。项目源码未指定开源许可证，模型和依赖各自遵循其许可。

**English** · The installer includes a model. For a source checkout, supply a trusted GGUF and your own C++ project. The standard-library tests check safeguards and rollback. The [training guide](training/README.md) covers a separate environment for LoRA, DPO and simplified GRPO.
