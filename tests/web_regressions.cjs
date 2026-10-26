const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

// Execute the shipped script; the DOM double retains controls, drafts and events.
const script = fs.readFileSync("lol_match_ledger/web/static/app.js", "utf8");
const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, {
    value: "", hidden: false, disabled: false, options: [], events: {},
    addEventListener(type, handler) { this.events[type] = handler; },
    replaceChildren(...children) { this.options = children; },
    showModal() { this.open = true; }, close() { this.open = false; }, focus() {},
    fire(type) { return this.events[type]({preventDefault() {}}); }
  });
  return elements.get(id);
}
let server = {
  report: {
    players: [], rewards: [], series_rewards: {}, series_labels: {s1:"2026-10-12"},
    series: [{id: "s1", team_a: "A", team_b: "B", games: 1, score_a: 1, score_b: 0,
              format: "BO3", winner: null, status: "in_progress"}],
    games: [{series_id: "s1", game_number: 1, team: "A", account: "a", champion: "Garen",
             kills: 1, deaths: 2, assists: 3, winner: "A", source: "first.png"}]
  },
  player_refs: {},
  tencent: {configured: false, message: "offline"}
};
const writes = [];
const revisions = () => Object.fromEntries(server.report.series.map(series => [series.id,
  Object.fromEntries(Array.from({length:5}, (_,i) => [String(i+1), JSON.stringify([series, server.player_refs,
    server.report.games.filter(g => g.series_id === series.id && g.game_number === i+1),
    server.report.screenshots?.find(g => g.series_id === series.id && g.game_number === i+1)])]))]));
let gameRows = [], gameSelects = [];
element("ledger-token").content = "test-token";
const context = vm.createContext({
  document: {getElementById: element, querySelectorAll: selector => selector === "#game-rows tr" ? gameRows :
               selector === "#game-rows select" ? gameSelects :
               selector === "#game-rows select[data-key='name']" ? gameSelects.filter(s=>s.dataset.key === "name") : [],
             body: {classList: {add() {}, remove() {}}}},
  Option: function(text, value) { this.text = text; this.value = value; },
  crypto: require("node:crypto").webcrypto,
  fetch: async (url, options) => {
    assert.equal(options.headers["X-Ledger-Token"], "test-token");
    if (options.method === "POST") writes.push({url, body: options.body});
    if (["/api/import", "/api/delete-game"].includes(url)) {
      const data = JSON.parse(options.body);
      const games = url === "/api/import" ? data.games : [data];
      if (games.some(g => g.expected_revision !== revisions()[g.series_id][g.game_number])) {
        return {ok:false,json:async () => ({ok:false,error:"比赛或小局已变化，请重新载入小局"})};
      }
      return {ok:true, json:async () => ({ok:true,games:[{status:"created"}]})};
    }
    if (["/api/reward", "/api/delete-reward"].includes(url)) {
      const data = JSON.parse(options.body);
      if (server.player_refs[data.previous_name] !== data.player_id) {
        return {ok:false,json:async () => ({ok:false,error:"人员信息已变化，请重新选择奖金接收人"})};
      }
    }
    if (url === "/api/players" && process.argv[2] === "game-ids-stale") {
      return {ok:false,json:async () => ({ok:false,error:"游戏ID已变化，请重新读取人员信息"})};
    }
    return {ok: true, json: async () => ({ok: true, ...structuredClone(server), game_revisions:revisions()})};
  }
});
const flush = () => new Promise(resolve => setImmediate(resolve));
const changeGame = async mode => {
  element("game-select").value = mode;
  await element("game-select").fire("change");
};
const refresh = async () => { await element("refresh").fire("click"); await flush(); };
const choices = () => element("game-select").options.map(option => option.value);
const selectPerson = async value => {
  element("person-select").value = value;
  await element("person-select").fire("change");
};
const statPlayer = (name, reward="200.00", seriesRate=0.5, gameRate=0.5, games=4, rating=null) =>
  ({name,accounts:[],game_ids:[],reward,series:2,series_wins:1,series_win_rate:seriesRate,games,game_wins:2,
    game_win_rate:gameRate,kills:6,deaths:3,assists:8,kda:14/3,
    avg_kills:6/games,avg_deaths:3/games,avg_assists:8/games,avg_rating:rating,
    winner_mvp:null,loser_mvp:null,mvp_rate:null,common_position:null});
