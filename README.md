# LoLMatchLedger

LOL 5v5 比赛账本：人工填网页，AI 识别截图生成 JSON，Python 验证、查重、统计并同步腾讯文档。支持 BO3 / BO5、同队替补、多个账号归属同一人和人工指定奖金。

日常按姓名录入和查看，无需填写人员 ID。人员名单显示姓名与游戏 ID，一个人可对应多个 ID；历史截图简称留在本地用于识别。游戏 ID 填完整账号或已确认昵称，不猜缺失编号。原图按日期归档，小局保留截图时间、时长、经济、伤害、评分和 MVP / SVP 标记。口述奖金默认是整场胜方每位实际参赛者的金额（含出场替补），按人去重登记，无需重复确认名单；明确指定时按用户说明执行。只登记奖金，不追踪发放状态。

SQLite 保存原始记录；腾讯表格供朋友查看。不生成 Excel，不内置模型，奖金按约定登记，不执行转账。运行只需 Python 3.11+，没有第三方运行依赖。

## 开始使用

在仓库根目录执行：

```powershell
python -m lol_match_ledger ui
```

Windows 也可双击 `start-ui.bat`。浏览器打开后：登记人员 → 新建比赛 → 录入小局 → 登记奖金 → 同步腾讯。

给 AI 截图时可说：

> 使用这个仓库录入截图。比赛“周末-001”，BO3，甲队对乙队，图片依次为第 1、2、3 局。先读取 context 核对账号；看不清的数字问我。录入后核对统计，已配置腾讯时再同步。

## 文档

- [使用说明](docs/usage.md)：人工操作、配置、命令、腾讯接入和备份。
- [AI 录入说明](docs/ai-entry.md)：识别步骤、JSON 格式和更正规则。
- [设计文档](docs/design.md)：模块职责、数据模型、事务与同步策略。
- [配置示例](config.example.toml)：可选，复制为 `config.toml` 后调整。

默认使用 `data/ledger.sqlite3`，网页地址为 `http://127.0.0.1:8765/`。战绩录入命令和 JSON 格式继续可用，旧账本可直接打开。奖金仅记录金额，已取消 `--paid` 发放参数。

AI 日常录入直接生成一份包含比赛、标准小局和可选每人奖金的 JSON，按比赛编号保存为 `input/records/MATCH_ID.json`，再运行 `entry input/records/MATCH_ID.json --dry-run` 预检、`entry input/records/MATCH_ID.json --sync` 保存并同步（命令前缀均为 `python -m lol_match_ledger`）。工具负责原图归档、查重、战绩与奖金事务及结果回读，无需为每场编写处理脚本。格式见 [AI 录入说明](docs/ai-entry.md)。

核对且正式保存后，将 JSON 的 `source` 改为回执中的归档相对路径，并纳入 Git 保存录入历史。截图是原始证据，JSON 是结构化录入记录；截图和 SQLite 单独备份，凭据及临时资料继续排除。更正战绩或奖金后，同时更新对应 JSON。

腾讯接入推荐个人 token，Python 同步四张子表：个人统计、比赛记录、小局明细、人员名单。小局明细每场一行，左侧日期，右侧第 1～5 局横排原图，最新比赛在上；个人统计先按累计奖金从高到低排序，同额再按场均评分从高到低排序，同额无评分的排最后，两项相同保持原顺序，并显示场均击杀、死亡、助攻、评分、胜败方 MVP 次数和场均 MVP 比例。场均按小局计算，未核对的评分或 MVP 不计为 0。接入步骤见使用说明。

使用个人 token 时，每次同步自动冻结四张子表的标题行和第一列，滚动时保留列名与姓名或日期。

## 开发验证

```powershell
python -m unittest discover -s tests -v
```

Node.js 可选，仅用于网页脚本回归测试；未安装时这部分会明确跳过。代码主要在 `lol_match_ledger/`，虚构输入在 `examples/`，输入约束在 `schemas/game.schema.json`。维护规则见 [AGENTS.md](AGENTS.md)。
