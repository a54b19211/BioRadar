# BioRadar

BioRadar 是医药与公共卫生情报雷达。它做两件事：

1. **回答研究问题**：你问一个问题，它到 Data-Fabric 里找材料、逐篇阅读、需要时让程序算数，再交给 BioCheck 写稿并逐句核验，最后给出带引用的报告和结构化判断（结论、置信、真实性、影响、核实优先级）。
2. **持续监测**：新材料一进 Fabric，它就分诊、归入专题，按资料时间推进专题状态（萌发 → 升温 → 降温 → 休眠 → 再唤醒）；Fabric 抽出的测量对象（已核一致、有冲突、未核都带标记）按专题进序列，只有已核且口径完整的才参与比较，重要变化自动触发一次分析。

历史回放（例如 2019 年底的武汉）走同一套流程，只是每一步都带截止时间，Fabric 只返回截止前公开可见的版本。

代码地图、开发约定和设计取舍见下文「BioRadar 设计、代码地图与开发约定」一节。部署和共用设施（WeKnora、PostgreSQL 17、systemd 与监控）见仓库 a54b19211/ZK-radar-deploy，这里不重复。

## 依赖的服务

| 部分 | 仓库 | 雷达怎么用 |
| --- | --- | --- |
| 资料、版本、材料关系 | fabric | 只读 HTTP（`BIORADAR_FABRIC_URL`），不写它的库 |
| 下一步选择与停止 | a54b19211/Bio-Planner | `BIORADAR_PLANNER_URL`，默认端口 18561 |
| 写稿与逐句核验 | BioCheck | `BIORADAR_BIOCHECK_URL`，默认端口 18562 |
| 机制证据评价 | MechEvidence | `BIORADAR_MECHEVIDENCE_URL`，默认端口 18563 |
| 语义检索 | WeKnora，经 fabric 的 `weknora/` 模块 | 雷达只开关 `BIORADAR_SEMANTIC_SEARCH`，不直连 |
| 人工审核图谱 | Atlas，经 Fabric 来源 `reviewed_graph` | `BIORADAR_GRAPH_LOOKUP`，默认关闭 |

三个专业服务都是独立 HTTP 服务，自己调模型，响应里返回 `llm_calls`，雷达记账。服务没配置时，对应步骤记为未运行，不用别的方法顶替。

## 一次分析是怎么跑的

```
提问 ─► plan        模型拟定待查问题 Q1..Qn 和检索词（关闭思考模式）
     ─► investigate 循环：planner 选下一步 → 雷达执行
                     search  到 Fabric 按词检索（可选语义检索）
                     read    读一篇固定版本，模型摘出带逐字短引的事实 F1..Fn
                     fetch   （实时模式）让 Fabric 去上游抓新记录
     ─► compute     需要算数时，模型只写算式，程序用原文数值计算（A1..An）
     ─► mechanism   问题涉及机制时，把研究材料交给 MechEvidence
     ─► report      BioCheck 按槽写稿 → 按断言单元逐句核验（`/v2/verify`）→ 必要时修订再核验（最多两轮）
     ─► assess      模型按核验后的报告给结构化判断和情报等级
```

编号全部由程序分配，模型只引用；短引由程序在原文里查找，找不到的事实直接丢弃；材料原文只在 `evidence` 表里存一次；模型调用（包括三个服务自己发起的）都记在 `llm_calls` 表里。每个阶段结束保存一次进度，worker 中断后从保存的阶段继续。

`method=planner` 是逐步规划；`method=baseline` 是固定流程（每组检索词搜一次，按顺序读，读满即停），用作对照。`complete` 只表示停止调查，不等于报告 PASS。没通过核验的报告照常显示草稿和逐句核验意见，页面和导出标「报告待核」和原因。

planner 要先于雷达部署：investigate 开始时雷达读 planner 的 `/health`，没有 `channels`（0.2.0 之前）就以 `planner_outdated` 停下。

## 启动

需要 Python 3.12、Docker Compose、Node 22，以及 uv 0.13.0（在 PATH 上，或 `make UV=<路径>`；`pyproject.toml` 的 `required-version` 拒绝别的版本）。

