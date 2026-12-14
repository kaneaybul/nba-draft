import { useMemo, useState } from 'react';

export type Change = { key: string; label: string; value: number };
export type HistoryPoint = { date: string; total: number; players: number; picks: number; reporting_cap: number; vintage: string };
export type LeagueTeam = { team: string; points?: HistoryPoint[] };
type TradeWaiver = { player: string; acquired: string; waived: string; dead_cap: number; source: string };
type TradePiece = { id: string; name: string; direction: 'in' | 'out' | 'terms'; value: number | null; basis_date?: string | null };
type TradeDeal = { id: string; date: string; source: string; counterparties: string[]; pieces: TradePiece[]; net: number };
export type AttributionAnalysis = {
  start: string; end: string; opening: number; closing: number; change: number;
  categories: Record<string, number>; components: Record<string, Record<string, number>>;
  contributors: Record<string, { player: string; value: number }[]>;
  tradeWaivers: TradeWaiver[];
  tradeDeals?: TradeDeal[];
  validation: { reconciliation_error: number };
};
export const money = (value: number) => `${value <= -50000 ? '−' : ''}$${(Math.abs(value) / 1e6).toLocaleString(undefined, { maximumFractionDigits: 1 })}M`;
export const signedMoney = (value: number) => `${value >= 50000 ? '+' : ''}${money(value)}`;
export const categoryLabels = {
  minutes: 'Injuries / Minutes Distribution', aging: 'Aging', player: 'Player Development', draft: 'Draftee Talent Revisions', control_loss: 'Loss of Team Control', trades: 'Trades',
  contracts: 'Contract Management', fa: 'FA Signings', own_picks: 'Own Pick Revaluation',
  acquired_picks: 'Acquired Pick Revaluation', lottery: 'Lottery Luck',
  automatic: 'Automatic Pick Additions',
};
export type CategoryKey = keyof typeof categoryLabels;
export const rankingLabels = { change: 'Value change', ...categoryLabels, total: 'Total asset value', players: 'Player value', picks: 'Pick value' };
export type RankingMetric = keyof typeof rankingLabels;
const categoryKeys = Object.keys(categoryLabels) as CategoryKey[];
export const hasSplitDraftAccounting = (valuationMethod?: string) => valuationMethod === 'peak4-payroll-0.8-v17' || valuationMethod === 'peak4-payroll-0.8-v18' || valuationMethod === 'peak4-payroll-0.8-v19' || valuationMethod === 'peak4-payroll-0.8-v20-sparse-direct-role-refit-20261116-evidence-v2-transient-roster';
export const accountingCategoryKeys = (split: boolean, sparse=false): CategoryKey[] => categoryKeys.filter(key => (split || key !== 'control_loss')&&(sparse||key!=='minutes'));
export const categoryLabel = (key: string, split = true) => key === 'draft' && !split ? 'Draftee Development' : categoryLabels[key as CategoryKey];
export const accountingRankingLabels = (split: boolean, sparse=false) => Object.fromEntries(Object.entries(rankingLabels).filter(([key]) => (split || key !== 'control_loss')&&(sparse||key!=='minutes')).map(([key, label]) => [key, key === 'draft' && !split ? 'Draftee Development' : label]));

