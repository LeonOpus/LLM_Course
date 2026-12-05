# 银行制度 RAG 演练

这是可本地启动、浏览与评测的工程演练。所有银行、人员角色、条款和数值均为虚构。服务默认绑定 Linux 主机回环地址，页面上的演练账号供切换权限场景。

- [从零到一交付报告](../技术总结文档/Project_02_银行制度RAG_从零到一技术交付.html)
- [数据与标注说明](data/README.md)
- [现场评测结果](results/evaluation.json) · [模型故障与容器重启验收](results/acceptance.json) · [浏览器截图](results/workbench.png)

## 1. 启动

本机具备 Docker Compose 时可以先跑词法版。首启构建镜像时需要能够下载 Python 依赖。

```bash
cd "/home/leon/GitHub/LLM_Course/Project_02_银行制度RAG"
docker compose up --build -d --wait
curl --fail http://127.0.0.1:18202/api/health
```

浏览器打开 `http://127.0.0.1:18202/`，选深圳柜员，问“分期手续费是多少？”。切换查询日期到 2026-05-31，再和 2026-06-01 的答案比较。远程连接时先在 VS Code 的「端口」面板转发服务器的 18202 端口。

完整模型版需要另起一个终端，加载提前下好的模型权重。本机实测使用 RTX 3090、Python 3.12、PyTorch 2.5.1+cu121、Transformers 4.48.0。若在其他机器运行，请替换为已有的 Python 环境和模型路径。

```bash
export BANK_MODEL_PYTHON=/home/leon/miniconda3/envs/llm-course/bin/python
export BANK_BGE_PATH=/home/leon/Model/ModelScope/BAAI/bge-m3
export BANK_QWEN_PATH=/home/leon/Model/ModelScope/Qwen/Qwen2.5-1.5B-Instruct
./scripts/run_models.sh
```

在项目目录另一个终端运行以下命令。容器和本机模型进程分别在 18202、18203，Compose 的 host 网络使用 Linux 的回环地址。SQLite 的 `index` 命名卷保存索引和审计记录。GPU 驱动和权重留在宿主机。

```bash
curl --fail http://127.0.0.1:18203/health
BANK_MODEL_URL=http://127.0.0.1:18203 docker compose up --build -d --wait
curl --fail http://127.0.0.1:18202/api/health
```

## 2. 故障排查与复现

| 情况 | 检查 |
| --- | --- |
| 页面打不开 | 运行 `docker compose ps`、`docker compose logs --tail=30 api`，检查 18202 端口和远程转发。 |
| 只能选词法检索 | 查两个健康接口。必须同时有可用的模型进程和已建成的向量索引。用模型版命令启动服务，首次挂上可用模型时会给词法索引补向量。 |
| 结果不符合预期 | 记录工作台里的请求 ID、账号、查询日期和检索模式，再看候选、引用原文和耗时。 |
| 修改 Markdown、清单、主题词表 | 先 `docker compose build`。继续用原运行模式重新创建 API，再执行 `docker compose exec api python -m app.manage reindex`。读旧索引到新事务成功提交，此后读新索引。 |
| 更换嵌入模型或输入规范 | 停止流量并整库重建向量，再做检索回归。相同向量维度也不能直接混用。 |
| 停止演练 | 在项目目录运行 `docker compose down`。在启动模型的终端按 Ctrl+C，索引卷继续保留。 |

```bash
docker compose exec -T api python -m app.evaluate > results/evaluation.json
"${BANK_MODEL_PYTHON:-python}" -m unittest discover -s tests -v
```

测试环境需要项目 Python 依赖与 `httpx`。HTTP 评测会写入演练审计。查询授权由服务端按账号、租户、网点、角色和所选日期判定。演练登录允许选择五个预置身份，重启后重新登录。语料切片依赖 Markdown 标题，生产接入 PDF、表格或扫描件时需要先验证解析质量。内存向量扫描和串行模型进程适合这批小数据。本地联调用的是单机回环服务，正式上线还涉及身份系统、发布审批、监控与容量验收。