const renderedRows = id => [...element(id).innerHTML.matchAll(/<tr>(.*?)<\/tr>/g)]
  .map(match => [...match[1].matchAll(/<t[dh]>(.*?)<\/t[dh]>/g)].map(cell => cell[1]));

async function run() {
  if (process.argv[2] === "names") {
    server.report.players = Array.from({length:11}, (_,i) => ({...statPlayer("Person"+i),accounts:["Alias"+i]}));
    server.player_refs = Object.fromEntries(server.report.players.map((p,i)=>[p.name,"hidden-"+i]));
    server.report.games = Array.from({length:10}, (_,i) => ({...server.report.games[0],name:"Person"+i,account:"Alias"+i,team:i<5?"A":"B"}));
  } else if (process.argv[2] === "person-sentinel") {
    server.report.players = [{...statPlayer("new"),accounts:["Original"]}];
    server.player_refs = {new:"new"};
  } else if (process.argv[2] === "cached-person-rename") {
    server.report.players = [{...statPlayer("原姓名"),accounts:["Original"],game_ids:["原账号#11111"]}];
    server.player_refs = {原姓名:"stable-person"};
  } else if (process.argv[2] === "cached-reward-rename") {
    server.report.players = [statPlayer("原姓名"),statPlayer("另一人")];
    server.player_refs = {原姓名:"stable-person",另一人:"other-person"};
    server.report.games = [{...server.report.games[0],name:"原姓名"},{...server.report.games[0],name:"另一人"}];
    server.report.series[0].winner="A";
    server.report.rewards = [{series_id:"s1",name:"原姓名",amount:"20.00"},{series_id:"s1",name:"另一人",amount:"10.00"}];
  } else if (["game-ids", "game-ids-stale"].includes(process.argv[2])) {
    server.report.players = [{...statPlayer("甲"),accounts:["旧简称", "完整账号#12345", "<img onerror=alert(1)>#67890"],
      game_ids:["完整账号#12345", "<img onerror=alert(1)>#67890"]}, statPlayer("乙")];
    server.player_refs = {甲:"hidden-1",乙:"hidden-2"};
  } else if (process.argv[2] === "statistics") {
    server.report.players = [statPlayer("game-low","200",0.5,0.4,10,9), statPlayer("reward-low","99.99",1,1,30,12.345),
      statPlayer("few-games","200.0",0.5,0.5,3,10),statPlayer("series-low","200.00",0.4,1,20,8),
      statPlayer("many-games-b","200",0.5,0.5,5,10),statPlayer("many-games-a","200.00",0.5,0.5,5,10),
      statPlayer("reward-high","1000.00",0,0,1,0),statPlayer("null-series","200",null,1,20),
      statPlayer("null-game","200",0,null,30),statPlayer("zero-rates","200",0,0,2,11),
      statPlayer("zero-rating","200",0,0,2,0)];
    server.player_refs = Object.fromEntries(server.report.players.map((p,i)=>[p.name,"stable-"+i]));
    Object.assign(server.report.series[0],{games:3,score_a:1,score_b:2,winner:"B"});
    server.report.series_rewards = {s1:500};
    server.report.games = [{...server.report.games[0],name:"队员甲"}, {...server.report.games[0],name:"替补甲",game_number:2},
      {...server.report.games[0],name:"队员甲",game_number:3}, {...server.report.games[0],name:"队员乙",team:"B"}];
  }
  vm.runInContext(script, context);
  await flush();
  assert.equal(element("game-select").value, server.report.series[0].winner ? String(server.report.series[0].games) : "new");
  element("game-source").value = "unsaved-draft.png";

  switch (process.argv[2]) {
    case "save-without-refresh":
    case "delete-without-refresh":
    case "new-without-refresh": {
      const editing = process.argv[2] !== "new-without-refresh";
      if (editing) await changeGame("1");
      element("game-source").value="unsaved-draft.png";
      const loaded = revisions().s1[editing ? "1" : "2"];
      server.report.games[0].kills=11;
      if (!editing) Object.assign(server.report.series[0],{games:2,score_b:1});
      const deleting = process.argv[2] === "delete-without-refresh";
      const submission = element(deleting ? "delete-game" : "game-form").fire(deleting ? "click" : "submit");
      if (editing) element("confirm-action").fire("click");
      await submission;
      await flush();
      assert.equal(writes.length,1);
      const data = JSON.parse(writes[0].body);
      assert.equal((deleting ? data : data.games[0]).expected_revision,loaded);
      assert.equal(element("game-source").value,"unsaved-draft.png");
      assert.match(element("message").textContent,/已变化/);
      assert.equal(element("message").className,"notice error");
      return;
    }
    case "cached-reward-rename": {
      element("reward-amount").value="30.00";
      server.report.players[0].name="新姓名";
      server.report.players[1].name="原姓名";
      server.player_refs={新姓名:"stable-person",原姓名:"other-person"};
      server.report.games[0].name="新姓名";
      server.report.games[1].name="原姓名";
      server.report.rewards[0].name="新姓名";
      server.report.rewards[1].name="原姓名";
      await refresh();
      assert.ok(element("reward-player").options.some(o=>o.value==="新姓名"));
      for (const [id,event] of [["reward-form","submit"],["delete-reward","click"]]) {
        const submission=element(id).fire(event);
        element("confirm-action").fire("click");
        await submission;
        await flush();
        const saved=JSON.parse(writes.at(-1).body);
        assert.equal(saved.player_id,"stable-person");
        assert.equal(saved.previous_name,"原姓名");
        assert.equal(element("reward-amount").value,"30.00");
        assert.match(element("message").textContent,/重新选择/);
      }
      element("reward-player").value="新姓名";
      await element("reward-player").fire("change");
      element("reward-amount").value="30.00";
      const submission=element("reward-form").fire("submit");
      element("confirm-action").fire("click");
      await submission;
      await flush();
      assert.equal(JSON.parse(writes.at(-1).body).previous_name,"新姓名");
      assert.equal(element("message").className,"notice success");
      return;
    }
    case "names":
      assert.equal(element("person-select").options[2].text,"Person0");
      assert.equal(element("person-select").options[2].value,"person:hidden-0");
      assert.doesNotMatch(element("roster").innerHTML,/hidden-|Alias|别名/);
      server.report.games[0].rating=0;
      server.report.games[0].mvp=true;
      server.report.games[1].rating=12.345;
      server.report.games[1].mvp=false;
      await refresh();
      await changeGame("1");
      assert.match(element("game-rows").innerHTML,/data-key='rating'.*?value='0'/);
      assert.match(element("game-rows").innerHTML,/<option value='true' selected>/);
      assert.match(element("game-rows").innerHTML,/<option value='false' selected>/);
      const nameSelects = Array.from({length:10},(_,i) => ({value:i===0?"Person10":"Person"+i,dataset:{key:"name",name:"Person"+i,account:"Alias"+i},
        replaceChildren(...children) { this.options=children; }}));
      const mvpSelects = Array.from({length:10},(_,i) => ({value:i===0?"true":i===1?"false":"",dataset:{key:"mvp"},
        replaceChildren(...children) { this.options=children; }}));
      gameSelects=[...nameSelects,...mvpSelects];
      gameRows = nameSelects.map((select,i) => ({dataset:{team:i<5?"A":"B"},
        querySelector:selector=>selector === "select[data-key='mvp']" ? mvpSelects[i] : select,
        querySelectorAll:()=>[{dataset:{key:"champion"},value:"Garen"},...['kills','deaths','assists'].map(key=>({dataset:{key},value:"1"})),
          {dataset:{key:"rating"},value:i===0?"0":i===1?"12.345":""}]}));
      await refresh();
      assert.equal(mvpSelects[0].value,"true");
      assert.equal(mvpSelects[1].value,"false");
      assert.equal(mvpSelects[2].value,"");
      const submission = element("game-form").fire("submit");
      element("confirm-action").fire("click");
      await submission;
      await flush();
      const saved = JSON.parse(writes.find(w=>w.url==="/api/import").body).games[0].players;
      assert.equal(saved[0].name,"Person10");
      assert.equal(saved[0].account,undefined);
      assert.equal(saved[1].account,"Alias1");
      assert.equal(saved[0].rating,0);
      assert.equal(saved[0].mvp,true);
      assert.equal(saved[1].rating,12.345);
      assert.equal(saved[1].mvp,false);
      assert.equal(saved[2].rating,null);
      assert.equal(saved[2].mvp,null);
      assert.ok(saved.every(p=>!("player_id" in p)));
      return;
    case "person-sentinel": {
      assert.deepEqual(element("person-select").options.map(option=>option.value),["","new","person:new"]);
      assert.equal(element("person-select").value,"new");
      assert.equal(element("person-name").value,"");
      await selectPerson("person:new");
      assert.equal(element("person-name").value,"new");
      assert.equal(element("person-accounts").value,"Original");
      element("person-name").value="新称呼";
      const submission=element("people-form").fire("submit");
      assert.equal(element("confirmation").open,true);
      element("confirm-action").fire("click");
      await submission;
      await flush();
      const saved=JSON.parse(writes.find(w=>w.url==="/api/players").body).players[0];
      assert.deepEqual(saved,{id:"new",previous_name:"new",previous_game_ids:[],name:"新称呼",accounts:["Original"],game_ids:[]});
      await selectPerson("new");
      element("person-name").value="新人";
      await element("people-form").fire("submit");
      await flush();
      const created=JSON.parse(writes.filter(w=>w.url==="/api/players")[1].body).players[0];
      assert.deepEqual(created,{name:"新人",accounts:[],game_ids:[]});
      return;
    }
    case "cached-person-rename": {
      await selectPerson("person:stable-person");
      element("person-name").value="草稿姓名";
      element("person-accounts").value="DraftAccount";
      server.report.players[0].name="服务器新姓名";
      server.report.players[0].game_ids=["AI新账号#22222"];
      server.report.players.push(statPlayer("原姓名"));
      server.player_refs={服务器新姓名:"stable-person",原姓名:"different-person"};
      await refresh();
      assert.equal(element("person-select").value,"person:stable-person");
      assert.equal(element("person-name").value,"草稿姓名");
      const submission=element("people-form").fire("submit");
      assert.match(element("confirmation-text").textContent,/原姓名/);
      element("confirm-action").fire("click");
      await submission;
      await flush();
      const saved=JSON.parse(writes.find(w=>w.url==="/api/players").body).players[0];
      assert.deepEqual(saved,{id:"stable-person",previous_name:"原姓名",previous_game_ids:["原账号#11111"],name:"草稿姓名",
        accounts:["DraftAccount"],game_ids:["原账号#11111"]});
      return;
    }
    case "game-ids": {
      assert.deepEqual(renderedRows("roster")[0],["姓名","游戏ID"]);
      assert.match(element("roster").innerHTML,/完整账号#12345<br>&lt;img onerror=alert\(1\)&gt;#67890/);
      assert.doesNotMatch(element("roster").innerHTML,/<img|hidden-|旧简称/);
      assert.deepEqual(renderedRows("roster")[2],["乙",""]);
      await selectPerson("person:hidden-1");
      assert.equal(element("person-game-ids").value,"完整账号#12345\n<img onerror=alert(1)>#67890");
      assert.match(element("person-accounts").value,/旧简称/);
      element("person-game-ids").value=" 新账号#11111 \r\n\r\n已确认昵称 ";
      await refresh();
      assert.equal(element("person-game-ids").value," 新账号#11111 \r\n\r\n已确认昵称 ");
      const submission=element("people-form").fire("submit");
      element("confirm-action").fire("click");
      await submission;
      await flush();
      const saved=JSON.parse(writes.find(w=>w.url==="/api/players").body).players[0];
      assert.deepEqual(saved.game_ids,["新账号#11111","已确认昵称"]);
      assert.deepEqual(saved.previous_game_ids,["完整账号#12345","<img onerror=alert(1)>#67890"]);
      assert.deepEqual(saved.accounts,["旧简称","完整账号#12345","<img onerror=alert(1)>#67890"]);
      assert.equal(element("person-game-ids").value,"");
      server.report.players[0].game_ids=saved.game_ids;
      await refresh();
      await selectPerson("person:hidden-1");
      assert.equal(element("person-game-ids").value,"新账号#11111\n已确认昵称");
      await selectPerson("person:hidden-2");
      assert.equal(element("person-game-ids").value,"");
      return;
    }
    case "game-ids-stale": {
      await selectPerson("person:hidden-1");
      element("person-game-ids").value="草稿账号#33333";
      server.report.players[0].game_ids=["AI新账号#22222"];
      await refresh();
      assert.equal(element("person-game-ids").value,"草稿账号#33333");
      const submission=element("people-form").fire("submit");
      element("confirm-action").fire("click");
      await submission;
      await flush();
      const saved=JSON.parse(writes.find(w=>w.url==="/api/players").body).players[0];
      assert.deepEqual(saved.previous_game_ids,["完整账号#12345","<img onerror=alert(1)>#67890"]);
      assert.deepEqual(saved.game_ids,["草稿账号#33333"]);
      assert.equal(element("person-game-ids").value,"草稿账号#33333");
      assert.equal(element("person-select").value,"person:hidden-1");
      assert.match(element("message").textContent,/游戏ID已变化/);
      assert.equal(element("message").className,"notice error");
      return;
    }
    case "statistics": {
      const expected=["reward-high","zero-rates","few-games","many-games-b","many-games-a","game-low","series-low","zero-rating","null-series","null-game","reward-low"];
      const rows=renderedRows("player-stats");
      assert.deepEqual(rows[0],["姓名","奖金（元）","参赛场次","系列赛胜场","系列赛胜率","出场局数","小局胜场","小局胜率","击杀","死亡","助攻","累计 KDA",
        "场均击杀","场均死亡","场均助攻","场均评分","胜方 MVP（次）","败方 MVP（次）","场均 MVP","常用位置"]);
      assert.deepEqual(rows.slice(1).map(row=>row[0]),expected);
      assert.equal(rows.find(row=>row[0]==="reward-high")[4],"0.00%");
      assert.equal(rows.find(row=>row[0]==="null-series")[4],"—");
      assert.equal(rows.find(row=>row[0]==="null-series")[15],"—");
      assert.deepEqual(rows.find(row=>row[0]==="reward-high").slice(12),["6.00","3.00","8.00","0.00","—","—","—","—"]);
      Object.assign(server.report.players[0],{avg_rating:13.234,winner_mvp:1,loser_mvp:0,mvp_rate:1/3,common_position:"中30%，辅20%，野20%"});
      await refresh();
      assert.deepEqual(renderedRows("player-stats").slice(1).map(row=>row[0]),["reward-high","game-low",...expected.filter(name=>!["reward-high","game-low"].includes(name))]);
      const changed=renderedRows("player-stats").find(row=>row[0]==="game-low");
      assert.deepEqual(changed.slice(12),["0.60","0.30","0.80","13.23","1","0","33.33%","中30%，辅20%，野20%"]);
      const seriesRows=renderedRows("series-stats");
      assert.deepEqual(seriesRows[0],["日期","赛制","A队队员","B队队员","A胜局","B胜局","胜方","每人奖金（元）"]);
      assert.deepEqual(seriesRows[1],["2026-10-12","BO3","替补甲、队员甲","队员乙","1","2","B队","500"]);
      assert.doesNotMatch(element("series-stats").innerHTML,/进行中|已结束/);
      for (const [amount, displayed] of [[0, "0"], [12.34, "12.34"],
        ["队员乙：200.00\n替补甲：100.00", "队员乙：200.00<br>替补甲：100.00"],
        ["<img onerror=alert(1)>：200.00", "&lt;img onerror=alert(1)&gt;：200.00"], [null, ""]]) {
        server.report.series_rewards.s1=amount;
        await refresh();
        assert.equal(renderedRows("series-stats")[1][7],displayed);
        assert.doesNotMatch(element("series-stats").innerHTML,/<img/);
      }
      server.report.series_labels.s1="2026-10-12\n<img onerror=alert(1)>";
      await refresh();
      assert.equal(renderedRows("series-stats")[1][0],"2026-10-12<br>&lt;img onerror=alert(1)&gt;");
      assert.doesNotMatch(element("series-stats").innerHTML,/<img/);
      server.report.players.reverse();
      await refresh();
      assert.deepEqual(renderedRows("player-stats").slice(1).map(row=>row[0]),
        ["reward-high","game-low","zero-rates","many-games-a","many-games-b","few-games","series-low","zero-rating","null-game","null-series","reward-low"]);
      return;
    }
    case "screenshot":
      server.report.screenshots = [{series_id:"s1", game_number:1, screenshot:{time:"20:26", duration_minutes:38, headline:"34/29",
        teams:{A:{kills:34,deaths:29,assists:77,gold:"78.84k",objectives:[8,1,2,3]}},
        players:[{name:"Person0",display_name:"<img onerror=alert(1)>",gold:"26.27k",damage:"62.8k",rating:"13.2",mvp:true},
          {name:"Person1",display_name:"P1",gold:"0",damage:"0",rating:"0",mvp:false},
          {name:"Person2",display_name:"P2",gold:"0",damage:"0",rating:"0"}]}}];
      await refresh();
      await changeGame("1");
      assert.equal(element("screenshot-data").hidden, false);
      assert.match(element("screenshot-summary").textContent, /20:26.*38/);
      assert.match(element("screenshot-players").innerHTML, /26.27k/);
      assert.match(element("screenshot-players").innerHTML, /&lt;img/);
      assert.doesNotMatch(element("screenshot-players").innerHTML, /<img/);
      assert.deepEqual(renderedRows("screenshot-players").slice(1).map(row=>row[5]),["MVP / SVP","无","未确认"]);
      server.report.screenshots[0].screenshot.players[0].damage = "63.1k";
      await refresh();
      assert.equal(element("save-game").disabled, true);
      await element("game-form").fire("submit");
      assert.equal(writes.length, 0);
      await changeGame("new");
      assert.equal(element("screenshot-data").hidden, true);
      return;
    case "unchanged":
      await refresh();
      assert.equal(element("game-select").value, "new");
      assert.equal(element("save-game").disabled, false);
      assert.equal(element("reload-game").hidden, true);
      break;
    case "completed":
      Object.assign(server.report.series[0], {games: 3, score_a: 2, score_b: 1, winner: "A", status: "completed"});
      await refresh();
      assert.equal(element("game-select").value, "stale");
      assert.deepEqual(choices(), ["", "stale", "1", "2", "3"]);
      assert.match(element("game-select").options[1].text, /第 2 局/);
      assert.equal(element("save-game").disabled, true);
      assert.equal(element("reload-game").hidden, false);
      assert.equal(element("delete-game").hidden, true);
      await element("game-form").fire("submit");
      await element("delete-game").fire("click");
      assert.equal(writes.length, 0);
      break;
    case "appended":
      Object.assign(server.report.series[0], {games: 2, score_b: 1});
      await refresh();
      assert.equal(element("game-select").value, "stale");
      assert.equal(element("save-game").disabled, true);
      assert.match(element("game-select").options.find(option => option.value === "new").text, /第 3 局/);
      assert.equal(element("game-source").value, "unsaved-draft.png");
      await changeGame("new");
      assert.equal(element("save-game").disabled, false);
      assert.equal(element("reload-game").hidden, true);
      assert.match(element("save-game").textContent, /第 3 局/);
      assert.equal(element("message").className, "notice success");
      return;
    case "metrics-corrected":
    case "corrected":
      await changeGame("1");
      element("game-source").value = "unsaved-draft.png";
      if (process.argv[2] === "metrics-corrected") {
        server.report.games[0].rating = 9.8;
        server.report.games[0].mvp = false;
      } else {
        server.report.games[0].kills = 9;
        server.report.games[0].source = "updated-source.png";
      }
      await refresh();
      assert.equal(element("game-select").value, "1");
      assert.equal(element("save-game").disabled, true);
      const cancelled = element("reload-game").fire("click");
      assert.equal(element("confirmation").open, true);
      assert.match(element("confirmation-text").textContent, /清除/);
      element("cancel-action").fire("click");
      await cancelled;
      assert.equal(element("game-source").value, "unsaved-draft.png");
      assert.equal(element("save-game").disabled, true);
      const accepted = element("reload-game").fire("click");
      server.report.games[0].source = "latest-source.png";
      element("confirm-action").fire("click");
      await accepted;
      assert.equal(element("game-select").value, "1");
      assert.equal(element("save-game").disabled, false);
      assert.equal(element("reload-game").hidden, true);
      assert.equal(element("game-source").value, "latest-source.png");
      if (process.argv[2] === "metrics-corrected") {
        assert.match(element("game-rows").innerHTML,/data-key='rating'.*?value='9.8'/);
        assert.match(element("game-rows").innerHTML,/<option value='false' selected>/);
      }
      assert.equal(element("message").className, "notice success");
      return;
    default:
      throw new Error("Unknown regression case");
  }
  assert.equal(element("game-source").value, "unsaved-draft.png");
}
run().catch(error => { console.error(error); process.exitCode = 1; });