export type AttributionInterval = {
  start: string; end: string; opening: number; closing: number;
  categories: Record<string, number>; components: Record<string, Record<string, number>>;
  contributors: Record<string, { player: string; value: number }[]>;
  reconciliation_error: number;
};
export type AttributionLedger = { team: string; method: string; valuation_method: string; intervals: AttributionInterval[]; trade_waivers?: TradeWaiver[]; trade_deals?: TradeDeal[] };
export function aggregateAttribution(ledger: AttributionLedger, start: string, end: string, opening: number, closing: number, valuationMethod?: string): AttributionAnalysis | null {
  const split = hasSplitDraftAccounting(valuationMethod);
  const expectedKeys = accountingCategoryKeys(split,valuationMethod==='peak4-payroll-0.8-v20-sparse-direct-role-refit-20261116-evidence-v2-transient-roster');
  const expectedAttribution = valuationMethod==='peak4-payroll-0.8-v20-sparse-direct-role-refit-20261116-evidence-v2-transient-roster'?'forecast-based-attribution-v12-sparse-refit-20261116-evidence-v2-transient-roster':split ? 'forecast-based-attribution-v9' : (valuationMethod === 'peak4-payroll-0.8-v13' || valuationMethod === 'peak4-payroll-0.8-v14' || valuationMethod === 'peak4-payroll-0.8-v15' || valuationMethod === 'peak4-payroll-0.8-v16' || valuationMethod === 'peak4-payroll-0.8-v21' || valuationMethod === 'dcf8-career-payroll-0.8-v22')
    ? 'forecast-based-attribution-v8'
    : /^peak4-payroll-0\.8-v(?:[1-9]|1[0-2])$/.test(valuationMethod ?? '')
      ? 'forecast-based-attribution-v7' : null;
  if (!expectedAttribution || ledger.method !== expectedAttribution || ledger.valuation_method !== valuationMethod || start > end) return null;
  const rows = ledger.intervals.filter(row => start < row.end && row.end <= end);
  if (start !== end && (!rows.length || rows[0].start !== start || rows[rows.length - 1].end !== end)) return null;
  const categories = Object.fromEntries(expectedKeys.map(key => [key, 0]));
  const components: Record<string, Record<string, number>> = {};
  const contributions: Record<string, Record<string, number>> = {};
  let prior = start, value = opening;
  for (const row of rows) {
    if (row.start !== prior || Math.abs(row.opening - value) > .01 || !Number.isFinite(row.reconciliation_error) || Math.abs(row.reconciliation_error) > .01) return null;
    if (Object.keys(row.categories).length !== expectedKeys.length || expectedKeys.some(key => !Number.isFinite(row.categories[key]))) return null;
    if (Math.abs(row.opening + Object.values(row.categories).reduce((a, b) => a + b, 0) - row.closing) > .01) return null;
    for (const [key, amount] of Object.entries(row.categories)) {
      categories[key] += amount;
      components[key] ??= {};
      const parts = row.components[key];
      if (!parts || Math.abs(Object.values(parts).reduce((a, b) => a + b, 0) - amount) > .01) return null;
      for (const [label, part] of Object.entries(parts)) components[key][label] = (components[key][label] ?? 0) + part;
      contributions[key] ??= {};
      for (const c of row.contributors[key] ?? []) contributions[key][c.player] = (contributions[key][c.player] ?? 0) + c.value;
    }
    prior = row.end; value = row.closing;
  }
  const error = opening + Object.values(categories).reduce((a, b) => a + b, 0) - closing;
  if (Math.abs(value - closing) > .01 || Math.abs(error) > .01) return null;
  const tradeWaivers = ledger.trade_waivers?.filter(deal => start < deal.waived && deal.waived <= end) ?? [];
  const tradeDeals = ledger.trade_deals?.filter(deal => start < deal.date && deal.date <= end);
  return { start, end, opening, closing, change: closing - opening, categories, components, tradeWaivers, tradeDeals,
    contributors: Object.fromEntries(Object.entries(contributions).map(([key, people]) => [key, Object.entries(people).map(([player, value]) => ({ player, value })).sort((a, b) => Math.abs(b.value) - Math.abs(a.value))])), validation: { reconciliation_error: error } };
}

