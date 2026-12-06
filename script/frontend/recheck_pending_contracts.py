"""Targeted signed-term checks only. Returns additions; never modifies saved ledgers.
fetch_one's raw files live only in an automatically removed temporary directory.
No rotation, inferred salaries, alternate providers, or identity-by-name alone.
"""
from __future__ import annotations
import copy,json,math,re,sys,tempfile,unicodedata
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen

TEAM_SLUGS={
 'ATL':'hawks','BKN':'nets','BOS':'celtics','CHA':'hornets','CHI':'bulls',
 'CLE':'cavaliers','DAL':'mavericks','DEN':'nuggets','DET':'pistons','GSW':'warriors',
 'HOU':'rockets','IND':'pacers','LAC':'clippers','LAL':'lakers','MEM':'grizzlies',
 'MIA':'heat','MIL':'bucks','MIN':'timberwolves','NOP':'pelicans','NYK':'knicks',
 'OKC':'thunder','ORL':'magic','PHI':'sixers','PHX':'suns','POR':'trailblazers',
 'SAC':'kings','SAS':'spurs','TOR':'raptors','UTA':'jazz','WAS':'wizards',
}
_SUFFIXES={'jr','sr','ii','iii','iv','v'}

def _key(s):return re.sub('[^a-z0-9]','',unicodedata.normalize('NFKD',str(s)).encode('ascii','ignore').decode().lower())
def _tokens(s):
 text=unicodedata.normalize('NFKD',str(s)).encode('ascii','ignore').decode().lower()
 parts=[re.sub('[^a-z0-9]','',p)for p in re.split(r'[\s\-]+',text)]
 parts=[p for p in parts if p]
 while len(parts)>1 and parts[-1] in _SUFFIXES:parts.pop()
 return parts

def _edit_distance(a,b):
 if a==b:return 0
 if not a:return len(b)
 if not b:return len(a)
 prev=list(range(len(b)+1))
 for i,ca in enumerate(a,1):
  curr=[i]
  for j,cb in enumerate(b,1):
   curr.append(min(prev[j]+1,curr[j-1]+1,prev[j-1]+(ca!=cb)))
  prev=curr
 return prev[-1]

def _names_compatible(source_name,expected_name,*,dob_verified=False):
 """Exact normalized match, or DOB-verified same-last-name spelling/nickname variant."""
 if not source_name or not expected_name:return False
 if _key(source_name)==_key(expected_name):return True
 if not dob_verified:return False
 sp,ep=_tokens(source_name),_tokens(expected_name)
 if len(sp)<2 or len(ep)<2 or sp[-1]!=ep[-1]:return False
 sf,ef=sp[0],ep[0]
 if sf==ef:return True
 if min(len(sf),len(ef))>=2 and (sf.startswith(ef) or ef.startswith(sf)):return True
 return sf[0]==ef[0] and _edit_distance(sf,ef)<=2

def _dob(s):
 for fmt in ('%Y-%m-%d','%b %d, %Y','%B %d, %Y'):
  try:return datetime.strptime(str(s).strip(),fmt).date().isoformat()
  except ValueError:pass
 return None

def _url(s):
 u=urlparse(str(s));return u.scheme=='https' and u.hostname in ('www.salaryswish.com','salaryswish.com') and u.path.startswith('/players/') and not u.query and not u.fragment

def fetch_official_nba_profile(nba_id,expected_name,*,opener=None):
 """Fetch verified (birthdate_iso, official_url) from www.nba.com/player/<id>.
 Returns None on network/schema/identity mismatch; never invents identity.
 """
 pid=int(nba_id)
 if pid<=0:return None
 url=f'https://www.nba.com/player/{pid}'
 open_fn=opener or (lambda req:urlopen(req,timeout=12))
 try:
  req=Request(url,headers={'User-Agent':'Mozilla/5.0','Accept':'text/html'})
  with open_fn(req) as resp:
   final_url=resp.geturl() if hasattr(resp,'geturl') else url
   if urlparse(final_url).hostname not in ('www.nba.com','nba.com'):return None
   body=resp.read(2_500_000).decode('utf-8',errors='ignore')
  matches=re.findall(r'<script\b(?=[^>]*\bid=[\"\']__NEXT_DATA__[\"\'])[^>]*>(.*?)</script>',body,re.S)
  if len(matches)!=1:return None
  info=json.loads(matches[0])['props']['pageProps']['player']['info']
  if int(info.get('PERSON_ID',-1))!=pid:return None
  official_name=(info.get('DISPLAY_FIRST_LAST') or f"{info.get('FIRST_NAME','')} {info.get('LAST_NAME','')}".strip()).strip()
  if not _names_compatible(official_name,expected_name,dob_verified=True):return None
  dob=_dob(str(info.get('BIRTHDATE',''))[:10])
  if not dob:return None
  return dob,final_url
 except Exception:
  return None

