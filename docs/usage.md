# 使用说明

## 启动与人工录入

安装 Python 3.11+。在仓库根目录执行 `python -m lol_match_ledger ui`，或 Windows 双击 `start-ui.bat`。保持命令窗口打开；按 Ctrl+C 停止。网页只供本机操作，朋友通过腾讯共享表格查看。

1. **人员登记**：填写姓名或群内称呼，重名用不同称呼区分，无需人员 ID。游戏 ID 每行一个，显示在人员名单；填写完整账号或已确认昵称，不猜缺失编号。“截图识别账号”保留旧简称与别名供 AI 核对。改名或修改游戏 ID 时选原人员，历史记录继续归属于此人。
2. **新建比赛**：填写唯一编号、日期、BO3 / BO5 和两个固定队名。换红蓝方时仍用原队名。
3. **录入小局**：双方按姓名各选 5 人，填写英雄、K / D / A、胜方和来源；评分选填，MVP 标记选“未确认 / 非 MVP / MVP 或 SVP”。上局人员可沿用核对，数字与标记重新填写。看不清的评分留空，MVP 只按画面标记确认，不根据评分排名推断。
4. **奖金登记**：比赛结束后，口述金额默认给整场胜方每位实际参赛者（含出场替补）同额登记，按人去重，无需重复确认名单；明确指定名单或各人金额时按用户说明执行。只有“总奖金/奖金池”按总额处理，分配不明确时再核对。每次保存更新完整金额，不追加一笔，不追踪发放状态。
5. **同步腾讯**：完成接入后点击同步，成功才表示共享表格已经更新。

选择已录小局可查看和更正。更正、撤销小局及撤销奖金需确认。撤销必须保持局数连续；有奖金时，先撤销受影响奖金，再调整战绩。

AI 录入后点“刷新统计”即可。刷新统计保留小局草稿；比赛、小局或人员姓名变化时暂停保存和撤销，核对后点“重新载入小局”并确认。即使尚未刷新，保存和撤销也会检查载入版本，拒绝覆盖他人的新修改。奖金接收人已改名时，旧表单同样拒绝操作，保留金额草稿，重新选择人员核对后再保存。浏览器整页刷新、关闭网页或重新选择小局会丢失尚未保存的内容。

AI 录入的 PNG 原图按日期保存在 `screenshots/`，来源写在对应小局中。同步会将原始图片直接上传到腾讯“小局明细”：每场比赛一行，左侧日期，右侧第 1～5 局从左到右横排，最新日期在上。未打的局留空；已录但无原图的局显示“未提供原图”。比赛记录和小局明细不再单列比赛 ID；同一天有多场时，在日期下方用“第1场”“第2场”等区分。内部比赛编号仍在本地用于查重、关联和更正。图片只调整展示尺寸，不压缩原文件。本地网页仍可展开原始数据核对时间、时长、经济、伤害、评分、MVP 标记和队伍统计。人工更正评分或 MVP 可以保留原图证据，统计使用更正后的战绩值。

## 配置

无需配置也能使用。需要调整时执行 `Copy-Item config.example.toml config.toml`，然后编辑。

| 参数 | 默认值 | 用途 |
| --- | --- | --- |
| `ledger.path` | `data/ledger.sqlite3` | 本地账本 |
| `ledger.timeout` | `5.0` | SQLite 等待其他写入完成的秒数 |
| `web.port` | `8765` | 本机网页端口；0 表示自动分配 |
| `tencent.credentials` | `.secrets/tencent.json` | 授权文件路径 |
| `tencent.target` | `data/tencent-target.json` | 目标表格 ID 和链接 |
| `tencent.timeout` | `30.0` | 每个 HTTP 请求的超时秒数 |

优先级：默认值 < 配置文件 < 命令行参数。默认查找当前目录 `config.toml`；也可通过 `--config` 指定。配置中的所有路径，包括未修改的默认路径，都相对配置文件目录；命令行路径和输入 JSON 路径相对当前目录。超时必须为有限正数，端口为 0–65535 的整数；未知配置项会报错，避免拼写错误被忽略。

```powershell
python -m lol_match_ledger --config config.toml ui
python -m lol_match_ledger --db data/season.sqlite3 ui --port 8766
```