```sh
make bootstrap          # .venv：只按 uv.lock 安装（uv sync --frozen，Python 3.12）
make init               # 生成 ops/.env（随机数据库密码、登录凭据、会话密钥）
# 编辑 ops/.env：Fabric 地址和令牌、三个服务的地址和令牌、模型的地址/模型名/密钥
make dev                # 启动 postgres、redis、api、worker、monitor、web
```

网页在 `http://127.0.0.1:15176`，第一次用用户名 `admin` 和 `ops/.env` 里的 `BIORADAR_DEV_CREDENTIAL` 登录，这一步建出第一个管理员；之后用 `POST /api/users` 加人，用 `PATCH /api/users/admin` 换掉管理员凭据。接口文档在 `http://127.0.0.1:18100/docs`。

三个专业服务各自启动（见各自仓库的 README），例如 `uvicorn mechevidence.service:app --port 18563`。

常驻运行用 `ops/systemd/` 的样例单元（api 18100、worker、monitor，以及 planner、biocheck、mechevidence），代码在 `/data/projects/<仓库>`，配置在 `~/.config/bioradar/*.env`（0600）；网页镜像用 `ops/Dockerfile.web` 构建，主机网络下的 nginx 配置是 `ops/nginx-host.conf`。改代码后：`uv sync --frozen`，有新迁移时 `alembic -c db/alembic.ini upgrade head`，再重启 api、worker、monitor。

## 配置

变量名是 `services/bioradar/config.py` 里的设置名加 `BIORADAR_` 前缀；JSON 值要加单引号，例如 `BIORADAR_SOURCES='["pubmed","clinicaltrials"]'`。默认值都指向本机（PostgreSQL `127.0.0.1:15436`、Redis `127.0.0.1:16379`、Fabric `127.0.0.1:18511`）。常用的：

| 变量 | 说明 |
| --- | --- |
| `BIORADAR_DATABASE_URL`、`BIORADAR_REDIS_URL` | 数据库与 RQ 队列 |
| `BIORADAR_FABRIC_URL`、`BIORADAR_FABRIC_READ_TOKEN` | Fabric 读接口 |
| `BIORADAR_PLANNER_URL`、`BIORADAR_BIOCHECK_URL`、`BIORADAR_MECHEVIDENCE_URL`（及各自 `_TOKEN`） | 专业服务；空表示该步不运行 |
| `BIORADAR_BIOCHECK_VERIFY` | `v2`（默认，按断言单元核验）或 `v1` |
| `BIORADAR_MECHEVIDENCE_CONTRACT` | `v1`（默认）或 `v2`（版本绑定契约，雷达签发每次模型请求的授权） |
| `BIORADAR_MODEL_ATTEMPT_TOKEN` | v2 时 MechEvidence 回调雷达授权端点用的令牌（即它的 `MECH_AUTHORIZATION_TOKEN`）；`MECH_AUTHORIZATION_URL` / `MECH_OUTCOME_URL` 指向本服务的 `/internal/v1/model-attempts/authorize` 与 `/{attempt_id}/outcome` |
| `BIORADAR_LLM_PROVIDER`、`BIORADAR_LLM_BASE_URL`、模型名与密钥 | 雷达自己的模型调用（`openai` 库，任何 OpenAI 兼容服务） |
| `BIORADAR_SEMANTIC_SEARCH` | 经 Fabric `POST /api/fabric/search` 做语义检索；命中只是指针，原文回 Fabric 按固定版本读 |
| `BIORADAR_GRAPH_LOOKUP` | 规划时按题面对象查人工审核图谱（每次最多 3 个对象、每个前 5 个图包）；图包目前只有实体和 document_refs，没有已审核的关系边 |
| `BIORADAR_MONITOR_SOURCES`、`BIORADAR_BACKFILL_RUN_IDS` | 监测读哪些来源；哪些 Fabric 回填批次只算背景 |
| `BIORADAR_AUTO_ANALYSES_PER_HOUR`、`BIORADAR_DAILY_AUTO_TOKENS` | 自动分析的频率和每日 token 软上限 |
| `BIORADAR_SESSION_SECRET` | 会话 cookie 签名密钥（`make init` 随机生成） |