def find_team_roster_urls(team,player_name,*,opener=None):
 """Discover candidate SalarySwish player URLs on the signing team's roster page matching last name."""
 slug=TEAM_SLUGS.get(str(team or '').upper())
 tokens=_tokens(player_name)
 if not slug or len(tokens)<2:return []
 last=tokens[-1]
 url=f'https://www.salaryswish.com/teams/{slug}'
 open_fn=opener or (lambda req:urlopen(req,timeout=12))
 try:
  req=Request(url,headers={'User-Agent':'Mozilla/5.0','Accept':'text/html'})
  with open_fn(req) as resp:
   body=resp.read(2_500_000).decode('utf-8',errors='ignore')
 except Exception:
  return []
 found=set()
 for href,label in re.findall(r'href=[\"\'](/players/[a-z0-9-]+)[\"\'][^>]*>(.*?)</a>',body,re.S|re.I):
  clean_label=re.sub(r'<[^>]+>',' ',label).strip()
  slug_parts=[p for p in href.removeprefix('/players/').split('-') if p and p not in _SUFFIXES]
  label_tokens=_tokens(clean_label)
  if (slug_parts and slug_parts[-1]==last) or (label_tokens and label_tokens[-1]==last):
   full='https://www.salaryswish.com'+href
   if _url(full):found.add(full)
 return sorted(found)[:5]

def review_result(pending,result,identity,asof):
 """Pure review: identity is accepted NBA-ID/provider binding, not fetched claims."""
 pid=int(pending['nba_id']);observed=pending['known_from'];day=date.fromisoformat(asof);date.fromisoformat(observed)
 if observed>asof:return [],'future_pending_signing'
 if int(identity.get('nba_id',-1))!=pid or identity.get('confirmed')is not True:return [],'identity_not_accepted'
 if result.get('status')!='available':return [],'provider_'+str(result.get('status','unavailable'))
 if int(result.get('nba_id',-1))!=pid:return [],'wrong_returned_identity'
 verified_url=identity.get('source_url');dob=identity.get('birthdate')
 if not verified_url and not dob:return [],'provider_identity_binding_missing'
 if verified_url and (not _url(verified_url)or result.get('url')!=verified_url):return [],'provider_profile_changed'
 candidates=[]
 for a in result.get('agreements',[]):
  try:
   if int(a.get('nba_id',-1))!=pid or a.get('signing_team')!=pending['team']:continue
   known=a.get('known_from','');date.fromisoformat(known)
   if not observed<=known<=asof:continue
   if a.get('source')!=result.get('url') or not _url(a.get('source')):continue
   dob_verified=False
   if dob:
    if not _dob(dob)or _dob(a.get('source_profile_birthdate'))!=_dob(dob):continue
    dob_verified=True
   if not _names_compatible(a.get('source_profile_name'),identity.get('player_name',pending['player_name']),dob_verified=dob_verified):continue
   if a.get('schedule_complete')is not True or a.get('table_complete')is not True:continue
   if a.get('annual_rate_unresolved_years') or (a.get('max_salary_asof_review_required')and not a.get('max_salary_asof_formula_verified')):continue
   cells=a.get('salaries',[]);years=[int(c['year'])for c in cells]
   if not years or len(set(years))!=len(years)or sorted(years)!=list(range(min(years),max(years)+1)):continue
   year=day.year+(day.month>=7)
   if year not in years:continue
   if any(not isinstance(c.get('amount'),(int,float))or isinstance(c['amount'],bool)or not math.isfinite(c['amount'])or c['amount']<=0 or c.get('known_from',known)>asof for c in cells):continue
   if int(a.get('expiry_season',0))!=max(years):continue
   if a.get('resets_prior_schedule')is not True or any(t in a.get('contract_type','').upper()for t in ('EXTENSION','RENEGOTIATION')):continue
   if bool(pending.get('two_way'))!=('TWO-WAY'in a.get('contract_type','').upper()):continue
   candidates.append(a)
  except (ValueError,TypeError,KeyError):continue
 unique={json.dumps(a,sort_keys=True):a for a in candidates}
 if len(unique)!=1:return [],'absent_stale_incomplete_or_ambiguous_terms'
 addition=copy.deepcopy(next(iter(unique.values())))
 addition.update(pending_event_id=pending.get('event_id'),pending_event_date=observed)
 if not addition['pending_event_id']:return [],'missing_confirmed_pending_event'
 return [addition],None

