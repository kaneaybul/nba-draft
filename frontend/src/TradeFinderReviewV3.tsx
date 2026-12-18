import { useEffect, useState } from "react";

type Side = {
  expected_titles_delta_5: number;
  expected_titles_delta_8: number;
  remaining_asset_delta_m: number;
  active_salary_delta_m: number;
  annual_delta: number[];
  sensitivity_title_delta_5: number | null;
  sensitivity_title_delta_8: number | null;
};
type Card = {
  id: string;
  teams: string[];
  assets: { id: string; name: string; owner: string }[];
  sides: Record<string, Side>;
  sensitivity_positive: boolean;
  paired_lower_bound_positive: boolean;
};
type Report = {
  model: "title-window-review-v3";
  as_of: string;
  coverage_scope: string;
  sampled_packages: number;
  app_checked: number;
  app_clear: number;
  candidates: Card[];
};
const signed = (n: number, decimals=2) => `${n > 0 ? "+" : ""}${n.toFixed(decimals)}`;
const titleDelta = (n: number) => `${signed(n * 100)} per 100 simulations`;

export function TradeFinderReviewV3({ selectedTeam }: { selectedTeam: string }) {
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    fetch("/data/trade_review_v3.json",{cache:"no-cache",signal:controller.signal})
      .then(async res => {
        if (!res.ok) throw new Error("No staged review was installed in this build.");
        const candidate: Report = await res.json();
        if (candidate.model !== "title-window-review-v3" || !Array.isArray(candidate.candidates)) {
          throw new Error("The staged review used an incompatible format.");
        }
        setReport(candidate);
      })
      .catch(err => { if (!controller.signal.aborted) setError(String(err.message)); });
    return () => controller.abort();
  },[]);
  if (error) return <section className="section-heading"><h2>Trade Finder research</h2><p role="status">{error}</p></section>;
  if (!report) return <p role="status">Loading the staged trade review…</p>;
  return <TradeFinderReviewV3Results report={report} selectedTeam={selectedTeam} />;
}

export function TradeFinderReviewV3Results({ report, selectedTeam }: { report: Report; selectedTeam: string }) {
  const cards = report.candidates.filter(c => c.teams.includes(selectedTeam));
  return <section aria-label="Trade Finder research">
    <div className="section-heading">
      <span>Research only · {report.as_of}</span>
      <h2>Trade Finder research</h2>
      <p>{report.app_clear} frontier variants passed the modeled Trade Machine rules after {report.app_checked} checks.</p>
      <p>These trades improve both title windows in the main run. A pass is not NBA approval or a prediction that a GM agrees.</p>
    </div>
    {cards.length === 0 && <p>No cleared title-window candidates for {selectedTeam} in this staged sample.</p>}
    {cards.map(c => <article key={c.id} className="trade-recs-toolbar">
      <div>
        <h3>{c.teams.join(" / ")}</h3>
        <p>{c.teams.map(team => `${team} sends ${c.assets.filter(a => a.owner===team).map(a=>a.name).join(", ")}`).join(" · ")}</p>
        <p>{c.sensitivity_positive ? "Direction held in tighter rerun" : "Direction did not hold or was not checked in tighter rerun"}.
          {!c.paired_lower_bound_positive && " Scenario ranges include losses."}</p>
        <ul>{c.teams.map(team => {
          const d=c.sides[team];
          return <li key={team}><strong>{team}</strong>: {titleDelta(d.expected_titles_delta_5)} over five seasons;
            {" "}{titleDelta(d.expected_titles_delta_8)} over eight (years 6–8 are extrapolated);
            {" "}remaining assets {signed(d.remaining_asset_delta_m)}M; current payroll {signed(d.active_salary_delta_m)}M.</li>;
        })}</ul>
      </div>
    </article>)}
  </section>;
}
