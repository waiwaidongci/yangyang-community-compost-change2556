# 社区堆肥站交班记录变点定位

小蒲社区园艺站四人值班组，负责公共堆放棚交接的纯后端工作流。值班组分时记录棚内空气温湿度和进场周转箱重量。按日均值核对时会漏掉半日换班偏移，多通道同时位移时难定位起始记录，翻日志时常重复查看已经核对过的时段。向园艺站领班发布记录分段和疑似换班断点，按可用查册次数生成带前后窗口范围的复核单。

## 目录结构

```text
├── backend/                   构建 FastAPI 服务和后台计算进程
│   ├── migrations/            PostgreSQL 建表脚本，定义用户、数据集、计算任务和审核记录
│   ├── scripts/               装载演示账号、样本数据与配法回读
│   │   ├── seed_demo.py       创建演示用户并导入本项目的样本批次
│   │   └── pairing_readback.py 生成两棚配法回读 Markdown/JSON 报告
│   ├── tests/                 pairing 求解、贴签并发与 HTTP 接口测试（pytest）
│   ├── pytest.ini             以 backend/ 为 pythonpath 的 pytest 配置
│   ├── src/                   API 和后台任务共用的 Python 源码
│   │   ├── app.py             FastAPI 应用入口，挂载路由和中间件
│   │   ├── worker.py          后台进程入口，领取并执行队列中的计算任务
│   │   ├── domain/            社区堆肥站交班记录变点定位的输入约束、算法和样本生成逻辑
│   │   │   ├── contract.py    定义观测字段、取值范围和计算参数
│   │   │   ├── algorithm.py   实现稳健双窗 CUSUM 变点检测
│   │   │   ├── fixture.py     生成演示用的合成观测数据
│   │   │   ├── pairing.py     两棚变点保序最优配对、贴签板与晚到重配
│   │   │   └── pairing_demo.py 两棚配对确定性示例台账与 X14 提取锚点
│   │   ├── models/            读写 PostgreSQL 中的用户、数据集、任务和审计记录
│   │   ├── routes/            提供登录、数据集导入、任务查询、结果审核和两棚配对接口
│   │   ├── schemas/           校验数据集、计算任务和配对请求字段
│   │   └── services/          处理数据导入、执行计算、导出审核结果和配对板注册表
│   ├── Dockerfile             构建 API 和后台进程共用的镜像
│   └── requirements.txt       后端 Python 依赖
├── gateway/                   Nginx 入口配置，将 HTTP 请求转发至后端 API
└── docker-compose.yml         配置网关、API、后台进程、PostgreSQL 和 Redis
```

## 本机启动

```bash
cp .env.example .env
python3 -c 'import pathlib,secrets; p=pathlib.Path(".env"); s=p.read_text(); p.write_text(s.replace("replace-with-a-random-string-of-32-or-more-characters",secrets.token_hex(32))); p.chmod(0o600)'
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18299/healthz
curl --fail http://127.0.0.1:18299/api/workflow
```

直接访问 API 使用端口 19299，通过网关使用 18299，PostgreSQL 映射至 17799。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `xiaopu-yard-shift-X14.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-community-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/compost-station-shift-log` 定位 `xiaopu-yard-shift-X14.csv`。自有批次通过 `POST /api/compost-station-shift-log` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 稳健双窗 CUSUM 变点检测 指标 `holdout_confirmed_share`。门槛为 ≥ 0.67，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18299/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-community-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 容量约束交接

审批通过后，`GET /api/runs/{id}/release/shift-log-windows?capacity=5` 生成本班次计划。
容量接受 0–500 的整数。容量为 0 时交接项为空，同时保留本批的需求摘要。下游可用返回的输入 SHA-256 定位源批次。

上游为社区园艺站棚内的空气温湿度与进场周转箱的总称量记录。值班员导入 `xiaopu-yard-shift-X14.csv` 对应的连续时段 JSON，领班按排班本逐次核对最可能发生转折的记录。种子以 180 个等间距时段模拟进场和棚内读数，其中第 44、90 和 133 槽发生水平变化。

相邻双窗以两侧读数中位数的差作为稳健 CUSUM 对比，用检出子集相邻差的 MAD 估计通道尺度，再取跨通道差向量的二范数识别候选。每三个时段抽出第二个，独立于候选计算，在两侧窗口上复算幅度并核对主通道方向。验收指标是候选的留出确认比例。没有检出候选的批次按 1.0 计，并独立报告候选计数为零。导入槽号有重复、间断，或批次长度不足三倍窗口时应拦截。模型使用前后窗口，仅用于离线复核。