来源能力只来自 Fabric 的 `/sources`（`capabilities`）：新分析和监测只用 Fabric 标为可选的来源，`legacy_documents` 可读不可选。监测每 30 秒读一次 Fabric 变更流，一个来源第一次被监测时从当前末尾开始；历史材料用回放分析。

## 接口

```sh
curl -c c.txt -X POST localhost:18100/api/session -H 'content-type: application/json' -d '{"name":"<用户名>","credential":"<登录凭据>"}'
curl -b c.txt -X POST localhost:18100/api/analyses -H 'content-type: application/json' \
  -d '{"question":"……","direction":"pipeline","method":"planner"}'
curl -b c.txt localhost:18100/api/analyses/<id>
```

- `direction`：`pipeline`、`public_health`、`policy` 等；决定检索范围（`research/run/search.py` 的 `SEARCH_SCOPES`）。
- 历史回放：加 `"cutoff": "2019-12-31T00:00:00+08:00"`（必须带时区）。`"replay_mode"`：`current`（不带 cutoff）、`operational_replay`（当时系统实际已有的）、`public_history_reconstruction`（有公开可得证明的）；后两种必须带 cutoff，不给时有 cutoff 按 `public_history_reconstruction`。追问沿用上一轮的模式。
- 追问、导出（Markdown）、专题、观测、用户管理（`/api/users`，角色 viewer / analyst / admin）等其余接口见 `/docs`。
- 分析详情里能看到每一步检索和阅读、读了哪些固定版本、每条事实的短引、逐句核验结果、判断表和模型调用账；`publishable`、`hold`、`hold_reason` 标明是否已核。

## 检查

```sh
make test               # 全部单元测试（SQLite，Fabric、模型和各服务都是替身）
make test-pg            # 真实 PostgreSQL 上的租约、冻结表测试（临时 postgres:17-alpine 容器；没有 Docker 就失败）
make test-redis         # 队列在真实 Redis 上的测试（临时 redis:7.4-alpine 容器）
make lint               # ruff：基础规则 E4, E7, E9, F, W, I，本仓库另开 E（行宽 110）
make metrics            # 函数 80 行 / 圈复杂度 20；例外写在 scripts/metrics_exceptions.txt，只减不增
make check              # 以上全部 + make web-check
make check-install      # /tmp 里只按 uv.lock 新建环境，逐个导入 bioradar 模块
make check-migrations   # 临时 PostgreSQL 上 upgrade → 比对模型 → downgrade → upgrade
```

`tests/golden/` 是行为基线（存盘的 progress、证据、外发记录和对外视图，逐字节比对）；有意改行为时用 `BIORADAR_GOLDEN_UPDATE=1` 重新生成，并在同一个提交里审阅差异。真实 planner 的测试要 `BIORADAR_TEST_PLANNER_URL`，没有时显示为跳过。`test-pg` 和 `test-redis` 只对脚本本次新建的容器运行（`tests_pg/guard.py` 核对），手工给的 URL 一律拒绝。访问 PyPI / npm 超时时，只给那几条命令临时加 `HTTPS_PROXY` / `HTTP_PROXY`，不写进全局配置。

## 验收实验

`scripts/scenarios.py` 在隔离环境里跑四个实验：A 不明病原聚集（模拟）、B 新药突破（模拟）、C 产业趋势（模拟，利用率必须由程序计算）、D 新冠 2019 年真实公开资料回放（四个截止点，加 MERS 和流感季对照，另有逐日监测回放）。

```sh
python scripts/scenarios.py abc --data <场景目录> --out <输出目录>
python scripts/scenarios.py d --data <场景目录>/D --out <输出目录>
python scripts/scenarios.py d --data <场景目录>/D --out <输出目录> --skip-import --cases none --daily 2019-12-01 2020-01-21
```

模拟场景的日期整体提前两个月（Fabric 不接受未来的可见时间）。结果写在 `<输出目录>/runs.jsonl` 和 `reports/`。密封答案放在雷达读不到的目录，评分由非作者独立复核。PASS 只表示 BioCheck 机器核验没发现问题，不等于独立复核通过。

