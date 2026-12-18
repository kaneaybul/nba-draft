import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { readFileSync } from "node:fs";
import { build } from "../../frontend/node_modules/esbuild/lib/main.js";

const src=fileURLToPath(new URL("../../frontend/src/",import.meta.url));
const bundle=await build({stdin:{contents:`
  import * as React from "react";
  import {renderToStaticMarkup} from "react-dom/server";
  import {TradeFinderReviewV3Results} from "./TradeFinderReviewV3";
  export const render=(report,team)=>renderToStaticMarkup(React.createElement(TradeFinderReviewV3Results,{report,selectedTeam:team}));
`,resolveDir:src,loader:"ts"},platform:"node",bundle:true,format:"cjs",jsx:"automatic",write:false});
const mod={exports:{}};
Function("module","exports","require",bundle.outputFiles[0].text)(mod,mod.exports,createRequire(import.meta.url));
const report=JSON.parse(readFileSync(process.argv[2],"utf8"));
const html=mod.exports.render(report,"UTA");
assert.match(html,/Trade Finder research/);
assert.match(html,/Jaxson Hayes/);
assert.match(html,/Direction did not hold/);
assert.match(html,/Scenario ranges include losses/);
assert.match(mod.exports.render(report,"DEN"),/No cleared title-window candidates/);
console.log("Five preview rendering checks passed");
