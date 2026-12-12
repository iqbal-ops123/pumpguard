// Bitget pre-pump setup study (PumpGuard research, run 2026-12-12).
//
// How to run: open https://api.bitget.com/api/v2/public/time in a browser tab
// (so requests are same-origin), paste this whole file into the DevTools console,
// then run:   await PREPUMP.collect();  PREPUMP.analyze();  PREPUMP.summary()
// Optional:   await PREPUMP.collect({maxSymbols: 30})  for a quick test run.
// A full collect takes about 30 minutes, mostly because the taker buy/sell
// endpoint allows 1 request per second. Results land in window.RES.
//
// Endpoints (all public, no key). The older v2 versions of the open interest,
// long/short and taker endpoints either have no history or return empty data.
//   /api/v2/mix/market/contracts, /candles, /history-candles (1D, 90 per call)
//   /api/v3/market/open-interest-history           period=1d    (30 days)
//   /api/v3/market/futures-account-long-short      period=1Dutc (30 days)
//   /api/v3/market/futures-position-long-short     period=1Dutc (30 days)
//   /api/v3/market/futures-active-buy-sell         period=1d    (30 days, 1 req/s)
//   /api/v2/mix/market/history-fund-rate (pageSize=100), /current-fund-rate
// Contracts flagged isRwa=YES (stocks, metals, ETFs) are excluded.