## 未完成

- 真实模型验收：真实阅读、规模测试和 24 小时连续运行还没做。
- 规划可能把题面没点名的地点、机构、病名写进待查问题（现在由规划规则拦），要用新代码完整重跑 D 验证。
- C 的 planner 定向稿没有稳定 PASS：数据和计算都对，写稿模型的总结句会自相矛盾；可以让 BioCheck 写稿时总结句只复述正文，或覆盖检查判不完整时带理由重写全稿。
- D 的判断不稳定：大固定材料集一次只读 20 篇；下一步按来源类型（官方通报优先）排读取顺序。
- 监测分诊里出现删帖、辟谣（`information_events`）的记录应直接作为专题分析的种子（A 漏读过删帖信号）。
- 演示来源 `external_archive` 里三个场景混在一起，检索「更正」会命中别的场景。
- 一份分析里只要有一条材料不可读，整份正文都暂不显示（没有按句子保留其余部分）。
- 公共卫生专题的「重新唤醒」在新代码上还没复现过；A 的新聚集该唤醒旧专题还是另开，要看 `research/prompts.py` 的 TRIAGE 再验一次。

## BioRadar 设计、代码地图与开发约定

上文讲怎么用；这一节讲代码在哪、为什么是这个样子、改代码时守什么。代码注释里的「ADR 00NN」「README 决策 00NN」都指本节同号的小节（0008 是 2026-11-03 的修订记录，已删，不再列）；更早的讨论在 git 历史里。

### 代码地图

所有路径相对 `services/bioradar/`。

| 部分 | 文件 |
| --- | --- |
| 运行、接入、部署 | `app.py`（FastAPI 接口和对外出口）、`config.py`、`db.py`（表）、`ops.py`（worker、monitor 和运维命令）、`text.py`、`adapters/`（Fabric、模型、三个服务、来源能力）、`research/analyses.py`（建分析、派发、执行、恢复）、`research/views.py`（对外视图）、`research/lease.py`、`research/clock.py`、`research/lineage.py`；仓库根的 `db/`（迁移）、`ops/`（Docker、systemd、nginx） |
| 研究方法 | `research/pipeline.py`（`Run`：阶段表、存盘、记账）、`research/run/`（各阶段：plan、investigate、search、read、calculate、mechanism、report、slots、sections、assess、submit、decisions、seeds）、`research/state.py`（progress 的每个键）、`research/prompts.py`、`research/schemas.py`、`research/compute.py` |
| 监测与专题 | `research/monitor.py`、`research/triage.py`、`research/topics.py`、`research/domain.py`、`research/scheduling.py`、`research/groups.py`、`research/propositions.py`、`research/revision.py`、`research/measure_history.py` |
| 机制评价契约 | `mech/`（请求、`receipt` 校验、`ledger` 尝试账本） |
| 页面、导出、验收 | 仓库根的 `apps/web/`（Vue）、`scripts/scenarios.py` |

### 开发约定

**先把事情做完**

- 交付单位是用户能完成的一条操作：提问 → 取证 → 报告 → 核验 → 追问或导出。只建接口、写计划不算完成。
- 有合理默认值就继续做；需要外部条件时写清依赖，同时完成不受影响的部分。没做到的写进 README 的「未完成」，写具体原因和下一步。
- 测试数据、真实材料、机器判断和人工决定分开记录。不编造模型调用、研究成绩或接通状态。

**代码要简单**

- 一个 Python 应用（FastAPI + SQLAlchemy + 一个 RQ 队列）、一个 Vue 应用、PostgreSQL、Redis。普通函数优先；不加通用 Agent、工作流平台、第二队列、插件框架、注册中心，也不加没有当前用途的抽象层。
- 哈希只用在三处：Fabric 给的来源版本号、分析输入去重（`analyses.input_hash`）、模型调用幂等。
- 模型输出要小：最多两层、少量必填字段。编号（E1、Q1、F1、A1、句子序号）由程序分配，模型只引用；无效的一条丢掉并记入 notes，不让整份输出失败。结构化阶段（规划、阅读、计算、评估、分诊）关闭思考模式。
- 证据原文只存一次（`evidence` 表），模型调用只记一次（`llm_calls` 表）。progress 里不放请求和原始响应（planner 的决策记录除外，见决策 0013）。
- 雷达不复制专业服务的算法；服务没配置时，对应步骤记为未运行。
- 注释和 docstring 解释代码今天为什么这样，不引用评审轮次或任务编号（决策 0001）。
- 测试覆盖真实错误和容易误伤的正确例子，不写断言手续的测试。

