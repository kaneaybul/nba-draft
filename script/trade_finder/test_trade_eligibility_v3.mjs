import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { build } from "../../frontend/node_modules/esbuild/lib/main.js";

const src = fileURLToPath(new URL("../../frontend/src/", import.meta.url));
async function moduleFor(file, appended="") {
  const result=await build({stdin:{contents:readFileSync(src+file,"utf8")+appended,resolveDir:src,loader:"ts"},
    platform:"node",format:"esm",bundle:true,write:false});
  return import("data:text/javascript;base64,"+Buffer.from(result.outputFiles[0].contents).toString("base64"));
}
const {sharedAgreementSigningClearance: clearance, reviewedNewTeamSigningClearance: reviewed}=await moduleFor("tradeSigningEvidence.ts");
const {signingMoratoriumCheck: check, salaryProtectionDisclosureCheck: disclosure, salaryProtectionAdjustedOutgoingSalary: matching}=await moduleFor("tradeMachine.ts", "\nexport {signingMoratoriumCheck,salaryProtectionDisclosureCheck};");
const bound=(d,t="VETERAN CONTRACT")=>clearance("Signed agreement known from "+d+"; ownership verified 2026-12-17",t);
assert.equal(bound("2026-07-09").signingTradeClearsBy,"2027-01-15");
assert.equal(bound("2025-07-09").signingTradeClearsBy,"2026-01-15");
assert.equal(bound("2026-09-18", "ROOKIE SCALE EXTENSION").signingTradeClearsBy,"2027-03-18");
assert.equal(bound("2026-07-03", "DESIGNATED VETERAN EXTENSION").signingTradeClearsBy,"2027-07-03");
assert.equal(bound("2026-07-01","ROOKIE SCALE CONTRACT").signingTradeClearsBy,"2026-07-31");
assert.equal(bound("2026-11-17","TWO-WAY CONTRACT").signingTradeClearsBy,"2026-12-17");
assert.equal(bound("2026-02-29"),null);
assert.equal(bound("2026-12-19"),null);
assert.equal(bound("2026-07-09","UNREVIEWED"),null);
assert.equal(clearance("Ownership verified 2026-12-17","ROOKIE SCALE CONTRACT"),null);
const player={label:"Test",...bound("2026-07-09")};
assert.equal(check("UTA",[player],"2026-12-17",{year:2027}).status,"warn");
assert.equal(check("UTA",[player],"2027-01-15",{year:2027}).status,"pass");
assert.equal(check("UTA",[player],null,{year:2027}).status,"warn");
assert.equal(check("UTA",[{...player,signingTradeRestrictionUntil:"2027-02-15"}],"2027-01-15",{year:2027}).status,"fail");
const hayes={kind:"new_team_free_agent", previous_team:"LAL", known_signed_by:"2026-07-10",
             source_url:"https://www.nba.com/news/jaxson-hayes-jazz-free-agency-2026"};
assert.equal(reviewed(hayes, "UTA").signingTradeClearsBy,"2026-12-15");
assert.equal(reviewed(hayes, "LAL"),null);
assert.equal(check("UTA",[{...player,...reviewed(hayes,"UTA")}],"2026-12-17",{year:2027}).status,"pass");
assert.equal(check("UTA",[{...player,...reviewed(hayes,"UTA")}],"2026-12-14",{year:2027}).status,"warn");
const partial={kind:"player",label:"Known",salary:3000000,currentSeasonGuaranteedSalary:2600000};
assert.equal(matching(partial),2600000);
assert.equal(disclosure("BOS",[partial],{year:2027},{}).status,"pass");
const uncertain={...partial,currentSeasonGuaranteedSalary:null,currentSeasonGuaranteeUnverified:true};
assert.equal(matching(uncertain),0);
assert.equal(disclosure("BOS",[uncertain],{year:2027},{}).status,"warn");
assert.equal(disclosure("BOS",[uncertain],{year:2027},{isJan8ToRegularSeasonEndWindow:true}).status,"pass");
console.log("23 signing and guarantee evidence checks passed");
