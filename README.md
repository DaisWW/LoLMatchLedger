# LoLMatchLedger

LOL 比赛账本。人工网页表单和 AI JSON 命令共用同一份账本，Python 工具负责入账、查重、计算统计和同步腾讯共享表格。

你负责录入，朋友通过同一个腾讯表格链接查看。日常不需要打开本地表格，也不生成 Excel。

## 第一版能力

- 两个录入入口：人工用本机网页表单，AI 用标准 JSON 和命令行。
- 登记人员、游戏账号及改名后的别名；按真人汇总多个账号。
- 标准 5v5 小局录入，按固定队名归属，支持同队替补。
- BO3/BO5 自动计分、判断结束，阻止缺局、超出已结束系列赛的小局和同人换边。
- 原始 K/D/A 汇总，统计出场局数、小局胜率、参赛场次和系列赛胜率。
- 每人指定奖金，分别记录应得、已发、待发；金额按整数分保存。
- 同一比赛小局重复录入跳过，数据冲突必须明确更正，批量失败整体回滚。
- 腾讯账号授权、令牌刷新、创建在线表格和同步五个工作表。
- 同步失败保留本地数据；重新同步更新完整统计，并清理已撤销记录对应的旧行。

截图识别由现有 AI 会话完成。本工具不内置模型调用，也不获取国服战绩 API。

## 运行

安装 Python 3.11 或以上版本。在仓库根目录执行，不需要安装第三方运行依赖：

```powershell
python -m lol_match_ledger --help
python -m lol_match_ledger init
```

也可以执行 `python -m pip install -e .` 安装命令入口，随后使用 `lol-ledger`。

命令结果使用 JSON；交互式授权另有操作提示。成功退出码为 0，失败退出码为 1。全局参数 `--db`、`--credentials`、`--target` 必须放在子命令前。

## 人工录入：双击启动

Windows 双击仓库里的 `start-ui.bat`，自动打开 `http://127.0.0.1:8765/`。保持启动的命令窗口打开，关闭后录入台停止运行，已保存的记录仍在。也可以从终端启动：

```powershell
python -m lol_match_ledger ui
```

1. **人员登记**：填写姓名 / 群内称呼和截图中的准确账号，多个账号每行一个。双方选手都需登记。后来改名或增加账号，选择已有人员再保存，不重新建人。
2. **新建比赛**：填写比赛名称 / 唯一编号、日期、BO3 或 BO5，以及两个固定队名，保存后进入小局录入。
3. **录入小局**：选择比赛和下一局，双方各选择 5 人，填写英雄与 K / D / A、胜方和来源，点击保存。账号可以沿用上局供核对，数字不能留空，也不会自动补 0。
4. **奖金登记**：整场结束后选择比赛和参赛人员，填写应得总额与累计已发总额。红包实际发出后更新已发金额；保存金额是更新完整金额，不是增加一笔。
5. **统计总览 / 同步腾讯**：本地保存后统计自动更新。腾讯接入完成后，点击右上角“同步腾讯”，成功才表示朋友的共享表格已经更新。

查看或更正小局时，在“录入小局”选择已录局，会载入现有数据。保存更正、撤销小局和撤销奖金需要明确确认。撤销小局须保持小局连续；更正使奖金失去有效比赛或参赛人员时，会要求先撤销相关奖金。录入报错时表单内容保留。

录入台只监听本机，不是供朋友访问的网站；朋友查看腾讯共享表格。刷新网页或关闭网页会丢失尚未保存的填写内容，保存完成的数据不会丢失。

AI 和网页都默认使用 `data/ledger.sqlite3`。AI 录入期间网页可以保持打开，点击“刷新统计”读取最新数据。自定义账本时，两边使用同一 `--db` 路径。端口被占用可使用 `ui --port 8766`。

## AI 录入：发截图