**研究执行**

- 主动提问、追问、专题自动分析、历史回放都走 `research/analyses.py` → `research/pipeline.py`。
- 进度的每个键在 `research/state.py`（RunState）里声明；对外视图只输出标了 SHOWN 的字段，新字段默认不外露。
- 每个阶段结束保存一次进度；中断后从保存的阶段继续，正在进行的那次调用会重发一次（已知成本）。
- 历史回放必须带截止时间；不得用后来才知道的名称或结局作检索词。
- 保留 baseline 作对照，改 planner 方法时不悄悄改 baseline 的顺序和范围。
- PASS 只表示 BioCheck 本次机器核验没发现问题；独立复核、科研结论成立、人工采用是不同的结果，分开记录。

**源码、配置与运行**

- 开始前看 Git 状态，不覆盖别人的修改；正常提交，不强推，不重写历史。
- 凭据、模型密钥只放私有配置（0600），不进代码、报告、前端或日志。
- 测试用独立数据库、Redis 库号和端口，跑完关掉。交付前运行 `make check`；改到数据库或队列时，再在真实 PostgreSQL/RQ 上跑一次提问到报告的完整流程。

### 设计决策

#### 决策 0001 注释不引用评审轮次

注释说明今天的理由；只有带着历史才讲得清的理由（版本序列、争论过的取舍）记在本文，代码指过来。具体的失败案例写成失败本身，不写轮次号。存进数据的版本标识（生产者、`checker_version`）保持写入时的样子，读的时候原样显示。

#### 决策 0002 测量的生产者与核验器版本（已被 0010 取代）

雷达自己最后写的是 measure.v9 + checker v16（之后 measure.v10 的规则原样搬进 Fabric）。旧行按写入时的版本读，`research/measure_history.py` 原样显示 `checker_version`，从不重核或改标。

#### 决策 0003 完整可比域

同名指标常常不可比（报告日 vs 发病日、分母不同、同一记录里两个组）。只有指标族确定、且该族要求的每个维度都被证实（逐维核验或由核验器匹配的字段承载）时才自动比较；unknown 从不当「不适用」。有缺口的点照常存、作为线索列出缺口，不参与比较。组键用定长哈希拼族和维度；同一记录同一组两个不同值都保留、都不比较；升级后的点接替旧点（`hand_over`）。代码：`research/domain.py`、`序列同步（已删除）._join`。

#### 决策 0004 上一轮报告与已撤权来源

追问带着上一轮报告规划，而那份报告的来源可能后来被撤权。规则：只有它整条链上的每个来源现在都可读时才用，每次使用和每次对外调用前都查，查不过就以 `upstream_access_withdrawn` 停下；链条成环、断开或超过 `LINEAGE_DEPTH` 算未知，不算「没有更早来源」。对外视图里，继承了不可读报告那一轮模型写的东西整体隐藏，只留程序文字、自身记录仍可读的短引、只由用户原话组成的检索词和停止原因。存储不改，视图按请求时 Fabric 的来源清单现算。代码：`research/pipeline.py`、`app.py`（`redact`）。

#### 决策 0005 发布标记与来源撤权

