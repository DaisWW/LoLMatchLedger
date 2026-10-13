# 设计文档

## 目标与边界

同一份本地账本支持人工网页和 AI JSON 录入。Python 负责确定性校验、查重、统计与发布；AI 负责识别和核对截图，不直接写数据库或共享表格。

标准 5v5，BO3 / BO5，系列赛内队名固定，允许同队替补。奖金由人指定，不推导分配方案，不执行转账。Python 3.11+，运行时只使用标准库。

## 目录与职责

```text
lol_match_ledger/
  __main__.py          # python -m 入口
  cli.py               # 命令参数与 JSON 输出
  app.py               # 人工、AI 共用的应用操作
  config.py            # 默认值、TOML、命令行覆盖
  domain.py            # 纯校验、金额、输入规范化与比赛计分
  ledger.py            # SQLite 写入、查重与事务
  schema.sql           # 数据表定义
  reports.py           # 原始明细读取、统计、AI 上下文
  errors.py            # 可展示错误与部分成功结果
  jsonio.py            # JSON 读取和原子文件替换
  tencent/
    auth.py            # 个人 token 配置、OAuth 与凭据读取
    client.py          # 旧版 OAuth HTTP 协议与固定限制
    mcp.py             # 个人 token 的 MCP 传输与表格适配
    tables.py          # 报表转四张共享子表
    images.py          # 归档 PNG 预检、原字节与展示尺寸
    sync.py            # 同步互斥、分块、旧行清理与状态
  web/
    server.py          # 本机 HTTP、请求校验与静态资源
    static/            # index.html、styles.css、app.js
docs/                  # 使用、AI 操作与本设计
examples/              # 可直接运行的虚构 JSON
schemas/               # 小局 JSON 格式约束
tests/                 # 标准库 unittest 与可选网页脚本测试
```

```mermaid
flowchart LR
    Human[人工网页] --> HTTP[web/server.py]
    AI[AI / 终端] --> CLI[cli.py]
    HTTP --> App[app.py]
    CLI --> App
    App --> Ledger[ledger.py]
    Ledger --> Domain[domain.py]
    Ledger --> Reports[reports.py]
    Ledger --> DB[(SQLite)]
    Reports --> DB
    App --> Tencent[tencent/]
    Tencent --> Shared[腾讯共享表格]
```

入口只负责协议转换，不复制业务校验。`Application` 管理操作与同步顺序，`Ledger` 是唯一业务写入入口。域函数不访问数据库或网络，报表转换不访问腾讯。配置一次加载为不可变 `Settings`。

保持小模块和具体函数，不引入 ORM、依赖注入容器、通用仓储接口或多套领域模型。JSON 边界使用字典，数据库写入使用命名列和命名参数；只对需要独立测试或复用的职责拆分文件。

## 数据模型与查重

| 表 | 唯一键 | 保存内容 |
| --- | --- | --- |
| `players` | 内部稳定键 | 真人姓名 / 群内称呼 |
| `accounts` | 去空白后账号的 `casefold()` | 显示账号与所属人员 |
| `series` | 比赛 ID | 日期、赛制、两个固定队名 |
| `games` | 比赛 ID + 小局编号 | 胜方、来源、业务指纹 |
| `performances` | 比赛 ID + 小局编号 + 内部人员键 | 原账号（人工未提供时为空）、队伍、英雄、K / D / A |
| `game_screenshots` | 比赛 ID + 小局编号 | 截图原始数据 JSON，外键关联小局 |
| `rewards` | 比赛 ID + 内部人员键 | 个人奖金整数分 |

对外按姓名定位人员，新登记自动生成内部键；已有键继续沿用，无需迁移历史账本。姓名不作为数据库主键，改名通过 `previous_name` 定位原人员，战绩、奖金及查重指纹不变。登记时在写锁内检查重名；旧账本重名时拒绝含糊的姓名操作，要求用不同称呼区分。旧版显式 ID 输入仍兼容。

游戏账号可选，但截图识别需已确认的账号映射。账号不得转给别人；同一姓名再次登记追加账号，姓名与账号同时提供时必须一致。人工按姓名录入不会猜测游戏账号。比赛编号内容不同则拒绝。小局指纹是胜方和按内部人员键排序的真人、队伍、英雄、K / D / A 的 SHA256，不包含来源、账号别名或选手输入顺序。