export function TradeBreakdown({ deals }: { deals: TradeDeal[] }) {
  if (!deals.length) return <p>No dated deals in this range.</p>;
  return <>
    <h4>Deals in this range</h4>
    <p className="ah-caption">Deal estimates use pre-trade player quotes and reviewed pick terms. When a pick needs a later historical mark, its date appears beside the value. The waterfall uses period marks. Cash and trade exceptions carry no asset value.</p>
    <div className="ah-trade-list">
      {deals.map((deal, index) => {
        const incomplete = deal.pieces.some(piece => piece.value === null);
        const hasPrices = deal.pieces.some(piece => piece.value !== null);
        return <details key={`${deal.date}-${deal.id}`} className="ah-trade-deal" open={index === 0}>
          <summary>
            <span>{deal.date} · {deal.counterparties.join(', ')}</span>
            <strong className={deal.net >= 0 ? 'ah-positive' : 'ah-negative'}>
              {hasPrices ? `${incomplete ? 'Priced net' : 'Net'} ${signedMoney(deal.net)}` : 'Value unavailable'}
            </strong>
          </summary>
          <div className="ah-trade-pieces">
            {([['in', 'Incoming'], ['out', 'Outgoing'], ['terms', 'Rights changes']] as const).map(([direction, label]) => {
              const pieces = deal.pieces.filter(piece => piece.direction === direction)
                .sort((a, b) => Number(a.value === null) - Number(b.value === null) || Math.abs(b.value ?? 0) - Math.abs(a.value ?? 0));
              if (direction === 'terms' && !pieces.length) return null;
              const priced = pieces.filter(piece => piece.value !== null);
              const subtotal = priced.reduce((sum, piece) => sum + (piece.value ?? 0), 0);
              return <div key={direction}>
                <h4 className="ah-ledger-heading">
                  <span>{label}</span>
                  {priced.length > 0 && <strong className={subtotal >= 0 ? 'ah-positive' : 'ah-negative'}>{signedMoney(subtotal)}</strong>}
                </h4>
                {pieces.length ? <ul>{pieces.map((piece, i) => <li key={`${piece.id}-${i}`}>
                  <span title={piece.basis_date ? `Quote as of ${piece.basis_date}` : undefined}>{piece.name}
                    {piece.basis_date && piece.basis_date > deal.date && <small> · {piece.basis_date} mark</small>}
                  </span>
                  <strong className={piece.value === null ? undefined : piece.value >= 0 ? 'ah-positive' : 'ah-negative'}>{piece.value === null ? 'Unpriced' : signedMoney(piece.value)}</strong>
                </li>)}</ul> : <p className="ah-caption">No modeled assets</p>}
              </div>;
            })}
          </div>
          {deal.source.startsWith('https://') && <a className="ah-trade-source" href={deal.source} target="_blank" rel="noreferrer">Transaction source</a>}
        </details>;
      })}
    </div>
  </>;
}

export function ContributorLedger({ rows }: { rows: { player: string; value: number }[] }) {
  const positives = rows.filter(row => row.value > 0).sort((a, b) => b.value - a.value);
  const negatives = rows.filter(row => row.value < 0).sort((a, b) => a.value - b.value);
  const posSum = positives.reduce((sum, row) => sum + row.value, 0);
  const negSum = negatives.reduce((sum, row) => sum + row.value, 0);
  return <div className="ah-trade-pieces ah-contributor-ledger">
    <div>
      <h4 className="ah-ledger-heading"><span>Positive</span><strong className="ah-positive">{signedMoney(posSum)}</strong></h4>
      {positives.length ? <ul>{positives.map(row => <li key={row.player}><span>{row.player}</span><strong className="ah-positive">{signedMoney(row.value)}</strong></li>)}</ul> : <p className="ah-caption">None</p>}
    </div>
    <div>
      <h4 className="ah-ledger-heading"><span>Negative</span><strong className="ah-negative">{signedMoney(negSum)}</strong></h4>
      {negatives.length ? <ul>{negatives.map(row => <li key={row.player}><span>{row.player}</span><strong className="ah-negative">{signedMoney(row.value)}</strong></li>)}</ul> : <p className="ah-caption">None</p>}
    </div>
  </div>;
}