把截图交给有本机仓库访问权限的 AI，说明比赛、赛制、固定队名、每张图的局数及胜方。AI 按 [AI 录入说明](docs/ai-entry.md) 识别账号、英雄、K / D / A，保存 JSON 并执行工具命令；清楚的信息直接录入，模糊数字与未知账号需要核对。

首次使用可这样说明：

> 使用 `C:\Workspace\Git\LoLMatchLedger` 录入这些截图。比赛“周末友谊赛-001”，BO3，甲队对乙队，截图依次为第 1、2、3 局。先核对人员账号映射，看不清的数字问我；录入后更新统计，腾讯已配置时再同步。

第一次还需提供“真人姓名 ↔ 游戏账号”对应关系。奖金单独指定，例如“小王这场应得 30 元，已发 10 元”，不能从截图推断。工具不内置图片识别或截图上传按钮；AI 入口是结构化 JSON 命令。

**腾讯接入状态**：代码与模拟验证已经具备，目前尚未配置正式授权、创建真实共享表格或验证线上写入。可以先用两个入口录入；腾讯接入后再发布已有统计。

## 离线试跑一场 BO3

示例中人员和战绩均为虚构。用独立的演示账本，避免混入正式记录：

```powershell
python -m lol_match_ledger --db data/demo.sqlite3 players examples/players.json
python -m lol_match_ledger --db data/demo.sqlite3 series examples/series.json
python -m lol_match_ledger --db data/demo.sqlite3 import examples/games.json
python -m lol_match_ledger --db data/demo.sqlite3 reward demo-bo3 p01 30.00 --paid 10.00
python -m lol_match_ledger --db data/demo.sqlite3 report --summary
python -m lol_match_ledger --db data/demo.sqlite3 sync-preview
```

示例结果：甲队 2:1 获胜。小王出场 3 局、小局胜率 2/3、系列赛胜率 100%、累计 KDA 为 5、待发奖金 20 元。重复运行 `import` 不会增加记录。

## 接入腾讯共享表格

