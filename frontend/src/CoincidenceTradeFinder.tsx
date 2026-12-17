import { useEffect, useMemo, useState } from "react";
import "./coincidenceTradeFinder.css";
import type { PickAsset, PlayerImpact } from "./types";
import type { TradeAsset, TradeSideState } from "./tradeScenarios";

type SuggestionPlayer = {
  id: string;
  nba_id: number | null;
  name: string;
  from?: string;
  val: number;
  sal27: number;
  age?: number;
  net?: number;
  mpg?: number;
  proj_mpg?: number;
};

type SuggestionPick = {
  asset_id: string;
  id: string;
  name: string;
  from?: string;
  origin: string;
  year: number;
  round: number;
  val: number;
};

type SuggestionSide = {
  team: string;
  projected_wins?: number;
  core_age?: number;
  in_players: SuggestionPlayer[];
  out_players: SuggestionPlayer[];
  in_picks: SuggestionPick[];
  out_picks: SuggestionPick[];
  val_net: number;
  gain: number;
  controlled: number;
  court: number;
  residual: number;
  title_delta: number;
  after: number[];
  alternative?: { headline: string; gain: number };
  sal_delta: number;
  new_salary: number;
  ducks_tax: boolean;
  cba_method?: string;
  reasons: string[];
};

type Archetype = "Buyer / Seller" | "Cap / Tax Relief" | "3-Team" | "Challenge Swap";

type SuggestionDeal = {
  id: string;
  kind: "2-team" | "3-team";
  archetype: Archetype;
  shakeup: boolean;
  teams: string[];
  headline: string;
  score: number;
  review: "legal" | "warning";
  warnings: string[];
  sides: Record<string, SuggestionSide>;
};

type TeamProfile = {
  team: string;
  team_name: string;
  projected_wins: number;
  core_age?: number;
  win_now?: number;
  record: string;
  net_rating: number;
  active_salary: number;
  tax_over: number;
  apron1_room: number;
  hard_cap: number | null;
  first_count: number;
  before: number[];
  pick_uses: {name: string; headline: string; gain: number}[];
  market: Record<string, { name: string; dcf: number; ask: number | null; bids: Record<string, number> }>;
  top_needs: string[];

};

type TradeSuggestionsPayload = {
  model: string;
  generated_at: string;
  as_of: string;
  season: number;
  thresholds: { cap: number; tax: number; apron1: number; apron2: number };
  team_profiles: Record<string, TeamProfile>;
  deals: SuggestionDeal[];
  by_team: Record<string, string[]>;
};

const fmtSigned = (v: number) => `${v >= 0 ? "+" : "−"}$${Math.abs(v).toFixed(1)}M`;
const normName = (s: string) => s.toLowerCase().replace(/[^a-z0-9]/g, "");

const ARCHETYPE_FILTERS: readonly ("All" | Archetype)[] = [
  "All",
  "Buyer / Seller",
  "Cap / Tax Relief",
  "3-Team",
  "Challenge Swap",
];