export function Waterfall({ opening, closing, changes, analysis, active=null, onToggle }: {
  opening: number; closing: number; changes: Change[]; analysis: AttributionAnalysis; active?:string|null; onToggle:(key:string)=>void;
}) {
  const split = Object.prototype.hasOwnProperty.call(analysis.categories, 'control_loss');
  const error = opening + changes.reduce((sum, row) => sum + row.value, 0) - closing;
  if (![opening, closing, ...changes.map(row => row.value)].every(Number.isFinite) || Math.abs(error) > .01) {
    return <p role="status">The category breakdown is unavailable for this period. Total change: {signedMoney(closing - opening)}.</p>;
  }
  let running = opening;
  const rows = [
    { key: 'opening', label: 'Starting value', value: opening, from: 0, to: opening, total: true },
    ...changes.map(row => { const from = running; running += row.value; return { ...row, label: categoryLabel(row.key, split) ?? row.label, from, to: running, total: false }; }),
    { key: 'closing', label: 'Ending value', value: closing, from: 0, to: closing, total: true },
  ];
  const low = Math.min(0, ...rows.flatMap(row => [row.from, row.to]));
  const high = Math.max(0, ...rows.flatMap(row => [row.from, row.to]));
  const span = Math.max(1, high - low);
  const y = (value: number) => 300 - (value - low) / span * 250;
  const width = Math.max(850, rows.length * 100 + 90);
  const step = (width - 90) / rows.length;
  const picked = changes.find(row => row.key === active);
  return <>
    <div className="ah-waterfall-scroll" tabIndex={0} aria-label="Asset value waterfall, scroll horizontally">
      <svg viewBox={`0 0 ${width} 405`} style={{ minWidth: width }} role="img" aria-label={`Asset value changed from ${money(opening)} to ${money(closing)}`}>
        <title>Asset value waterfall</title>
        {[0, .5, 1].map(t => { const value = low + t * span; return <g key={t}><line x1="75" x2={width - 10} y1={y(value)} y2={y(value)} stroke="currentColor" opacity=".15"/><text x="0" y={y(value) + 4}>{money(value)}</text></g>; })}
        {rows.map((row, index) => {
          const x = 85 + index * step;
          const top = y(Math.max(row.from, row.to));
          return <g key={row.key}>
            {index > 0 && <line x1={x - step + 62} x2={x} y1={y(rows[index - 1].to)} y2={y(rows[index - 1].to)} stroke="currentColor" opacity=".4" strokeDasharray="3 3"/>}
            <rect x={x} y={top} width="62" height={Math.max(1, Math.abs(y(row.from) - y(row.to)))} rx="3" fill={row.total ? '#88a9e8' : row.value >= 0 ? '#6bd4c3' : '#f18f99'}><title>{`${row.label}: ${row.total ? money(row.value) : signedMoney(row.value)}`}</title></rect>
            <text x={x + 31} y={top - 9} textAnchor="middle">{row.total ? money(row.value) : signedMoney(row.value)}</text>
            <text x={x + 31} y="330" textAnchor="middle">{row.label.split(' ').reduce<string[][]>((lines, word) => { const line = lines[lines.length - 1]; if (line.join(' ').length + word.length > 15) lines.push([word]); else line.push(word); return lines; }, [[]]).map((words, line) => <tspan key={line} x={x + 31} dy={line ? 16 : 0}>{words.join(' ')}</tspan>)}</text>
          </g>;
        })}
      </svg>
    </div>
    <div className="ah-change-chips" aria-label="Change categories">{changes.map(row => <button key={row.key} aria-pressed={active === row.key} onClick={() => onToggle(row.key)}><span>{categoryLabel(row.key, split) ?? row.label}</span><strong className={row.value >= 0 ? 'ah-positive' : 'ah-negative'}>{signedMoney(row.value)}</strong></button>)}</div>
    {picked && <section className="ah-drilldown"><h3>{categoryLabel(picked.key, split) ?? picked.label}</h3>
      {picked.key === 'trades' && analysis.tradeDeals ? <TradeBreakdown deals={analysis.tradeDeals}/> :
        analysis.components[picked.key] && <ul>{Object.entries(analysis.components[picked.key]).map(([label, value]) => <li key={label}><span>{label}</span><strong>{signedMoney(value)}</strong></li>)}</ul>}
      {picked.key === (split ? 'control_loss' : 'trades') && analysis.tradeWaivers.length > 0 && <>
        <h4>Reported dead cap</h4>
        <p className="ah-caption">Cap charges are separate from the asset value totals.</p>
        <ul>{analysis.tradeWaivers.map(deal => (
          <li key={deal.player}>
            <span>{deal.player}</span>
            <strong><a href={deal.source} target="_blank" rel="noreferrer">
              {deal.dead_cap.toLocaleString('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 })}
            </a></strong>
          </li>
        ))}</ul>
      </>}
      {(picked.key !== 'trades' || !analysis.tradeDeals) && !!analysis.contributors[picked.key]?.length && <ContributorLedger rows={analysis.contributors[picked.key]}/>}
    </section>}
  </>;
}

export type LeagueRow = {
  team: string; total: number; change: number; players: number; picks: number;
  categories: Record<string, number> | null;
};
export function leagueRows(teams: LeagueTeam[], ledgers: Record<string, AttributionLedger>, start: string, end: string, cap: number, valuationMethod?: string): LeagueRow[] {
  return teams.flatMap(team => {
    const first = team.points?.find(point => point.date === start && point.reporting_cap === cap);
    const last = team.points?.find(point => point.date === end && point.reporting_cap === cap);
    if (!first || !last || ![first.total, last.total, last.players, last.picks].every(Number.isFinite)) return [];
    const ledger = ledgers[team.team];
    const analysis = ledger?.team === team.team ? aggregateAttribution(ledger, start, end, first.total, last.total, valuationMethod) : null;
    return [{ team: team.team, total: last.total, change: last.total - first.total, players: last.players, picks: last.picks, categories: analysis?.categories ?? null }];
  });
}
export const leagueMetricValue = (row: LeagueRow, metric: RankingMetric): number | undefined =>
  metric in categoryLabels ? row.categories?.[metric] : row[metric as 'change' | 'total' | 'players' | 'picks'];
export function rankLeague(rows: LeagueRow[], metric: RankingMetric) {
  return rows.flatMap(row => {
    const value = leagueMetricValue(row, metric);
    return value !== undefined && Number.isFinite(value) ? [{ ...row, value }] : [];
  }).sort((a, b) => b.value - a.value || a.team.localeCompare(b.team));
}
export function LeagueComparison({ metric: selectedMetric, onMetricChange, teams, ledgers = {}, valuationMethod, loading = false, start, end, cap, selectedTeam, onSelect }: {
  metric?: RankingMetric; onMetricChange?: (metric: RankingMetric) => void;
  teams: LeagueTeam[]; ledgers?: Record<string, AttributionLedger>; valuationMethod?: string; loading?: boolean;
  start: string; end: string; cap: number; selectedTeam: string; onSelect: (team: string) => void;
}) {
  const [localMetric, setLocalMetric] = useState<RankingMetric>('change');
  const split = hasSplitDraftAccounting(valuationMethod);
  const labels = accountingRankingLabels(split,valuationMethod==='peak4-payroll-0.8-v20-sparse-direct-role-refit-20261116-evidence-v2-transient-roster');
  const requestedMetric = selectedMetric ?? localMetric;
  const metric = !split && requestedMetric === 'control_loss' ? 'change' : requestedMetric;
  const setMetric = onMetricChange ?? setLocalMetric;
  const rows = useMemo(() => leagueRows(teams, ledgers, start, end, cap, valuationMethod), [teams, ledgers, start, end, cap, valuationMethod]);
  const comparable = rankLeague(rows, metric);
  const missing = teams.filter(team => !comparable.some(row => row.team === team.team));
  const missingDates = teams.filter(team => !rows.some(row => row.team === team.team));
  const missingAttribution = rows.filter(row => !row.categories);
  const extent = Math.max(1, ...comparable.map(row => Math.abs(row.value)));
  const rank = comparable.findIndex(row => row.team === selectedTeam);
  const net = comparable.reduce((sum, row) => sum + row.value, 0);
  const avg = comparable.length ? net / comparable.length : 0;
  const label = labels[metric];
  const isChange = metric === 'change' || metric in categoryLabels;
  const format = isChange ? signedMoney : money;
  const columns: RankingMetric[] = ['total', 'change', ...accountingCategoryKeys(split,valuationMethod==='peak4-payroll-0.8-v20-sparse-direct-role-refit-20261116-evidence-v2-transient-roster'), 'players', 'picks'];
  return <section className="ah-league-panel">
    <div className="ah-chart-heading"><div><h2>Across the league</h2><p className="ah-caption">{start} → {end} · {comparable.length} teams with matching {metric in categoryLabels ? 'waterfalls, dates and cap' : 'dates and cap'}</p></div><label>Rank by<select value={metric} onChange={event => setMetric(event.target.value as RankingMetric)}>{Object.entries(labels).map(([key, name]) => <option key={key} value={key}>{name}</option>)}</select></label></div>
    <div className="ah-stats ah-league-stats"><div><span>{selectedTeam} rank · {label}</span><strong>{rank >= 0 ? `${rank + 1} / ${comparable.length}` : 'Unavailable'}</strong></div><div><span>League average · {label}</span><strong className={avg >= 0 ? 'ah-positive' : 'ah-negative'}>{comparable.length ? format(avg) : '—'}</strong></div><div><span>League combined · {label}</span><strong className={net >= 0 ? 'ah-positive' : 'ah-negative'}>{comparable.length ? format(net) : '—'}</strong></div><div><span>Highest · {label}</span><strong>{comparable[0]?.team ?? '—'}</strong></div><div><span>Lowest · {label}</span><strong>{comparable[comparable.length - 1]?.team ?? '—'}</strong></div></div>
    {loading && <p role="status" className="ah-caption">Loading league waterfall categories…</p>}
    {!loading && !comparable.length && <p role="status">No validated league data is available for this category and period.</p>}
    <div className="ah-ranking">{comparable.map((row, index) => <button key={row.team} className={row.team === selectedTeam ? 'ah-selected-team' : ''} onClick={() => onSelect(row.team)} aria-label={`${index + 1}. ${row.team}, ${label}: ${format(row.value)}`}><span className="ah-rank">{index + 1}</span><strong>{row.team}</strong><span className="ah-rank-track"><span className={row.value >= 0 ? 'ah-bar-positive' : 'ah-bar-negative'} style={{ left: row.value >= 0 ? '50%' : `${50 - Math.abs(row.value) / extent * 50}%`, width: `${Math.abs(row.value) / extent * 50}%` }}/></span><span>{format(row.value)}</span></button>)}</div>
    {!!missingDates.length && <p className="ah-caption">Missing matching observations: {missingDates.map(team => team.team).join(', ')}.</p>}
    {!loading && !!missingAttribution.length && <p className="ah-caption">Waterfall categories unavailable: {missingAttribution.map(row => row.team).join(', ')}. These teams are excluded from category rankings.</p>}
    {!!missing.length && metric in categoryLabels && <p className="ah-caption">Category ranking covers {comparable.length} of {teams.length} teams.</p>}
    <details className="ah-method"><summary>Full league table</summary><div className="ah-table ah-league-table" tabIndex={0} aria-label="League values and waterfall categories, scroll horizontally"><table><thead><tr><th scope="col">Rank</th><th scope="col">Team</th>{columns.map(key => <th key={key} scope="col" aria-sort={metric === key ? 'descending' : 'none'}><button onClick={() => setMetric(key)}>{labels[key]}</button></th>)}</tr></thead><tbody>{comparable.map((row, index) => <tr key={row.team}><td>{index + 1}</td><td>{row.team}</td>{columns.map(key => { const value = leagueMetricValue(row, key); return <td key={key}>{value === undefined ? '—' : key === 'change' || key in categoryLabels ? signedMoney(value) : money(value)}</td>; })}</tr>)}</tbody></table></div></details>
    <p className="ah-caption">Category rankings use the same waterfall amounts and selected dates. The categories sum to value change.</p>
  </section>;
}


