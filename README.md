# BioRadar

## 这是什么

BioRadar 的目标是做全领域生物医药情报雷达，有推、盯、问、查、写五种用法：新变化主动推给使用者，盯住关心的对象，随时提问，按对象查全貌，按需写成报告。

现在做到的是：按规则盯试验登记的变化和监管名单的新纳入，出带出处的卡片；卡片是初步观点，结论由研究员下；其余用法在建，见 `/data/docs/交接/`。

材料来自 Data-Fabric（只读），雷达自己不抓取；图谱查询走 Atlas。历史回放走同一套流程，只是每一步带截止时间，只用截止前公开可见的材料。

## 使用者能看到什么

页面在 `apps/web/src/pages/`，路由见 `apps/web/src/router.ts`：

| 路径 | 页面 | 内容 |
| --- | --- | --- |
| `/` | 业务全景 | 当前覆盖的领域、数量与最新动态 |
| `/ask`、`/analyses/:id` | 提问与分析详情 | 提问、追问；每步检索与阅读、短引、逐句核验、判断、导出 Markdown |
| `/topics`、`/topics/:id` | 专题 | 专题状态（萌发、升温、降温、休眠、再唤醒）与分析 |
| `/monitor` | 监测 | 新材料分诊与监测轮次 |
| `/brief`、`/brief/:week` | 周简报 | 按周的情报简报 |
| `/calendar` | 日历 | 即将发生的事件 |
| `/object`、`/object/:ref` | 查对象 | 按对象检索与对象详情 |
| `/judgments` | 判断 | 已形成的判断与重判原因 |
| `/inventory`、`/inventory/:id` | 数据家底 | 各来源的材料量与覆盖 |
| `/login`、`/register` | 登录、注册 | 角色 viewer / analyst / admin |

公网版（`VITE_PUBLIC=1` 构建）只开业务全景、数据家底、周简报、日历、查对象和登录注册，其余路由即使直接输地址也回首页（`apps/web/src/public.ts`）。

## 依赖的服务

| 部分 | 地址变量 | 说明 |
| --- | --- | --- |
| Data-Fabric | `BIORADAR_FABRIC_URL`、`BIORADAR_FABRIC_READ_TOKEN` | 资料、版本、材料关系；只读 HTTP，不写它的库 |
| Bio-Planner | `BIORADAR_PLANNER_URL`（端口 18561） | 下一步选择与停止；其 `/health` 须带 `channels`，否则分析以 `planner_outdated` 停下 |
| BioCheck | `BIORADAR_BIOCHECK_URL`（端口 18562） | 写稿与逐句核验 |
| MechEvidence | `BIORADAR_MECHEVIDENCE_URL`（端口 18563） | 机制证据评价 |
| Atlas | `BIORADAR_ATLAS_URL`、`BIORADAR_ATLAS_TOKEN` | 图谱 |
| 模型 | `BIORADAR_LLM_*` | 雷达自己的模型调用，任何 OpenAI 兼容服务 |

三个专业服务各自启动、自己调模型，响应里返回 `llm_calls`，雷达记账。服务没配置时对应步骤记为未运行，不用别的方法顶替。部署与共用设施（WeKnora、PostgreSQL 17、监控）见部署仓库，这里不重复。

## 怎么跑

开发服务器 `cpu-zk-dev` 上全部是 systemd 用户单元（样例在 `ops/systemd/`，代码在 `/data/projects/BioRadar`，环境文件 `~/.config/bioradar/radar.env`，权限 0600）：

| 单元 | 作用 |
| --- | --- |
| `bioradar-api` | FastAPI，`127.0.0.1:18100`，接口文档 `/docs` |
| `bioradar-worker` | 取 RQ 队列里的分析并执行（`python -m bioradar.ops worker`） |
| `bioradar-monitor` | 监测轮次与租约恢复（`python -m bioradar.ops monitor`） |
| `bioradar-insight-daily` / `-weekly`（timer） | 每日、每周的情报生成（`python -m bioradar.research.schedule daily|weekly`） |
| `bioradar-planner`、`-biocheck`、`-mechevidence` | 三个专业服务 |
| `bioradar-dev-gateway` | 开发机侧网关，只监听内网（tailscale）地址 8771，把放行清单内的请求转给 18100 |

公网：`http://118.195.140.111:9997` 由公网机 `nj-derp-tencent`（服务 `bioradar-public9997`，文件在 `/opt/bioradar-public9997`，配置 `/etc/bioradar-public9997.json`）提供。它自己托管前端静态文件，只把放行清单内的 GET/HEAD `/api/...` 和 `/health`（以及登录、注册、退出、改口令和公网审核的提交/审批 POST，见上节）经 dev gateway 转到雷达。公网机上没有库、密钥和写接口。同机的 9998、9999 是别人的，不要动。网关代码和样例配置在 `ops/public9997/`（`dev_gateway.py`、`public_gateway.py`、`relay.py`、`allowlist.py`、`*.example.json`、两个 `.service`）。

