# 企业 Text-to-SQL 训练与评测

在 Ubuntu 单张 RTX 3090 上，用 Qwen3.5-9B 把中文业务问题转换成 SQLite 查询。项目包含可重建的虚构数据、按数据库结构划分的数据集、4-bit QLoRA、同一模型开关 adapter 的对照、推理精度对照和命令行演示。

- [HTML 技术报告](../技术总结文档/Project_03技术总结_企业Text-to-SQL训练与评测.html)
- [数据集和固定种子](results/dataset.json) · [训练记录](results/training.json) · [逐题结果](results/comparison.json)
- [推理精度对照](results/precision.json) · [命令行实跑](results/demo.json) · [权重校验清单](results/model_manifest.json)

## 1. 环境

实测使用 Ubuntu 22.04.5 LTS x86_64、RTX 3090 24 GiB、NVIDIA 560.35.03、Python 3.12、SQLite 3.53.4、PyTorch 2.5.1+cu121。评测题用到了 SQLite 3.38 起提供的 `unixepoch()`，请用项目 Python 运行。

本机沿用已有 CUDA PyTorch，在项目环境里单独安装较新的 Transformers、PEFT 和 bitsandbytes。若要重建环境，在项目目录执行：

```bash
/home/leon/miniconda3/envs/llm-course/bin/python -m venv --system-site-packages .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -c 'import sqlite3, torch; print(sqlite3.sqlite_version, torch.__version__, torch.cuda.is_available())'
```

权重来源为 Qwen/Qwen3.5-9B 的官方 Safetensors 版本，本机放在 `/home/leon/Model/ModelScope/Qwen/Qwen3.5-9B`，四个分片合计约 19.3 GB。项目加载语言模块并在加载时量化为 NF4。现有 GGUF 文件可用于推理，训练流程使用 Safetensors。其他机器可下载同型号权重，用 `TEXT2SQL_MODEL` 或 `--model` 指向目录。

```bash
.venv/bin/hf download Qwen/Qwen3.5-9B --local-dir /your/model/path
export TEXT2SQL_MODEL=/your/model/path
```

## 2. 数据与验证

`text2sql/fixtures.py` 生成训练侧三组模拟业务、开发侧账单库和测试侧客服工单库。训练题从业务 SQL 模板构造，共 144 条。账单开发题 10 条、客服工单测试题 24 条独立编写。表名、列和关系按库切分，开发集与测试集均未进入训练。语料与数据库用固定代码和种子重建，没有采集真实银行数据。

```bash
.venv/bin/python -m text2sql.evaluation --check-data
.venv/bin/python -m unittest discover -s tests -v
```

每一道题在随机种子 121 和 587 生成的两份数据上运行。两份结果都与参考 SQL 的列数、行内容及重复次数一致才通过。明确要求排序的题也比较行顺序。数据库只读，使用 SQLite 授权回调限制可用操作，设执行时间与返回行数上限。

## 3. 单卡训练与评测

```bash
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 .venv/bin/python -m text2sql.experiment \
  --out runs/my_qlora_run --steps 36 --accumulation 4
```

`--out` 必须是新目录。默认 36 次 optimizer 更新，每步四个单样本前反向，共走过 144 个训练样本。保存 adapter 和逐步记录后，评测关掉和打开 adapter 两种状态。比较共用同一量化基座、输入、确定性解码及数据库。只对 SQL 续写和结束标记计算损失，系统提示、表定义和问题参与上下文。若训练已保存而评测中断，可用 `--adapter runs/3090_qlora/adapter --out runs/eval_retry` 重新执行评测。

复用本机生成的 adapter 做一题。路径 `runs/3090_qlora/adapter` 为本次交付实际保存位置。

```bash
.venv/bin/python -m text2sql.ask --adapter runs/3090_qlora/adapter \
  '哪些中心至少受理了 4 张工单？返回中心代码和数量，按代码升序。'
```

独立测试同一个 adapter 用 NF4 与 BF16 运行的准确率和推理时延。两种精度依次加载，首次使用建议先关闭自己已经不需要的其他 GPU 作业。

```bash
.venv/bin/python -m text2sql.precision --adapter runs/3090_qlora/adapter --out runs/my_precision_run
```

## 4. 读结果

- `comparison.json` 的 `format_error` 表示回答未提取出单条查询，`execution_error` 表示有数据库执行错误，`wrong_result` 表示 SQL 能执行但结果不符。
- `precision.json` 记录单请求预热后同步生成耗时与 PyTorch 峰值显存。延迟包含提示构建、tokenization、prefill、decode 及输出解码。没有进行 HTTP 压测或 TTFT 分解。
- 新输出保存在 `runs/`。小型原始结果单独归档到 `results/`，模型权重和 adapter 留在本机。
- 本次闭环是领域 SFT、受控评测与本机推理。继续预训练、强化学习、正式数据库权限接入和多卡训练属于后续实验。