同键同指纹为 `unchanged`，冲突需 `replace=true`。来源更正同样需明确替换，普通重复输入保留原来源。截图原始数据另作比较，已有小局的原始数据变化须明确替换；人工只更正战绩时保留原始数据。撤销小局级联删除对应截图数据，归档图片不删除。

截图时间、时长、队伍汇总与选手经济/伤害/评分保存在一张附表，不增加大量可空列。k 单位是截图近似显示值，保留字符串；目标计数按图标顺序记录，不推断含义。原图按日期存入 `screenshots/`，`games.source` 保存路径。腾讯按日期倒序直接展示原图，每个小局一个固定图片格。原图按已确认账号映射核对真人，允许同人别名，拒绝同人重复。

指纹序列化方式和原数据表沿用旧版，新增截图附表通过 `CREATE TABLE IF NOT EXISTS` 创建，不重写旧数据。旧 `rewards.paid_cents` 列仅为兼容旧账本保留，更新奖金不修改其历史值，所有入口和报表不再追踪发放状态。

## 校验与事务

所有写入统一使用 `BEGIN IMMEDIATE`，在读取账号归属、比赛结束状态或参赛资格前获得写锁；成功提交，异常整体回滚。整批小局在一次事务内写入，最后统一检查连续局数、提前结束、跨队和奖金有效性，返回的比赛状态在同一事务内产生。

每局完整 10 人、双方各 5 人，同一真人不能出现两次。小局从 1 连续编号，达到先赢 2 / 3 局后禁止追加。更正和撤销不能留下不连续小局或无效奖金。

金额用 Decimal 精确转换为整数分，不接受舍入后才合法的金额。奖金必须非负，上限为 10,000,000,000 元。口述金额默认是指定人员每人金额，分配规则仍由用户决定；不跟踪已发或待发。

读报表使用独立 `BEGIN` 快照，所有原始查询看到同一时刻的数据。人员、别名、小局和奖金一次批量读取后按人员分组，不逐人查询和反复扫描所有明细。汇总永不作为下一次统计输入。

不添加空迁移框架。当前扩展只增加附表，并用旧账本兼容测试验证；将来修改现有列时，须随变更提供明确迁移。

## 录入与错误协议

网页 POST 和命令行文件在入口转换为同一应用请求。网页选人、奖金命令和 AI 输入使用姓名。`context`、`report` 和网页 `state` 去掉内部人员键，截图资料也按姓名关联。`context` 返回姓名、账号映射和比赛状态；指定比赛后附完整的小局 JSON 及 `next_game`，结束时为 null，可用于 AI 核对和重新导入。

成功结果含 `ok: true`。输入、存储和接口错误由入口转换为 `ok: false`，命令行返回 1。本地提交后同步失败用专用 `SyncFailed` 标记，并返回 `local_saved: true`、`synced: false` 和保留原路径的 `retry_args`；只需重试同步，不能重新追加金额。

网页仅监听 127.0.0.1，校验 Host、Origin 和页面随机令牌，JSON 请求限制 1 MB。静态资源有固定路由，脚本使用 CSP nonce，数据展示转义。网页 `state` 单独提供不展示的人员引用映射；改名提交稳定引用和原姓名，在写锁内拒绝过期表单。`report` 和 `context` 仍只使用姓名。每次操作短暂打开账本连接，HTTP 请求串行执行；SQLite 协调其他进程的写入。

页面保留小局草稿和加载时的数据快照。刷新发现比赛或该局变化后阻止保存与撤销，重新载入需用户确认。确认更正是人工入口的操作步骤；CLI 通过 `--replace` 明确更正。它们共用账本冲突规则，网页快照保护不构成跨电脑同步机制。

## 腾讯发布与配置

获得按目标文件 ID 区分的本机 OS 文件锁后读取完整报表，锁随成功、失败和进程退出释放。依次完整写四张子表；重试覆盖原位置，撤销后写空旧行，避免重复累计。奖金仍在本地计算，旧“奖金明细”及验证为空的“工作表1”删除，之后不再生成。空白检查同时核对单元格和浮动图片、图表等独立对象；OAuth 无法核对独立对象，保留默认分页。