第一版使用腾讯官方 Open API。需要在 [腾讯开放平台](https://docs.qq.com/open/developers/) 注册开发者，创建应用并通过审核，取得 Client ID / Client Secret，并登记一个 HTTPS 授权回调地址。应用需要具备创建文件、读写在线表格的权限。普通腾讯账号登录本身不等于已经具备 API 凭据。

1. 执行交互式授权，扫码后复制浏览器跳转的完整地址：

```powershell
python -m lol_match_ledger auth --client-id YOUR_CLIENT_ID --redirect-uri https://YOUR_REGISTERED_DOMAIN/callback
```

Client Secret 通过不回显输入读取，也可以使用 `TENCENT_CLIENT_SECRET` 环境变量。授权令牌保存到已被 Git 忽略的 `.secrets/tencent.json`，不会在命令结果中输出。

2. 创建专用于本工具的在线表格，并发布正式账本：

```powershell
python -m lol_match_ledger tencent-create --title "LOL 比赛账本"
python -m lol_match_ledger sync
```

`tencent-create` 返回共享链接并保存接口文件 ID；配置存在时拒绝重复创建。同步生成 `个人统计`、`比赛记录`、`小局明细`、`奖金明细`、`人员名单`。在腾讯文档界面把链接权限设成朋友可查看，自己保留编辑权限；脚本不自动开启公开访问。

3. 日常录入后同步：

```powershell
python -m lol_match_ledger import input/game.json --sync
python -m lol_match_ledger reward MATCH_ID PLAYER_ID 30.00 --paid 10.00 --sync
```

如果返回 `local_saved: true`、`synced: false`，本地已入账，修复网络或授权后直接运行 `sync` 即可。授权过期执行 `python -m lol_match_ledger refresh`。

腾讯表格是发布结果。脚本会覆盖上述五个工作表，从表格手改的数据不会回流到内部账本；战绩更正和奖金修改应通过本工具完成。其他命名的子表不被修改。发布多个子表不是腾讯端事务，失败时线上可能短暂出现新旧结果混合，成功重试后会恢复一致。

腾讯 V3 单次更新限制为 1,000 行、200 列、10,000 单元格，每个批量最多 5 个操作，工具会自动分块。创建子表同样受 10,000 单元格限制，工具会遵守限制创建初始容量。工作表行列不足时返回具体扩展要求，请在腾讯界面扩展后重试。单个工作表超过 10,000 行时，第一版要求按赛季使用独立账本和专用表格。

官方 MCP 也提供表格编辑能力，但本仓库第一版没有实现 MCP 登录和传输适配。这里的同步命令需要上面的 Open API 授权。

## 正式数据与更正

人员和比赛文件结构参考 `examples/players.json`、`examples/series.json`。每小局可以是一个 JSON 对象，也可以按小局顺序提供数组；格式见 [AI 录入说明](docs/ai-entry.md) 和 `schemas/game.schema.json`。

```powershell
python -m lol_match_ledger players input/players.json
python -m lol_match_ledger series input/series.json
python -m lol_match_ledger import input/game.json
python -m lol_match_ledger import input/corrected-game.json --replace
python -m lol_match_ledger delete-game MATCH_ID 3
python -m lol_match_ledger delete-reward MATCH_ID PLAYER_ID
python -m lol_match_ledger sync
```

添加账号别名时，使用原人员 ID 再导入即可，旧账号映射保留；账号不能被静默转给别人。同一局必须包含双方各 5 人，未知账号先登记，不自动猜测是谁。`source` 保存截图的文件名或来源描述，不自动上传图片。

奖金金额每次是完整金额的更新，`--paid` 也是累计已发金额，不是本次新增金额。未填写 `--paid` 时会设为 0。整场结束且实际参赛的人才能登记奖金。更正不能让已有奖金变成未结束比赛或未参赛人员的奖励；需要时先撤销奖金、调整小局，再重新登记奖金。

## 统计口径

- 出场局数：实际参加的小局数。参赛场次：实际参加过的系列赛去重数。
- 小局胜率：个人所在队赢的小局 / 个人实际参加的小局。
- 系列赛胜率：所在队赢的已结束系列赛 / 个人参加过的已结束系列赛；进行中的系列赛不进入分母。替补参加过一局就算参加该系列赛。
- 累计 KDA：(总击杀 + 总助攻) / 总死亡；有出场但总死亡为 0 显示“无死亡”，无出场显示空白。
- 胜率无分母时显示空白。腾讯表格的胜率数值单位为百分数，例如 66.67 表示 66.67%。
- 奖金按人工指定金额累计，不根据胜方、KDA 或出场自动分配，不执行红包转账。

## 本地文件

- `data/ledger.sqlite3`：内部账本，保留原始明细以便查重和重算。
- `data/tencent-target.json`：共享表格接口 ID 和链接。
- `data/tencent-sync.json`：已上传区域及最近一次同步是否完整。
- `.secrets/tencent.json`：腾讯令牌。
- `input/`、`screenshots/`：用户输入与截图，可自行创建。

这些目录均不提交 Git。腾讯表格无法自动恢复本地账本，换电脑前请在工具未运行时备份 `data/`；凭据另行授权或安全迁移。

## 验证与接口来源

```powershell
python -m unittest discover -s tests -v
```

自动化测试覆盖 BO3/BO5、替补、重复和冲突、原子回滚、累计 KDA、奖金精度、腾讯请求和分块、失败重试及旧行清理。腾讯相关测试使用模拟接口；首次正式使用必须在授权后验证实际创建和同步，不能把模拟测试通过当成真实在线验证。

接口依据：[OAuth 授权](https://docs.qq.com/open/document/app/oauth2/)、[创建文档](https://docs.qq.com/open/document/app/openapi/v2/file/files/create.html)、[V3 批量更新](https://docs.qq.com/open/document/app/openapi/v3/sheet/batchupdate/update.html)、[请求结构与限制](https://docs.qq.com/open/document/app/openapi/v3/sheet/batchupdate/request.html)。