- 报告 BioCheck 状态是 PASS 且各节齐全才 `publishable: true`；其余 `publishable: false`、`hold: pending_verification`，`hold_reason` 写原因（`biocheck_timeout`、`not_checked`、`biocheck_<status>` 等）。planner 和模型从不设这几个字段，也不得为放行改成 PASS。标记不藏东西：待核报告的草稿、评估和逐句意见照常显示。
- 来源以 Fabric `/api/fabric/sources` 为准（成功缓存 5 分钟，失败不缓存）。所有出口（原文、详情、列表、导出、专题、观测）输出时统一检查；引用了当前不可读来源的分析，相关正文隐藏。每次带证据的外发（模型、BioCheck、MechEvidence）前都向 Fabric 确认来源仍可读。
- 监测的出口同样先给程序事实，再给模型判断。代码：`research/views.py`、`research/run/submit.py`、`research/topics.py`。

#### 决策 0006 待核的上一轮报告只作为待核线索

`analyses.create` 记下父分析的 `report_status` 和发布标记；`lineage.previous_check` 给出 `{report_status, pending}`（没有状态的旧记录算未核）。规划和 BioCheck 都收到这个标记，待核报告的草稿前面加固定标签，只能提供对象、检索方向和待核线索，不能写成已确立，也不绕过新一轮的发布标记。

#### 决策 0007 RQ 负责送达，数据库租约负责归属

- RQ 只把分析 id 送到 worker；丢任务、重启 Redis、重复入队都不能丢或重复结果，权威状态不在 Redis。
- 数据库租约管归属、幂等、隔离和恢复：`SELECT … FOR UPDATE SKIP LOCKED` 认领，写令牌和到期时间；只有持有未过期租约的才能提交，过期的工人不能覆盖接手者；失败计一次尝试、退避，到上限转终态留待复核。
- 分析的租约也带令牌（`analyses.lease_token`）：每次写入（进度、证据、外发记录、模型调用、结果）和每次对外请求前都在行锁里核对「令牌仍是自己的且未过期」并续租；被取代的 worker 得到 `lease.Lost`，什么也不写。失去租约前已发出的请求，晚到的回答仍记入旧尝试的审计并计入预算。
- monitor 每轮调 `analyses.recover`，把租约过期或没进 Redis 的分析重新入队；外发记录停在 `prepared` 的，原样保留、在 notes 记 `recovered_unknown_outcome`，不猜。
- 这些保证只能在真实 PostgreSQL 上验证（`make test-pg`）。

#### 决策 0009 来源能力由 Fabric 声明；MechEvidence v2

- `GET /api/fabric/sources` 每个来源带 `capabilities`，`adapters/capabilities.SourceCapabilities` 要么整份读要么不读；雷达不再保存任何来源集合（`tests/test_no_source_sets.py` 防回潮）。能力未知时不抓新、不读附件、不做登记比对，记一条 note，不用内置兜底。只有 `capabilities.select` 为真的来源可被新分析选中（否则 422 `source_not_selectable`）或监测。
- `BIORADAR_MECHEVIDENCE_CONTRACT=v2`：规则只在 MechEvidence 一处。雷达组请求，向 `POST /v2/reuse-key` 要评价器、reuse key 和材料回显（查缓存、判断单份材料能否发送都靠它）；发出前向 Fabric 重读材料；为每次评价签发授权（`model_attempt_authorizations`），在 `/internal/v1/model-attempts/*` 回答服务的每次模型请求；收到回执后按 `GET /v2/contract` 发布的 JSON Schema 校验形状、与 reuse-key 答复逐项比对，并核对自己的尝试账本（`mech/ledger`），全部一致才采用。契约取不到或不是 v2 时不发送（`mechevidence_contract_unavailable` / `_invalid`）。

#### 决策 0010 测量序列已删除（2026-11-16）

Fabric 的测量子系统和雷达的序列同步都删掉了（过度设计，从没在线上产出）。分析要用数字时，由模型读 Fabric 清洗正文并引用原句，BioCheck 按原文核对。雷达旧的八张测量表冻结为只读历史，随雷达重构清理。

#### 决策 0011 报告分节和五项检查

完成的分析存 `result.sections`，由程序从运行状态拼出、不调模型：`question`、`judgment`（主要判断、业务影响）、`evidence`（支持和反对）、`gaps`（局限）、`scenarios`（会改变判断的证据）、`visibility`（截止、读了什么、关键缺口；附录里每条记录分列 `published_at`、`first_seen_at`、`proof_available_at`、`replay_mode`，没有的写「未知」）、`recommendation`（目前为空，原因 `no_objectives`）。填不了的节标 `missing` 和原因；有缺节的报告即使 PASS 也标待核。代码：`research/run/sections.py`。

