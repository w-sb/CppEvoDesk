# CppEvoDesk

**Offline C++ coding agent for Windows** · Local GGUF inference · Build and test harness · LoRA training

CppEvoDesk 把一次代码修改放进可以检查的流程。用户指定目标和验收方式，Agent 在工作副本里修改、编译、运行测试，并将错误反馈给本地模型。确认差异后再写回工程。

[训练方法](training/README.md) · [安全边界](SECURITY.md) · [最小测试](tests/test_agent.py)

## 源码导览

| 入口 | 实现 |
| --- | --- |
| [LLM](offline_cpp_agent/local_cpu.py) · [推理进程](runtime/infer.mjs) | 单个本地 GGUF，CPU 推理，结构化输出与模型完整性检查 |
| [Harness](offline_cpp_agent/task_engine.py) · [工程理解](offline_cpp_agent/project.py) | 工程索引、上下文选择、多文件修改、编译诊断、验收与写回 |
| [经验](offline_cpp_agent/experience.py) · [版本管理](offline_cpp_agent/coresearch.py) | 本地记录、受限排序表达式、候选验证、手动启用与回退 |
| [训练](training/train.py) · [目标函数](training/algorithms.py) | LoRA 监督微调、DPO、简化 GRPO、适配器合并 |

## 先做无模型检查

在仓库根目录用 PowerShell 运行以下命令。需要带标准库的 Python 3.12 至 3.14。

```powershell
python -B -m unittest discover -s tests -v
```

检查模型文件导入、表达式限制、回归拦截和版本切换。公开版的排序检查仅使用合成数值特征。不同分组使用相同规则，不能据此推断在新工程上的成功率。建议先在自己的留出工程上验证，再决定是否启用候选。

## 在 Windows x64 上运行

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

这里只提供 Agent 源码和独立的训练实现。任务工程、测试模板、训练集、模型输出、日志、检查点、模型权重及安装包均由使用者在本地管理。基座模型及推理库沿用各自的许可条件。此版本未指定开源许可证。

**English** · Bring a trusted local GGUF and your own project. The public checks use synthetic features and random weights. No task sources, datasets, checkpoints or fine-tuned weights are distributed. See [training](training/README.md) for the separate fine-tuning environment.