def recheck_pending_contracts(pending,accepted_identities,asof,repo=None,max_checks=8,fetcher=None,team_url_finder=None):
 """Return {reviewed_additions, pending, checks}; no saved-state mutation.
 pending is caller's confirmed pending-only queue (nba_id/name/team/known_from).
 accepted_identities maps NBA ID to confirmed identity + previously accepted
 SalarySwish source_url OR independently confirmed birthdate. No name-only trust.
 """
 date.fromisoformat(asof)
 if not 1<=max_checks<=30:raise ValueError('Targeted bounded check limit required')
 rows=list(pending);ids=[int(r['nba_id'])for r in rows]
 if any(pid<=0 for pid in ids)or len(set(ids))!=len(ids):raise ValueError('Confirmed unique positive NBA IDs required')
 default_fetcher=fetcher is None
 if default_fetcher:
  root=Path(repo or Path(__file__).resolve().parents[2]);sys.path.insert(0,str(root/'script/asset_history/backfill'))
  from contracts import fetch_one
  fetcher=fetch_one
 if team_url_finder is None:
  team_url_finder=find_team_roster_urls if default_fetcher else (lambda team,name:[])
 additions=[];remaining=[];checks=[];attempts=0
 with tempfile.TemporaryDirectory(prefix='nba-pending-terms-')as directory:
  out=Path(directory);(out/'raw').mkdir()
  for row in rows:
   pid=int(row['nba_id']);identity=accepted_identities.get(pid,accepted_identities.get(str(pid),{}));reason=None;new=[]
   if attempts>=max_checks:reason='bounded_check_deferred'
   elif identity.get('confirmed')is not True or int(identity.get('nba_id',-1))!=pid:reason='identity_not_accepted'
   elif not identity.get('source_url')and not identity.get('birthdate'):reason='provider_identity_binding_missing'
   elif identity.get('source_url')and not _url(identity['source_url']):reason='provider_not_approved'
   elif row['known_from']>asof:reason='future_pending_signing'
   else:
    player={'nba_id':pid,'player_name':identity.get('player_name',row['player_name'])}
    if identity.get('source_url'):player['source_url']=identity['source_url']
    attempts+=1
    direct_url=None
    try:
     result=fetcher(player,out,True,out/'raw',asof)
     direct_url=result.get('url')
     new,reason=review_result(row,result,identity,asof)
    except Exception as e:reason='provider_error_'+type(e).__name__
    # Fallback: when a DOB-verified new player's name spelling differs on SalarySwish
    # (e.g. Zack vs Zach), inspect last-name matches on the signing team's roster page.
    if not new and not identity.get('source_url') and identity.get('birthdate') and row.get('team') in TEAM_SLUGS and attempts<max_checks:
     cand_urls=[u for u in team_url_finder(row['team'],row['player_name']) if _url(u) and u!=direct_url][:3]
     alt_matches={}
     for idx,cand_url in enumerate(cand_urls):
      if attempts>=max_checks:break
      attempts+=1
      cand_raw=out/f'raw_alt_{pid}_{idx}';cand_raw.mkdir(exist_ok=True)
      try:
       alt_res=fetcher({**player,'source_url':cand_url},out,True,cand_raw,asof)
       alt_new,_=review_result(row,alt_res,identity,asof)
       for item in alt_new:
        alt_matches[json.dumps(item,sort_keys=True)]=item
      except Exception:pass
     if len(alt_matches)==1:
      new=[next(iter(alt_matches.values()))];reason=None
     elif len(alt_matches)>1:
      reason='absent_stale_incomplete_or_ambiguous_terms'
   additions.extend(new);checks.append({'nba_id':pid,'resolved':bool(new),'reason':reason})
   if not new:remaining.append(copy.deepcopy(row))
 return {'asof':asof,'reviewed_additions':additions,'pending':remaining,'checks':checks,'attempts':attempts,'rotation':False,'saved_state_written':False}


def recheck(pending,saved_agreements,asof,*,repo=None,max_checks=8,fetcher=None,team_url_finder=None):
 """Public API. Bind pending IDs only to their already accepted saved profile.
 Optional pending fields verified_official_birthdate + official_identity_source
 (nba.com) are caller-reviewed identity evidence, never inferred from fetched names.
 """
 identities={}
 for row in pending:
  pid=int(row['nba_id']);saved=[a for a in saved_agreements if a.get('nba_id')is not None and int(a['nba_id'])==pid and a.get('known_from','9999')<=asof and _url(a.get('source')) and (_key(a.get('source_profile_name')or a.get('player_name'))==_key(row['player_name']) or _key(a.get('player_name'))==_key(row['player_name']))]
  urls={a['source']for a in saved}
  if len(urls)==1:
   identities[pid]={'nba_id':pid,'confirmed':True,'player_name':row['player_name'],'source_url':next(iter(urls))}
   births={_dob(a.get('source_profile_birthdate'))for a in saved if _dob(a.get('source_profile_birthdate'))}
   if len(births)==1:identities[pid]['birthdate']=next(iter(births))
  elif not urls and _dob(row.get('verified_official_birthdate')) and urlparse(str(row.get('official_identity_source',''))).hostname in ('www.nba.com','nba.com'):
   identities[pid]={'nba_id':pid,'confirmed':True,'player_name':row['player_name'],'birthdate':_dob(row['verified_official_birthdate'])}
 return recheck_pending_contracts(pending,identities,asof,repo,max_checks,fetcher,team_url_finder=team_url_finder)
