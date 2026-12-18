// The shared agreement ledger's observation date is an upper bound, not an
// exact execution date. CBA-101 (NBA), Trade Rules, Waiting Period for New Contracts.
function utcDate(raw: string): Date | null {
  const d = new Date(raw + "T00:00:00Z");
  return Number.isFinite(d.getTime()) && d.toISOString().slice(0,10) === raw ? d : null;
}

function addMonths(d: Date, n: number): Date {
  // Retain a conservative bound for short months; overflow never clears earlier.
  return new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth()+n, d.getUTCDate()));
}

export function sharedAgreementSigningClearance(notes: string, contractType: string | null | undefined) {
  const m = notes.match(/^Signed agreement known from (\d{4}-\d{2}-\d{2}); ownership verified (\d{4}-\d{2}-\d{2})(?:;|$)/);
  if (!m) return null;
  const observed = utcDate(m[1]), ownership = utcDate(m[2]);
  if (!observed || !ownership || observed > ownership) return null;
  const type = String(contractType ?? "").toUpperCase();
  const jan = Date.UTC(observed.getUTCFullYear() + (observed.getUTCMonth() >= 6 ? 1 : 0), 0, 15);
  let expiry: number;
  if (/DESIGNATED VETERAN.*EXTENSION/.test(type)) {
    expiry = +addMonths(observed,12);
  } else if (/EXTENSION/.test(type)) {
    expiry = +addMonths(observed,6);
  } else if (/^ROOKIE SCALE CONTRACT$|^TWO-WAY CONTRACT(?: \(REST OF SEASON\))?$/.test(type)) {
    expiry = +observed + 30*86400000;
  } else if (/^VETERAN CONTRACT(?: \(REST OF SEASON\))?$|^ROOKIE CONTRACT$/.test(type)) {
    // Including the potential Bird/Early Bird over-cap raise case costs time
    // but can't turn an ambiguous current contract into a false pass.
    expiry = Math.max(+addMonths(observed,3),jan);
  } else {
    return null; // leave an unknown agreement type unknown
  }
  return {signingTradeClearsBy: new Date(expiry).toISOString().slice(0,10),
          signingTradeRestrictionReason: "latest possible expiry from dated agreement evidence"};
}

type NewTeamSigning = {kind: "new_team_free_agent"; known_signed_by: string; previous_team: string; source_url: string};

export function reviewedNewTeamSigningClearance(evidence: NewTeamSigning | undefined, team: string | undefined) {
  if (!evidence || evidence.kind !== "new_team_free_agent" || !team ||
      !/^[A-Z]{3}$/.test(evidence.previous_team) || evidence.previous_team === team ||
      !evidence.source_url.startsWith("https://www.nba.com/")) return null;
  const bound = utcDate(evidence.known_signed_by);
  if (!bound) return null;
  const december = Date.UTC(bound.getUTCFullYear() - (bound.getUTCMonth() < 6 ? 1 : 0), 11, 15);
  const expiry = Math.max(+addMonths(bound, 3), december);
  return { signingTradeClearsBy: new Date(expiry).toISOString().slice(0,10),
           signingTradeRestrictionReason: "verified signing with a new team" };
}
