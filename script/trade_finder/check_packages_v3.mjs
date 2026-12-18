// Bundle the same trade adapters as the UI without changing the app entrypoint.
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { build } from "../../frontend/node_modules/esbuild/lib/main.js";

const src = fileURLToPath(new URL("../../frontend/src/", import.meta.url));
const {outputFiles} = await build({
  stdin: {
    contents: readFileSync(src + "App.tsx", "utf8") +
      "\nexport {buildTradeMachineResult, buildTradeContractMap};",
    resolveDir: src, loader: "tsx"
  },
  format: "esm", platform: "browser", bundle: true, write: false,
  loader: {".css":"empty"}, define: {"import.meta.env": "{}", "process.env.NODE_ENV": '"production"'}
});
const api = await import("data:text/javascript;base64,"+Buffer.from(outputFiles[0].contents).toString("base64"));
const {as_of, deals, data_dir, trade_deadline, regular_season_end} = JSON.parse(readFileSync(0,"utf8"));
const read = name => JSON.parse(readFileSync(data_dir+"/"+name+".json","utf8"));
const capTracker = read("cap_tracker");
const players = read("v2/impact_players/2027");
const byId = new Map(players.map(p=>[p.nba_id,p]));
const picks = new Map(read("pick_assets").map(k=>[k.asset_id,k]));
const contractMap = api.buildTradeContractMap(capTracker.contracts);
const status = {};
const details = {};
for (const d of deals) {
  const sides = d.teams.map(team => ({team,assets:[]}));
  let valid = true;
  for (const [toTeam,s] of Object.entries(d.sides)) {
    for (const item of [...s.in_players,...s.in_picks]) {
      const player = byId.get(item.nba_id);
      const pick = picks.get(item.asset_id);
      const from = sides.find(side=>side.team===item.from);
      if (!from || !(item.asset_id ? pick?.team===item.from : player?.team===item.from)) {
        valid = false;
        break;
      }
      from.assets.push(item.asset_id ? {kind:"pick",pick,toTeam} : {kind:"player",player,toTeam});
    }
  }
  const result = valid && api.buildTradeMachineResult({capTracker},2027,players,sides,contractMap,
    {tradeDate:as_of,tradeDeadlineDate:trade_deadline,regularSeasonEndDate:regular_season_end});
  const warnings = result ? result.checks.filter(c => c.status === "warn").map(c => c.label) : [];
  status[d.id] = [result?.status ?? "illegal", [...new Set(warnings)]];
  details[d.id] = result ? result.checks.filter(c => c.status !== "pass").map(({code,status,detail}) => ({code,status,detail})) : [];
}
process.stdout.write(JSON.stringify(process.env.TRADE_ELIGIBILITY_DETAILS ? {status,details} : status));