`--config`、`--db`、`--credentials`、`--target` 放在子命令前。网页与 AI 使用相同配置或同一 `--db`。同步状态自动保存到目标配置旁边；默认是 `tencent-sync.json`，自定义 `season.json` 则是 `season-sync.json`。配置中不放令牌或 Client Secret。

## AI 与命令行

日常可发日期、奖金和战绩截图（例如 `11.23 -200` 附图），AI 会录入并默认同步腾讯文档。需要时补充比赛编号、赛制、固定队名、小局编号和胜方，首次还需提供真人与账号映射。AI 不确定的账号、数字和奖金由你核对。执行规则见 [AI 录入说明](ai-entry.md)。

| 操作 | 命令（前缀均为 `python -m lol_match_ledger`） |
| --- | --- |
| 读取人员与比赛 | `context` |
| 读取某场比赛及完整已录小局 | `context --series MATCH_ID` |
| 登记人员 / 增加账号 | `players input/players.json` |
| 整场截图预检（不写入） | `entry input/records/MATCH_ID.json --dry-run` |
| 归档原图、录入整场与胜方每人奖金并同步 | `entry input/records/MATCH_ID.json --sync` |
| 新建比赛 | `series input/series.json` |
| 录入小局或整批小局 | `import input/games.json` |
| 明确更正小局 / 来源 | `import input/corrected.json --replace` |
| 补录 / 明确更正逐局位置 | `positions input/positions.json` / `positions input/positions.json --replace` |
| 撤销小局 | `delete-game MATCH_ID 3` |
| 更新完整奖金金额 | `reward MATCH_ID "姓名" 30.00` |
| 撤销奖金 | `delete-reward MATCH_ID "姓名"` |
| 查看完整统计 / 摘要 | `report` / `report --summary` |
| 离线预览共享表格 | `sync-preview` |
| 发布完整统计 | `sync` |

`import` 和 `reward` 可加 `--sync`。重复小局跳过，战绩冲突必须明确 `--replace`；整批失败全部回滚。来源或账号别名变化不算新小局；只改来源也需 `--replace`，普通重复导入保留原来源。

日常 AI 截图录入优先使用 `entry`：同一份 JSON 包含 `series`、标准格式的 `games` 数组，以及可选的 `winner_reward` 每人金额。先预检，再用 `entry ... --sync` 正式录入并同步。用户明确要求仅本地保存时，省略 `--sync`。腾讯尚未接入或同步失败时，保留本地录入并报告待同步状态；接入或故障恢复后只重试 `sync`。原图自动按日期、局号与 SHA-256 归档，比赛、战绩与胜方奖金在同一事务内保存，替补按全场实际出场者去重。回执从账本回读比分、参赛名单、人数和奖金。冲突不会覆盖；更正仍用已有的单项命令。格式、原图与预检规则见 [AI 录入说明](ai-entry.md)。