#### 决策 0012 候选组和命题编号

没有成员表。专题分析在 `result.groups` 里存它最新材料所在的组（展示组），按截止时间算：成员只按明确依据连接（`same_record`、`fabric_relation`、`event_id`、`text_reference`），每个成员带依据、经由谁连接和 `confirmed_at`；候选是只靠键（病原+地区 30 天内、或地点+定位句）靠近的别组材料，单列、不计数、不移动起止时间。`backfill_run_ids` 指定的回填版本只作背景，不进计数、基线和首次可见时间。判断的命题编号（`prop_id`、`question_key`、`content_rev`）在存结果时分配，专题内单调（迁移 0024）。代码：`research/groups.py`、`research/propositions.py`。

#### 决策 0013 来源与通道分开；每次 planner 调用可重建

- 候选和历史项带真实 `source`，检索另带 `channel`（`fabric_literal` / `weknora_semantic`）；阅读没有通道。语义检索每个来源提供一次、召回限在该来源。每轮声明全部四个通道：图谱 `03_not_run`、GDELT 线索 `not_supported`、语义检索关闭时 `not_configured`。
- 每次 planner 调用在 `progress.decisions` 追加一条：不含历史的请求、`history_ref`（动作数和哈希）、整份请求的 `request_sha256`、完整响应、planner 的 `/health`、`action_index`；失败和停止也记。历史由 `actions[:n]` 重建，哈希对得上才算同一请求。一次分析合计不超过 1 MiB，放不下的那一轮只留哈希并标 `snapshot_truncated`。
- planner 的 `/health` 没有 `channels` 时以 `planner_outdated` 停下。代码：`research/run/decisions.py`、`research/run/investigate.py`。

#### 决策 0014 按断言单元核验，报告按槽写

- 核验走 `POST /v2/verify`（`BIORADAR_BIOCHECK_VERIFY=v2`，`v1` 是退路）。每个请求带 `sections: [{kind, start, end}]`，即草稿每段的位置和节类型；评估结论作为一个 `judgment` 节核验，分句由 BioCheck 做。回执放在 `report.claims`，每个版本记 `checker_version` 和 `rules_version`。
- 写稿前程序把规划的判断问题列成槽 J1、J2…，写稿和评估都按槽引用；槽的命题编号在存结果时才分配（决策 0012），写稿时不告诉模型。目前每个槽都是 `free` 问题。
- 某一槽段落写成立、评估判不足时，用剩下的修订额度改写并重核，仍不一致则待核。代码：`research/run/slots.py`、`research/run/report.py`、`research/run/assess.py`。

#### 决策 0015 命题所依据记录的新版本

监测轮不调模型地查看每个触及专题的新版本（旧版本放进过专题或被专题分析读过，或它更正/撤回这样的记录），按读取时的模式和截止时间问 Fabric 的 `/api/fabric/version-differences`，写一条 `version` 事件：原因、Fabric 的差异种类、`reason`、`sample`，以及 `affected`（依据旧版本的命题）。更正/撤回 → `source_corrected`，优先重判；`raw_changed`、`serialization_only` → `pending_review`；只是投影、正文或字段位置变动 → `processing_upgrade`；这些命题都要重判。每个版本和原因只写一次。代码：`research/revision.py`、`research/scheduling.py`。

#### 决策 0016 新闻索引线索

新闻索引的记录（`LEAD_SOURCES`：GDELT）是线索，不是其来源的陈述。监测照常分诊，但只保留相关性（`observations.relevance`：related / unrelated / uncertain）；线索不进专题、不触发警报、永远未核。在候选组里，只有线索的组确认成员数为 0、没有起止时间，排在有确认成员的组之后；线索通过明确依据连到别的来源材料时才随那个组计数。读取时线索单独取最新的 `MAX_LEADS` 条，不挤掉新闻。代码：`adapters/fabric.py`、`research/triage.py`、`research/groups.py`。
