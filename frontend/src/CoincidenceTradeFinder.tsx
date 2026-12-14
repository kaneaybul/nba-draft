import { useEffect, useMemo, useState } from "react";
import "./coincidenceTradeFinder.css";
import type { PickAsset, PlayerImpact } from "./types";
import type { TradeAsset, TradeSideState } from "./tradeScenarios";

type SuggestionPlayer = {
  id: string;
  nba_id: number | null;
  name: string;
  from?: string;
  v21: number;
  sal27: number;
  age?: number;
  net?: number;
};

type SuggestionPick = {
  id: string;
  name: string;
  from?: string;
  origin: string;
  year: number;
  round: number;
  v21: number;
};

type SuggestionSide = {
  team: string;
  window: string;
  in_players: SuggestionPlayer[];
  out_players: SuggestionPlayer[];
  in_picks: SuggestionPick[];
  out_picks: SuggestionPick[];
  v21_net: number;
  utility: number;
  sal_delta: number;
  new_salary: number;
  ducks_tax: boolean;
  reasons: string[];
};

type SuggestionDeal = {
  id: string;
  kind: "2-team" | "3-team";
  shakeup: boolean;
  teams: string[];
  headline: string;
  min_utility: number;
  avg_utility: number;
  sides: Record<string, SuggestionSide>;
};

type TeamProfile = {
  team: string;
  team_name: string;
  window: string;
  projected_wins: number;
  record: string;
  net_rating: number;
  active_salary: number;
  tax_over: number;
  apron1_room: number;
  hard_cap: number | null;
  first_count: number;
  top_needs: string[];
  surplus_players: string[];
};

type TradeSuggestionsPayload = {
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
  const [kindFilter, setKindFilter] = useState<"all" | "2-team" | "3-team">("all");
  const [includeShakeups, setIncludeShakeups] = useState(true);

  useEffect(() => {
    const controller = new AbortController();
    fetch("/data/trade_suggestions.json", { cache: "no-cache", signal: controller.signal })
      .then((res) => {
        if (!res.ok) throw new Error(`Trade suggestions unavailable (${res.status})`);
        return res.json();
      })
      .then((data: TradeSuggestionsPayload) => {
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
      .filter((d) => (kindFilter === "all" || d.kind === kindFilter) && (includeShakeups || !d.shakeup));
  }, [payload, selectedTeam, kindFilter, includeShakeups]);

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
          if (match) {
            assets.push({ kind: "player", id: `player-${match.nba_id ?? match.player_name}`, player: match, toTeam: dest });
          }
        }
        for (const k of destSide.in_picks.filter((x) => x.from === team)) {
          const match = picks.find(
            (pk) =>
              pk.team === team &&
              pk.draft_year === k.year &&
              pk.round === k.round &&
              (pk.origin_team === k.origin || pk.label?.includes(k.origin))
          );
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
    onOpenInSandbox(left, right, third);
  };

  if (error) return <p role="alert" className="ctf-message">{error}</p>;
  if (!payload) return <p role="status" className="ctf-message">Loading coincidence-of-wants trade engine…</p>;

  return (
    <div className="ctf-root">
      {profile && (
        <section className="ctf-profile">
          <div>
            <span>GM Window</span>
            <strong>{profile.window} · {profile.record} ({profile.projected_wins.toFixed(0)}W proj)</strong>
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
            <span>Draft Chest</span>
            <strong>{profile.first_count} future 1sts · {profile.surplus_players.length ? `Surplus: ${profile.surplus_players.slice(0, 2).join(", ")}` : "Clean rotation"}</strong>
          </div>
        </section>
      )}

      <div className="ctf-controls">
        <div className="ctf-pills" role="group" aria-label="Trade size filter">
          {(["all", "2-team", "3-team"] as const).map((k) => (
            <button key={k} type="button" className={kindFilter === k ? "active" : ""} onClick={() => setKindFilter(k)}>
              {k === "all" ? "All deals" : k === "2-team" ? "2-Team" : "3-Team"}
            </button>
          ))}
        </div>
        <label className="ctf-toggle">
          <input type="checkbox" checked={includeShakeups} onChange={(e) => setIncludeShakeups(e.target.checked)} />
          <span>Include core shakeups</span>
        </label>
        <span className="ctf-meta">CBA-legal · v21 as of {payload.as_of} · {deals.length} deals</span>
      </div>

      {deals.length === 0 ? (
        <div className="empty trade-recs-empty">No CBA-legal coincidence-of-wants trades match these filters for {selectedTeam}.</div>
      ) : (
        <div className="ctf-list">
          {deals.map((deal, idx) => {
            const orderedTeams = [selectedTeam, ...deal.teams.filter((t) => t !== selectedTeam)];
            return (
              <article key={deal.id} className="ctf-card">
                <header className="ctf-card-header">
                  <div>
                    <span className="ctf-rank">#{idx + 1}</span>
                    <span className={`ctf-badge ${deal.kind === "3-team" ? "three" : ""}`}>{deal.kind.toUpperCase()}</span>
                    {deal.shakeup && <span className="ctf-badge shakeup">SHAKEUP</span>}
                    <h3>{deal.headline}</h3>
                  </div>
                  <div className="ctf-card-actions">
                    <span className="ctf-score" title="Weakest-link GM utility score (every team must gain)">
                      Mutual fit <strong>+{deal.min_utility.toFixed(0)}</strong>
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
                            <span className="ctf-window">{side.window}</span>
                          </div>
                          <div className="ctf-side-nums">
                            <span className={side.v21_net >= 0 ? "ctf-pos" : "ctf-neg"}>v21 {fmtSigned(side.v21_net)}</span>
                            <span className="ctf-sal">
                              Sal {fmtSigned(side.sal_delta)}
                              {side.ducks_tax && <em className="ctf-tax-pill">Ducks Tax</em>}
                            </span>
                          </div>
                        </div>

                        <ul className="ctf-assets">
                          {side.in_players.map((p) => (
                            <li key={p.id}>
                              <span>
                                {p.name}
                                {p.from && <small> from {p.from}</small>}
                              </span>
                              <strong className={p.v21 >= 0 ? "ctf-pos" : "ctf-neg"}>{fmtSigned(p.v21)}</strong>
                            </li>
                          ))}
                          {side.in_picks.map((k) => (
                            <li key={k.id} className="ctf-pick-row">
                              <span>
                                {k.name}
                                {k.from && <small> from {k.from}</small>}
                              </span>
                              <strong className="ctf-pos">{fmtSigned(k.v21)}</strong>
                            </li>
                          ))}
                        </ul>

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