`capacity` 以可人工对照的前后记录窗口对计。容量规划优先分配留出证据强的断点，重叠的窗口仅派发证据更强的一份，最终按时间顺序给出窗口起止槽号以及要对照的读数。偏移可能源于记录方式、天气或运营班次变化，仍需检查原值班记录。

验证时可将额度设为 0、1、4，确认耗用数及未派发量；以固定无变化输入检查零候选行为；打乱行顺序并重新计算可比较断点槽号，移除任何中间槽号可复核间断处理。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `slot` | 1–99999 |
| `shed_air_c` | -20–60 |
| `shed_rh_pct` | 0–100 |
| `cart_inbound_kg` | 0–300 |

调优字段为 `window_slots`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 两棚串联换料配批与贴签交接

审批通过的称重变点可继续用于两棚（前棚进料、后棚接料）串联换料认批。配对口径固化在 `backend/src/domain/pairing.py`：

- 输入为两份**获批日志中经留出确认的称重变点**台账（槽号 + 涨跌方向）；`pairing.extract_weighing_events` 复用稳健双窗 CUSUM 的 scout/confirmation 三分行与 MAD 尺度，只保留发现与留出确认同向且过阈的称重峰值。
- 合法配对：后棚槽号晚于前棚 **6–24 槽**，且两边**同涨或同跌**；每个变点至多用一次；按前棚槽号排序后后棚槽号严格递增（批序不颠倒、不交叉）。
- 目标按岗位口径字典序优化：先**最大化配对批数**（接料员尽量认全），再在最大批数配法中**最小化 `max |滞后−12|`**（领班让偏得最远的一批也靠近平常 12 槽），随后最小化总偏差并以槽号序列确定性兜底。求解为保序网格 DP + 瓶颈二分，并与暴力枚举对拍。
- `LabelBoard` 是线程安全贴签板：同一批号的两槽原子提交即**锁定不拆对**，重复提交幂等；槽位复用、批号冲突、交叉批序分别返回冲突/顺序错误。晚到记录并入全量台账后调用 `repare`，已贴批号与槽对作为强制锚点原样保留，仅重配未贴点，新批号延续发号；多线程并发贴签由同一把可重入锁与顺序校验守住批序。

回读脚本（在 `backend/` 下）生成可直接贴班的表格与机器可读结果：

```bash
python3 scripts/pairing_readback.py                 # 确定性两棚示例台账 + X14 真实提取锚点
python3 scripts/pairing_readback.py --input ledgers.json   # 接入真实两份获批变点台账
```

产物写入 `reports/pairing_readback.md`（配了哪些槽、认出几批、最远差几槽、贴签/晚到演示、X14 确认变点）与 `reports/pairing_readback.json`。随附示例台账为 6 个前棚点 / 14 个后棚点，最优配法认出 **6 批**，配对为 `(20→28, 38→50, 57→69, 74→86, 96→108, 118→130)`，滞后 `8/12/12/12/12/12` 槽，**最远差 12 槽基准 4 槽**（B01）；同批数的先到先配贪心基线最远差为 6 槽。仓库种子 `xiaopu-yard-shift-X14.csv` 是单棚日志，脚本第四节复算其默认窗口下 3 个留出确认称重变点（槽 43/88/133，涨/涨/跌，`holdout_confirmed_share=1.0`）作为提取链路锚点。

HTTP 接口（需登录，读权限即可；路由前缀 `/api/pairing`）：

```bash
# 纯推荐回读
curl --fail http://127.0.0.1:18299/api/pairing/recommend \
  -H "Authorization: Bearer <token>" -H 'Content-Type: application/json' \
  -d '{"front":[{"slot":20,"direction":"up"},{"slot":38,"direction":"up"}],"rear":[{"slot":28,"direction":"up"},{"slot":50,"direction":"up"}]}'
# 开贴签板 -> 按计划贴签 / 并发 commit / 晚到 repare / 回读
curl --fail -X POST http://127.0.0.1:18299/api/pairing/boards -H "Authorization: Bearer <token>"
curl --fail -X POST http://127.0.0.1:18299/api/pairing/boards/<board_id>/label-plan -H "Authorization: Bearer <token>" -H 'Content-Type: application/json' -d @plan.json
curl --fail -X POST http://127.0.0.1:18299/api/pairing/boards/<board_id>/repare -H "Authorization: Bearer <token>" -H 'Content-Type: application/json' -d @late.json
curl --fail http://127.0.0.1:18299/api/pairing/boards/<board_id>/readback -H "Authorization: Bearer <token>"
curl --fail http://127.0.0.1:18299/api/pairing/demo -H "Authorization: Bearer <token>"
```

测试：`cd backend && python3 -m pytest tests/`（84 项，含 60 组随机实例暴力对拍、并发贴签竞速、晚到锁定重配与 API 生命周期）。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