JSON 修改须先经录入或更正命令保存到账本，`sync` 才会发布这次修改；同步命令读取 SQLite，不扫描 JSON 文件。历史核对的批量预检、更正、正式 JSON 复验，以及腾讯接口读回验收统一按 [AI 工作流程](ai-entry.md#工作流程与文件职责) 执行。识别依据、用户确认和无法核实的信息保存在 `input/audits/YYYY-MM-DD.json`。

奖金只登记每人金额；不使用 `--paid`，不显示已发或待发。人员和比赛格式参考 `examples/players.json`、`examples/series.json`，小局参考 `examples/games.json`。

人员 JSON 使用 `{"players":[{"name":"小王","game_ids":["游戏账号#12345"],"accounts":["截图旧简称"]}]}`。两个列表均可省略；游戏 ID 自动登记为识别账号，`accounts` 追加旧简称或别名。提供 `game_ids` 会更新该人的完整展示列表，空数组清空展示，省略则保留；撤下展示的 ID 仍留作历史识别账号。改名使用 `{"previous_name":"小王","name":"王哥"}`，放在 `players` 数组内。重名会报错，不会把两个人自动合并。

`context` 和 `report` 使用姓名，不显示内部人员键，并返回 `game_ids` 与识别账号。腾讯四张子表均不显示人员 ID，人员名单列姓名与游戏 ID，多个 ID 换行显示；历史识别别名保留在本地。AI 修改前重新读取 `context`；修改展示列表时可带读取到的 `previous_game_ids`，列表已变化会报错。网页编辑自动校验所选人员、当前姓名与载入时的游戏 ID 列表；冲突时保留草稿，重新选择原人员核对后再保存。

成功退出码 0，输出 JSON 到 stdout；失败退出码 1，错误 JSON 到 stderr。`--help` 与交互式授权会显示文字提示。若失败结果包含 `local_saved: true`、`synced: false`，本地已经入账，修复问题后用**相同配置参数**执行 `sync`。`retry_args` 给出包含原账本与目标路径的命令参数数组，AI 可以直接用于重试。

## 离线试跑

示例是虚构数据，使用独立账本：

```powershell
python -m lol_match_ledger --db data/demo.sqlite3 players examples/players.json
python -m lol_match_ledger --db data/demo.sqlite3 series examples/series.json
python -m lol_match_ledger --db data/demo.sqlite3 import examples/games.json
python -m lol_match_ledger --db data/demo.sqlite3 reward demo-bo3 "小王" 30.00
python -m lol_match_ledger --db data/demo.sqlite3 report --summary
```

结果：甲队 2:1 获胜，小王出场 3 局，累计 KDA 为 5，奖金 30 元。重复 `import` 不增加记录。用 `--db data/demo.sqlite3 ui` 可打开同一示例账本。

## 腾讯接入

推荐使用 [腾讯文档个人 token](https://docs.qq.com/scenario/open-claw.html)，无需申请 OAuth 应用。首次执行下面的命令，按提示粘贴 token，输入不回显：

```powershell
python -m lol_match_ledger auth-token
python -m lol_match_ledger tencent-create --title "LOL 比赛账本"
python -m lol_match_ledger sync
```

token 保存在 `.secrets/tencent.json`，不放进源码、TOML 或命令行参数。也支持 `TENCENT_DOCS_TOKEN` 环境变量：`auth-token` 可将它保存到授权文件；其他腾讯命令在授权文件不存在时读取该变量，已存在的文件优先。token 失效后在腾讯页面重新获取，再执行 `auth-token`；个人 token 不使用 `refresh`。

后续人工录入后点击网页“同步腾讯”，AI 则通过相同 Python 命令发布：

```powershell
python -m lol_match_ledger import input/games.json --sync
python -m lol_match_ledger sync
```

Python 直接调用官方 MCP 接口，不需要安装腾讯 skill、Node.js 或额外 SDK。接口成功才返回 `synced: true`。新建表格命令只创建目标，首次 `sync` 再生成四张子表。同步前检查全部 PNG 原图；文件缺失、无效或超过单图 10 MB 时停止，不改远程表格。恢复归档后重新执行 `sync`。

截图核对或新增统计列发布后，按 [腾讯同步与验收](ai-entry.md#腾讯同步与验收) 从接口读回受影响数据，与 `sync-preview` 比较，并分别记录发布和读回结果。回执中的本地比分、名单和奖金是账本回读结果；远端单元格核验另行完成。

已有腾讯开放平台应用时，也保留原 OAuth 方式。在 [腾讯开放平台](https://docs.qq.com/open/developers/) 注册应用并通过审核，获得 Client ID / Client Secret，登记 HTTPS 回调地址，并申请创建文件与读写在线表格权限：

```powershell
python -m lol_match_ledger auth --client-id YOUR_CLIENT_ID --redirect-uri https://YOUR_DOMAIN/callback
python -m lol_match_ledger tencent-create --title "LOL 比赛账本"
python -m lol_match_ledger sync
```

OAuth 授权时按提示扫码，复制跳转后的完整地址。Client Secret 不回显，也可由 `TENCENT_CLIENT_SECRET` 环境变量提供。OAuth 令牌过期时执行 `refresh`。旧 OAuth 适配器仅支持文字统计；有原图时请切换个人 token，工具会在远程写入前提示。

创建命令返回共享链接。在腾讯文档中设置朋友可查看，自己保留编辑权限。配置存在时不会重复创建。同步维护四张子表：个人统计、比赛记录、小局明细、人员名单。旧“奖金明细”分页及空白“工作表1”会删除；本地奖金继续保存并计入个人统计。

个人 token 每次同步都会冻结这四张子表的标题行（第一行）和第一列，上下滚动时保留列名，左右滚动时保留姓名或日期。手动取消冻结后，下次同步会恢复；冻结设置失败也会报告同步失败，可修复后重试。旧 OAuth 接口不支持自动冻结，可在腾讯界面手动设置，或切换个人 token。

这四张子表会被完整覆盖，手改内容不会回流到账本。原图按固定单元格清空后重写，重试不会叠加图片。网络或授权失败保留本地数据；修复后执行 `sync`，重试不会重复累计。多个子表并非腾讯端事务，失败时可能短暂混合新旧结果。

同一电脑对同一表格每次只允许一个同步；不同电脑需要人为协调。提示容量不足时在腾讯界面扩展指定子表后重试，超过 10,000 行按赛季拆分账本和表格。

个人 token 接口已用独立虚构 BO3 数据完成创建、五张子表逐格读回、重复导入与同步、更正及撤销后旧行清理验证；测试数据与正式账本分开。OAuth 路径仍以模拟接口回归为主。

## 统计与备份

- 小局胜率：所在队赢的小局 / 实际参加的小局。
- 系列赛胜率：所在队赢的已结束系列赛 / 参加过的已结束系列赛；替补出场过一局即算参赛，进行中的比赛不进入分母。
- 累计 KDA：总击杀与总助攻之和 / 总死亡；有出场且无死亡显示“无死亡”，无出场显示空白。胜率无分母也显示空白。
- 场均击杀、死亡、助攻：各项累计值 / 实际出场小局数，保留 2 位小数。
- 场均评分：已录评分之和 / 已录评分小局数；评分缺失不作 0。旧账本会从已存截图评分补入，未保存评分的局仍为空。
- 胜方 MVP、败方 MVP：获得标记且所在队获胜 / 失利的次数；败方截图可能写为 SVP，两者分别统计。每队每局最多一名，最高评分不等于已确认 MVP。
- 场均 MVP：胜败方 MVP 次数之和 / 该人已明确 MVP 或非 MVP 的小局数，以百分比显示。未确认的小局不进入分母；全部未知时 MVP 次数和比例留空。`report` 的 `rated_games`、`mvp_games` 可查看已确认的评分、标记局数。
- 常用3个位置出场比例：按个人逐局位置计数，取次数最多的 3 个非空位置，各位置次数 / 个人全部出场局数，显示百分比和局数分数。并列按上单、打野、中单、下路、辅助排序；不足 3 个只列已有位置。未知位置不参与排名，单独显示待确认局数及比例；无出场留空。`report` 返回 `common_positions`、`position_games` 和 `unknown_position_games`，不会按英雄或其他字段推断缺失位置。
- 金额按整数分保存，统计从原始明细重新计算。腾讯胜率数值单位为百分数，如 66.67 表示 66.67%。
- 网页和腾讯个人统计先按累计奖金从高到低排序，同额再按场均评分从高到低排序，同额无评分的排最后，两项相同保持原顺序。系列赛指标在前，小局指标在后。
- 比赛记录按日期从新到旧排列，与小局明细一致；同日多场按场次降序。列出双方全部实际出场者，包括替补；胜方按固定双方顺序写“A队”或“B队”。“每人奖金(元)”使用已有登记：金额一致时显示每人金额，金额不同时按姓名逐项列出，未登记留空。

停止网页及录入命令后备份账本文件、目标配置和同步状态；默认都在 `data/`。同时备份 `screenshots/` 原图和 `input/` 录入 JSON。自定义路径时备份对应文件。腾讯表格不能恢复本地账本；换电脑后重新授权或安全迁移凭据。

核对且正式保存的整场录入 JSON 按比赛编号放在 `input/records/MATCH_ID.json`，纳入 Git 保存录入历史；`source` 使用正式回执里的归档截图相对路径，更正后同步更新对应 JSON。截图是原始证据，JSON 是结构化录入记录，Git 中的 JSON 不能代替原图和账本备份。

历史核对依据保存在 `input/audits/YYYY-MM-DD.json`，包含逐局依据、用户确认、更正差异、原图 SHA-256、已知限制和本地验证、腾讯发布及读回结果。其用途是追溯；重新入账仍使用 `input/records/` 的正式输入和既有人员账号数据。

`input/records/*.json` 和 `input/audits/*.json` 可由 Git 跟踪；其余 `input/` 内容、`data/`、`.secrets/`、`screenshots/` 和 `config.toml` 继续忽略。只暂存核对后的正式 JSON、审计 JSON 和本次任务文件，不提交截图、SQLite、凭据、临时报告或处理脚本。