腾讯所有子表以姓名展示人员，不发布内部人员键。人员名单只列姓名，本地保留识别所需账号别名。个人统计按奖金、系列赛胜率、小局胜率、出场局数依次降序；比赛记录聚合实际全体队员，包括替补，胜方映射 A/B。列数减少时按历史同步范围写空旧列。

图片在任何远程写入前统一预检 PNG、尺寸和 10 MB 上限；原字节 base64 通过 `insert_image` 上传，不压缩。每次清空图片列后重写，避免重试叠加，旧行高度同时恢复。展示宽度固定 720 px，行高按原图比例设置。普通 MCP 请求仍按 900 KB 分块，只有图片工具放宽至单图上限所需的 base64 请求大小。OAuth 不支持这一图片写入，有原图时在预检阶段提示切换个人 token。

每次上传前原子保存最大已触及范围和 `complete: false`；只有所有接口请求成功才记录 `complete: true`。腾讯没有跨子表事务，失败可能部分更新，完整重试恢复一致。本机文件锁不协调不同电脑。

`Application` 按凭据格式选择适配器：`token` 使用官方文档 MCP（创建文件）及独立 Sheet MCP（子表和单元格操作）；OAuth 的 Client ID / Open ID / Access Token 使用原 Open API。两种适配器共用现有快照发布、锁、分块和失败状态，不复制业务统计。

OAuth API 的 1,000 行、200 列、10,000 单元格及单批 5 操作集中在 `client.py`，发布层沿用这些保守上限。MCP 适配器额外按 UTF-8 请求体字节拆分，预留余量低于腾讯建议的 1 MB。文字明确写为 STRING，数字写为 NUMBER，空字符串覆盖旧单元格；不使用会自动识别公式且跳过空值的 CSV 写入。子表网格容量和已用范围分开处理；接口未提供已用范围时按完整网格清理。

MCP 初始化后使用 JSON-RPC 调用固定工具，支持 JSON、SSE 和会话标头。只有传输、协议和工具业务结果均成功才接受写入；HTTP 不自动重试写请求，失败交给显式 `sync` 重试。错误不输出令牌、URL 或响应正文。

配置只含文件路径、网页端口、SQLite 和 HTTP 超时。默认不配置即可启动；路径解析和覆盖规则见 [使用说明](usage.md)。目标与凭据分开，同步状态路径由目标配置派生。token 和 Client Secret 只从环境或不回显输入获得；凭据文件不存在时允许从 `TENCENT_DOCS_TOKEN` 读取个人 token。

## 验证

执行 `python -m unittest discover -s tests -v`。覆盖赛制、替补、查重、更正、回滚、统计快照、并发奖金、金额精度、配置、AI 上下文、HTTP 入口、腾讯分块与失败重试。安装 Node.js 后同一命令执行真实页面脚本的草稿回归；无 Node 时明确跳过。

腾讯自动化测试使用模拟接口，覆盖 MCP 初始化、JSON/SSE、业务失败、脱敏、带类型写入、请求体分块和失败重试。个人 token 已完成主文档四张子表读回、12 张原图上传、重复同步及旧行旧列清理的真实验证；OAuth 路径未完成真实联调。浏览器里的图片展示效果尚未现场核对。发布前还应检查安装包包含 `schema.sql` 和网页资源，并用浏览器验证外部脚本与 CSP 可正常工作。

协议来源：[腾讯官方 MCP 说明包](https://cdn.addon.tencentsuite.com/static/tencent-docs.zip)（`references/manage_references.md`、`sheet/api/mcp-api.md`）与服务的 `tools/list`；[OAuth](https://docs.qq.com/open/document/app/oauth2/)、[创建文件](https://docs.qq.com/open/document/app/openapi/v2/file/files/create.html)、[V3 更新](https://docs.qq.com/open/document/app/openapi/v3/sheet/batchupdate/update.html)、[请求限制](https://docs.qq.com/open/document/app/openapi/v3/sheet/batchupdate/request.html)。