export function CoincidenceTradeFinder({
  selectedTeam,
  players,
  picks,
  onOpenInSandbox,
}: {
  selectedTeam: string;
  players: PlayerImpact[];
  picks: PickAsset[];
  onOpenInSandbox: (left: TradeSideState, right: TradeSideState, third: TradeSideState | null) => void;
}) {
  const [payload, setPayload] = useState<TradeSuggestionsPayload | null>(null);
  const [error, setError] = useState("");
  const [archFilter, setArchFilter] = useState<"All" | Archetype>("All");
  const [target, setTarget] = useState("");
  const [openError, setOpenError] = useState("");
  const [includeShakeups, setIncludeShakeups] = useState(true);

  useEffect(() => {
    const controller = new AbortController();
    fetch("/data/trade_suggestions.json", { cache: "no-cache", signal: controller.signal })
      .then((res) => {
        if (!res.ok) throw new Error(`Trade suggestions unavailable (${res.status})`);
        return res.json();
      })
      .then((data: TradeSuggestionsPayload) => {
        if (data.model !== "title-dcf-v2") throw new Error("Awaiting the updated Trade Finder feed.");
        setPayload(data);
        setError("");
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(String(err.message));
      });
    return () => controller.abort();
  }, []);

  const profile = payload?.team_profiles[selectedTeam];
  const deals = useMemo(() => {
    if (!payload) return [];
    const byId = new Map(payload.deals.map((d) => [d.id, d]));
    const ids = payload.by_team[selectedTeam] ?? [];
    return ids
      .map((id) => byId.get(id))
      .filter((d): d is SuggestionDeal => Boolean(d))
      .filter((d) => (archFilter === "All" || d.archetype === archFilter) && (includeShakeups || !d.shakeup));
  }, [payload, selectedTeam, archFilter, includeShakeups]);

  const openDeal = (deal: SuggestionDeal) => {
    const orderedTeams = [selectedTeam, ...deal.teams.filter((t) => t !== selectedTeam)];
    const playerById = new Map<number, PlayerImpact>();
    const playerByName = new Map<string, PlayerImpact>();
    for (const p of players) {
      if (p.nba_id != null) playerById.set(Number(p.nba_id), p);
      playerByName.set(`${p.team}:${normName(p.player_name)}`, p);
    }

    const buildSide = (team: string): TradeSideState => {
      const assets: TradeAsset[] = [];
      for (const dest of orderedTeams) {
        if (dest === team) continue;
        const destSide = deal.sides[dest];
        if (!destSide) continue;
        for (const p of destSide.in_players.filter((x) => x.from === team)) {
          const match =
            (p.nba_id != null ? playerById.get(p.nba_id) : undefined) ??
            playerByName.get(`${team}:${normName(p.name)}`);
          if (match && match.team === team) {
            assets.push({ kind: "player", id: `player-${match.nba_id ?? match.player_name}`, player: match, toTeam: dest });
          }
        }
        for (const k of destSide.in_picks.filter((x) => x.from === team)) {
          const match = picks.find(pk => pk.team === team && pk.asset_id === k.asset_id);
          if (match) {
            assets.push({ kind: "pick", id: `pick-${match.asset_id ?? k.id}`, pick: match, toTeam: dest });
          }
        }
      }
      return { team, assets };
    };

    const left = buildSide(orderedTeams[0]);
    const right = buildSide(orderedTeams[1]);
    const third = orderedTeams[2] ? buildSide(orderedTeams[2]) : null;
    const built = [left, right, ...(third ? [third] : [])];
    if (built.some(({team, assets}) => assets.length !== deal.sides[team].out_players.length + deal.sides[team].out_picks.length)) {
      setOpenError("A roster or pick has changed. Refresh before loading this deal.");
      return;
    }
    setOpenError("");
    onOpenInSandbox(left, right, third);
  };

  if (error) return <p role="alert" className="ctf-message">{error}</p>;
  if (!payload) return <p role="status" className="ctf-message">Loading coincidence-of-wants trade engine…</p>;

  const options = Object.entries(profile?.market ?? {}).sort((a,b) => b[1].dcf-a[1].dcf);
  const active = profile?.market[target] ?? options[0]?.[1];
  const bids = Object.entries(active?.bids ?? {}).sort((a,b) => b[1]-a[1]);
  const extent = Math.max(1,...bids.map(([,v]) => Math.abs(v)));
  return (
    <div className="ctf-root">
      {openError && <p role="alert">{openError}</p>}
      {profile && (
        <section className="ctf-profile">
          <div>
            <span>Championship Window</span>
            <strong>
              {profile.record} ({profile.projected_wins.toFixed(0)}W)
              {` · ${profile.before.reduce((a,b)=>a+b,0).toFixed(3)} expected titles over 5 seasons`}
            </strong>
          </div>
          <div>
            <span>Cap / Tax Posture</span>
            <strong className={profile.tax_over > 0 ? "ctf-neg" : "ctf-pos"}>
              {profile.tax_over > 0 ? `+$${profile.tax_over.toFixed(1)}M over tax` : `$${Math.abs(profile.tax_over).toFixed(1)}M under tax`}
              {profile.hard_cap ? " · Hard-capped" : ""}
            </strong>
          </div>
          <div>
            <span>Top On-Court Needs</span>
            <strong>{profile.top_needs.length ? profile.top_needs.join(" · ") : "Balanced"}</strong>
          </div>
          <div>
            <span>Draft assets</span>
            <strong>
              {profile.first_count} verified whole firsts
            </strong>
          </div>
        </section>
      )}

      {active && <details className="ctf-card">
        <summary style={{cursor:"pointer"}}>Trade market · {active.name} · {bids.length} potential buyers</summary>
        <p><select aria-label="Market player" value={profile?.market[target] ? target : options[0]?.[0]} onChange={e=>setTarget(e.target.value)}>
          {options.map(([id,p])=><option key={id} value={id}>{p.name}</option>)}
        </select> · DCF {fmtSigned(active.dcf)} · Lowest sampled return {active.ask == null ? "unobserved" : fmtSigned(active.ask)}</p>
        <p>Best net DCF return from each team among the two-team offers that improve both sides. Only offers sending this player alone or with picks are shown.</p>
        <div style={{display:"grid",gap:4,maxHeight:260,overflowY:"auto"}}>
          {bids.map(([team,v])=><div key={team} style={{display:"grid",gridTemplateColumns:"44px 1fr 100px",alignItems:"center"}}>
            <b>{team}</b><div style={{background:"linear-gradient(to right,transparent 49.8%,#8794a6 50%,transparent 50.2%)"}}>
              <div style={{height:9,background:v>=0?"#149984":"#d68141",width:Math.abs(v)/extent*50+"%",marginLeft:(50+Math.min(0,v)/extent*50)+"%"}} />
            </div><span style={{textAlign:"right"}}>{fmtSigned(v)}</span>
          </div>)}
        </div>
        {profile && profile.pick_uses.length > 0 && <details>
          <summary style={{cursor:"pointer"}}>Best use of each pick in published deals</summary>
          <p>Gains compare the entire package with holding the roster and picks. These alternatives cannot be added together.</p>
          {profile.pick_uses.map(k => <p key={k.name}><strong>{k.name}</strong> · {k.headline} · {fmtSigned(k.gain)}</p>)}
        </details>}
      </details>}
      <div className="ctf-controls">
        <div className="ctf-pills" role="group" aria-label="Trade archetype filter">
          {ARCHETYPE_FILTERS.map((a) => (
            <button key={a} type="button" className={archFilter === a ? "active" : ""} onClick={() => setArchFilter(a)}>
              {a === "All" ? "All deals" : a}
            </button>
          ))}
        </div>
        <label className="ctf-toggle">
          <input type="checkbox" checked={includeShakeups} onChange={(e) => setIncludeShakeups(e.target.checked)} />
          <span>Include core shakeups</span>
        </label>
        <span className="ctf-meta">Preliminary cap screen · As of {payload.as_of} · {deals.length} deals</span>
      </div>

      <small>Gain combines five seasons of title odds with remaining asset value in equivalent dollars. A team can give up title odds for more future value. The deadline is missing. Review restrictions in Trade Machine.</small>
      {deals.length === 0 ? (
        <div className="empty trade-recs-empty">No mutual gains match these filters for {selectedTeam}.</div>
      ) : (
        <div className="ctf-list">
          {deals.map((deal, idx) => {
            const orderedTeams = [selectedTeam, ...deal.teams.filter((t) => t !== selectedTeam)];
            return (
              <article key={deal.id} className="ctf-card">
                <header className="ctf-card-header">
                  <div>
                    <span className="ctf-rank">#{idx + 1}</span>
                    <span className={`ctf-badge ${deal.kind === "3-team" ? "three" : ""}`}>{deal.archetype.toUpperCase()}</span>
                    {deal.shakeup && <span className="ctf-badge shakeup">SHAKEUP</span>}
                    <h3>{deal.headline}</h3>
                    {deal.review === "warning" && (
                      <details>
                        <summary style={{cursor:"pointer"}}>Review {deal.warnings.length} Trade Machine checks</summary>
                        <ul>{deal.warnings.map(label => <li key={label}>{label}</li>)}</ul>
                      </details>
                    )}
                  </div>
                  <div className="ctf-card-actions">
                    <span className="ctf-score" title="Geometric mean of team gains relative to standing pat">
                      Mutual gain <strong>{fmtSigned(deal.score)}</strong>
                    </span>
                    <button type="button" className="ctf-open-btn" onClick={() => openDeal(deal)}>
                      Open in Trade Machine
                    </button>
                  </div>
                </header>

                <div className={`ctf-sides ctf-sides-${orderedTeams.length}`}>
                  {orderedTeams.map((t) => {
                    const side = deal.sides[t];
                    if (!side) return null;
                    return (
                      <div key={t} className={`ctf-side ${t === selectedTeam ? "focus" : ""}`}>
                        <div className="ctf-side-head">
                          <div>
                            <strong>{t}</strong>
                            <span className="ctf-window">
                              {side.projected_wins != null ? `${side.projected_wins.toFixed(0)}W` : ""}
                              {side.core_age != null ? ` · age ${side.core_age.toFixed(1)}` : ""}
                            </span>
                          </div>
                          <div className="ctf-side-nums">
                            <span className={side.val_net >= 0 ? "ctf-pos" : "ctf-neg"}>DCF {fmtSigned(side.val_net)}</span>
                            <span className="ctf-sal">
                              Sal {fmtSigned(side.sal_delta)}
                              {side.ducks_tax && <em className="ctf-tax-pill">Ducks Tax</em>}
                            </span>
                          </div>
                        </div>

                        <ul className="ctf-assets">
                          {side.in_players.map((p) => {
                            const showRole = p.mpg != null && p.proj_mpg != null && Math.abs(p.proj_mpg - p.mpg) >= 3;
                            return (
                              <li key={p.id}>
                                <span>
                                  {p.name}
                                  {p.from && <small> from {p.from}</small>}
                                  {showRole && <small> · {p.mpg!.toFixed(0)}→{p.proj_mpg!.toFixed(0)}m</small>}
                                </span>
                                <strong className={p.val >= 0 ? "ctf-pos" : "ctf-neg"}>{fmtSigned(p.val)}</strong>
                              </li>
                            );
                          })}
                          {side.in_picks.map((k) => (
                            <li key={k.id} className="ctf-pick-row">
                              <span>
                                {k.name}
                                {k.from && <small> from {k.from}</small>}
                              </span>
                              <strong className="ctf-pos">{fmtSigned(k.val)}</strong>
                            </li>
                          ))}
                          {side.in_players.length === 0 && side.in_picks.length === 0 && (
                            <li className="ctf-pick-row">
                              <span><small>Cap &amp; tax relief only</small></span>
                            </li>
                          )}
                        </ul>

                        <details>
                          <summary style={{cursor:"pointer"}}>Gain {fmtSigned(side.gain)} · {side.title_delta >= 0 ? "+" : "−"}{Math.abs(side.title_delta).toPrecision(3)} expected titles</summary>
                          <p>Title odds {fmtSigned(side.court)} plus remaining value {fmtSigned(side.residual)}. The latter includes picks, contract adjustments and value beyond year five.</p>
                          <p>DCF after adjusting for contract control {fmtSigned(side.controlled)}. Asset prices above show unadjusted v22 DCF.</p>
                          <table style={{width:"100%",fontVariantNumeric:"tabular-nums"}}>
                            <thead><tr><th>Season</th><th>Hold</th><th>Trade</th></tr></thead>
                            <tbody>{side.after.map((v,i)=><tr key={i}>
                              <td>{payload.season+i}</td>
                              <td>{(payload.team_profiles[t].before[i]*100).toFixed(2)}%</td>
                              <td>{(v*100).toFixed(2)}%</td>
                            </tr>)}</tbody>
                          </table>
                          {side.alternative && <p>Alternative · {side.alternative.headline} ({fmtSigned(side.alternative.gain)})</p>}
                        </details>
                        <div className="ctf-reasons">
                          {side.reasons.map((r, i) => (
                            <span key={i}>{r}</span>
                          ))}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