`scripts/radar.sh` 是运维辅助，会读 `~/.config/bioradar/radar.env`，凭据不上命令行也不打印：

```sh
scripts/radar.sh run <python 模块> [参数...]     # 带服务环境运行 python -m <模块>
scripts/radar.sh get '<路径>'                    # 以内置管理员身份 GET 18100
scripts/radar.sh post '<路径>' '<json>'          # 同上，POST
scripts/radar.sh biocheck <文件>                 # 把文件 POST 给 BioCheck /v4/card
```

本地从零起一套（Docker）：`make bootstrap`（`.venv`，只按 `uv.lock` 装，需要 uv 0.13.0 和 Python 3.12）→ `make init`（生成 `ops/.env`）→ 编辑 `ops/.env` → `make dev`，网页在 `http://127.0.0.1:15176`。第一次用用户名 `admin` 加 `ops/.env` 里的 `BIORADAR_DEV_CREDENTIAL` 登录，会建出第一个管理员；之后 `POST /api/users` 加人，`PATCH /api/users/admin` 换掉管理员凭据。

## 公网审核：账号、分组与导入

角色：`student`（学生）、`teacher`（老师）、`admin` 之外还有原来的 viewer/analyst/reviewer。学生和老师不在 viewer→admin 那条线上，只读权限同 viewer；能写什么由每个接口自己列出允许的角色（`require_any`），viewer 和自助注册账号永远不能提交。检查全在后端。

- 学生：提交判断（`POST /api/judgments/submit`，只进 Atlas 待审，不改对象）、标注（`/api/labels/next`、`POST /api/labels/{item_id}`）。
- 老师：只看、只批本组（`/api/judgments/group/...`、`/api/labels/group`、`/api/labels/disputes`）；管理员看全部，可带 `group=`。
- 转给 Atlas 的提交人、批准人、标注人一律是账号编号 `public_id`（`u` + 6 位十六进制），名字取自登录态，不信请求体；页面上的名字由雷达查账号表换回。
- 登录连错 5 次锁该账号 10 分钟；初始口令登录后 `must_change_password` 为真，改口令（`POST /api/session/change-password`）之前其他接口都返回 403。

主人建账号（只在内网服务器上跑，测试和开发不替主人建真实账号）：

```
scripts/radar.sh run bioradar.ops import-accounts 名单.csv [--out-dir 目录]
```

名单三列（第一行是表头也行）：账号名、角色（student/teacher/admin）、组名（学生和老师填；admin 留空）。程序自动建组、建号，每个新号生成一次性初始口令，标记首次登录必须改。口令只写进 `~/bioradar-accounts/初始口令-日期.csv`（目录 700、文件 600，不进仓库），屏幕上只打印个数。已有的账号不动，重复跑不会重建；名单有错就整份不建。老师所属组就是名单里他那一行的组。账号管理接口不在公网放行清单里。

`import-accounts` 加 `--ask-credential`：不生成随机口令，改为按提示输两遍（不回显）一个统一初始口令，名单里所有新账号都用它（只存哈希，不限长度，仍须首次登录改）；不写口令文件，屏幕只打印“新建 N 个、已存在跳过 M 个”。

主人重设已有账号的口令（只在内网服务器上跑）：

```
scripts/radar.sh run bioradar.ops set-credential 账号名 [--must-change] [--allow-short]
```

按提示输两遍新口令（不回显，必须一致，至少 10 位）；口令不能放在命令行或环境变量里。账号必须已存在，不会新建。会换掉口令哈希、清零登录失败次数、解除锁定，并让这个账号所有旧登录立即失效。默认不要求对方再改口令（管理员给自己设时用）；加 `--must-change` 则下次登录必须先改。`--allow-short` 取消 10 位下限（口令仍不能为空）。屏幕只打印“已更新 账号名”。

## 公网放行清单与换前端包

放行清单决定公网上能碰到哪些接口，改动必须**三处同改**，内容一致：

1. 仓库 `ops/public9997/allowlist.json`（提交进版本库）；
2. 公网机 `/opt/bioradar-public9997/allowlist.json`；
3. 开发机 `~/.local/share/bioradar-m58/allowlist.json`（dev gateway 读它）。

公网机上还要有 `allowlist.py`、`public_gateway.py`、`relay.py` 的同版本。改完两个网关都要重启（开发机 `systemctl --user restart bioradar-dev-gateway`，公网机 `sudo systemctl restart bioradar-public9997`）。清单规则见 `ops/public9997/allowlist.py` 开头：只 GET/HEAD（登录、注册、退出除外），路径只含字母数字和 `_-./`，查询键逐个列明，不放任何写库、出外网、管理或调试接口。

