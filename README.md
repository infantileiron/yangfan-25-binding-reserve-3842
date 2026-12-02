# 纸港修书·慈善修书外援金拨备

从含大量零支出的修书班次估计外请装订工时的拨备金额，按社群站点管理有限补贴。

纸港公益修书站联合会，8 人覆盖 6 个社区志愿修书站。站点接到捐赠修书任务后，活页重缝通常由志愿者完成，只有复杂裂脊或装帧再接需要外请。出纳月底才看到收据，周初仍按站点平摊拨备。

- 大量历史任务没有外请费用，直接拟合 log(金额) 会丢弃这些记录。
- 小额与高负荷任务按同一均值拨备，周末难以挪款。
- 财务需要分站拨备与超额待议条目。

**上游** 各站任务的册数、脊损比、志愿时长和历史外请实付金额。

**下游** 财务得到按站汇总的获拨、待议、无需预留金额及总余额。

## 业务接口

| 模块 | 接口 |
|---|---|
| 站点修书任务册 | `GET /api/datasets` 查询，`POST /api/datasets` 按内容哈希登记 CSV |
| 修书外援拨备测算 | `POST /api/runs` 提交异步计算，`GET /api/runs/{id}` 读取状态、结果和指标 |
| 任务预计外请费用 | `GET /api/domain/station-reserves/{run_id}` 提供下游结构化数据，`GET /api/runs/{id}/csv` 导出明细 |
| 站点拨备与待议表 | `POST /api/runs/{id}/review` 复核签发，`GET /api/runs/{id}/handoff.csv` 导出已签发项目 |
| 收据台账 | `GET /api/receipts` 列表，`POST /api/receipts` 入账（同收据号重试不重复登记），`POST /api/receipts/import` 按收据 CSV 批量入账，`GET /api/receipts/{key}` 详情 |
| 收据冲销与重算 | `POST /api/receipts/{key}/reverse` 冲销（未核实费用恢复未结、旧估费失效），`POST /api/receipts/{key}/recompute` 按票内实付重算 |
| 审计 | `GET /api/audit` 读取导入、计算、签发、退回、收据入账/冲销/重算记录 |

## 模型与输入

**复合 Poisson–Gamma Tweedie GLM**

以 power=1.5 的对数链接 Tweedie 回归建模零与正值并存的外请费用。仅用参考任务拟合标准化和回归；留出集计算 deviance 及 MAE，并与恒均值比较。候选金额取整到元，低额由站点统筹。其余按脊损、候估金额及编号稳定排序，同一拨备预算逐单扣减。

| CSV 字段 | 含义 | 格式 |
|---|---|---|
| `sample_id` | 样本编号 | text |
| `split` | 阶段 | 参考 / 留出 / 待处理 |
| `station` | 站点 | 东廊 / 北埠 / 桥南 / 松岭 / 西桥 / 内湾 |
| `books` | 册数 | 1–150 |
| `spine_damage` | 裂脊率 | 0–1 |
| `volunteer_hours` | 可用志愿时长 | 0–60 |
| `cost` | 外请费用（元） | 0–10000 · 可空 |
| `receipt_id` | 收据号（同一张收据的修书单共用） | text · 可空 · 旧版七列表头仍可导入 |
| `receipt_amount` | 票面金额（元，同票各行一致） | 0–100000 · 可空 |

运行参数 `budget` 默认 1600，范围 100–10000。已拨总额以该上限为准，金额低于 80 元交站点统筹。

**收据勾稽与双估法裁决**

装订师常把几张修书单开在一张收据上，系统按收据号把同票任务归组：

- 票内 `cost` 非空的行是已知实付，`cost=0` 同样照算；已知实付先从票面金额扣掉，余款只用于估计同票 `cost` 为空的单。未知单按模型原始预测权重分摊余款，采用最大余数法取整到元并保证分配合计等于余款；余款为 0 时各未知单估 0 元。已知实付超过票面金额按口径不成立处理，运行返回 `failed` 与诊断。
- 留出评估按收据整组划分：同一张收据的单必须同属参考拟合或留出评估，跨阶段拆票直接报错；指标同时给出 Tweedie、恒均值基线与收据余款估法（留出票留一行核算）的 deviance/MAE 及「是否可区分」判定。
- 两种估法在留出收据上分不出高下时，仍对每张新单分别按 80 元拨钱门槛判断；门槛意见分歧的新单处置为 `待议`（`comparison.disputed_sample_ids` 与行内 `pending_reason` 可查），不占预算；两法一致应拨的单按原排序与预算逐单扣减，一致低于门槛的交站点统筹；票内已有已知实付的新单记 `已核实`。
- 收据台账以收据号为业务键、内容摘要为辅：同一载荷重试返回既有记录与 `created=false`，不新增收据、不重复写审计；同号不同内容返回 409。冲销后票内未核实（费用未知/仅估费）行恢复 `未结` 并清空旧估费，已核实实付保留；`recompute` 可按当前票内实付重新核算。

