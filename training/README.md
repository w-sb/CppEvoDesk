# 用自己的数据训练

此目录将训练方法从工程任务、集群提交脚本及评分器中拆出。使用本地 Transformers 格式的基座目录，需包含分词器和 safetensors 权重。运行时使用的 GGUF 不能作为本脚本的训练输入。

## 独立环境和自检

在仓库根目录执行。以下示例使用 Python 3.12。依赖安装后可在断网环境中运行。显存、驱动与 PyTorch 构建需匹配。CPU 适合小模型自检。

```powershell
py -3.12 -m venv .train
.\.train\Scripts\python.exe -m pip install -r training\requirements.txt
.\.train\Scripts\python.exe -B -m training.smoke
```

自检用随机初始化的一层 Qwen2 和数字词表。它检查回复掩码、各阶段可训练参数更新、基座冻结和相同奖励跳过逻辑。没有使用业务任务或下载模型。

## 输入约定

在仓库外提供 UTF-8 JSON 对象，键为下表阶段名，值为记录数组。可省略整个阶段。每条记录提供字符串字段，按实际基座的聊天格式事先渲染 prompt，包含生成起始标记。脚本单独编码回答，按需补 EOS，超长直接报错。

| 阶段 | 字段 | 默认学习率 | 操作 |
| --- | --- | --- | --- |
| sft | prompt, answer | 6e-5 | 通用监督微调 |
| paired | prompt, answer | 3e-5 | 工程专项监督微调 |
| repair | prompt, answer | 2e-5 | 修复监督微调 |
| dpo | prompt, chosen, rejected | 4e-6 | 偏好对优化 |
| grpo | prompt, expected | 2e-6 | 同一提示下的组内相对奖励 |

默认 LoRA 挂载 q_proj 和 v_proj，秩为 8，alpha 为 16，dropout 为 0.05。按表中顺序各运行一遍，每条记录或一组样本独立更新，阶段间重建 AdamW，梯度范数上限为 1。

- 监督学习只计算回答部分的交叉熵。DPO 对回答的 token 对数概率求和，并在阶段开始前缓存每对样本的参考差值，beta 为 0.1。
- 简化 GRPO 每组默认采样 4 次，使用组内标准化奖励。固定采样时的对数概率，以 0.2 的裁剪范围更新两次，按回答长度取平均。未加入 KL 正则。奖励完全相同则跳过该组。
- 默认奖励比较去除首尾空白后的文本。可通过 `--reward module:function` 加载自己信任的本地函数，参数为记录字典、回复字符串，返回有限标量。自定义函数可使用自备字段代替 expected。评分模块以当前账户权限运行，须独立隔离可能执行生成代码的部分。

## 训练与合并

先将 PowerShell 环境变量 BASE、DATA、ADAPTER、MERGED 分别设为基座目录、训练文件、全新适配器目录和全新合并目录的绝对路径。模型和数据均应位于仓库外。

```powershell
.\.train\Scripts\python.exe -m training.train --base "$env:BASE" --data "$env:DATA" --out "$env:ADAPTER"
.\.train\Scripts\python.exe -m training.merge --base "$env:BASE" --adapter "$env:ADAPTER" --out "$env:MERGED"
```

续训时给 train 增加 `--adapter` 指定同一基座的可信适配器，同时选择新的输出目录。仅延续权重，不恢复优化器。查看 stats.json 中的更新次数和跳过数，在独立数据上验证后再合并。合并得到 Transformers 权重，转为 GGUF 和量化需自行使用兼容工具。私有训练结果可能记忆样本，请留在本地。