window.PREPUMP = (() => {
const BASE = 'https://api.bitget.com', P = 'USDT-FUTURES';
const sl = ms => new Promise(r => setTimeout(r, ms));
const qs = o => Object.entries(o).map(([k, v]) => k + '=' + v).join('&');
async function J(path, params) {
  for (let i = 0; i < 4; i++) {
    const r = await fetch(BASE + path + '?' + qs(params));
    if (r.status === 429) { await sl(1500 * (i + 1)); continue; }
    if (r.status === 403) throw new Error('Bitget refused the request (403)');
    return r.json();
  }
  return {};
}
const D = {status: {}};

async function collect(opts = {}) {
  const st = D.status;
  const con = (await J('/api/v2/mix/market/contracts', {productType: P})).data || [];
  let syms = con.filter(x => x.symbolType === 'perpetual' && x.symbolStatus === 'normal' && x.isRwa !== 'YES').map(x => x.symbol);
  if (opts.maxSymbols) syms = syms.slice(0, opts.maxSymbols);
  Object.assign(D, {SYMS: syms, CD: {}, HC: {}, OIH: {}, AC: {}, PO: {}, TB: {}, FH: {}, FC: {}});
  const job = async (name, gap, fn) => { st[name] = 0; for (const s of syms) { try { await fn(s); } catch (e) { (st.errors = st.errors || []).push(name + ':' + s); } st[name]++; await sl(gap); } };
  await Promise.all([
    job('candles', 100, async s => {
      D.CD[s] = (await J('/api/v2/mix/market/candles', {symbol: s, productType: P, granularity: '1D', limit: 200})).data || [];
      if (D.CD[s].length) D.HC[s] = (await J('/api/v2/mix/market/history-candles', {symbol: s, productType: P, granularity: '1D', limit: 200, endTime: +D.CD[s][0][0]})).data || [];
    }),
    job('leverage', 150, async s => {
      const o = await J('/api/v3/market/open-interest-history', {symbol: s, period: '1d', limit: 200});
      D.OIH[s] = (o.data && (o.data.list || o.data)) || [];
      D.AC[s] = (await J('/api/v3/market/futures-account-long-short', {symbol: s, period: '1Dutc'})).data || [];
      D.PO[s] = (await J('/api/v3/market/futures-position-long-short', {symbol: s, period: '1Dutc'})).data || [];
    }),
    job('funding', 150, async s => {
      D.FH[s] = (await J('/api/v2/mix/market/history-fund-rate', {symbol: s, productType: P, pageSize: 100})).data || [];
      const c = await J('/api/v2/mix/market/current-fund-rate', {symbol: s, productType: P});
      D.FC[s] = c.data && c.data[0];
    }),
    job('taker', 1050, async s => { D.TB[s] = (await J('/api/v3/market/futures-active-buy-sell', {symbol: s, period: '1d'})).data || []; }),
  ]);
  st.done = true;
  return st;
}

function analyze() {
const {SYMS, CD, HC, TB, FH, FC, OIH, AC, PO} = D;

const DAY = 86400e3, NOW = Date.now();
function rng(seed){return function(){seed|=0;seed=seed+0x6D2B79F5|0;let t=Math.imul(seed^seed>>>15,1|seed);t=t+Math.imul(t^t>>>7,61|t)^t;return((t^t>>>14)>>>0)/4294967296}}
const mean = a => a.length ? a.reduce((x,y)=>x+y,0)/a.length : NaN;
const median = a => {const b=a.filter(Number.isFinite).sort((x,y)=>x-y);if(!b.length)return NaN;const m=b.length>>1;return b.length%2?b[m]:(b[m-1]+b[m])/2};
const pct = (a,p) => {const b=a.filter(Number.isFinite).sort((x,y)=>x-y);if(!b.length)return NaN;const k=(b.length-1)*p,f=Math.floor(k),c=Math.ceil(k);return b[f]+(b[c]-b[f])*(k-f)};

// ---------- build clean daily series ----------
const SER = {};
for (const s of SYMS) {
  const m = new Map();
  for (const r of [...(HC[s]||[]), ...(CD[s]||[])]) m.set(+r[0], r);
  const rows = [...m.values()].map(r=>r.map(Number)).sort((a,b)=>a[0]-b[0]).filter(r => r[0]+DAY <= NOW); // drop unfinished day
  if (rows.length < 40) continue;
  SER[s] = {t:rows.map(r=>r[0]), o:rows.map(r=>r[1]), h:rows.map(r=>r[2]), l:rows.map(r=>r[3]), c:rows.map(r=>r[4]), qv:rows.map(r=>r[6])};
}
// latest-at-or-before helper over arrays of {ts, val}
function prep(arr, tsKey, valKey){return (arr||[]).map(x=>({ts:+x[tsKey], v:+x[valKey]})).filter(x=>Number.isFinite(x.v)).sort((a,b)=>a.ts-b.ts)}
function at(arr, t){let v=NaN;for(const x of arr){if(x.ts<=t)v=x.v;else break}return v}
function atTs(arr, t){let v=NaN;for(const x of arr){if(x.ts<=t)v=x.ts;else break}return v}
const LEV = {};
for (const s of Object.keys(SER)) {
  const oi = (OIH[s]||[]).map(x=>({ts:+x.timestamp, v:+x.openInterestValue})).filter(x=>Number.isFinite(x.v)).sort((a,b)=>a.ts-b.ts);
  const ac = prep(AC[s],'ts','longShortAccountRatio'), po = prep(PO[s],'ts','longShortPositionRatio');
  const tb = (TB[s]||[]).map(x=>({ts:+x.ts, b:+x.buyVolume, se:+x.sellVolume})).sort((a,b)=>a.ts-b.ts);
  const fhRaw = (FH[s]||[]).map(x=>({ts:+x.fundingTime, r:+x.fundingRate})).filter(x=>Number.isFinite(x.r)).sort((a,b)=>a.ts-b.ts);
  const curInt = FC[s] && +FC[s].fundingRateInterval || 8;
  const fh = fhRaw.map((x,k)=>{let iv=curInt; if(k>0){const g=(x.ts-fhRaw[k-1].ts)/3600e3; if([1,2,4,8].includes(Math.round(g)))iv=Math.round(g);} return {ts:x.ts, r8:x.r*8/iv}});
  LEV[s] = {oi, ac, po, tb, fh, curInt};
}

const PRICE_F = ['ret7','dd','vol_surge','tight','prior_pump'];
const LEV_F = ['taker_buy','oi3','oi7','acct','acct_chg3','top','top_vs_acct','fund3'];
const ALL_F = [...PRICE_F, ...LEV_F];

function feats(s, i, withLev, levTime) {
  const S = SER[s], f = {};
  const {c,h,l,qv} = S;
  f.ret7 = i>=7 ? c[i]/c[i-7]-1 : NaN;
  let hh=-Infinity; for(let k=0;k<=i;k++) if(h[k]>hh) hh=h[k]; f.dd = c[i]/hh;
  if (i>=30) { const a=mean(qv.slice(i-2,i+1)), b=mean(qv.slice(i-30,i-2)); f.vol_surge = b>0 ? a/b : NaN; } else f.vol_surge = NaN;
  if (i>=34) { const r1=Math.max(...h.slice(i-13,i+1))-Math.min(...l.slice(i-13,i+1)); const r2=Math.max(...h.slice(i-34,i-13))-Math.min(...l.slice(i-34,i-13)); f.tight = r2>0 ? r1/r2 : NaN; } else f.tight = NaN;
  let pp = NaN; for (let p=1; p<=i-10; p++) { const lo=Math.min(...l.slice(Math.max(0,p-30), p+1)); if (lo>0) { const v=h[p]/lo; if (!(pp>=v)) pp=v; } } f.prior_pump = pp;
  if (withLev) {
    const L = LEV[s], tc = levTime!==undefined ? levTime : S.t[i]+DAY; // end of day t
    const tbw = L.tb.filter(x => x.ts>=S.t[i]-2*DAY && x.ts<=S.t[i]);
    f.taker_buy = tbw.length===3 ? tbw.reduce((a,x)=>a+x.b,0)/tbw.reduce((a,x)=>a+x.b+x.se,0) : NaN;
    const oiNow = at(L.oi,tc), oiNowTs = atTs(L.oi,tc);
    const ok = Number.isFinite(oiNowTs) && tc-oiNowTs <= 1.01*DAY;
    f.oi3 = ok ? oiNow/at(L.oi,oiNowTs-3*DAY)-1 : NaN;
    f.oi7 = ok ? oiNow/at(L.oi,oiNowTs-7*DAY)-1 : NaN;
    const acTs = atTs(L.ac,tc), acOk = Number.isFinite(acTs) && tc-acTs <= 1.01*DAY;
    f.acct = acOk ? at(L.ac,tc) : NaN;
    f.acct_chg3 = acOk ? f.acct/at(L.ac,acTs-3*DAY) : NaN;
    const poTs = atTs(L.po,tc); f.top = Number.isFinite(poTs) && tc-poTs <= 1.01*DAY ? at(L.po,tc) : NaN;
    f.top_vs_acct = f.top/f.acct;
    const fw = L.fh.filter(x => x.ts>tc-3*DAY && x.ts<=tc);
    const earliest = L.fh.length ? L.fh[0].ts : Infinity;
    f.fund3 = (fw.length && earliest <= tc-3*DAY) ? mean(fw.map(x=>x.r8)) : NaN;
  }
  for (const k of Object.keys(f)) if (!Number.isFinite(f[k])) f[k] = null;
  return f;
}

// ---------- reference day index ----------
const lastT = Math.max(...Object.values(SER).map(S=>S.t[S.t.length-1]));
const levStart = Math.min(...Object.values(LEV).flatMap(L=>L.ac.length?[L.ac[0].ts]:[]));
// fast window: t from (levStart day) to lastT-3 days, capped to 27 days
const fastHi = lastT - 3*DAY, fastLo = Math.max(levStart, fastHi - 26*DAY);

// ---------- STEP 1: events ----------
const FAST = [], RUN = [];
for (const s of Object.keys(SER)) {
  const {t,c} = SER[s]; let lastF=-Infinity, lastR=-Infinity;
  for (let i=0;i<t.length;i++) {
    if (t[i]>=fastLo && t[i]<=fastHi && i+3<t.length) {
      const mx=Math.max(c[i+1],c[i+2],c[i+3]);
      if (mx>=1.6*c[i] && t[i]-lastF>=7*DAY) { FAST.push({s,i,date:new Date(t[i]+DAY).toISOString().slice(0,10),gain:mx/c[i]-1}); lastF=t[i]; }
    }
    if (i>=34 && i+7<t.length) {
      const mx=Math.max(...c.slice(i+1,i+8));
      if (mx>=1.8*c[i] && t[i]-lastR>=7*DAY) { RUN.push({s,i,t:t[i],date:new Date(t[i]+DAY).toISOString().slice(0,10),gain:mx/c[i]-1}); lastR=t[i]; }
    }
  }
}
// ---------- STEP 2: controls ----------
function pickControls(n, seed, lo, hi, fwd, minI) {
  const R = rng(seed), syms = Object.keys(SER).slice().sort(), out = [];
  const order = syms.map(s=>[R(),s]).sort((a,b)=>a[0]-b[0]).map(x=>x[1]);
  for (const s of order) {
    if (out.length>=n) break;
    const {t,c} = SER[s]; const cand=[];
    for (let i=minI;i<t.length-fwd;i++) if (t[i]>=lo && t[i]<=hi) { const mx=Math.max(...c.slice(i+1,i+1+fwd)); if (mx<=1.25*c[i]) cand.push(i); }
    if (cand.length) out.push({s, i:cand[Math.floor(R()*cand.length)]});
  }
  return out;
}
const CTRL = pickControls(110, 42, fastLo, fastHi, 3, 0);
const CTRL_R = pickControls(110, 43, 0, lastT-7*DAY, 7, 34);

for (const e of FAST) e.f = feats(e.s,e.i,true);
for (const e of CTRL) { e.f = feats(e.s,e.i,true); e.date = new Date(SER[e.s].t[e.i]+DAY).toISOString().slice(0,10); }
for (const e of RUN) e.f = feats(e.s,e.i,false);
for (const e of CTRL_R) { e.f = feats(e.s,e.i,false); e.t = SER[e.s].t[e.i]; }

// ---------- STEP 4: model ----------
function buildModel(events, ctrls, F) {
  const M = {};
  for (const k of F) {
    const cv = ctrls.map(e=>e.f[k]).filter(v=>v!==null);
    if (cv.length < 25) continue;
    const edges = [.2,.4,.6,.8].map(p=>pct(cv,p));
    const ev = events.map(e=>e.f[k]).filter(v=>v!==null);
    const cnt = [0,0,0,0,0]; for (const v of ev) cnt[bin(v,edges)]++;
    const N = ev.length;
    const lr = cnt.map(n => Math.log(((n+1)/(N+5))/0.2));
    M[k] = {edges, cnt, N, nCtrl: cv.length, lr, pumpMed: median(ev), normMed: median(cv), strength: Math.max(...lr)-Math.min(...lr)};
  }
  return M;
}
function bin(v,edges){let b=0;for(const e of edges) if (v>e) b++; return b}
function score(f, M){let s=0;for(const k in M){if(f[k]!==null && f[k]!==undefined) s+=M[k].lr[bin(f[k],M[k].edges)];}return s}
const MF = buildModel(FAST, CTRL, ALL_F);
const MR = buildModel(RUN, CTRL_R, PRICE_F);

// ---------- STEP 5: self tests ----------
function loo(events, ctrls, F) {
  const Mfull = buildModel(events, ctrls, F);
  const p90 = pct(ctrls.map(e=>score(e.f,Mfull)), 0.9);
  let hit=0; for (let j=0;j<events.length;j++){const M=buildModel(events.filter((_,k)=>k!==j), ctrls, F); if (score(events[j].f,M)>p90) hit++;}
  return {n:events.length, nCtrl:ctrls.length, hit, share: hit/events.length};
}
const LOO_F = loo(FAST, CTRL, ALL_F);
const LOO_R = loo(RUN, CTRL_R, PRICE_F);
const split = lastT - 30*DAY;
const trainE = RUN.filter(e=>e.t < split - 7*DAY), testE = RUN.filter(e=>e.t >= split);
const trainC = CTRL_R.filter(e=>e.t < split - 7*DAY);
const testC = pickControls(110, 44, split, lastT-7*DAY, 7, 34); for (const e of testC) e.f = feats(e.s,e.i,false);
const MT = buildModel(trainE, trainC, PRICE_F);
const p90T = pct(testC.map(e=>score(e.f,MT)),0.9);
const TSPLIT = {train:trainE.length, trainCtrl:trainC.length, test:testE.length, testCtrl:testC.length, hit:testE.filter(e=>score(e.f,MT)>p90T).length};
TSPLIT.share = TSPLIT.hit/Math.max(1,TSPLIT.test);

// ---------- STEP 6: today ----------
const TODAY = [];
for (const s of Object.keys(SER)) {
  const S=SER[s], i=S.t.length-1; if (S.t[i]!==lastT) continue;
  const avgVol = mean(S.qv.slice(-30));
  if (!(avgVol>=1e6)) continue;
  const f = feats(s,i,false);
  TODAY.push({s, i, avgVol, f});
}
const MFprice = {}; for (const k of PRICE_F) if (MF[k]) MFprice[k]=MF[k];
for (const e of TODAY) e.pscore = score(e.f, MFprice);
TODAY.sort((a,b)=>b.pscore-a.pscore);
const PRE = TODAY.slice(0,110);
for (const e of PRE) { e.f = feats(e.s, e.i, true, NOW); e.score = score(e.f, MF); e.rscore = score(e.f, MR); }
const RUNNING_ALL = TODAY.filter(e=>e.f.ret7!==null && e.f.ret7>=0.6).map(e=>({s:e.s,ret7:e.f.ret7}));
const RANK = PRE.filter(e=>!(e.f.ret7!==null && e.f.ret7>=0.6)).sort((a,b)=>b.score-a.score);
const ctrlScores = CTRL.map(e=>score(e.f,MF));
window.RES = {lastT, fastLo, fastHi, FAST, RUN, CTRL, CTRL_R, MF, MR, LOO_F, LOO_R, TSPLIT, TODAY_N: TODAY.length, RANK, RUNNING_ALL, ctrlP90: pct(ctrlScores,.9), ctrlP50: pct(ctrlScores,.5), nSer:Object.keys(SER).length, PRE, SER, NOW};
return summary();

}

function summary() {
  const R = window.RES, f2 = x => x === null || x === undefined || !isFinite(x) ? '' : (+x).toPrecision(3);
  return [
    `coins ${R.nSer}, fast pumps ${R.FAST.length}, runners ${R.RUN.length}`,
    `self-test: fast ${R.LOO_F.hit}/${R.LOO_F.n}, runners ${R.LOO_R.hit}/${R.LOO_R.n}, time split ${R.TSPLIT.hit}/${R.TSPLIT.test} (random = 10%)`,
    `match cutoff (ordinary 90th percentile): ${f2(R.ctrlP90)}`,
    'top 10: ' + R.RANK.slice(0, 10).map(e => e.s.replace('USDT', '') + ' ' + f2(e.score)).join(', '),
    'already running: ' + R.RUNNING_ALL.map(e => e.s.replace('USDT', '') + ' +' + Math.round(e.ret7 * 100) + '%').join(', '),
  ].join('\n');
}

return {collect, analyze, summary, data: D};
})();