演示除原始 `纸港_六站外援拨备_2026-11-29.csv`（260/80/8，结论保持 PG-P01 已拨 735 元、PG-P08 站点统筹）外，还播种 `纸港_收据分组拨备_2026-12-02.csv`（12 张参考收据、5 张留出收据、4 张新收据共 76 行）与 21 张台账收据：留出两估法 deviance 相对差约 1.9%（判为不可区分），唯一分歧单 `RC-P06`（收据估费 150 元 vs 模型约 56 元，分列 80 元两侧）进入待议，`RC-P02`/`RC-P04` 一致获拨 420/96 元，余额 1084 元。

数据不足或输入口径不成立时，任务返回 `failed` 及诊断信息。演示使用固定种子；可用数据版本 SHA-256、运行参数与依赖版本复现。

## 启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:19504/healthz
```

API `http://127.0.0.1:19504`，OpenAPI 入口 `/docs`，数据库端口 `18004`（loopback）。
网关、FastAPI、计算 worker、PostgreSQL 16、Redis 均由 Compose 管理。SQLAlchemy 负责持久化，scikit-learn/NumPy 与 SciPy 用于计算。

默认演示账号的邮箱为 `analyst@demo.local`、`reviewer@demo.local` 和 `viewer@demo.local`，统一密码 `Yangfan-demo-2026`。

| 角色 | 权限 |
|---|---|
| 分析员 `analyst` | 导入 CSV、提交计算、读取结果与导出 |
| 复核员 `reviewer` | 检查业务结果、签发或退回复核 |
| 观察员 `viewer` | 读取数据、计算、交接与审计 |

```bash
curl -fsS http://127.0.0.1:19504/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"analyst@demo.local","password":"Yangfan-demo-2026"}'
```

携带返回的 `token`，以 `Authorization: Bearer <token>` 访问业务接口。

## 演示班次

种子数据 `纸港_六站外援拨备_2026-11-29.csv` 的文件可从数据版本接口导出。

1. 08:05 各站上交 260 历史任务、80 留出任务和 8 新任务。
2. 08:20 导入新任务版本，核对零外请记录数。
3. 08:45 财务把本周拨备上限设为 1600 元。
4. 08:50 查看留出偏差与恒均值基线。
5. 09:10 复核高脊损任务先获拨，超额度任务待议。
6. 09:30 签发表交各站外援联络人。

收据场景的对应走查：导入 `纸港_收据分组拨备_2026-12-02.csv` 后以 `budget=1600` 提交测算，`GET /api/runs/{id}` 的 `result.comparison` 显示两估法在留出收据上不可区分、`RC-P06` 因门槛分歧进入 `待议`；在 `GET /api/receipts` 可见 21 张种子收据，对 `R-TEST-*` 类收据重复 `POST /api/receipts` 验证幂等，再 `POST /api/receipts/{id}/reverse` 冲销并观察未结行估费清空、`/audit` 留下 `receipt_reversed` 记录。

## 维护

- 在容器内重播 seed，执行 `docker compose exec -T backend python -m scripts.seed_demo`。同内容只登记一次；收据场景数据集与 21 张台账收据同样按内容/收据号幂等播种。
- 本地开发可安装 `backend/requirements.txt`，进入 `backend/` 后为 API 与 worker 设置相同的数据库和 Redis 连接，再分别运行 `uvicorn src.main:app` 和 `python -m src.worker`。
- 纯业务规则测试（收据扣减分摊、整组留出、双估法裁决、入账幂等与冲销重算、基线回归、CSV 表头兼容）位于 `backend/tests/`，在 `backend/` 下运行 `python -m pytest tests/ -q` 即可，无需数据库与 Redis。
- `backend/src/business` 存放数据生成、核心算法和业务交接（`receipts.py` 为收据核算/分组/裁决/台账状态机，`receipt_demo.py` 为收据场景种子），`models/routes/services` 管理存储、认证、任务、收据台账和复核，`scripts/seed_demo.py` 与 `migrations` 负责初始化。
- `BACKEND_PORT`、`DB_PORT` 控制本机端口，`SEED_DEMO` 控制启动演示数据，`DB_PASSWORD` 和 `JWT_SECRET` 配置连接与签名。部署时使用独立签名密钥及数据库密码，并关闭演示数据。
- `Role`、`Stage`、`Decision` 位于 `src/constants/workflow.py`，用于 JWT、运行响应和复核接口。
- 停止本项目用 `docker compose down`，保留数据库与计算产物命名卷。

本项目采用 MIT 许可，详见 LICENSE。