换公网前端包：

1. `cd apps/web && VITE_PUBLIC=1 npm run build`，把 `dist/` 拷到临时目录；再 `npm run build` 还原内网版。
2. 在开发机本地起一份副本，把业务全景、数据家底、周简报、日历、查对象都打开核一遍。
3. 打包传到公网机，先备份旧的：`/opt/bioradar-public9997/dist` 改名为 `dist.prev-日期`，换上新的 `dist`，重启 `bioradar-public9997`。
4. 坏了就换回备份目录。

## 配置在哪

- 雷达与 worker、monitor：`~/.config/bioradar/radar.env`（0600，不进仓库）。模板 `ops/env.example`；Docker 方式用 `ops/.env`（`make init` 生成）。
- 专业服务：`~/.config/bioradar/planner.env`、`biocheck.env`、`mechevidence.env`。
- dev gateway：`~/.config/bioradar-m58/dev-gateway.json`；公网机：`/etc/bioradar-public9997.json`；样例见 `ops/public9997/*.example.json`。
- 变量名是 `services/bioradar/config.py` 里的设置名加 `BIORADAR_` 前缀，JSON 值要加单引号。常用键：
  `BIORADAR_DATABASE_URL`、`BIORADAR_REDIS_URL`、`BIORADAR_FABRIC_URL`、`BIORADAR_FABRIC_READ_TOKEN`、`BIORADAR_PLANNER_URL/_TOKEN`、`BIORADAR_BIOCHECK_URL/_TOKEN`、`BIORADAR_MECHEVIDENCE_URL/_TOKEN`、`BIORADAR_LLM_PROVIDER/_BASE_URL/_MODEL/_API_KEY`、`BIORADAR_ATLAS_URL/_TOKEN`、`BIORADAR_SOURCES`、`BIORADAR_MONITOR_ENABLED`、`BIORADAR_MONITOR_SOURCES`、`BIORADAR_AUTO_ANALYSIS`、`BIORADAR_DAILY_AUTO_TOKENS`、`BIORADAR_SESSION_SECRET`、`BIORADAR_DEV_CREDENTIAL`。
  可选：`BIORADAR_BIOCHECK_VERIFY`（`v2` 默认 / `v1`）、`BIORADAR_MECHEVIDENCE_CONTRACT`（`v1` 默认 / `v2`，v2 时另需 `BIORADAR_MODEL_ATTEMPT_TOKEN`）、`BIORADAR_SEMANTIC_SEARCH`、`BIORADAR_GRAPH_LOOKUP`、`BIORADAR_BACKFILL_RUN_IDS`。
- 来源能力只来自 Fabric 的 `/api/fabric/sources`（`capabilities`）：新分析和监测只用标为可选的来源。

凭据、密钥只放私有配置，不进代码、报告、前端、日志和本文件。

## 迁移（alembic）

迁移在 `db/migrations/versions/`，当前最新 `0033_judgments`。有新迁移时：

```sh
cd /data/projects/BioRadar && .venv/bin/alembic -c db/alembic.ini upgrade head
```

新增迁移用下一个顺序号。`make check-migrations` 在临时 PostgreSQL 上做 upgrade → 比对模型 → downgrade → upgrade。

## 回放评测

取一个真实事件，只用它发生前存在的材料跑检测器，判断它有没有进当周简报。不调模型，不让 Atlas 同步，判定不读时钟：

```sh
scripts/radar.sh run bioradar.research.evaluate --all          # 全部案例
scripts/radar.sh run bioradar.research.evaluate --case <id>    # 单个案例
scripts/radar.sh run bioradar.research.evaluate --check-bank   # 校验题库；另有 --check-fixtures、--report
```

案例库在 `services/bioradar/research/rules/`（`s1.json`、`s2.json` 等）。目前只有已接通的信号会真正判定，其余记为 `rule_missing` 或 `unjudged`；最后一行输出是一行 JSON。

## 测试

```sh
make test               # 全部单元测试（SQLite，Fabric、模型和各服务是替身）
make test-pg            # 真实 PostgreSQL 上的租约、冻结表（临时 postgres:17-alpine 容器）
make test-redis         # 真实 Redis 上的队列（临时 redis:7.4-alpine 容器）
make lint               # ruff，行宽 110
make metrics            # 函数 80 行 / 圈复杂度 20，例外在 scripts/metrics_exceptions.txt，只减不增
make web-check          # 前端 npm ci + vue-tsc + 构建（Docker 里的 node 22）
make check              # 以上全部
make check-install      # 临时目录里按 uv.lock 新建环境并逐个导入模块
make check-migrations
```

