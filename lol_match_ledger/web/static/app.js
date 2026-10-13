const TOKEN = document.getElementById("ledger-token").content;
const $ = id => document.getElementById(id);
const esc = value => String(value ?? "").replace(/[&<>"']/g, char => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[char]));
let state, gameNumber, confirmationResolve, busy = false;
let gameSnapshot, gameStale = false;
let personRef, rewardRef;
const newId = prefix => prefix + crypto.randomUUID();
const currentSeries = () => state.report.series.find(s => s.id === $("game-series").value);
const percent = value => value == null ? "—" : (value * 100).toFixed(2) + "%";
const decimal = value => value == null ? "—" : value.toFixed(2);

function message(text, error = false) {
  $("message").hidden = false;
  $("message").className = "notice " + (error ? "error" : "success");
  $("message").textContent = text;
}
function confirmAction(text) {
  $("confirmation-text").textContent = text;
  $("confirmation").showModal();
  $("cancel-action").focus();
  return new Promise(resolve => confirmationResolve = resolve);
}
function finishConfirmation(accepted) {
  $("confirmation").close();
  confirmationResolve(accepted);
  confirmationResolve = undefined;
}
async function api(path, document) {
  const response = await fetch("/api/" + path, {
    method: document === undefined ? "GET" : "POST",
    headers: {"Content-Type":"application/json", "X-Ledger-Token":TOKEN},
    body: document === undefined ? undefined : JSON.stringify(document)
  });
  const result = await response.json();
  if (!response.ok || !result.ok) throw new Error(result.error || "操作失败");
  return result;
}
async function action(operation) {
  if (busy) return;
  busy = true;
  document.body.classList.add("busy");
  try { await operation(); }
  catch (error) { message("操作未完成：" + error.message + "。表单内容保留，可刷新统计核对已入账记录。", true); }
  finally { busy = false; document.body.classList.remove("busy"); }
}
function showTab(id) {
  document.querySelectorAll("main > section").forEach(section => section.hidden = section.id !== id);
  document.querySelectorAll("nav button").forEach(button => {
    if (button.dataset.tab === id) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
}
function options(element, entries, placeholder, selected = element.value) {
  element.replaceChildren(new Option(placeholder, ""), ...entries.map(([value, label]) => new Option(label, value)));
  element.value = entries.some(([value]) => value === selected) ? selected : "";
}
function table(id, headings, rows) {
  $(id).innerHTML = rows.length ? "<table><thead><tr>" + headings.map(h => "<th>" + esc(h) + "</th>").join("") + "</tr></thead><tbody>" +
    rows.map(row => "<tr>" + row.map(cell => "<td>" + esc(cell).replace(/\n/g, "<br>") + "</td>").join("") + "</tr>").join("") + "</tbody></table>" : "<p class='muted'>还没有记录。</p>";
}
function playerOptions() {
  return state.report.players.map(p => [p.name, p.name]);
}
function playerOrder(a, b) {
  return Number(b.reward) - Number(a.reward) || (b.series_win_rate ?? -1) - (a.series_win_rate ?? -1) ||
    (b.game_win_rate ?? -1) - (a.game_win_rate ?? -1) || b.games - a.games ||
    (a.name < b.name ? -1 : a.name > b.name ? 1 : 0);
}
async function reload() {
  state = await api("state");
  const {players, series} = state.report;
  $("series-count").textContent = series.length;
  $("game-count").textContent = series.reduce((sum, s) => sum + s.games, 0);
  $("reward-total").textContent = players.reduce((sum, p) => sum + Number(p.reward), 0).toFixed(2);
  table("player-stats", ["姓名", "奖金（元）", "参赛场次", "系列赛胜场", "系列赛胜率", "出场局数", "小局胜场", "小局胜率", "击杀", "死亡", "助攻", "累计 KDA",
    "场均击杀", "场均死亡", "场均助攻", "场均评分", "胜方 MVP（次）", "败方 MVP（次）", "场均 MVP"],
    [...players].sort(playerOrder).map(p => [p.name, p.reward, p.series, p.series_wins, percent(p.series_win_rate), p.games, p.game_wins,
      percent(p.game_win_rate), p.kills, p.deaths, p.assists, p.kda == null ? (p.games ? "无死亡" : "—") : p.kda.toFixed(2),
      decimal(p.avg_kills), decimal(p.avg_deaths), decimal(p.avg_assists), decimal(p.avg_rating),
      p.winner_mvp ?? "—", p.loser_mvp ?? "—", percent(p.mvp_rate)]));
  const teamMembers = new Map();
  state.report.games.forEach(g => {
    if (!teamMembers.has(g.series_id)) teamMembers.set(g.series_id, new Map());
    const teams = teamMembers.get(g.series_id);
    if (!teams.has(g.team)) teams.set(g.team, new Set());
    teams.get(g.team).add(g.name);
  });
  const members = (s, team) => [...(teamMembers.get(s.id)?.get(team) || [])].sort().join("、");
  table("series-stats", ["日期", "赛制", "A队队员", "B队队员", "A胜局", "B胜局", "胜方", "每人奖金（元）"], [...series].reverse().map(s =>
    [state.report.series_labels[s.id], s.format, members(s, s.team_a), members(s, s.team_b), s.score_a, s.score_b,
      s.winner === s.team_a ? "A队" : s.winner === s.team_b ? "B队" : "", state.report.series_rewards[s.id] ?? ""]));
  table("roster", ["姓名", "游戏ID"], players.map(p => [p.name, p.game_ids.join("\n")]));
  options($("person-select"), [["new", "＋ 登记新人员"], ...players.map(p => ["person:" + state.player_refs[p.name], p.name])], "请选择", $("person-select").value || "new");
  const matches = [...series].reverse();
  const label = s => s.id + " · " + s.team_a + " " + s.score_a + ":" + s.score_b + " " + s.team_b + (s.winner ? " · 已结束" : "");
  options($("game-series"), matches.map(s => [s.id, label(s)]), "请选择比赛", $("game-series").value || matches[0]?.id);
  const completed = matches.filter(s => s.winner);
  options($("reward-series"), completed.map(s => [s.id, label(s)]), "请选择已结束比赛", $("reward-series").value || completed[0]?.id);
  document.querySelectorAll("#game-rows select[data-key='name']").forEach(select => options(select, playerOptions(), "请选择选手"));
  $("tencent-status").textContent = state.tencent.message;
  $("sync").disabled = !state.tencent.configured;
  $("shared-link").hidden = !state.tencent.url;
  if (state.tencent.url) $("shared-link").href = state.tencent.url;
  refreshRewardOptions();
  refreshGame();
}
function preparePerson() {
  const person = state.report.players.find(p => "person:" + state.player_refs[p.name] === $("person-select").value);
  personRef = person ? {id:state.player_refs[person.name], previous_name:person.name, previous_game_ids:[...person.game_ids]} : undefined;
  $("person-name").value = person?.name || "";
  $("person-game-ids").value = person?.game_ids.join("\n") || "";
  $("person-accounts").value = person?.accounts.join("\n") || "";
}
function gameEntries(series) {
  const entries = [];
  if (!series.winner) entries.push(["new", "下一局 · 第 " + (series.games + 1) + " 局"]);
  for (let n = 1; n <= series.games; n++) entries.push([String(n), "第 " + n + " 局 · 查看 / 更正"]);
  return entries;
}
function gameRevision() {
  return state.game_revisions[currentSeries()?.id]?.[gameNumber];
}
function refreshGame() {
  const series = currentSeries();
  if (!series) return;
  gameStale = gameStale || Boolean(gameSnapshot && gameSnapshot !== gameRevision());
  const entries = gameEntries(series);
  let selected = $("game-select").value;
  if (gameStale && (selected === "new" || !entries.some(([value]) => value === selected))) {
    selected = "stale";
    entries.unshift([selected, "第 " + gameNumber + " 局 · 草稿待核对"]);
  }
  options($("game-select"), entries, "请选择小局", selected);
  $("reload-game").hidden = !gameStale;
  $("save-game").disabled = gameStale || !selected;
  if (gameStale) {
    $("delete-game").hidden = true;
    $("game-hint").textContent = "这场比赛或小局已更新，草稿仍保留，暂不能保存或撤销。请核对后点击“重新载入小局”，或选择最新小局；重新载入会清除当前草稿。";
  }
}
function prepareGame(selected) {
  const series = currentSeries();
  $("game-fields").hidden = !series;
  $("game-fields").disabled = !series;
  if (!series) return;
  const entries = gameEntries(series);
  const selection = entries.some(([value]) => value === selected) ? selected : (series.winner ? String(series.games) : "new");
  options($("game-select"), entries, "请选择小局", selection);
  loadGame();
}
function loadGame() {
  const series = currentSeries();
  const mode = $("game-select").value;
  const wasStale = gameStale;
  gameStale = false;
  gameSnapshot = undefined;
  $("reload-game").hidden = true;
  $("save-game").disabled = !series || !mode;
  $("screenshot-data").hidden = true;
  if (!series || !mode) { $("game-rows").replaceChildren(); $("delete-game").hidden = true; gameNumber = null; return; }
  const editing = mode !== "new";
  gameNumber = editing ? Number(mode) : series.games + 1;
  gameSnapshot = gameRevision();
  const rows = state.report.games.filter(g => g.series_id === series.id && g.game_number === (editing ? gameNumber : series.games));
  const screenshot = editing && state.report.screenshots?.find(g => g.series_id === series.id && g.game_number === gameNumber)?.screenshot;
  if (screenshot) {
    $("screenshot-data").hidden = false;
    $("screenshot-summary").textContent = screenshot.time + " · " + screenshot.duration_minutes + " 分钟 · 顶部击杀 " + screenshot.headline;
    table("screenshot-players", ["姓名", "原图显示名", "经济（原值）", "英雄伤害（原值）", "评分", "MVP 标记"],
      screenshot.players.map(p => [p.name, p.display_name, p.gold, p.damage, p.rating,
        p.mvp == null ? "未确认" : p.mvp ? "MVP / SVP" : "无"]));
    table("screenshot-teams", ["队伍", "K / D / A", "经济（原值）", "目标计数（画面顺序）"],
      Object.entries(screenshot.teams).map(([name, t]) => [name, [t.kills,t.deaths,t.assists].join(" / "), t.gold, t.objectives.join(" / ")]));
  }
  options($("game-winner"), [series.team_a, series.team_b].map(team => [team, team]), "请选择胜方", editing ? rows[0]?.winner : "");
  $("game-source").value = editing ? rows[0]?.source || "人工录入" : "人工录入";
  $("save-game").textContent = editing ? "保存第 " + gameNumber + " 局更正" : "录入第 " + gameNumber + " 局";
  $("delete-game").hidden = !editing;
  $("game-hint").textContent = editing ? "已载入已录战绩，修改后保存会要求确认。撤销小局须保持从第 1 局起连续，已有奖金时可能需先撤销奖金。" : "双方各按姓名选 5 人；沿用上局人员供核对，英雄和数字重新填写。看不清的数字请核实后再录，0 也需要明确填写。";
  $("game-rows").innerHTML = [series.team_a, series.team_b].flatMap(team => {
    const previous = rows.filter(g => g.team === team);
    return Array.from({length:5}, (_, index) => {
      const row = previous[index];
      const label = esc(team + " " + (index + 1));
      const mvp = editing ? row?.mvp : null;
      return "<tr data-team='" + esc(team) + "'><td>" + esc(team) + " · " + (index + 1) + "</td><td><select required data-key='name' aria-label='" + label + " 姓名' data-name='" + esc(row?.name || "") + "' data-account='" + esc(editing ? row?.account || "" : "") + "'></select></td>" +
        ["champion", "kills", "deaths", "assists"].map(key => "<td><input required data-key='" + key + "' aria-label='" + label + " " + ({champion:"英雄",kills:"击杀",deaths:"死亡",assists:"助攻"}[key]) + "' " + (key === "champion" ? "type='text'" : "type='number' min='0' step='1'") + " value='" + esc(editing ? row?.[key] ?? "" : "") + "'></td>").join("") +
        "<td><input data-key='rating' aria-label='" + label + " 评分' type='number' min='0' step='any' value='" + esc(editing ? row?.rating ?? "" : "") + "'></td>" +
        "<td><select data-key='mvp' aria-label='" + label + " MVP 标记'><option value=''" + (mvp == null ? " selected" : "") + ">未确认</option><option value='false'" + (mvp === false ? " selected" : "") + ">非 MVP</option><option value='true'" + (mvp === true ? " selected" : "") + ">MVP / SVP</option></select></td></tr>";
    });
  }).join("");
  document.querySelectorAll("#game-rows select[data-key='name']").forEach(select => options(select, playerOptions(), "请选择选手", select.dataset.name));
  if (wasStale) message("已载入最新小局，请核对后保存。");
}
function rewardRecord() {
  return state.report.rewards.find(r => r.series_id === $("reward-series").value && r.name === $("reward-player").value);
}
function refreshRewardOptions() {
  const id = $("reward-series").value;
  const participants = new Set(state.report.games.filter(g => g.series_id === id).map(g => g.name));
  const people = state.report.players.filter(p => participants.has(p.name));
  options($("reward-player"), people.map(p => [p.name, p.name]), "请选择参赛人员", $("reward-player").value || people[0]?.name);
  table("reward-list", ["姓名", "奖金（元）"], state.report.rewards.filter(r => r.series_id === id).map(r => [r.name, r.amount]));
}
function prepareRewards() {
  refreshRewardOptions();
  loadReward();
}
function loadReward() {
  const name = $("reward-player").value;
  rewardRef = name ? {series_id:$("reward-series").value, player_id:state.player_refs[name], previous_name:name} : undefined;
  const reward = rewardRecord();
  $("reward-amount").value = reward?.amount || "";
  $("delete-reward").hidden = !reward;
  $("save-reward").textContent = reward ? "更新这笔奖金" : "保存奖金";
}

document.querySelectorAll("nav button").forEach(button => button.addEventListener("click", () => showTab(button.dataset.tab)));
$("confirm-action").addEventListener("click", () => finishConfirmation(true));
$("cancel-action").addEventListener("click", () => finishConfirmation(false));
$("confirmation").addEventListener("cancel", event => { event.preventDefault(); finishConfirmation(false); });
$("person-select").addEventListener("change", preparePerson);
$("game-series").addEventListener("change", () => prepareGame());
$("game-select").addEventListener("change", () => { if ($("game-select").value !== "stale") loadGame(); });
$("reward-series").addEventListener("change", prepareRewards);
$("reward-player").addEventListener("change", loadReward);
$("refresh").addEventListener("click", () => action(async () => { await reload(); message(gameStale ? "统计已刷新。这场比赛或小局已更新，草稿保留，请核对后重新载入小局。" : "统计已刷新。正在填写的表单保留。", gameStale); }));
$("sync").addEventListener("click", () => action(async () => {
  message("正在同步腾讯，请稍候…");
  await api("sync", {});
  await reload();
  message("腾讯同步成功，朋友可以查看最新统计。");
}));
$("people-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (busy || !$("person-select").value) return;
  const person = {...personRef, name:$("person-name").value.trim(),
    game_ids:$("person-game-ids").value.split(/\r?\n/).map(a => a.trim()).filter(Boolean),
    accounts:$("person-accounts").value.split(/\r?\n/).map(a => a.trim()).filter(Boolean)};
  if (personRef && !await confirmAction("保存“" + person.previous_name + "”的姓名、游戏 ID 及识别账号？旧识别账号会继续保留。")) return;
  action(async () => {
    await api("players", {players:[person]});
    await reload();
    $("person-select").value = "new";
    preparePerson();
    message("人员已保存。战绩和统计按真人归属，录入后记得同步腾讯。");
  });
});
$("series-form").addEventListener("submit", event => {
  event.preventDefault();
  action(async () => {
    const id = $("series-id").value.trim();
    await api("series", {id, date:$("series-date").value, format:$("series-format").value, teams:[$("team-a").value.trim(), $("team-b").value.trim()]});
    await reload();
    $("game-series").value = id;
    prepareGame();
    showTab("games");
    $("series-id").value = newId("match-");
    message("比赛已建立，可以录入小局。");
  });
});
$("game-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (busy || gameStale || !currentSeries() || !$("game-select").value) return;
  const replace = $("game-select").value !== "new";
  if (replace && !await confirmAction("确认更正“" + currentSeries().id + "”第 " + gameNumber + " 局？统计会按更正后的战绩重新计算。")) return;
  action(async () => {
    const players = [...document.querySelectorAll("#game-rows tr")].map(row => {
      const select = row.querySelector("select[data-key='name']");
      const player = {team:row.dataset.team, name:select.value};
      if (select.value === select.dataset.name && select.dataset.account) player.account = select.dataset.account;
      row.querySelectorAll("input").forEach(input => player[input.dataset.key] = input.dataset.key === "champion" ? input.value.trim() : (input.value.trim() === "" ? null : Number(input.value)));
      const mvp = row.querySelector("select[data-key='mvp']").value;
      player.mvp = mvp === "" ? null : mvp === "true";
      return player;
    });
    const id = $("game-series").value;
    const result = await api("import", {replace, games:[{series_id:id, game_number:gameNumber, expected_revision:gameSnapshot,
      winner:$("game-winner").value, source:$("game-source").value.trim(), players}]});
    await reload();
    prepareGame();
    if (state.report.series.find(s => s.id === id)?.winner) $("reward-series").value = id;
    prepareRewards();
    message(result.games[0].status === "unchanged" ? "这局已录过，未重复入账。" : "小局已保存，统计已更新。接入后点击“同步腾讯”发布。");
  });
});
$("reload-game").addEventListener("click", async () => {
  if (busy || !await confirmAction("重新载入小局会清除当前尚未保存的填写内容，确认继续？")) return;
  await action(async () => {
    await reload();
    prepareGame($("game-select").value);
  });
});
$("delete-game").addEventListener("click", async () => {
  if (busy || gameStale || !currentSeries() || !gameNumber || !await confirmAction("确认撤销“" + currentSeries().id + "”第 " + gameNumber + " 局？统计将重新计算。")) return;
  action(async () => {
    await api("delete-game", {series_id:$("game-series").value, game_number:gameNumber, expected_revision:gameSnapshot});
    await reload(); prepareGame(); prepareRewards();
    message("小局已撤销，统计已更新。接入后点击同步腾讯。");
  });
});
$("reward-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (busy || !rewardRef) return;
  if (rewardRecord() && !await confirmAction("确认更新“" + rewardRef.series_id + "”中“" + rewardRef.previous_name + "”的奖金为 " + $("reward-amount").value + " 元？")) return;
  action(async () => {
    await api("reward", {...rewardRef, amount:$("reward-amount").value});
    await reload(); prepareRewards();
    message("奖金已保存。接入后点击“同步腾讯”更新共享账目。");
  });
});
$("delete-reward").addEventListener("click", async () => {
  if (busy || !rewardRef || !await confirmAction("确认撤销“" + rewardRef.series_id + "”中“" + rewardRef.previous_name + "”的奖金记录？")) return;
  action(async () => {
    await api("delete-reward", {...rewardRef});
    await reload(); prepareRewards();
    message("奖金记录已撤销。接入后点击同步腾讯。");
  });
});
const today = new Date();
$("series-date").value = [today.getFullYear(), String(today.getMonth()+1).padStart(2,"0"), String(today.getDate()).padStart(2,"0")].join("-");
$("series-id").value = newId("match-");
action(async () => { await reload(); preparePerson(); prepareGame(); prepareRewards(); });