没有 `make` 环境时可直接 `.venv/bin/python -m pytest -q`。`tests/golden/` 是行为基线（逐字节比对），有意改行为时用 `BIORADAR_GOLDEN_UPDATE=1` 重新生成并在同一提交里审阅差异。`test-pg`、`test-redis` 只对脚本本次新建的容器运行。访问 PyPI / npm 超时时，只给那几条命令临时加 `HTTPS_PROXY` / `HTTP_PROXY`，不写进全局配置。前端要求 Node 22.12 到 23 之前。

## 目录

```
services/bioradar/     后端
  app.py               FastAPI 接口与对外出口
  config.py db.py      设置、表
  ops.py               worker、monitor 与运维命令
  adapters/            Fabric、模型、三个专业服务、来源能力
  mech/                机制评价契约（请求、回执校验、尝试账本）
  research/            分析流水线（analyses、pipeline、run/ 各阶段）、监测与专题
                       （monitor、triage、topics、groups、propositions）、简报与卡片
                       （brief、cards、schedule）、检测与回放评测（detectors、rules/、evaluate）
apps/web/              Vue 前端（Element Plus）
db/                    alembic 配置与迁移
ops/                   Docker、systemd 样例、nginx、public9997 网关
scripts/               radar.sh、test_*.sh、check_*.sh、code_metrics.py
tests/ tests_pg/ tests_redis/
```

## 一次分析是怎么跑的

```
提问 ─► plan        模型拟定待查问题 Q1..Qn 和检索词（关闭思考模式）
     ─► investigate 循环：planner 选下一步 → 雷达执行（search 检索 / read 读固定版本摘事实 F1..Fn / fetch 实时抓取）
     ─► compute     需要算数时，模型只写算式，程序用原文数值计算（A1..An）
     ─► mechanism   涉及机制时交给 MechEvidence
     ─► report      BioCheck 按槽写稿 → 按断言单元逐句核验 → 必要时修订再核验（最多两轮）
     ─► assess      模型按核验后的报告给结构化判断
```

编号全部由程序分配，模型只引用；短引由程序在原文里查找，找不到的事实丢弃；材料原文在 `evidence` 表只存一次，模型调用在 `llm_calls` 只记一次。每个阶段结束存一次进度，worker 中断后从存的阶段继续。`method=planner` 是逐步规划，`method=baseline` 是固定流程对照。报告 BioCheck 状态为 PASS 且各节齐全才算可发布，否则照常显示草稿并标「报告待核」和原因；PASS 只表示机器核验没发现问题，不等于独立复核。

接口示例（`direction` 决定检索范围；回放加带时区的 `cutoff`，另有 `replay_mode`）：

```sh
scripts/radar.sh post /api/analyses '{"question":"……","direction":"pipeline","method":"planner"}'
scripts/radar.sh get /api/analyses/<id>
```

## 开发约定

- 一个 Python 应用（FastAPI + SQLAlchemy + 一个 RQ 队列）、一个 Vue 应用、PostgreSQL、Redis。普通函数优先，不加通用 Agent、工作流平台、第二队列、插件框架和没有当前用途的抽象层。
- 模型输出要小；编号由程序分配；无效的一条丢掉并记入 notes。结构化阶段关闭思考模式。
- 进度的每个键在 `research/state.py` 声明，对外视图只输出标了 SHOWN 的字段。
- 来源以 Fabric `/api/fabric/sources` 为准，所有出口输出时统一检查可读性；来源被撤权的分析，相关正文隐藏。
- 历史回放必须带截止时间，不得用后来才知道的名称或结局作检索词。
- 租约归属在数据库（`research/lease.py`），RQ 只负责送达；这些保证只能在真实 PostgreSQL 上验证（`make test-pg`）。
- 注释说明代码今天为什么这样，不引用评审轮次或任务编号。测试覆盖真实错误，不写走过场的断言。
- 正常提交，不强推，不重写历史；开始前看 Git 状态，不覆盖别人的修改。

## 交接注意

- **合并后必须重启常驻服务**：常驻进程跑的是启动时加载的代码，合并后不重启就一直是旧代码。有新迁移先 `alembic upgrade head`，再 `uv sync --frozen`（依赖有变时），然后重启 `bioradar-api`、`bioradar-worker`、`bioradar-monitor`（timer 触发的 insight 任务每次新起进程，不必重启）。重启后看一条新产生的记录确认用的是新代码。
- 改放行清单要三处同改并重启两个网关；公网机上的 9998、9999 不是本项目的。
- 改库的操作先在测试库验证；线上库用有界查询，不做全表扫描。
- planner 要先于雷达部署（`channels` 检查）。
- 还没做的：真实模型下规模和 24 小时连续运行验收；监测分诊里的删帖、辟谣记录应直接作为专题分析种子；一份分析里只要有一条材料不可读，整份正文暂不显示（没按句子保留其余部分）。
