/**
 * 決算トレード・サイクル予測検証システム
 * フロントエンドロジック (app.js)
 * ローカルAPIサーバー & GitHub Pages完全サーバーレス（localStorage永続化＋ブラウザ直接株価解析）両対応版
 */

let allRecords = [];
let currentFilter = 'all';
let currentOpportunities = [];
let currentChartData = null;
let staticDashboardData = null;
let tseMasterMap = null;
let netCashChartsCache = null;
let isStaticMode = false;

const STORAGE_RECORDS_KEY = 'ett_records_v1';
const STORAGE_DELETED_KEY = 'ett_deleted_keys_v1';

const TECHNICAL_PATTERNS_DEF = {
  '直近高値ブレイク型': { base_win_rate: 0.65, typical_gain: 18.0 },
  '25日線押し目反発型': { base_win_rate: 0.62, typical_gain: 14.0 },
  'カップウィズハンドル型': { base_win_rate: 0.68, typical_gain: 22.0 },
  'ボリンジャースクイーズ型': { base_win_rate: 0.60, typical_gain: 16.0 },
  'ダブルボトム反転型': { base_win_rate: 0.58, typical_gain: 15.0 }
};

document.addEventListener('DOMContentLoaded', async () => {
  initTabs();
  initFormCalculations();
  initMarketDataHandlers();
  initEventListeners();
  await checkAndInitStaticMode();
  await loadData();
  await loadScreenerOpportunities();
  loadNetCashData();
});

// ==========================================================
// 🌐 静的モード（GitHub Pages等）判定 ＆ localStorage 永続化層
// ==========================================================

function normalizeCode(raw) {
  return String(raw || '').trim().toUpperCase().replace(/\.T$/, '');
}

function makeRecordKey(rec) {
  return `${normalizeCode(rec.ticker)}_${String(rec.earnings_date || '').slice(0, 10)}`;
}

async function checkAndInitStaticMode() {
  const isStaticHost =
    window.location.hostname.endsWith('github.io') ||
    window.location.hostname.endsWith('pages.dev') ||
    window.location.hostname.endsWith('netlify.app') ||
    window.location.protocol === 'file:';
  if (isStaticHost) {
    await loadStaticData();
  }
}

async function loadStaticData() {
  try {
    const res = await fetch(`./data/dashboard_data.json?t=${Date.now()}`, { cache: 'no-store' });
    if (res.ok) {
      const data = await res.json();
      enableStaticMode(data);
      return true;
    }
  } catch (e) {
    console.warn('Failed to load static dashboard data:', e);
  }
  return false;
}

async function ensureTseMasterLoaded() {
  if (tseMasterMap) return tseMasterMap;
  try {
    const res = await fetch('./data/tse_master.json');
    if (res.ok) {
      tseMasterMap = await res.json();
      return tseMasterMap;
    }
  } catch (e) {
    console.warn('tse_master.json load skipped:', e);
  }
  tseMasterMap = {};
  return tseMasterMap;
}

async function ensureNetCashChartsLoaded() {
  if (netCashChartsCache) return netCashChartsCache;
  try {
    const res = await fetch(`./data/net_cash_charts.json?t=${Date.now()}`, { cache: 'no-store' });
    if (res.ok) {
      netCashChartsCache = await res.json();
      return netCashChartsCache;
    }
  } catch (e) {
    console.warn('net_cash_charts.json load skipped:', e);
  }
  netCashChartsCache = {};
  return netCashChartsCache;
}

function enableStaticMode(data) {
  isStaticMode = true;
  staticDashboardData = data || {};
  if (!staticDashboardData.charts) staticDashboardData.charts = {};

  const liveBadge = document.getElementById('live-indicator-badge');
  if (liveBadge) liveBadge.style.display = 'none';

  const staticBadge = document.getElementById('static-mode-badge');
  if (staticBadge) {
    staticBadge.style.display = 'inline-block';
    const timeSpan = document.getElementById('static-updated-time');
    if (timeSpan && data.updated_at) {
      timeSpan.textContent = `(自動更新: ${data.updated_at})`;
    }
  }

  const btnClear = document.getElementById('btn-clear-db');
  if (btnClear) {
    btnClear.style.display = 'inline-block';
    btnClear.textContent = '🔄 公開初期データに同期リセット';
    btnClear.title = 'ブラウザ保存データをリセットし、最新の自動更新データを再読み込みします';
  }
}

function getDeletedKeysSet() {
  try {
    const raw = localStorage.getItem(STORAGE_DELETED_KEY);
    return new Set(raw ? JSON.parse(raw) : []);
  } catch (_) {
    return new Set();
  }
}

function saveDeletedKeysSet(setObj) {
  try {
    localStorage.setItem(STORAGE_DELETED_KEY, JSON.stringify(Array.from(setObj)));
  } catch (_) {}
}

function getStoredStaticRecords() {
  const deletedSet = getDeletedKeysSet();
  const baseRecords = (staticDashboardData && Array.isArray(staticDashboardData.records))
    ? staticDashboardData.records
    : [];

  let localList = null;
  try {
    const raw = localStorage.getItem(STORAGE_RECORDS_KEY);
    if (raw) localList = JSON.parse(raw);
  } catch (_) {
    localList = null;
  }

  if (!Array.isArray(localList)) {
    const initial = baseRecords.filter(r => !deletedSet.has(makeRecordKey(r)));
    saveStoredStaticRecords(initial);
    return initial;
  }

  // ローカル保存分をベースに、自動更新JSONの新規銘柄＆自動検証完了ステータスをマージ
  const byKey = new Map();
  localList.forEach(r => {
    const k = makeRecordKey(r);
    if (!deletedSet.has(k)) byKey.set(k, { ...r });
  });

  baseRecords.forEach(serverRec => {
    const k = makeRecordKey(serverRec);
    if (deletedSet.has(k)) return;
    if (!byKey.has(k)) {
      byKey.set(k, { ...serverRec });
    } else {
      const loc = byKey.get(k);
      // ローカルがpendingのまま＆サーバー側で自動検証完了した場合は最新結果を反映
      if (loc.status !== 'completed' && serverRec.status === 'completed') {
        byKey.set(k, { ...serverRec, pred_id: loc.pred_id || serverRec.pred_id });
      }
    }
  });

  const merged = Array.from(byKey.values());
  // pred_id の一意性を保証
  let maxId = merged.reduce((m, r) => Math.max(m, Number(r.pred_id) || 0), 100);
  merged.forEach(r => {
    if (!r.pred_id) {
      maxId += 1;
      r.pred_id = maxId;
    }
  });

  merged.sort((a, b) => String(b.earnings_date || '').localeCompare(String(a.earnings_date || '')) || (b.pred_id - a.pred_id));
  saveStoredStaticRecords(merged);
  return merged;
}

function saveStoredStaticRecords(records) {
  try {
    localStorage.setItem(STORAGE_RECORDS_KEY, JSON.stringify(records));
  } catch (e) {
    console.warn('localStorage save failed:', e);
  }
}

// ==========================================================
// 📡 クライアントサイド市場データ取得 ＆ テクニカル計算エンジン
// ==========================================================

async function fetchYahooChartViaProxy(symbol, range = '6mo', interval = '1d') {
  const targetUrl = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(symbol)}?range=${range}&interval=${interval}&includePrePost=false`;
  const proxyBuilders = [
    (u) => `https://corsproxy.io/?${encodeURIComponent(u)}`,
    (u) => `https://api.allorigins.win/raw?url=${encodeURIComponent(u)}`,
    (u) => `https://api.codetabs.com/v1/proxy?quest=${encodeURIComponent(u)}`
  ];

  let lastErr = null;
  for (const buildUrl of proxyBuilders) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 6500);
    try {
      const res = await fetch(buildUrl(targetUrl), { signal: controller.signal });
      clearTimeout(timer);
      if (!res.ok) continue;
      const json = await res.json();
      const result = json?.chart?.result?.[0];
      if (result && result.timestamp && result.indicators?.quote?.[0]) {
        return result;
      }
    } catch (err) {
      clearTimeout(timer);
      lastErr = err;
    }
  }
  throw new Error(lastErr?.message || `市場データ (${symbol}) への接続がタイムアウトしました`);
}

function computeTechnicalBundleFromRaw(code, name, sector, earningsDate, rawCandles) {
  const valid = rawCandles.filter(c =>
    c.close !== null && c.close !== undefined && !Number.isNaN(c.close) && c.close > 0
  );
  if (valid.length === 0) {
    throw new Error(`銘柄コード ${code} の有効な日足データがありません。`);
  }

  const closes = valid.map(c => c.close);
  const highs = valid.map(c => c.high ?? c.close);
  const lows = valid.map(c => c.low ?? c.close);
  const vols = valid.map(c => c.volume ?? 0);

  // Rolling helpers
  const rollingMean = (arr, idx, win) => {
    if (idx + 1 < win) return null;
    let s = 0;
    for (let i = idx - win + 1; i <= idx; i++) s += arr[i];
    return s / win;
  };
  const rollingStd = (arr, idx, win, meanVal) => {
    if (idx + 1 < win || meanVal === null) return null;
    let sq = 0;
    for (let i = idx - win + 1; i <= idx; i++) {
      const d = arr[i] - meanVal;
      sq += d * d;
    }
    return Math.sqrt(sq / (win - 1 || 1));
  };

  // RSI14
  const rsiArr = new Array(valid.length).fill(null);
  for (let i = 13; i < valid.length; i++) {
    let gain = 0;
    let loss = 0;
    for (let j = i - 13; j <= i; j++) {
      const diff = j > 0 ? closes[j] - closes[j - 1] : 0;
      if (diff > 0) gain += diff;
      else loss += -diff;
    }
    const avgG = gain / 14;
    const avgL = loss / 14;
    rsiArr[i] = avgL === 0 ? 100 : round1(100 - (100 / (1 + avgG / avgL)));
  }

  const candles = valid.map((c, i) => {
    const m25 = rollingMean(closes, i, 25);
    const m75 = rollingMean(closes, i, 75);
    const sd25 = rollingStd(closes, i, 25, m25);
    const vMa25 = rollingMean(vols, i, 25);
    return {
      date: c.date,
      open: round1(c.open ?? c.close),
      high: round1(c.high ?? c.close),
      low: round1(c.low ?? c.close),
      close: round1(c.close),
      volume: Math.round(c.volume ?? 0),
      ma25: m25 !== null ? round1(m25) : null,
      ma75: m75 !== null ? round1(m75) : null,
      bb_upper: (m25 !== null && sd25 !== null) ? round1(m25 + sd25 * 2) : null,
      bb_lower: (m25 !== null && sd25 !== null) ? round1(m25 - sd25 * 2) : null,
      rsi: rsiArr[i],
      vol_ma25: vMa25 !== null ? Math.round(vMa25) : null
    };
  });

  const last = candles[candles.length - 1];
  const currentPrice = last.close;
  const ma25 = last.ma25 ?? currentPrice;
  const ma75 = last.ma75 ?? ma25;
  const ma25Bias = ma25 > 0 ? round2(((currentPrice - ma25) / ma25) * 100) : 0;
  const bbUpper = last.bb_upper ?? round1(currentPrice * 1.06);
  const bbLower = last.bb_lower ?? round1(currentPrice * 0.94);

  // ATR14
  const trs = [];
  for (let i = 1; i < candles.length; i++) {
    const hi = candles[i].high;
    const lo = candles[i].low;
    const pc = candles[i - 1].close;
    trs.push(Math.max(hi - lo, Math.abs(hi - pc), Math.abs(lo - pc)));
  }
  const atrSlice = trs.slice(-14);
  const atr14 = atrSlice.length > 0
    ? Math.max(1.0, round1(atrSlice.reduce((a, b) => a + b, 0) / atrSlice.length))
    : Math.max(1.0, round1(currentPrice * 0.03));

  // 直近20日高値 & 直近30日波動 (A, B, C)
  const tail20 = candles.slice(-20);
  const high20d = Math.max(...tail20.map(c => c.high));

  const tail30 = candles.slice(-30);
  let idxA = 0;
  tail30.forEach((c, idx) => { if (c.low < tail30[idxA].low) idxA = idx; });
  const lowA = tail30[idxA].low;

  const afterA = tail30.slice(idxA);
  let idxBRel = 0;
  afterA.forEach((c, idx) => { if (c.high > afterA[idxBRel].high) idxBRel = idx; });
  const highB = afterA[idxBRel].high;

  const afterB = afterA.slice(idxBRel);
  const pullC = afterB.length > 1 ? Math.min(...afterB.map(c => c.low)) : currentPrice;

  const waveTargets = (highB > lowA && pullC <= highB)
    ? {
        N_target: round1(pullC + (highB - lowA)),
        V_target: round1(highB + (highB - pullC)),
        E_target: round1(highB + (highB - lowA))
      }
    : {
        N_target: round1(currentPrice * 1.15),
        V_target: round1(currentPrice * 1.20),
        E_target: round1(currentPrice * 1.25)
      };

  // パターン判定 (market_data.py 収益強化版準拠: 偽ダブルボトム・未放れスクイーズ排除)
  const tail10 = candles.slice(-10);
  const high10d = Math.max(...tail10.map(c => c.high));
  const ma5 = rollingMean(closes, closes.length - 1, 5) ?? currentPrice;
  const ma25Prev5 = closes.length >= 30 ? rollingMean(closes, closes.length - 6, 25) : ma25;
  const ma25Rising = ma25 >= (ma25Prev5 ?? ma25) * 0.998;
  const curVolRatio = (last.vol_ma25 && last.vol_ma25 > 0) ? (last.volume / last.vol_ma25) : 1.0;

  let technicalPattern = '下降・様子見型';
  if (currentPrice >= high20d * 0.985 && currentPrice >= ma25) {
    technicalPattern = '直近高値ブレイク型';
  } else if (ma25 > 0 && (bbUpper - bbLower) / ma25 < 0.08 && currentPrice > ma25 && currentPrice >= high10d * 0.99 && curVolRatio >= 1.2) {
    technicalPattern = 'ボリンジャースクイーズ型';
  } else if (ma25 > 0 && Math.abs(currentPrice - ma25) / ma25 <= 0.03 && currentPrice >= ma25 * 0.99 && ma25Rising && currentPrice >= ma5 * 0.995) {
    technicalPattern = '25日線押し目反発型';
  } else if (currentPrice >= ma25 && ma25 >= ma75 && ma25Rising) {
    technicalPattern = 'カップウィズハンドル型';
  } else if (currentPrice >= ma25 && currentPrice > ma5 && lowA < ma25 * 0.96 && pullC >= lowA * 0.99 && currentPrice >= high10d * 0.98) {
    technicalPattern = 'ダブルボトム反転型';
  }

  let rawTarget = waveTargets.N_target;
  if (technicalPattern === '直近高値ブレイク型') rawTarget = waveTargets.V_target;
  else if (technicalPattern === 'カップウィズハンドル型') rawTarget = waveTargets.E_target;

  const maxRealisticTarget = round1(Math.min(currentPrice * 1.18, currentPrice + atr14 * 3.2));
  let targetPrice = round1(Math.min(rawTarget, maxRealisticTarget));
  if (targetPrice <= currentPrice) targetPrice = round1(currentPrice + Math.max(atr14 * 2.0, currentPrice * 0.06));
  const halfTargetPrice = round1(currentPrice + Math.max(atr14 * 1.6, (targetPrice - currentPrice) * 0.55));

  const candidateStop = round1(Math.min(pullC * 0.97, ma25 * 0.97));
  const minStopDist = round1(currentPrice - atr14 * 1.2);
  let stopLoss = round1(Math.min(candidateStop, minStopDist));
  stopLoss = Math.max(stopLoss, round1(currentPrice * 0.915));
  if (stopLoss >= currentPrice) stopLoss = round1(currentPrice * 0.95);

  const reward = targetPrice - currentPrice;
  const risk = currentPrice - stopLoss;
  const expectedReturnPct = round2((reward / currentPrice) * 100);
  const rrRatio = risk > 0 ? round2(reward / risk) : 99.9;

  // チャート診断テキスト生成
  const curRsi = last.rsi ?? 50.0;
  const volRatio = (last.vol_ma25 && last.vol_ma25 > 0) ? round2(last.volume / last.vol_ma25) : 1.0;
  const diagnosis = [];
  if (currentPrice >= ma25) {
    diagnosis.push(ma25 >= ma75
      ? '【上昇トレンド】株価 ≧ 25MA ≧ 75MA（パーフェクトオーダー形成中）'
      : '【底打ち反転】25日移動平均線を上抜け、上昇軌道へ転換中');
  } else {
    diagnosis.push('【調整局面】25日線下での自律反発・底値固めを監視');
  }
  if (ma25Bias >= 0 && ma25Bias <= 5.0) {
    diagnosis.push(`【押し目妙味】25日線乖離率 +${ma25Bias}%（過熱感がなく買いやすい水準）`);
  } else if (ma25Bias > 10.0) {
    diagnosis.push(`【過熱警戒】25日線乖離率 +${ma25Bias}%（上昇ピッチ急、押し目待ち推奨）`);
  }
  if (curRsi >= 70) diagnosis.push(`【モメンタム強】RSI(14)は ${curRsi}（買い圧力優勢）`);
  else if (curRsi <= 35) diagnosis.push(`【売られすぎ反転】RSI(14)は ${curRsi}（リバウンド圏）`);
  else diagnosis.push(`【中立ゾーン】RSI(14)は ${curRsi}（上値余地十分）`);
  if (volRatio >= 1.5) diagnosis.push(`【出来高急増】直近出来高は25日平均の ${volRatio}倍（資金流入）`);

  const liveData = {
    ticker: code,
    name: name || code,
    sector: sector || '一般',
    current_price: currentPrice,
    price_date: last.date,
    earnings_date: earningsDate || '',
    technical_pattern: technicalPattern,
    ma25: ma25,
    ma75: ma75,
    ma25_bias_pct: ma25Bias,
    bb_upper: bbUpper,
    bb_lower: bbLower,
    wave_a: lowA,
    wave_b: highB,
    wave_c: pullC,
    wave_targets: waveTargets,
    target_price: targetPrice,
    half_target_price: halfTargetPrice,
    stop_loss: stopLoss,
    expected_return_pct: expectedReturnPct,
    risk_reward_ratio: rrRatio,
    trailing_pe: 0,
    consensus_status: '中立',
    revision_probability: '★★★ 標準 (テクニカル自動算出)'
  };

  const chartData = {
    ticker: code,
    name: name || code,
    current_price: currentPrice,
    target_price: targetPrice,
    stop_loss: stopLoss,
    earnings_date: earningsDate || '',
    technical_pattern: technicalPattern,
    expected_return_pct: expectedReturnPct,
    risk_reward_ratio: rrRatio,
    wave_targets: waveTargets,
    wave_points: { a: lowA, b: highB, c: pullC },
    technical_diagnosis: diagnosis,
    candles: candles
  };

  return { liveData, chartData };
}

async function getStockBundleStaticOrLive(tickerInput) {
  const code = normalizeCode(tickerInput);
  if (!code) throw new Error('銘柄コードを入力してください。');

  const master = await ensureTseMasterLoaded();
  const mEntry = master[code] || null; // [name, sector, earnings_date]
  const oppMatch = (staticDashboardData?.opportunities || []).find(o => normalizeCode(o.ticker) === code);
  const recMatch = allRecords.find(r => normalizeCode(r.ticker) === code);
  const ncMatch = (netCashPayload?.stocks || []).find(s => normalizeCode(s.code) === code);
  const cachedChart = staticDashboardData?.charts?.[code];

  const resolvedName = oppMatch?.name || ncMatch?.name || cachedChart?.name || (mEntry ? mEntry[0] : '') || recMatch?.name || code;
  const resolvedSector = oppMatch?.sector || ncMatch?.sector || (mEntry ? mEntry[1] : '') || recMatch?.sector || '一般';
  const resolvedEarnings = oppMatch?.earnings_date || cachedChart?.earnings_date || (mEntry ? mEntry[2] : '') || recMatch?.earnings_date || '';

  // 1. 事前キャッシュ済みの6ヶ月日足がある場合は即座に高精度データを構築（0ms・プロキシ不要）
  if (cachedChart && Array.isArray(cachedChart.candles) && cachedChart.candles.length > 0) {
    const bundle = computeTechnicalBundleFromRaw(
      code,
      resolvedName,
      resolvedSector,
      resolvedEarnings,
      cachedChart.candles
    );
    if (oppMatch) {
      bundle.liveData.revision_probability = oppMatch.revision_probability || bundle.liveData.revision_probability;
      bundle.liveData.earnings_growth = oppMatch.earnings_growth;
      bundle.liveData.consensus_status = (oppMatch.revision_stars >= 4) ? '上振れ期待' : '中立';
    }
    return bundle;
  }

  // 1b. 実質ネットキャッシュ株の事前キャッシュ日足 (data/net_cash_charts.json) を確認（0ms・プロキシ不要）
  const ncCharts = await ensureNetCashChartsLoaded();
  const ncTuples = ncCharts?.[code];
  if (Array.isArray(ncTuples) && ncTuples.length > 0) {
    const rawFromTuples = ncTuples.map(t => ({
      date: t[0],
      open: t[1],
      high: t[2],
      low: t[3],
      close: t[4],
      volume: t[5]
    }));
    const bundle = computeTechnicalBundleFromRaw(
      code,
      resolvedName,
      resolvedSector,
      resolvedEarnings,
      rawFromTuples
    );
    if (staticDashboardData) {
      if (!staticDashboardData.charts) staticDashboardData.charts = {};
      staticDashboardData.charts[code] = bundle.chartData;
    }
    return bundle;
  }

  // 2. キャッシュ外の任意の東証銘柄はブラウザからYahoo Finance v8 APIをプロキシ経由で直接取得
  const symbol = /^\d{4}[A-Z]?$/.test(code) ? `${code}.T` : code;
  try {
    const yfRes = await fetchYahooChartViaProxy(symbol, '6mo', '1d');
    const ts = yfRes.timestamp || [];
    const q = yfRes.indicators.quote[0] || {};
    const rawCandles = ts.map((tSec, idx) => {
      const dt = new Date(tSec * 1000);
      const yyyy = dt.getFullYear();
      const mm = String(dt.getMonth() + 1).padStart(2, '0');
      const dd = String(dt.getDate()).padStart(2, '0');
      return {
        date: `${yyyy}-${mm}-${dd}`,
        open: q.open?.[idx],
        high: q.high?.[idx],
        low: q.low?.[idx],
        close: q.close?.[idx],
        volume: q.volume?.[idx]
      };
    });

    const fallbackName = resolvedName !== code ? resolvedName : (yfRes.meta?.longName || yfRes.meta?.shortName || code);
    const bundle = computeTechnicalBundleFromRaw(code, fallbackName, resolvedSector, resolvedEarnings, rawCandles);
    if (staticDashboardData) {
      staticDashboardData.charts[code] = bundle.chartData;
    }
    return bundle;
  } catch (proxyErr) {
    // 万一プロキシが全てブロックされた環境でも、監視リストやスクリーナーに情報があればフォールバック返却
    const src = oppMatch || recMatch;
    if (src && src.current_price) {
      const cur = Number(src.current_price);
      const tgt = Number(src.target_price || round1(cur * 1.12));
      const stp = Number(src.stop_loss || round1(cur * 0.94));
      return {
        liveData: {
          ticker: code,
          name: resolvedName,
          sector: resolvedSector,
          current_price: cur,
          earnings_date: resolvedEarnings,
          technical_pattern: src.technical_pattern || '直近高値ブレイク型',
          ma25: src.ma25 || cur,
          ma75: src.ma25 || cur,
          ma25_bias_pct: src.ma25_bias_pct || 0,
          bb_upper: round1(cur * 1.06),
          bb_lower: round1(cur * 0.94),
          wave_a: round1(cur * 0.92),
          wave_b: round1(cur * 1.05),
          wave_c: round1(cur * 0.97),
          wave_targets: src.wave_targets || {
            N_target: round1(cur * 1.13),
            V_target: round1(cur * 1.16),
            E_target: round1(cur * 1.21)
          },
          target_price: tgt,
          stop_loss: stp,
          expected_return_pct: src.expected_return_pct || round2(((tgt - cur) / cur) * 100),
          risk_reward_ratio: src.risk_reward_ratio || 2.0,
          trailing_pe: 0,
          consensus_status: src.consensus_status || '中立',
          revision_probability: src.revision_probability || '★★★ 標準'
        },
        chartData: null
      };
    }
    throw proxyErr;
  }
}

// クライアントサイドでの決算後・戦略別時系列シミュレーション (tracker.py 準拠)
function simulatePostEarningsFromCandles(candles, record, actualDateStr, strategyOverride) {
  const strat = String(strategyOverride || record?.strategy || 'A').toUpperCase();
  const eDate = String(actualDateStr || record?.earnings_date || '').slice(0, 10);
  const pickDate = String(record?.pick_date || '').slice(0, 10);
  const targetPrice = Number(record?.target_price || 0);
  const stopLoss = Number(record?.stop_loss || 0);

  const sorted = [...candles].sort((a, b) => a.date.localeCompare(b.date));
  if (sorted.length === 0) {
    throw new Error('検証用の日足データが不足しています。');
  }

  let entryCandidates = pickDate ? sorted.filter(c => c.date > pickDate) : [];
  if (entryCandidates.length === 0) {
    entryCandidates = sorted.filter(c => c.date >= eDate);
  }
  if (entryCandidates.length === 0) {
    throw new Error(`決算日 (${eDate}) 以降の市場データがまだ確定していません。`);
  }

  const entryCandle = entryCandidates[0];
  const entryDate = entryCandle.date;
  const entryPrice = entryCandle.open || record?.current_price || entryCandle.close;

  let windowCandles = [];
  if (strat === 'A') {
    windowCandles = sorted.filter(c => c.date >= entryDate && c.date < eDate);
  } else if (strat === 'B') {
    const postDates = sorted.filter(c => c.date >= eDate);
    const cutoff = postDates.length >= 2 ? postDates[1].date : (postDates[0]?.date || sorted[sorted.length - 1].date);
    windowCandles = sorted.filter(c => c.date >= entryDate && c.date <= cutoff);
  } else {
    windowCandles = sorted.filter(c => c.date >= Math.max(entryDate, eDate)).slice(0, 10);
    if (windowCandles.length === 0) {
      windowCandles = sorted.filter(c => c.date >= entryDate).slice(0, 10);
    }
  }
  if (windowCandles.length === 0) windowCandles = [entryCandle];

  let exitDate = windowCandles[windowCandles.length - 1].date;
  let exitPrice = windowCandles[windowCandles.length - 1].close;
  let exitReason = 'TIME';

  for (const c of windowCandles) {
    if (stopLoss > 0 && c.open <= stopLoss) {
      exitDate = c.date; exitPrice = c.open; exitReason = 'STOP_GAP'; break;
    }
    if (targetPrice > 0 && c.open >= targetPrice) {
      exitDate = c.date; exitPrice = c.open; exitReason = 'TARGET_GAP'; break;
    }
    const hitStop = stopLoss > 0 && c.low <= stopLoss;
    const hitTarget = targetPrice > 0 && c.high >= targetPrice;
    if (hitStop && hitTarget) {
      exitDate = c.date; exitPrice = stopLoss; exitReason = 'STOP_AMBIGUOUS'; break;
    } else if (hitStop) {
      exitDate = c.date; exitPrice = stopLoss; exitReason = 'STOP'; break;
    } else if (hitTarget) {
      exitDate = c.date; exitPrice = targetPrice; exitReason = 'TARGET'; break;
    }
  }

  const maxHigh = Math.max(...windowCandles.map(c => c.high));
  const minLow = Math.min(...windowCandles.map(c => c.low));
  const actualReturnPct = entryPrice > 0 ? round2(((exitPrice - entryPrice) / entryPrice) * 100) : 0;

  let winLoss = 'DRAW';
  if (exitReason === 'TARGET' || exitReason === 'TARGET_GAP') winLoss = 'WIN';
  else if (exitReason.startsWith('STOP')) winLoss = 'LOSS';
  else if (actualReturnPct >= 3.0) winLoss = 'WIN';
  else if (actualReturnPct <= -2.5) winLoss = 'LOSS';

  const postCandles = sorted.filter(c => c.date >= eDate);
  const postOpen = postCandles.length > 0 ? postCandles[0].open : entryPrice;

  return {
    ticker: normalizeCode(record?.ticker || ''),
    earnings_actual_date: eDate,
    post_open_price: round1(postOpen),
    week_high_price: round1(maxHigh),
    week_low_price: round1(minLow),
    week_close_price: round1(exitPrice),
    trading_days_counted: windowCandles.length,
    strategy: strat,
    entry_date: entryDate,
    entry_price: round1(entryPrice),
    exit_date: exitDate,
    exit_price: round1(exitPrice),
    exit_reason: exitReason,
    win_loss: winLoss,
    actual_return_pct: actualReturnPct
  };
}

// ==========================================================
// 🧠 クライアントサイド予測評価 ＆ 自己学習アナライザー (predictor.py / analyzer.py 準拠)
// ==========================================================

function queryHistoricalPatternStatsClient(patternName) {
  const patDef = TECHNICAL_PATTERNS_DEF[patternName] || { base_win_rate: 0.60, typical_gain: 15.0 };
  const baseWin = patDef.base_win_rate;
  const typGain = patDef.typical_gain;

  const completed = allRecords.filter(r => r.status === 'completed' && r.win_loss && r.technical_pattern === patternName);
  if (completed.length > 0) {
    const total = completed.length;
    const wins = completed.filter(r => r.win_loss === 'WIN').length;
    const k = 5.0;
    const smoothedWinRate = round1(((wins + k * baseWin) / (total + k)) * 100);
    const sumGain = completed.reduce((acc, r) => acc + (Number(r.max_gain_pct) || 0), 0);
    const smoothedGain = round1((sumGain + k * typGain) / (total + k));
    return {
      sample_count: total,
      win_rate: smoothedWinRate,
      avg_gain: smoothedGain
    };
  }
  return {
    sample_count: 0,
    win_rate: round1(baseWin * 100),
    avg_gain: typGain
  };
}

function evaluatePredictionClient(payload) {
  const cur = Number(payload.current_price || 0);
  const target = Number(payload.target_price || 0);
  const stop = Number(payload.stop_loss || 0);
  const reward = target - cur;
  const risk = cur - stop;
  const expectedReturnPct = cur > 0 ? round2((reward / cur) * 100) : 0;
  const riskPct = (cur > 0 && risk > 0) ? round2((risk / cur) * 100) : 0;
  const rrRatio = risk > 0 ? round2(reward / risk) : 99.9;

  const hStats = queryHistoricalPatternStatsClient(payload.technical_pattern);

  let score = 50.0;
  if (rrRatio >= 3.0) score += 25;
  else if (rrRatio >= 2.0) score += 15;
  else if (rrRatio >= 1.5) score += 5;
  else score -= 15;

  const prog = Number(payload.progress_rate || 0);
  if (prog >= 80.0) score += 15;
  else if (prog >= 50.0) score += 8;

  if (payload.consensus_status === '上振れ期待') score += 10;
  else if (payload.consensus_status === '下振れ懸念') score -= 20;

  if (hStats.win_rate >= 70.0) score += 15;
  else if (hStats.win_rate >= 60.0) score += 10;
  else if (hStats.win_rate < 50.0) score -= 10;

  score = Math.max(10.0, Math.min(100.0, round1(score)));
  let rating = 'C (見送り推奨)';
  if (score >= 80) rating = 'S (極めて有望)';
  else if (score >= 70) rating = 'A (積極参入)';
  else if (score >= 55) rating = 'B (中立・監視)';

  return {
    score,
    rating,
    expected_return_pct: expectedReturnPct,
    risk_pct: riskPct,
    risk_reward_ratio: rrRatio,
    historical_stats: hStats
  };
}

function generateSeasonAnalysisClient(seasonId) {
  const records = seasonId
    ? allRecords.filter(r => r.season_id === seasonId)
    : allRecords;
  const completed = records.filter(r => r.status === 'completed' && r.win_loss);

  if (completed.length === 0) {
    return {
      season_id: seasonId || '全期間',
      total_predictions: records.length,
      completed_trades: 0,
      win_rate: 0.0,
      pattern_ranking: [],
      progress_summary: [],
      actionable_insights: [],
      loss_reviews: [],
      message: '完了したトレード結果がまだありません。決算後1週間の結果を記録してください。'
    };
  }

  const totalCompleted = completed.length;
  const wins = completed.filter(r => r.win_loss === 'WIN');
  const losses = completed.filter(r => r.win_loss === 'LOSS');
  const draws = completed.filter(r => r.win_loss === 'DRAW');
  const winRate = round1((wins.length / totalCompleted) * 100);

  const avgActualReturn = round2(completed.reduce((s, r) => s + (Number(r.actual_return_pct) || 0), 0) / totalCompleted);
  const avgMaxGain = round2(completed.reduce((s, r) => s + (Number(r.max_gain_pct) || 0), 0) / totalCompleted);

  const grossProfit = wins.reduce((s, r) => s + (r.actual_return_pct > 0 ? Number(r.actual_return_pct) : 0), 0);
  const grossLoss = Math.abs(losses.reduce((s, r) => s + (r.actual_return_pct < 0 ? Number(r.actual_return_pct) : 0), 0));
  const profitFactor = grossLoss > 0 ? round2(grossProfit / grossLoss) : (grossProfit > 0 ? 99.9 : 1.0);
  const targetHits = completed.filter(r => Number(r.target_hit) === 1).length;
  const targetHitRate = round1((targetHits / totalCompleted) * 100);

  const patMap = {};
  completed.forEach(r => {
    const p = r.technical_pattern || 'その他';
    if (!patMap[p]) patMap[p] = { total: 0, wins: 0, maxGains: 0, returns: 0 };
    patMap[p].total += 1;
    if (r.win_loss === 'WIN') patMap[p].wins += 1;
    patMap[p].maxGains += Number(r.max_gain_pct) || 0;
    patMap[p].returns += Number(r.actual_return_pct) || 0;
  });

  const patternRanking = Object.entries(patMap).map(([pattern, d]) => ({
    pattern,
    sample_count: d.total,
    wins: d.wins,
    win_rate: round1((d.wins / d.total) * 100),
    avg_max_gain: round2(d.maxGains / d.total),
    avg_return: round2(d.returns / d.total)
  })).sort((a, b) => (b.win_rate - a.win_rate) || (b.avg_return - a.avg_return));

  const buckets = {
    '80%以上 (超高進捗)': { total: 0, wins: 0, returns: 0 },
    '50%〜79% (標準進捗)': { total: 0, wins: 0, returns: 0 },
    '50%未満 (低進捗)': { total: 0, wins: 0, returns: 0 }
  };
  completed.forEach(r => {
    const pr = Number(r.progress_rate) || 0;
    const key = pr >= 80 ? '80%以上 (超高進捗)' : (pr >= 50 ? '50%〜79% (標準進捗)' : '50%未満 (低進捗)');
    buckets[key].total += 1;
    if (r.win_loss === 'WIN') buckets[key].wins += 1;
    buckets[key].returns += Number(r.actual_return_pct) || 0;
  });

  const progressSummary = Object.entries(buckets)
    .filter(([, b]) => b.total > 0)
    .map(([bucket, b]) => ({
      bucket,
      count: b.total,
      win_rate: round1((b.wins / b.total) * 100),
      avg_return: round2(b.returns / b.total)
    }));

  const actionableInsights = [];
  if (patternRanking.length > 0) {
    const best = patternRanking[0];
    actionableInsights.push(
      `【最優秀テクニカル】『${best.pattern}』は勝率 ${best.win_rate}%（平均最大上昇 +${best.avg_max_gain}%）と高いパフォーマンスを記録。最優先ピックアップ対象として推奨。`
    );
  }
  if (patternRanking.length > 1) {
    const worst = patternRanking[patternRanking.length - 1];
    if (worst.win_rate < 50.0) {
      actionableInsights.push(
        `【要注意パターン】『${worst.pattern}』は勝率 ${worst.win_rate}% に留まりました。騙しブレイクや出尽くし売りに警戒し、出来高確認を厳格化してください。`
      );
    }
  }
  actionableInsights.push(
    `【全体プロフィットファクター】現在のPFは ${profitFactor}（目標達成率 ${targetHitRate}%）。2%損失ルールと決算前日手仕舞い（戦略A）の徹底でさらなる安定化が見込めます。`
  );

  const lossReviews = losses
    .filter(r => r.review_notes)
    .map(r => ({ ticker: r.ticker, name: r.name, notes: r.review_notes }));

  return {
    season_id: seasonId || '全期間',
    total_predictions: records.length,
    completed_trades: totalCompleted,
    wins: wins.length,
    losses: losses.length,
    draws: draws.length,
    win_rate: winRate,
    avg_actual_return: avgActualReturn,
    avg_max_gain: avgMaxGain,
    profit_factor: profitFactor,
    target_hit_rate: targetHitRate,
    pattern_ranking: patternRanking,
    progress_summary: progressSummary,
    actionable_insights: actionableInsights,
    loss_reviews: lossReviews
  };
}

function generateMarkdownReportClient(seasonId) {
  const a = generateSeasonAnalysisClient(seasonId);
  if (a.message) {
    return `# 決算トレード シーズン分析レポート\n\n${a.message}`;
  }
  let md = `# 📊 決算トレード シーズン分析・次期予測指針レポート\n**対象シーズン: ${a.season_id}**\n\n---\n\n`;
  md += `## 1. 総合パフォーマンス\n`;
  md += `- **検証済みトレード数**: ${a.completed_trades} 件 （総予測数: ${a.total_predictions} 件）\n`;
  md += `- **勝敗**: ${a.wins} 勝 ${a.losses} 敗 ${a.draws} 分\n`;
  md += `- **勝率**: **${a.win_rate}%**\n`;
  md += `- **平均最大上昇率**: **+${a.avg_max_gain}%**\n`;
  md += `- **平均確定リターン**: **${a.avg_actual_return >= 0 ? '+' : ''}${a.avg_actual_return}%**\n`;
  md += `- **プロフィットファクター (PF)**: **${a.profit_factor}**\n`;
  md += `- **目標株価的中率**: **${a.target_hit_rate}%**\n\n---\n\n`;
  md += `## 2. テクニカルパターン別 実績ランキング\n\n`;
  a.pattern_ranking.forEach((p, i) => {
    md += `${i + 1}. **${p.pattern}** — 検証 ${p.sample_count}件 / 勝率 **${p.win_rate}%** / 平均最大 +${p.avg_max_gain}% / 平均確定 ${p.avg_return >= 0 ? '+' : ''}${p.avg_return}%\n`;
  });
  md += `\n---\n\n## 3. 💡 次期決算シーズンへの学習フィードバック\n`;
  a.actionable_insights.forEach(txt => { md += `- ${txt}\n`; });
  if (a.loss_reviews.length > 0) {
    md += `\n### ⚠️ 敗戦事例からの教訓・メモ\n`;
    a.loss_reviews.forEach(lr => { md += `- **[${lr.ticker}] ${lr.name}**: ${lr.notes}\n`; });
  }
  return md;
}

// ==========================================================
// 🖥 UI初期化 ＆ イベントハンドラ
// ==========================================================

function initTabs() {
  const tabs = document.querySelectorAll('.tab-btn');
  tabs.forEach(tab => {
    tab.addEventListener('click', () => {
      tabs.forEach(t => t.classList.remove('active'));
      document.querySelectorAll('.tab-pane').forEach(p => p.classList.remove('active'));

      tab.classList.add('active');
      const targetPane = document.getElementById(tab.dataset.tab);
      if (targetPane) targetPane.classList.add('active');

      if (tab.dataset.tab === 'tab-insights') {
        loadAnalysis();
      } else if (tab.dataset.tab === 'tab-net-cash') {
        if (!netCashLoaded) loadNetCashData();
        else renderNetCashTable();
      }
    });
  });
}

function applyFetchedStockToForm(d, statusDiv) {
  document.getElementById('p-name').value = d.name || '';
  document.getElementById('p-sector').value = d.sector || '';
  document.getElementById('p-current-price').value = d.current_price;
  if (d.earnings_date) {
    document.getElementById('p-earnings-date').value = d.earnings_date;
  }
  document.getElementById('p-target-price').value = d.target_price;
  document.getElementById('p-stop-loss').value = d.stop_loss;
  document.getElementById('p-pattern').value = d.technical_pattern;
  document.getElementById('p-progress').value = d.trailing_pe || '';
  document.getElementById('p-consensus').value = d.consensus_status || '中立';

  document.getElementById('wave-a').value = d.wave_a;
  document.getElementById('wave-b').value = d.wave_b;
  document.getElementById('wave-c').value = d.wave_c;
  document.getElementById('wave-n-val').textContent = `${d.wave_targets.N_target.toLocaleString()} 円`;
  document.getElementById('wave-v-val').textContent = `${d.wave_targets.V_target.toLocaleString()} 円`;
  document.getElementById('wave-e-val').textContent = `${d.wave_targets.E_target.toLocaleString()} 円`;
  document.getElementById('wave-n-val').dataset.val = d.wave_targets.N_target;
  document.getElementById('wave-v-val').dataset.val = d.wave_targets.V_target;
  document.getElementById('wave-e-val').dataset.val = d.wave_targets.E_target;

  const techCard = document.getElementById('tech-metrics-card');
  if (techCard) {
    techCard.style.display = 'block';
    document.getElementById('metric-ma25').textContent = `${d.ma25} 円`;
    document.getElementById('metric-bias').textContent = `${d.ma25_bias_pct >= 0 ? '+' : ''}${d.ma25_bias_pct}%`;
    document.getElementById('metric-bias').style.color = d.ma25_bias_pct >= 0 ? 'var(--accent-emerald)' : 'var(--accent-rose)';
    document.getElementById('metric-bbu').textContent = `${d.bb_upper} 円`;
    document.getElementById('metric-bbl').textContent = `${d.bb_lower} 円`;
  }

  document.getElementById('p-notes').value =
    `【自動テクニカル判定】パターン: ${d.technical_pattern}\n` +
    `25日線: ${d.ma25}円 (乖離: ${d.ma25_bias_pct}%), 業績判定: ${d.revision_probability || '★★★'}\n` +
    (d.earnings_growth ? `純利益成長: ${d.earnings_growth >= 0 ? '+' : ''}${d.earnings_growth}%\n` : '') +
    `波動目標: N=${d.wave_targets.N_target}円 / V=${d.wave_targets.V_target}円 / E=${d.wave_targets.E_target}円`;

  if (statusDiv) {
    statusDiv.className = 'fetch-status success';
    const edLabel = d.earnings_date ? ` / 決算予定: ${d.earnings_date}` : ' / 決算日を手入力してください';
    statusDiv.innerHTML = `✅ [${d.ticker}] ${d.name}（現値: ${d.current_price.toLocaleString()}円${edLabel}）の市場データを正常反映しました！`;
  }

  triggerPreviewEvaluation();
  calculateTab2Position();
}

function initMarketDataHandlers() {
  // 1. 銘柄コードから市場データをリアルタイム自動取得
  const btnFetch = document.getElementById('btn-fetch-live');
  if (btnFetch) {
    btnFetch.addEventListener('click', async () => {
      const tickerInput = document.getElementById('p-ticker').value.trim();
      const statusDiv = document.getElementById('fetch-status-msg');

      if (!tickerInput) {
        alert('東証の銘柄コード（4桁、例: 6501, 6758）を入力してください。');
        return;
      }

      statusDiv.className = 'fetch-status loading';
      statusDiv.innerHTML = `📡 東証市場データから [${tickerInput}] の株価・日足・テクニカル指標を解析中...`;
      btnFetch.disabled = true;

      try {
        if (!isStaticMode) {
          try {
            const res = await fetch(`/api/stock/fetch?ticker=${encodeURIComponent(tickerInput)}`);
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            const result = await res.json();
            if (!result.success) throw new Error(result.error || 'データ取得失敗');
            applyFetchedStockToForm(result.data, statusDiv);
            return;
          } catch (apiErr) {
            // API非稼働環境の場合は自動でWebクライアント解析へフォールバック
            if (!staticDashboardData) await loadStaticData();
          }
        }

        const bundle = await getStockBundleStaticOrLive(tickerInput);
        applyFetchedStockToForm(bundle.liveData, statusDiv);
      } catch (err) {
        statusDiv.className = 'fetch-status error';
        statusDiv.innerHTML = `❌ エラー: ${err.message}`;
      } finally {
        btnFetch.disabled = false;
      }
    });
  }

  // フォーム側の「チャート表示」ボタン
  const btnFormChart = document.getElementById('btn-view-chart-form');
  if (btnFormChart) {
    btnFormChart.addEventListener('click', () => {
      let ticker = document.getElementById('p-ticker').value.trim();
      if (!ticker) {
        ticker = (allRecords && allRecords.length > 0) ? allRecords[0].ticker : '6501';
        document.getElementById('p-ticker').value = ticker;
      }
      openChartModal(ticker);
    });
  }

  // 2. 決算後/戦略別の実績株価自動取得ボタン（モーダル内）
  const btnFetchPost = document.getElementById('btn-fetch-post-prices');
  if (btnFetchPost) {
    btnFetchPost.addEventListener('click', async () => {
      const predId = document.getElementById('r-pred-id').value;
      const ticker = document.getElementById('r-ticker').value;
      const actualDate = document.getElementById('r-actual-date').value;
      const statusDiv = document.getElementById('result-fetch-status');
      const strat = window._currentModalStrategy || 'A';

      if (!ticker || !actualDate) {
        alert('銘柄コードと決算日が必要です。');
        return;
      }

      statusDiv.className = 'fetch-status loading';
      statusDiv.innerHTML = `📡 戦略${strat}ルールに基づく時系列シミュレーションを実行中...`;
      btnFetchPost.disabled = true;

      const renderSimBanner = (d) => {
        document.getElementById('r-post-open').value = d.post_open_price;
        document.getElementById('r-week-high').value = d.week_high_price;
        document.getElementById('r-week-low').value = d.week_low_price;
        document.getElementById('r-week-close').value = d.week_close_price;
        window._currentSimResult = d;

        const reasonLabelMap = {
          'TARGET': '🎯 目標株価到達（指値利確）',
          'TARGET_GAP': '🚀 上放れ寄り付き（寄付利確）',
          'STOP': '🛑 損切りライン到達',
          'STOP_GAP': '⚠️ 下放れ寄り付き（寄付即損切り）',
          'STOP_AMBIGUOUS': '⚠️ 同日高安両接触（保守的損切り判定）',
          'TIME': '⏱️ 戦略ルール期限手仕舞い（前日または翌日引け）'
        };
        const reasonText = reasonLabelMap[d.exit_reason] || (d.exit_reason ? `決済理由: ${d.exit_reason}` : '');

        statusDiv.className = 'fetch-status success';
        statusDiv.innerHTML = `
          ✅ <strong>戦略${d.strategy || strat}精密検証完了</strong><br>
          ・約定エントリー: ${d.entry_date ? `${d.entry_date}寄付 ${d.entry_price}円` : '予測値基準'}<br>
          ・決済: ${d.exit_date ? `${d.exit_date} ${d.exit_price}円 (${reasonText})` : `${d.week_close_price}円`}<br>
          ・結果: <strong>${d.win_loss || '判定済'}</strong>（損益: ${d.actual_return_pct >= 0 ? '+' : ''}${d.actual_return_pct}% / 期間内高値: ${d.week_high_price}円）
        `;
      };

      try {
        if (!isStaticMode) {
          const queryParams = new URLSearchParams({
            ticker: ticker,
            date: actualDate,
            pred_id: predId || '',
            strategy: strat
          });
          const res = await fetch(`/api/stock/post-earnings?${queryParams.toString()}`);
          if (res.ok) {
            const result = await res.json();
            if (!result.success) throw new Error(result.error || '実績データの取得に失敗しました。');
            renderSimBanner(result.data);
            return;
          }
        }

        // Web単体モード: 日足バンドルからクライアントサイド時系列検証を実行
        const rec = allRecords.find(r => String(r.pred_id) === String(predId)) || { ticker, earnings_date: actualDate, strategy: strat };
        const bundle = await getStockBundleStaticOrLive(ticker);
        if (!bundle.chartData || !bundle.chartData.candles) {
          throw new Error('対象銘柄の日足データを取得できませんでした。手入力で記録してください。');
        }
        const simData = simulatePostEarningsFromCandles(bundle.chartData.candles, rec, actualDate, strat);
        renderSimBanner(simData);
      } catch (err) {
        statusDiv.className = 'fetch-status error';
        statusDiv.innerHTML = `❌ 取得失敗: ${err.message}`;
      } finally {
        btnFetchPost.disabled = false;
      }
    });
  }

  // 3. 今週の注目銘柄スクリーナータブへ移動＆更新
  const btnAutoScreen = document.getElementById('btn-auto-screen-modal');
  if (btnAutoScreen) {
    btnAutoScreen.addEventListener('click', openAutoScreenModal);
  }

  // 全モーダル共通: 背景（黒いオーバーレイ部分）クリックまたは Esc キーで確実に閉じられるようにする
  document.querySelectorAll('.modal-overlay').forEach(overlay => {
    overlay.addEventListener('click', (e) => {
      if (e.target === overlay) {
        overlay.classList.remove('active');
      }
    });
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      const activeModals = Array.from(document.querySelectorAll('.modal-overlay.active'));
      if (activeModals.length > 0) {
        activeModals[activeModals.length - 1].classList.remove('active');
      }
    }
  });

  // 4. DBクリア / 公開初期データへリセット
  const btnClear = document.getElementById('btn-clear-db');
  if (btnClear) {
    btnClear.addEventListener('click', async () => {
      if (isStaticMode) {
        if (confirm('ブラウザに保存した追加・削除・編集データをリセットし、最新の自動更新データ（初期状態）に戻しますか？')) {
          localStorage.removeItem(STORAGE_RECORDS_KEY);
          localStorage.removeItem(STORAGE_DELETED_KEY);
          await loadStaticData();
          await loadData();
          loadAnalysis();
          alert('最新の公開初期データに同期リセットしました。');
        }
        return;
      }

      if (confirm('【確認】データベース内の全レコードを削除し、実運用のためにまっさらな状態に初期化しますか？')) {
        try {
          const res = await fetch('/api/db/clear', { method: 'POST' });
          const result = await res.json();
          if (result.success) {
            alert('データベースを初期化しました。本番トレードの予測を登録してください。');
            loadData();
            loadAnalysis();
          }
        } catch (err) {
          alert('初期化エラー: ' + err);
        }
      }
    });
  }
}

let currentSelectedStrategy = 'ALL';

function insertOrReplaceScanStatsBar(statsHtml) {
  document.querySelectorAll('#tab-screener .scan-stats-bar, #auto-screen-modal .scan-stats-bar').forEach(el => el.remove());
  const tabsEl = document.querySelector('.strategy-filter-tabs');
  if (tabsEl && statsHtml) {
    tabsEl.insertAdjacentHTML('beforebegin', statsHtml);
  }
}

// 今週の注目銘柄スクリーナータブへ切り替え＆読み込み
async function openAutoScreenModal() {
  const screenerTabBtn = document.querySelector('.tab-btn[data-tab="tab-screener"]');
  if (screenerTabBtn) {
    screenerTabBtn.click();
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }
  await loadScreenerOpportunities();
}

async function loadScreenerOpportunities() {
  const loading = document.getElementById('auto-screen-loading');
  const resultsDiv = document.getElementById('auto-screen-results');
  const container = document.getElementById('opportunities-container');
  if (!loading || !resultsDiv || !container) return;

  loading.style.display = 'block';
  resultsDiv.style.display = 'none';
  container.innerHTML = '';
  currentOpportunities = [];
  currentSelectedStrategy = 'ALL';

  if (isStaticMode && staticDashboardData && Array.isArray(staticDashboardData.opportunities)) {
    loading.style.display = 'none';
    resultsDiv.style.display = 'block';
    currentOpportunities = staticDashboardData.opportunities;
    const badgeScr = document.getElementById('badge-screener');
    if (badgeScr) badgeScr.textContent = currentOpportunities.length;
    const scanStats = staticDashboardData.scan_stats;
    if (scanStats) {
      const statsHtml = `<div class="scan-stats-bar" style="background:rgba(6,182,212,0.08); border:1px solid rgba(6,182,212,0.2); border-radius:8px; padding:10px 16px; margin-bottom:12px; font-size:13px; color:var(--text-muted);">
        📊 自動解析データ: <strong>${scanStats.total_scanned || '東証全銘柄'}</strong> 走査 → 決算日該当 <strong>${scanStats.matched ?? '---'}</strong> 銘柄 → 3大戦略基準通過 <strong>${currentOpportunities.length}</strong> 銘柄 (更新: ${staticDashboardData.updated_at || '最新'})
      </div>`;
      insertOrReplaceScanStatsBar(statsHtml);
    }
    updateStrategyTabCounts();
    filterOpportunitiesByStrategy('ALL');
    const btnBatch = document.getElementById('btn-batch-register-selected');
    if (btnBatch) btnBatch.onclick = handleBatchRegister;
    return;
  }

  try {
    const res = await fetch('/api/stock/auto-screen');
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const result = await res.json();

    loading.style.display = 'none';
    resultsDiv.style.display = 'block';

    if (!result.opportunities || result.opportunities.length === 0) {
      container.innerHTML = `<div style="text-align:center; padding:30px; color:var(--text-dim);">現在、決算日が近く一定のスコア基準を満たす銘柄は見つかりませんでした。別の日に再度お試しください。</div>`;
      return;
    }

    currentOpportunities = result.opportunities;
    const badgeScr = document.getElementById('badge-screener');
    if (badgeScr) badgeScr.textContent = currentOpportunities.length;

    const scanStats = result.scan_stats;
    if (scanStats) {
      const statsHtml = `<div class="scan-stats-bar" style="background:rgba(6,182,212,0.08); border:1px solid rgba(6,182,212,0.2); border-radius:8px; padding:10px 16px; margin-bottom:12px; font-size:13px; color:var(--text-muted);">
        📊 スキャン統計: 東証 <strong>${scanStats.total_scanned || '---'}</strong> 銘柄走査 → 決算日該当 <strong>${scanStats.matched || '---'}</strong> 銘柄 → 3大戦略スコア基準通過 <strong>${currentOpportunities.length}</strong> 銘柄
        ${scanStats.from_cache ? ' (キャッシュデータ)' : ` (${scanStats.elapsed_sec || '---'}秒)`}
      </div>`;
      insertOrReplaceScanStatsBar(statsHtml);
    }

    updateStrategyTabCounts();
    filterOpportunitiesByStrategy('ALL');
    document.getElementById('btn-batch-register-selected').onclick = handleBatchRegister;

  } catch (err) {
    const loaded = staticDashboardData ? true : await loadStaticData();
    if (loaded && staticDashboardData && Array.isArray(staticDashboardData.opportunities)) {
      await loadScreenerOpportunities();
    } else {
      loading.innerHTML = `<p style="color:var(--accent-rose);">自動発掘エラー: ${err.message}</p>`;
    }
  }
}

function updateStrategyTabCounts() {
  const countAll = currentOpportunities.length;
  const countA = currentOpportunities.filter(o => o.strategy === 'A').length;
  const countB = currentOpportunities.filter(o => o.strategy === 'B').length;
  const countC = currentOpportunities.filter(o => o.strategy === 'C').length;

  const elAll = document.getElementById('strat-count-all');
  const elA = document.getElementById('strat-count-a');
  const elB = document.getElementById('strat-count-b');
  const elC = document.getElementById('strat-count-c');

  if (elAll) elAll.textContent = countAll;
  if (elA) elA.textContent = countA;
  if (elB) elB.textContent = countB;
  if (elC) elC.textContent = countC;
}

function filterOpportunitiesByStrategy(strategy) {
  currentSelectedStrategy = strategy;

  document.querySelectorAll('.strat-tab-btn').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.strategy === strategy);
  });

  const bannerIcon = document.getElementById('strat-guide-icon');
  const bannerText = document.getElementById('strat-guide-text');
  if (bannerText && bannerIcon) {
    if (strategy === 'A') {
      bannerIcon.textContent = '⚡';
      bannerText.innerHTML = '<strong>【戦略A: 決算前モメンタム】</strong> 決算発表4〜14日前に仕込み、決算発表直前（前日引け）に全決済する先回り手法です。<span style="color:var(--accent-rose); font-weight:700;">※ 決算持ち越しは厳禁</span>';
    } else if (strategy === 'B') {
      bannerIcon.textContent = '🎯';
      bannerText.innerHTML = '<strong>【戦略B: 決算またぎ上方修正】</strong> 高進捗・上昇トレンドから上方修正期待が高い銘柄を厳選し、<span style="color:var(--accent-amber); font-weight:700;">決算サプライズ</span>を狙う手法です。';
    } else if (strategy === 'C') {
      bannerIcon.textContent = '🚀';
      bannerText.innerHTML = '<strong>【戦略C: 決算後PEAD】</strong> 決算発表直後、好決算＋出来高増を確認してから初動・押し目に乗り、数週間のドリフトを狙う手法です。';
    } else {
      bannerIcon.textContent = '🌐';
      bannerText.innerHTML = 'プロの決算トレード3大戦略（戦略A: 前モメンタム / 戦略B: またぎ / 戦略C: 後PEAD）に基づき銘柄を自動分類。タブで絞り込めます。';
    }
  }

  renderFilteredOpportunities();
}

function renderFilteredOpportunities() {
  const container = document.getElementById('opportunities-container');
  const chkSelectAll = document.getElementById('chk-select-all-opps');
  container.innerHTML = '';

  const filtered = currentSelectedStrategy === 'ALL'
    ? currentOpportunities
    : currentOpportunities.filter(o => o.strategy === currentSelectedStrategy);

  if (filtered.length === 0) {
    container.innerHTML = `<div style="text-align:center; padding:30px; color:var(--text-dim);">現在この戦略に適合する銘柄はありません。他の戦略タブをご覧ください。</div>`;
    updateSelectedCount();
    return;
  }

  filtered.forEach((opp) => {
    const origIdx = currentOpportunities.indexOf(opp);
    const card = document.createElement('div');
    card.className = `opp-card opp-card-strat-${(opp.strategy || 'A').toLowerCase()}`;

    const reasonsHtml = (opp.reasons || []).map(r => `<span class="opp-reason-tag">✓ ${r}</span>`).join('');

    let stratBadgeClass = 'strat-badge-a';
    if (opp.strategy === 'B') stratBadgeClass = 'strat-badge-b';
    if (opp.strategy === 'C') stratBadgeClass = 'strat-badge-c';

    card.innerHTML = `
      <div class="opp-checkbox-wrap">
        <input type="checkbox" class="opp-check-item" data-index="${origIdx}" checked>
      </div>
      <div style="flex:1;">
        <div class="opp-header">
          <span class="strat-badge ${stratBadgeClass}">${opp.strategy_badge || opp.strategy_name || '戦略'}</span>
          <span class="opp-ticker">${opp.ticker}</span>
          <span class="opp-name">${opp.name}</span>
          <span class="opp-rank">${opp.rank}</span>
        </div>

        <div class="opp-action-callout">
          <span class="opp-action-text">${opp.trade_action || ''}</span>
        </div>

        <div class="opp-meta">
          <span>決算日: <strong>${opp.earnings_date}</strong> <span style="color:${opp.days_until_earnings < 0 ? 'var(--accent-emerald)' : 'var(--accent-orange)'}; font-weight:700;">(${opp.days_until_earnings < 0 ? `好決算発表済・${Math.abs(opp.days_until_earnings)}日前` : opp.days_until_earnings === 0 ? '本日発表予定！' : opp.days_until_earnings === 1 ? '明日発表！' : `あと約${opp.days_until_earnings}日`})</span></span>
          <span>テクニカル: <strong>${opp.technical_pattern}</strong></span>
          <span>25日線乖離: ${opp.ma25_bias_pct >= 0 ? '+' : ''}${opp.ma25_bias_pct}%</span>
          <span>業績判定: <strong style="color:var(--accent-amber);">${opp.revision_probability || '★★★ 標準'}</strong></span>
          ${opp.progress_op !== null && opp.progress_op !== undefined ? `<span>対通期進捗: <strong style="color:var(--text-cyan);">${opp.progress_op}%</strong></span>` : ''}
          ${opp.earnings_growth !== null && opp.earnings_growth !== undefined ? `<span>純利益成長: <strong style="color:var(--accent-emerald);">${opp.earnings_growth >= 0 ? '+' : ''}${opp.earnings_growth}%</strong></span>` : ''}
          ${opp.market_cap ? `<span>時価総額: ${Math.round(opp.market_cap / 100000000).toLocaleString()}億円</span>` : ''}
          ${opp.volume_ratio ? `<span>出来高比: ${opp.volume_ratio}倍</span>` : ''}
        </div>
        <div class="opp-price-box">
          <span>現値: <strong>${opp.current_price.toLocaleString()}円</strong></span> ➔ 
          <span>想定目標: <strong class="opp-target-val">${opp.target_price.toLocaleString()}円 (+${opp.expected_return_pct}%)</strong></span>
          ${opp.half_target_price ? `<span style="color:var(--text-cyan);">| 半分利確: ${opp.half_target_price.toLocaleString()}円</span>` : ''}
          <span style="color:var(--text-dim);">| 損切り: ${opp.stop_loss.toLocaleString()}円 (RR: 1:${opp.risk_reward_ratio})</span>
        </div>
        <div class="opp-reasons">
          ${reasonsHtml}
        </div>
      </div>
      <div class="opp-actions">
        <div class="opp-score-badge">適性スコア ${opp.score} pt</div>
        <div class="opp-strat-scores" style="font-size:10px; color:var(--text-dim); text-align:center; margin-bottom:4px;">
          A:${opp.strategy_scores ? opp.strategy_scores.A : '--'} | B:${opp.strategy_scores ? opp.strategy_scores.B : '--'} | C:${opp.strategy_scores ? opp.strategy_scores.C : '--'}
        </div>
        <div style="display:flex; flex-direction:column; gap:5px; width:100%;">
          <button class="btn btn-secondary btn-sm" onclick='openPositionModalDirect(${JSON.stringify(opp).replace(/'/g, "&apos;")})'>
            💼 ロット計算
          </button>
          <button class="btn btn-secondary btn-sm" onclick="openChartModal('${opp.ticker}')">
            📈 チャート確認
          </button>
          <button class="btn btn-primary btn-sm" onclick='registerOpportunityDirectly(${JSON.stringify(opp).replace(/'/g, "&apos;")})'>
            💾 登録
          </button>
        </div>
      </div>
    `;
    container.appendChild(card);
  });

  document.querySelectorAll('.opp-check-item').forEach(chk => {
    chk.addEventListener('change', updateSelectedCount);
  });

  chkSelectAll.checked = true;
  chkSelectAll.onchange = () => {
    const isChecked = chkSelectAll.checked;
    document.querySelectorAll('.opp-check-item').forEach(chk => {
      chk.checked = isChecked;
    });
    updateSelectedCount();
  };

  updateSelectedCount();
}

function updateSelectedCount() {
  const checked = document.querySelectorAll('.opp-check-item:checked');
  const countEl = document.getElementById('opps-selected-count');
  if (countEl) countEl.textContent = checked.length;
}

function addItemsToLocalStore(items) {
  const current = getStoredStaticRecords();
  const deletedSet = getDeletedKeysSet();
  let maxId = current.reduce((m, r) => Math.max(m, Number(r.pred_id) || 0), 100);
  let inserted = 0;

  items.forEach(item => {
    const key = makeRecordKey(item);
    deletedSet.delete(key);
    const existingIdx = current.findIndex(r => makeRecordKey(r) === key);
    if (existingIdx >= 0) {
      current[existingIdx] = { ...current[existingIdx], ...item, pred_id: current[existingIdx].pred_id };
    } else {
      maxId += 1;
      current.unshift({ ...item, pred_id: maxId, created_at: new Date().toISOString() });
    }
    inserted += 1;
  });

  saveDeletedKeysSet(deletedSet);
  saveStoredStaticRecords(current);
  return inserted;
}

// 選択された銘柄を一括登録
async function handleBatchRegister() {
  const checkedBoxes = document.querySelectorAll('.opp-check-item:checked');
  if (checkedBoxes.length === 0) {
    alert('登録する銘柄を1件以上選択してください。');
    return;
  }

  const season = document.getElementById('season-selector').value || '2026Q3';
  const todayStr = new Date().toISOString().split('T')[0];

  const itemsToRegister = [];
  checkedBoxes.forEach(chk => {
    const idx = parseInt(chk.dataset.index);
    const opp = currentOpportunities[idx];
    if (opp) {
      itemsToRegister.push({
        season_id: season,
        ticker: opp.ticker,
        name: opp.name,
        sector: opp.sector,
        pick_date: todayStr,
        earnings_date: opp.earnings_date,
        current_price: opp.current_price,
        target_price: opp.target_price,
        stop_loss: opp.stop_loss,
        expected_return_pct: opp.expected_return_pct,
        risk_reward_ratio: opp.risk_reward_ratio,
        technical_pattern: opp.technical_pattern,
        progress_rate: 0.0,
        consensus_status: '上振れ期待',
        strategy: opp.strategy || 'A',
        notes: `【${opp.strategy_name || '決算スクリーナー'}】${opp.trade_action || ''}\nスコア: ${opp.score}pt (${opp.rank})\n根拠: ${(opp.reasons || []).join(' / ')}`,
        status: 'pending'
      });
    }
  });

  if (isStaticMode) {
    const cnt = addItemsToLocalStore(itemsToRegister);
    alert(`選択された ${cnt} 銘柄をブラウザ監視リストに一括登録しました！`);
    closeAutoScreenModal();
    document.querySelector('.tab-btn[data-tab="tab-watchlist"]').click();
    await loadData();
    return;
  }

  try {
    const res = await fetch('/api/predictions/batch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items: itemsToRegister })
    });
    const result = await res.json();
    if (result.success) {
      alert(`選択された ${result.inserted_count} 銘柄を一括登録しました！\n監視リストに追加されました。`);
      closeAutoScreenModal();
      document.querySelector('.tab-btn[data-tab="tab-watchlist"]').click();
      loadData();
    }
  } catch (err) {
    alert('一括登録エラー: ' + err);
  }
}

function closeAutoScreenModal() {
  document.getElementById('auto-screen-modal')?.classList.remove('active');
}

// 単一銘柄の登録
async function registerOpportunityDirectly(opp) {
  const season = document.getElementById('season-selector').value || '2026Q3';
  const todayStr = new Date().toISOString().split('T')[0];

  const payload = {
    season_id: season,
    ticker: opp.ticker,
    name: opp.name,
    sector: opp.sector,
    pick_date: todayStr,
    earnings_date: opp.earnings_date,
    current_price: opp.current_price,
    target_price: opp.target_price,
    stop_loss: opp.stop_loss,
    expected_return_pct: opp.expected_return_pct,
    risk_reward_ratio: opp.risk_reward_ratio,
    technical_pattern: opp.technical_pattern,
    progress_rate: 0.0,
    consensus_status: '上振れ期待',
    strategy: opp.strategy || 'A',
    notes: `【${opp.strategy_name || '決算スクリーナー'}】${opp.trade_action || ''}\nスコア: ${opp.score}pt (${opp.rank})\n根拠: ${(opp.reasons || []).join(' / ')}`,
    status: 'pending'
  };

  if (isStaticMode) {
    addItemsToLocalStore([payload]);
    alert(`[${opp.ticker}] ${opp.name} を監視・予測リストに登録しました！`);
    closeAutoScreenModal();
    document.querySelector('.tab-btn[data-tab="tab-watchlist"]').click();
    await loadData();
    return;
  }

  try {
    const res = await fetch('/api/predictions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const result = await res.json();
    if (result.success) {
      alert(`[${opp.ticker}] ${opp.name} を監視・予測リストに登録しました！`);
      closeAutoScreenModal();
      document.querySelector('.tab-btn[data-tab="tab-watchlist"]').click();
      loadData();
    }
  } catch (err) {
    alert('登録エラー: ' + err);
  }
}

function selectStockForPrediction(ticker) {
  closeAutoScreenModal();
  document.querySelector('.tab-btn[data-tab="tab-new-pickup"]').click();
  document.getElementById('p-ticker').value = ticker;
  document.getElementById('btn-fetch-live').click();
}

// ==========================================================
// 📈 金融テクニカルチャート・Canvas描画エンジン
// ==========================================================

async function openChartModal(ticker) {
  const code = normalizeCode(ticker);
  const autoModal = document.getElementById('auto-screen-modal');
  if (autoModal && autoModal.classList.contains('active')) {
    autoModal.classList.remove('active');
  }

  const modal = document.getElementById('chart-modal');
  const loading = document.getElementById('chart-loading');
  const content = document.getElementById('chart-content-area');

  modal.classList.add('active');
  loading.style.display = 'block';
  loading.innerHTML = `
    <div class="spinner"></div>
    <p style="margin-top:10px; color:var(--text-cyan); font-weight:600;">[${code}] の東証日足データ＆テクニカル指標を描画中...</p>
  `;
  content.style.display = 'none';

  if (staticDashboardData?.charts?.[code]) {
    const data = staticDashboardData.charts[code];
    currentChartData = data;
    renderChartModalContent(data, loading, content);
    return;
  }

  if (!isStaticMode) {
    try {
      const res = await fetch(`/api/stock/chart?ticker=${encodeURIComponent(code)}&period=6mo`);
      if (res.ok) {
        const json = await res.json();
        if (json.success && json.data) {
          currentChartData = json.data;
          renderChartModalContent(json.data, loading, content);
          return;
        }
      }
    } catch (_) {}
  }

  try {
    const bundle = await getStockBundleStaticOrLive(code);
    if (!bundle.chartData) {
      throw new Error('日足ローソク足データを取得できませんでした。');
    }
    currentChartData = bundle.chartData;
    renderChartModalContent(bundle.chartData, loading, content);
  } catch (err) {
    loading.innerHTML = `<p style="color:var(--accent-rose);">チャート取得エラー: ${err.message}</p>`;
  }
}

function renderChartModalContent(data, loading, content) {
  document.getElementById('chart-stock-title').textContent = `[${data.ticker}] ${data.name}`;
  document.getElementById('chart-pattern-badge').textContent = data.technical_pattern;

  document.getElementById('cs-price').textContent = `${data.current_price.toLocaleString()} 円`;
  document.getElementById('cs-target').textContent = `${data.target_price.toLocaleString()} 円`;
  document.getElementById('cs-stop').textContent = `${data.stop_loss.toLocaleString()} 円`;
  document.getElementById('cs-gain').textContent = `+${data.expected_return_pct}%`;
  document.getElementById('cs-rr').textContent = `1 : ${data.risk_reward_ratio}`;
  document.getElementById('cs-earnings').textContent = data.earnings_date || '--';

  const diagList = document.getElementById('chart-diagnosis-list');
  diagList.innerHTML = '';
  (data.technical_diagnosis || []).forEach(txt => {
    const li = document.createElement('li');
    li.textContent = txt;
    diagList.appendChild(li);
  });

  document.getElementById('cw-a').textContent = `${data.wave_points.a}円`;
  document.getElementById('cw-b').textContent = `${data.wave_points.b}円`;
  document.getElementById('cw-c').textContent = `${data.wave_points.c}円`;
  document.getElementById('cw-n').textContent = `${data.wave_targets.N_target.toLocaleString()} 円`;
  document.getElementById('cw-v').textContent = `${data.wave_targets.V_target.toLocaleString()} 円`;
  document.getElementById('cw-e').textContent = `${data.wave_targets.E_target.toLocaleString()} 円`;

  document.getElementById('btn-chart-adopt').onclick = () => {
    closeChartModal();
    selectStockForPrediction(data.ticker);
  };

  loading.style.display = 'none';
  content.style.display = 'block';

  setTimeout(() => {
    renderCandleChart(data.candles, data);
  }, 50);
}

function closeChartModal() {
  document.getElementById('chart-modal').classList.remove('active');
}

function renderCandleChart(candles, meta) {
  const canvas = document.getElementById('main-stock-canvas');
  if (!canvas) return;

  const rect = canvas.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  const widthCss = rect.width || 760;
  const heightCss = rect.height || 400;
  canvas.width = widthCss * dpr;
  canvas.height = heightCss * dpr;

  const ctx = canvas.getContext('2d');
  ctx.scale(dpr, dpr);

  const w = widthCss;
  const h = heightCss;

  const priceH = h * 0.72;
  const volH = h * 0.22;
  const padRight = 60;
  const padTop = 20;

  const viewCandles = candles.slice(-70);
  const n = viewCandles.length;
  if (n === 0) return;

  let minP = Math.min(...viewCandles.map(c => c.low));
  let maxP = Math.max(...viewCandles.map(c => c.high));

  if (meta.target_price) maxP = Math.max(maxP, meta.target_price * 1.02);
  if (meta.stop_loss) minP = Math.min(minP, meta.stop_loss * 0.98);

  viewCandles.forEach(c => {
    if (c.bb_upper) maxP = Math.max(maxP, c.bb_upper);
    if (c.bb_lower) minP = Math.min(minP, c.bb_lower);
  });

  const pRange = maxP - minP || 1;
  const pToY = (p) => padTop + (priceH - padTop) * (1 - (p - minP) / pRange);

  const maxV = Math.max(...viewCandles.map(c => c.volume)) || 1;
  const vToH = (v) => (v / maxV) * volH;

  const candleW = (w - padRight) / n;
  const barW = Math.max(2, candleW * 0.65);

  ctx.fillStyle = '#0a0e17';
  ctx.fillRect(0, 0, w, h);

  ctx.strokeStyle = 'rgba(255, 255, 255, 0.05)';
  ctx.lineWidth = 1;
  const gridSteps = 5;
  for (let i = 0; i <= gridSteps; i++) {
    const gP = minP + (pRange / gridSteps) * i;
    const gY = pToY(gP);
    ctx.beginPath();
    ctx.moveTo(0, gY);
    ctx.lineTo(w - padRight, gY);
    ctx.stroke();

    ctx.fillStyle = '#64748b';
    ctx.font = '10px JetBrains Mono, monospace';
    ctx.textAlign = 'left';
    ctx.fillText(`${Math.round(gP).toLocaleString()}`, w - padRight + 6, gY + 3);
  }

  ctx.beginPath();
  let firstBB = true;
  for (let i = 0; i < n; i++) {
    const c = viewCandles[i];
    if (c.bb_upper) {
      const x = i * candleW + candleW / 2;
      const y = pToY(c.bb_upper);
      if (firstBB) { ctx.moveTo(x, y); firstBB = false; }
      else { ctx.lineTo(x, y); }
    }
  }
  for (let i = n - 1; i >= 0; i--) {
    const c = viewCandles[i];
    if (c.bb_lower) {
      const x = i * candleW + candleW / 2;
      const y = pToY(c.bb_lower);
      ctx.lineTo(x, y);
    }
  }
  ctx.closePath();
  ctx.fillStyle = 'rgba(139, 92, 246, 0.07)';
  ctx.fill();

  ['bb_upper', 'bb_lower'].forEach(key => {
    ctx.beginPath();
    ctx.strokeStyle = 'rgba(139, 92, 246, 0.4)';
    ctx.lineWidth = 1;
    let started = false;
    for (let i = 0; i < n; i++) {
      const c = viewCandles[i];
      if (c[key]) {
        const x = i * candleW + candleW / 2;
        const y = pToY(c[key]);
        if (!started) { ctx.moveTo(x, y); started = true; }
        else { ctx.lineTo(x, y); }
      }
    }
    ctx.stroke();
  });

  ctx.beginPath();
  ctx.strokeStyle = '#f59e0b';
  ctx.lineWidth = 1.5;
  let started75 = false;
  for (let i = 0; i < n; i++) {
    const c = viewCandles[i];
    if (c.ma75) {
      const x = i * candleW + candleW / 2;
      const y = pToY(c.ma75);
      if (!started75) { ctx.moveTo(x, y); started75 = true; }
      else { ctx.lineTo(x, y); }
    }
  }
  ctx.stroke();

  ctx.beginPath();
  ctx.strokeStyle = '#06b6d4';
  ctx.lineWidth = 2;
  let started25 = false;
  for (let i = 0; i < n; i++) {
    const c = viewCandles[i];
    if (c.ma25) {
      const x = i * candleW + candleW / 2;
      const y = pToY(c.ma25);
      if (!started25) { ctx.moveTo(x, y); started25 = true; }
      else { ctx.lineTo(x, y); }
    }
  }
  ctx.stroke();

  if (meta.target_price) {
    const tY = pToY(meta.target_price);
    ctx.save();
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = '#10b981';
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(0, tY);
    ctx.lineTo(w - padRight, tY);
    ctx.stroke();
    ctx.fillStyle = '#10b981';
    ctx.font = '10px JetBrains Mono';
    ctx.fillText(`目標: ${meta.target_price}円`, w - padRight + 6, tY + 3);
    ctx.restore();
  }

  if (meta.stop_loss) {
    const sY = pToY(meta.stop_loss);
    ctx.save();
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = '#f43f5e';
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(0, sY);
    ctx.lineTo(w - padRight, sY);
    ctx.stroke();
    ctx.fillStyle = '#f43f5e';
    ctx.font = '10px JetBrains Mono';
    ctx.fillText(`損切: ${meta.stop_loss}円`, w - padRight + 6, sY + 3);
    ctx.restore();
  }

  for (let i = 0; i < n; i++) {
    const c = viewCandles[i];
    const x = i * candleW + candleW / 2;
    const isUp = c.close >= c.open;
    const color = isUp ? '#10b981' : '#f43f5e';

    ctx.strokeStyle = color;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(x, pToY(c.high));
    ctx.lineTo(x, pToY(c.low));
    ctx.stroke();

    const openY = pToY(c.open);
    const closeY = pToY(c.close);
    const bodyTop = Math.min(openY, closeY);
    const bodyH = Math.max(2, Math.abs(closeY - openY));

    ctx.fillStyle = color;
    ctx.fillRect(x - barW / 2, bodyTop, barW, bodyH);

    const vH = vToH(c.volume);
    ctx.fillStyle = isUp ? 'rgba(16, 185, 129, 0.35)' : 'rgba(244, 63, 94, 0.35)';
    ctx.fillRect(x - barW / 2, h - vH - 6, barW, vH);
  }

  canvas.onmousemove = (e) => {
    const mRect = canvas.getBoundingClientRect();
    const mouseX = e.clientX - mRect.left;
    const idx = Math.floor(mouseX / candleW);

    if (idx >= 0 && idx < n) {
      const c = viewCandles[idx];
      document.getElementById('th-date').textContent = c.date;
      document.getElementById('th-open').textContent = c.open.toLocaleString();
      document.getElementById('th-high').textContent = c.high.toLocaleString();
      document.getElementById('th-low').textContent = c.low.toLocaleString();
      document.getElementById('th-close').textContent = c.close.toLocaleString();
      document.getElementById('th-ma25').textContent = c.ma25 ? `${c.ma25.toLocaleString()}` : '--';
      document.getElementById('th-ma75').textContent = c.ma75 ? `${c.ma75.toLocaleString()}` : '--';
      document.getElementById('th-vol').textContent = c.volume.toLocaleString();
    }
  };
}

// ==========================================================
// 📋 監視リスト描画 ＆ CRUD操作
// ==========================================================

function renderTable(records) {
  const tbody = document.getElementById('records-tbody');
  tbody.innerHTML = '';

  const filtered = records.filter(r => {
    if (currentFilter === 'pending') return r.status === 'pending';
    if (currentFilter === 'completed') return r.status === 'completed';
    return true;
  });

  document.getElementById('badge-total').textContent = filtered.length;

  if (filtered.length === 0) {
    tbody.innerHTML = `<tr><td colspan="11" style="text-align:center; padding: 40px; color: var(--text-dim);">該当する銘柄データがありません。「🔍 決算直前 注目銘柄スクリーナー」から一括登録するか、銘柄コードを入力して登録してください。</td></tr>`;
    return;
  }

  const today = new Date();
  today.setHours(0, 0, 0, 0);

  filtered.forEach(r => {
    const tr = document.createElement('tr');

    const eDate = new Date(r.earnings_date);
    eDate.setHours(0, 0, 0, 0);
    const diffDays = Math.round((eDate - today) / (1000 * 60 * 60 * 24));

    let statusHtml = '';
    if (r.status === 'completed') {
      const badgeClass = r.win_loss === 'WIN' ? 'win-badge' : (r.win_loss === 'LOSS' ? 'loss-badge' : 'status-pill');
      statusHtml = `<span class="${badgeClass}">検証済 (${r.win_loss})</span>`;
    } else {
      if (diffDays > 0) {
        statusHtml = `<span class="status-pill status-pending">決算まで ${diffDays} 日</span>`;
      } else if (diffDays === 0) {
        statusHtml = `<span class="status-pill status-pending" style="color:var(--accent-cyan); border-color:var(--accent-cyan);">本日決算！</span>`;
      } else {
        statusHtml = `<span class="status-pill status-pending" style="color:var(--accent-emerald); border-color:var(--accent-emerald);">決算通過 (検証可)</span>`;
      }
    }

    let resultColHtml = '<span class="text-dim">未検証</span>';
    if (r.status === 'completed') {
      const retVal = Number(r.actual_return_pct || 0);
      const maxVal = Number(r.max_gain_pct || 0);
      const retColor = retVal >= 0 ? 'text-success' : 'text-danger';
      resultColHtml = `
        <div>
          <strong class="${retColor}">確定: ${retVal >= 0 ? '+' : ''}${retVal}%</strong>
          <span style="font-size:11px; display:block; color:var(--text-muted)">最大: +${maxVal}% (${r.target_hit ? '目標達成🎯' : '未達'})</span>
        </div>
      `;
    }

    tr.innerHTML = `
      <td class="col-cell-status" data-label="状態">${statusHtml}</td>
      <td class="stock-clickable-cell col-cell-stock" data-label="銘柄" onclick="jumpToRealtimeAnalysis('${r.ticker}')" title="クリックしてリアルタイム分析へジャンプ">
        <strong class="stock-jump-link">${r.ticker} ↗</strong>
        <span class="stock-name-label">${r.name}</span>
      </td>
      <td class="col-cell-date" data-label="決算日">${r.earnings_date}</td>
      <td class="col-cell-tech" data-label="テクニカル" onclick="jumpToRealtimeAnalysis('${r.ticker}')" style="cursor:pointer;" title="クリックしてリアルタイム分析へジャンプ">
        <span class="tech-pattern-text">${r.technical_pattern}</span>
      </td>
      <td class="col-cell-target" data-label="目標株価" onclick="jumpToRealtimeAnalysis('${r.ticker}')" style="cursor:pointer;" title="クリックしてリアルタイム分析へジャンプ">
        <span class="price-flow"><span class="price-curr">${Number(r.current_price).toLocaleString()}円</span> ➔ <strong class="price-tgt">${Number(r.target_price).toLocaleString()}円</strong></span>
      </td>
      <td class="col-cell-gain" data-label="想定上昇率"><strong class="text-success gain-pill">+${r.expected_return_pct}%</strong></td>
      <td class="col-cell-stop" data-label="損切り"><span class="stop-loss-val">${Number(r.stop_loss).toLocaleString()}円</span></td>
      <td class="col-cell-rr" data-label="RR比"><span class="rr-val">1 : ${r.risk_reward_ratio}</span></td>
      <td class="col-cell-consensus" data-label="コンセンサス"><span class="consensus-val">${r.consensus_status || '中立'}</span></td>
      <td class="col-cell-result" data-label="結果">${resultColHtml}</td>
      <td class="col-cell-actions" data-label="操作">
        <div class="row-action-btns">
          <button class="btn btn-secondary btn-sm btn-action-analyze" onclick="jumpToRealtimeAnalysis('${r.ticker}')" title="リアルタイム分析へジャンプ">
            🔍 分析
          </button>
          <button class="btn btn-secondary btn-sm btn-action-chart" onclick="openChartModal('${r.ticker}')" title="テクニカルチャートを表示">
            📈 チャート
          </button>
          <button class="btn btn-secondary btn-sm btn-action-result" onclick="openResultModal(${r.pred_id})">
            ${r.status === 'completed' ? '修正' : '📝 結果記録'}
          </button>
          <button class="btn btn-danger-outline btn-sm btn-action-del" onclick="handleDelete(${r.pred_id})" title="削除">🗑️</button>
        </div>
      </td>
    `;
    tbody.appendChild(tr);
  });
}

function jumpToRealtimeAnalysis(ticker) {
  const tabBtn = document.querySelector('.tab-btn[data-tab="tab-new-pickup"]');
  if (tabBtn) tabBtn.click();

  const tickerInput = document.getElementById('p-ticker');
  if (tickerInput) tickerInput.value = ticker;

  const btnFetch = document.getElementById('btn-fetch-live');
  if (btnFetch) btnFetch.click();

  window.scrollTo({ top: 0, behavior: 'smooth' });
}

function initEventListeners() {
  document.querySelectorAll('.filter-chip').forEach(chip => {
    chip.addEventListener('click', () => {
      document.querySelectorAll('.filter-chip').forEach(c => c.classList.remove('active'));
      chip.classList.add('active');
      currentFilter = chip.dataset.filter;
      renderTable(allRecords);
    });
  });

  const seasonSelect = document.getElementById('season-selector');
  if (seasonSelect) {
    seasonSelect.addEventListener('change', () => {
      loadData();
      loadAnalysis();
    });
  }

  document.getElementById('form-prediction').addEventListener('submit', handlePredictionSubmit);
  document.getElementById('form-result').addEventListener('submit', handleResultSubmit);
  document.getElementById('btn-export-md').addEventListener('click', showMarkdownReport);

  const todayStr = new Date().toISOString().split('T')[0];
  document.getElementById('p-pick-date').value = todayStr;
}

function initFormCalculations() {
  const waveA = document.getElementById('wave-a');
  const waveB = document.getElementById('wave-b');
  const waveC = document.getElementById('wave-c');

  function updateWaves() {
    const a = parseFloat(waveA.value);
    const b = parseFloat(waveB.value);
    const c = parseFloat(waveC.value);

    if (b > a && c <= b) {
      const n = Math.round(c + (b - a));
      const v = Math.round(b + (b - c));
      const e = Math.round(b + (b - a));
      document.getElementById('wave-n-val').textContent = `${n.toLocaleString()} 円`;
      document.getElementById('wave-v-val').textContent = `${v.toLocaleString()} 円`;
      document.getElementById('wave-e-val').textContent = `${e.toLocaleString()} 円`;
      document.getElementById('wave-n-val').dataset.val = n;
      document.getElementById('wave-v-val').dataset.val = v;
      document.getElementById('wave-e-val').dataset.val = e;
    } else {
      document.getElementById('wave-n-val').textContent = '-- 円';
      document.getElementById('wave-v-val').textContent = '-- 円';
      document.getElementById('wave-e-val').textContent = '-- 円';
    }
  }

  [waveA, waveB, waveC].forEach(el => el.addEventListener('input', updateWaves));
  document.getElementById('btn-calc-preview').addEventListener('click', triggerPreviewEvaluation);
}

function applyTarget(type) {
  let val = null;
  if (type === 'wave-n') val = document.getElementById('wave-n-val').dataset.val;
  if (type === 'wave-v') val = document.getElementById('wave-v-val').dataset.val;
  if (type === 'wave-e') val = document.getElementById('wave-e-val').dataset.val;

  if (val) {
    document.getElementById('p-target-price').value = val;
    triggerPreviewEvaluation();
    calculateTab2Position();
  }
}

async function triggerPreviewEvaluation() {
  const payload = {
    ticker: document.getElementById('p-ticker').value,
    name: document.getElementById('p-name').value,
    current_price: parseFloat(document.getElementById('p-current-price').value || 0),
    target_price: parseFloat(document.getElementById('p-target-price').value || 0),
    stop_loss: parseFloat(document.getElementById('p-stop-loss').value || 0),
    technical_pattern: document.getElementById('p-pattern').value,
    progress_rate: parseFloat(document.getElementById('p-progress').value || 0),
    consensus_status: document.getElementById('p-consensus').value,
    low_a: parseFloat(document.getElementById('wave-a').value || 0),
    high_b: parseFloat(document.getElementById('wave-b').value || 0),
    pull_c: parseFloat(document.getElementById('wave-c').value || 0)
  };

  if (!payload.current_price || !payload.target_price || !payload.stop_loss) {
    return;
  }

  const applyEvalResult = (data) => {
    document.getElementById('preview-score').textContent = data.score;
    document.getElementById('preview-rating').textContent = data.rating;
    document.getElementById('preview-expected-return').textContent = `+${data.expected_return_pct}%`;
    document.getElementById('preview-risk').textContent = `-${data.risk_pct}%`;
    document.getElementById('preview-rr').textContent = `1 : ${data.risk_reward_ratio}`;

    const hStats = data.historical_stats;
    const histEl = document.getElementById('preview-history-text');
    if (histEl && hStats) {
      if (hStats.sample_count > 0) {
        histEl.innerHTML =
          `過去実績: 同パターン <strong>${hStats.sample_count}件</strong> 中、平滑化勝率 <strong class="text-success">${hStats.win_rate}%</strong>、平均最大上昇 <strong class="text-cyan">+${hStats.avg_gain}%</strong> です。`;
      } else {
        histEl.innerHTML =
          `過去実績: 基準モデル勝率 <strong>${hStats.win_rate}%</strong>（想定上昇 +${hStats.avg_gain}%）。検証結果が増えると自動学習されます。`;
      }
    }
  };

  if (!isStaticMode) {
    try {
      const res = await fetch('/api/predict/evaluate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      if (res.ok) {
        const data = await res.json();
        applyEvalResult(data);
        return;
      }
    } catch (_) {}
  }

  applyEvalResult(evaluatePredictionClient(payload));
}

async function handlePredictionSubmit(e) {
  e.preventDefault();

  const cur = parseFloat(document.getElementById('p-current-price').value);
  const target = parseFloat(document.getElementById('p-target-price').value);
  const stop = parseFloat(document.getElementById('p-stop-loss').value);

  const expGain = round2(((target - cur) / cur) * 100);
  const risk = cur - stop;
  const rr = risk > 0 ? round2((target - cur) / risk) : 99.9;

  const payload = {
    season_id: document.getElementById('p-season').value,
    ticker: normalizeCode(document.getElementById('p-ticker').value),
    name: document.getElementById('p-name').value,
    sector: document.getElementById('p-sector').value,
    pick_date: document.getElementById('p-pick-date').value,
    earnings_date: document.getElementById('p-earnings-date').value,
    current_price: cur,
    target_price: target,
    stop_loss: stop,
    expected_return_pct: expGain,
    risk_reward_ratio: rr,
    technical_pattern: document.getElementById('p-pattern').value,
    progress_rate: parseFloat(document.getElementById('p-progress').value || 0),
    consensus_status: document.getElementById('p-consensus').value,
    strategy: 'A',
    notes: document.getElementById('p-notes').value,
    status: 'pending'
  };

  if (isStaticMode) {
    addItemsToLocalStore([payload]);
    alert(`実銘柄 [${payload.ticker}] ${payload.name} を予測リストに登録しました！`);
    document.getElementById('form-prediction').reset();
    document.getElementById('p-pick-date').value = new Date().toISOString().split('T')[0];
    document.querySelector('.tab-btn[data-tab="tab-watchlist"]').click();
    await loadData();
    return;
  }

  try {
    const res = await fetch('/api/predictions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const result = await res.json();
    if (result.success) {
      alert(`実銘柄 [${payload.ticker}] ${payload.name} を予測リストに登録しました！`);
      document.getElementById('form-prediction').reset();
      document.getElementById('p-pick-date').value = new Date().toISOString().split('T')[0];
      document.querySelector('.tab-btn[data-tab="tab-watchlist"]').click();
      loadData();
    }
  } catch (err) {
    alert('登録エラー: ' + err);
  }
}

async function loadData() {
  const season = document.getElementById('season-selector').value;

  if (isStaticMode && staticDashboardData) {
    const stored = getStoredStaticRecords();
    allRecords = season ? stored.filter(r => r.season_id === season) : stored;
    renderTable(allRecords);
    updateKPIs(allRecords);
    return;
  }

  const url = season ? `/api/records?season_id=${encodeURIComponent(season)}` : '/api/records';

  try {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    allRecords = await res.json();
    renderTable(allRecords);
    updateKPIs(allRecords);
  } catch (err) {
    console.warn('API connection failed, switching to serverless static mode:', err);
    const loaded = await loadStaticData();
    if (loaded && staticDashboardData) {
      const stored = getStoredStaticRecords();
      allRecords = season ? stored.filter(r => r.season_id === season) : stored;
      renderTable(allRecords);
      updateKPIs(allRecords);
    }
  }
}

function updateKPIs(records) {
  const total = records.length;
  const completed = records.filter(r => r.status === 'completed');
  const wins = completed.filter(r => r.win_loss === 'WIN');

  document.getElementById('kpi-total-preds').textContent = total;
  document.getElementById('kpi-completed-preds').textContent = completed.length;

  if (completed.length > 0) {
    const winRate = round1((wins.length / completed.length) * 100);
    const avgGain = round1(completed.reduce((acc, c) => acc + (Number(c.max_gain_pct) || 0), 0) / completed.length);

    const winGains = wins.reduce((acc, c) => acc + (c.actual_return_pct > 0 ? Number(c.actual_return_pct) : 0), 0);
    const losses = completed.filter(r => r.win_loss === 'LOSS');
    const lossAmounts = Math.abs(losses.reduce((acc, c) => acc + (c.actual_return_pct < 0 ? Number(c.actual_return_pct) : 0), 0));
    const pf = lossAmounts > 0 ? round2(winGains / lossAmounts) : (winGains > 0 ? 99.9 : 1.0);

    document.getElementById('kpi-win-rate').textContent = `${winRate}%`;
    document.getElementById('kpi-avg-max-gain').textContent = `+${avgGain}%`;
    document.getElementById('kpi-pf').textContent = pf;
  } else {
    document.getElementById('kpi-win-rate').textContent = '--%';
    document.getElementById('kpi-avg-max-gain').textContent = '--%';
    document.getElementById('kpi-pf').textContent = '--';
  }
}

function openResultModal(predId) {
  const record = allRecords.find(r => Number(r.pred_id) === Number(predId));
  if (!record) return;

  window._currentModalStrategy = record.strategy || 'A';
  window._currentSimResult = null;

  document.getElementById('r-pred-id').value = predId;
  document.getElementById('r-ticker').value = record.ticker;
  document.getElementById('r-actual-date').value = record.earnings_actual_date || record.earnings_date;
  document.getElementById('r-result-type').value = record.earnings_result_type || '通期上方修正';

  document.getElementById('r-post-open').value = record.post_open_price || '';
  document.getElementById('r-week-high').value = record.week_high_price || '';
  document.getElementById('r-week-low').value = record.week_low_price || '';
  document.getElementById('r-week-close').value = record.week_close_price || '';
  document.getElementById('r-review-notes').value = record.review_notes || '';
  document.getElementById('result-fetch-status').innerHTML = '';

  const stratBadge = record.strategy ? `【戦略${record.strategy}】` : '';
  const summary = `
    <strong>[${record.ticker}] ${record.name}</strong> ${stratBadge}
    （決算予定日: <strong>${record.earnings_date}</strong> / パターン: ${record.technical_pattern}）<br>
    事前想定: エントリー <strong>${record.current_price}円</strong> ➔ 目標 <strong>${record.target_price}円</strong> (+${record.expected_return_pct}%) / 損切り <strong>${record.stop_loss}円</strong>
  `;
  document.getElementById('modal-stock-summary').innerHTML = summary;
  document.getElementById('result-modal').classList.add('active');
}

function closeResultModal() {
  document.getElementById('result-modal').classList.remove('active');
  window._currentSimResult = null;
}

async function handleResultSubmit(e) {
  e.preventDefault();

  const predId = parseInt(document.getElementById('r-pred-id').value);
  const sim = window._currentSimResult || {};

  const payload = {
    prediction_id: predId,
    earnings_actual_date: document.getElementById('r-actual-date').value,
    earnings_result_type: document.getElementById('r-result-type').value,
    post_open_price: parseFloat(document.getElementById('r-post-open').value),
    week_high_price: parseFloat(document.getElementById('r-week-high').value),
    week_low_price: parseFloat(document.getElementById('r-week-low').value),
    week_close_price: parseFloat(document.getElementById('r-week-close').value),
    review_notes: document.getElementById('r-review-notes').value,
    strategy: sim.strategy || window._currentModalStrategy || 'A',
    entry_date: sim.entry_date || null,
    entry_price: sim.entry_price || null,
    exit_date: sim.exit_date || null,
    exit_price: sim.exit_price || null,
    exit_reason: sim.exit_reason || null
  };

  if (isStaticMode) {
    const stored = getStoredStaticRecords();
    const idx = stored.findIndex(r => Number(r.pred_id) === predId);
    if (idx >= 0) {
      const rec = stored[idx];
      const baseEntry = payload.entry_price || Number(rec.current_price);
      const exitP = payload.exit_price || payload.week_close_price;
      const maxGainPct = baseEntry > 0 ? round2(((payload.week_high_price - baseEntry) / baseEntry) * 100) : 0;
      const actualRetPct = sim.actual_return_pct !== undefined
        ? sim.actual_return_pct
        : (baseEntry > 0 ? round2(((exitP - baseEntry) / baseEntry) * 100) : 0);
      const targetHit = payload.week_high_price >= Number(rec.target_price) ? 1 : 0;
      const stopHit = payload.week_low_price <= Number(rec.stop_loss) ? 1 : 0;

      let winLoss = sim.win_loss;
      if (!winLoss) {
        if (stopHit && !targetHit) winLoss = 'LOSS';
        else if (targetHit && !stopHit) winLoss = 'WIN';
        else if (actualRetPct >= 2.0) winLoss = 'WIN';
        else if (actualRetPct <= -2.0) winLoss = 'LOSS';
        else winLoss = 'DRAW';
      }

      stored[idx] = {
        ...rec,
        ...payload,
        status: 'completed',
        max_gain_pct: maxGainPct,
        actual_return_pct: actualRetPct,
        target_hit: targetHit,
        stop_hit: stopHit,
        win_loss: winLoss
      };
      saveStoredStaticRecords(stored);
      alert(`戦略検証結果を保存しました！\n判定: ${winLoss} (確定損益: ${actualRetPct >= 0 ? '+' : ''}${actualRetPct}% / 最大上昇: +${maxGainPct}%)`);
      closeResultModal();
      await loadData();
      loadAnalysis();
    }
    return;
  }

  try {
    const res = await fetch('/api/results', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (data.success) {
      alert(`戦略検証結果を保存しました！\n判定: ${data.result.win_loss} (実確定損益: ${data.result.actual_return_pct >= 0 ? '+' : ''}${data.result.actual_return_pct}% / 最大上昇: +${data.result.max_gain_pct}%)`);
      closeResultModal();
      loadData();
      loadAnalysis();
    }
  } catch (err) {
    alert('保存エラー: ' + err);
  }
}

async function handleDelete(predId) {
  if (!confirm('この予測および結果データを削除しますか？')) return;

  if (isStaticMode) {
    const stored = getStoredStaticRecords();
    const target = stored.find(r => Number(r.pred_id) === Number(predId));
    if (target) {
      const delSet = getDeletedKeysSet();
      delSet.add(makeRecordKey(target));
      saveDeletedKeysSet(delSet);
    }
    const next = stored.filter(r => Number(r.pred_id) !== Number(predId));
    saveStoredStaticRecords(next);
    await loadData();
    loadAnalysis();
    return;
  }

  try {
    const res = await fetch(`/api/predictions/${predId}`, { method: 'DELETE' });
    const data = await res.json();
    if (data.success) {
      loadData();
      loadAnalysis();
    }
  } catch (err) {
    alert('削除エラー: ' + err);
  }
}

async function loadAnalysis() {
  const season = document.getElementById('season-selector').value;

  if (isStaticMode) {
    renderAnalysis(generateSeasonAnalysisClient(season));
    return;
  }

  const url = season ? `/api/analysis?season_id=${encodeURIComponent(season)}` : '/api/analysis';
  try {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    renderAnalysis(data);
  } catch (_) {
    renderAnalysis(generateSeasonAnalysisClient(season));
  }
}

function renderAnalysis(data) {
  const patTbody = document.getElementById('patterns-tbody');
  patTbody.innerHTML = '';
  if (data.pattern_ranking && data.pattern_ranking.length > 0) {
    data.pattern_ranking.forEach((p, idx) => {
      const tr = document.createElement('tr');
      tr.innerHTML = `
        <td><strong>#${idx + 1}</strong></td>
        <td>${p.pattern}</td>
        <td>${p.sample_count}件</td>
        <td><strong class="text-success">${p.win_rate}%</strong> (${p.wins}勝)</td>
        <td><strong class="text-cyan">+${p.avg_max_gain}%</strong></td>
        <td>${p.avg_return >= 0 ? '+' : ''}${p.avg_return}%</td>
      `;
      patTbody.appendChild(tr);
    });
  } else {
    patTbody.innerHTML = `<tr><td colspan="6" style="text-align:center; padding:20px; color:var(--text-dim);">実トレード検証データが蓄積されると、パターン別の実績勝率ランキングが自動集計されます。</td></tr>`;
  }

  const progTbody = document.getElementById('progress-tbody');
  progTbody.innerHTML = '';
  if (data.progress_summary && data.progress_summary.length > 0) {
    data.progress_summary.forEach(p => {
      const tr = document.createElement('tr');
      tr.innerHTML = `
        <td><strong>${p.bucket}</strong></td>
        <td>${p.count}件</td>
        <td><strong class="text-success">${p.win_rate}%</strong></td>
        <td>${p.avg_return >= 0 ? '+' : ''}${p.avg_return}%</td>
      `;
      progTbody.appendChild(tr);
    });
  }

  const insightsUl = document.getElementById('insights-ul');
  insightsUl.innerHTML = '';
  if (data.actionable_insights && data.actionable_insights.length > 0) {
    data.actionable_insights.forEach(txt => {
      const li = document.createElement('li');
      li.textContent = txt;
      insightsUl.appendChild(li);
    });
  } else {
    insightsUl.innerHTML = `<li>トレード結果を記録していくと、次の決算シーズンで勝率を最大化するアドバイスが自動生成されます。</li>`;
  }

  const reviewsDiv = document.getElementById('reviews-div');
  reviewsDiv.innerHTML = '';
  if (data.loss_reviews && data.loss_reviews.length > 0) {
    data.loss_reviews.forEach(lr => {
      const div = document.createElement('div');
      div.className = 'review-item';
      div.innerHTML = `
        <div class="review-title">[${lr.ticker}] ${lr.name}</div>
        <div class="review-desc">${lr.notes}</div>
      `;
      reviewsDiv.appendChild(div);
    });
  } else {
    reviewsDiv.innerHTML = `<p style="color:var(--text-dim); font-size:12px;">損切り・敗戦記録はありません。</p>`;
  }
}

async function showMarkdownReport() {
  const season = document.getElementById('season-selector').value;

  if (isStaticMode) {
    document.getElementById('markdown-content').value = generateMarkdownReportClient(season);
    document.getElementById('markdown-modal').classList.add('active');
    return;
  }

  const url = season ? `/api/report/markdown?season_id=${encodeURIComponent(season)}` : '/api/report/markdown';
  try {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const md = await res.text();
    document.getElementById('markdown-content').value = md;
    document.getElementById('markdown-modal').classList.add('active');
  } catch (_) {
    document.getElementById('markdown-content').value = generateMarkdownReportClient(season);
    document.getElementById('markdown-modal').classList.add('active');
  }
}

function closeMarkdownModal() {
  document.getElementById('markdown-modal').classList.remove('active');
}

async function copyMarkdown() {
  const content = document.getElementById('markdown-content');
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(content.value);
    } else {
      content.select();
      document.execCommand('copy');
    }
    alert('Markdownレポートをクリップボードにコピーしました！');
  } catch (_) {
    content.select();
    document.execCommand('copy');
    alert('Markdownレポートをクリップボードにコピーしました！');
  }
}

function round1(val) { return Math.round(val * 10) / 10; }
function round2(val) { return Math.round(val * 100) / 100; }

// ================================================================
// 💼 ポジションサイザー（資金管理＆ロット算出）制御
// ================================================================
let currentTab2Leverage = 1.0;
let currentModalLeverage = 1.0;
let currentModalOpp = null;

function calculateTab2Position() {
  const capital = parseFloat(document.getElementById('pos-capital')?.value || 1000000);
  const riskPct = parseFloat(document.getElementById('pos-risk-pct')?.value || 2.0);
  const curPrice = parseFloat(document.getElementById('p-current-price')?.value || 0);
  const targetPrice = parseFloat(document.getElementById('p-target-price')?.value || 0);
  const stopLoss = parseFloat(document.getElementById('p-stop-loss')?.value || 0);

  if (!curPrice || curPrice <= 0 || !stopLoss || stopLoss <= 0) {
    return;
  }

  const maxLoss = capital * (riskPct / 100);
  const stopWidth = Math.abs(curPrice - stopLoss) || (curPrice * 0.05);
  let shares = Math.floor((maxLoss / stopWidth) / 100) * 100;
  let isOddLot = false;
  if (shares === 0) {
    shares = Math.max(1, Math.floor(maxLoss / stopWidth));
    isOddLot = true;
  }

  const totalCost = Math.round(shares * curPrice);
  const reqMargin = Math.round(totalCost / currentTab2Leverage);
  const actualLoss = Math.round(shares * stopWidth);
  const targetGain = targetPrice > 0 ? Math.round(shares * (targetPrice - curPrice)) : 0;
  const rr = stopWidth > 0 && targetPrice > curPrice ? round2((targetPrice - curPrice) / stopWidth) : 0;

  const elShares = document.getElementById('pos-res-shares');
  const elMargin = document.getElementById('pos-res-margin');
  const elLoss = document.getElementById('pos-res-loss');
  const elProfit = document.getElementById('pos-res-profit');
  const elRR = document.getElementById('pos-res-rr');

  if (elShares) elShares.textContent = `${shares.toLocaleString()} 株${isOddLot ? ' (単元未満株)' : ''}`;
  if (elMargin) elMargin.textContent = `${reqMargin.toLocaleString()} 円 (総額: ${totalCost.toLocaleString()}円)`;
  if (elLoss) elLoss.textContent = `-${actualLoss.toLocaleString()} 円 (${round1(actualLoss / capital * 100)}%)`;
  if (elProfit) elProfit.textContent = `+${targetGain.toLocaleString()} 円 (${round1(targetGain / capital * 100)}%)`;
  if (elRR) elRR.textContent = `1 : ${rr}`;
}

function openPositionModalDirect(opp) {
  currentModalOpp = opp;
  const modal = document.getElementById('position-modal');
  if (!modal) return;

  const infoEl = document.getElementById('pos-modal-stock-info');
  if (infoEl) {
    infoEl.innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:center; background:rgba(255,255,255,0.03); padding:10px 14px; border-radius:6px; margin-bottom:14px; border:1px solid rgba(255,255,255,0.06); flex-wrap:wrap; gap:8px;">
        <div>
          <strong style="font-size:16px; color:var(--text-main);">[${opp.ticker}] ${opp.name}</strong>
          <span class="strat-badge strat-badge-${(opp.strategy || 'A').toLowerCase()}" style="margin-left:8px;">${opp.strategy_badge || opp.strategy_name || ''}</span>
        </div>
        <div style="font-size:13px;">
          現値: <strong style="color:var(--text-cyan); font-family:var(--font-mono);">${opp.current_price.toLocaleString()}円</strong> | 
          目標: <strong style="color:var(--accent-emerald); font-family:var(--font-mono);">${opp.target_price.toLocaleString()}円 (+${opp.expected_return_pct}%)</strong> | 
          損切り: <strong style="color:var(--accent-rose); font-family:var(--font-mono);">${opp.stop_loss.toLocaleString()}円</strong>
        </div>
      </div>
    `;
  }

  modal.classList.add('active');
  recalculateModalPosition();
}

function closePositionModal() {
  document.getElementById('position-modal')?.classList.remove('active');
}

function getTsePriceLimit(price) {
  if (price < 100) return 30;
  if (price < 200) return 50;
  if (price < 500) return 80;
  if (price < 700) return 100;
  if (price < 1000) return 150;
  if (price < 1500) return 300;
  if (price < 2000) return 400;
  if (price < 3000) return 500;
  if (price < 5000) return 700;
  if (price < 7000) return 1000;
  if (price < 10000) return 1500;
  if (price < 15000) return 3000;
  if (price < 20000) return 4000;
  if (price < 30000) return 5000;
  return 7000;
}

function recalculateModalPosition() {
  if (!currentModalOpp) return;
  const capital = parseFloat(document.getElementById('pos-m-capital')?.value || 1000000);
  const riskPct = parseFloat(document.getElementById('pos-m-risk')?.value || 2.0);
  const cur = currentModalOpp.current_price;
  const stop = currentModalOpp.stop_loss;
  const target = currentModalOpp.target_price;
  const strat = String(currentModalOpp.strategy || 'A').toUpperCase();

  const maxLoss = capital * (riskPct / 100);
  const stopWidth = Math.abs(cur - stop) || (cur * 0.05);
  let exactShares = maxLoss / stopWidth;
  let gapCapped = false;
  if (strat === 'B') {
    const tseLimit = getTsePriceLimit(cur);
    const maxGapShares = (capital * 0.03) / tseLimit;
    if (maxGapShares < exactShares) {
      exactShares = maxGapShares;
      gapCapped = true;
    }
  }
  let shares = Math.floor(exactShares / 100) * 100;
  let isOddLot = false;
  if (shares === 0) {
    shares = Math.max(1, Math.floor(exactShares));
    isOddLot = true;
  }

  const totalCost = Math.round(shares * cur);
  const reqMargin = Math.round(totalCost / currentModalLeverage);
  const actualLoss = Math.round(shares * stopWidth);
  const profit = Math.round(shares * (target - cur));
  const rr = stopWidth > 0 ? round2((target - cur) / stopWidth) : 0;
  const capRatio = round1((reqMargin / capital) * 100);

  const elShares = document.getElementById('pos-m-shares');
  const elMargin = document.getElementById('pos-m-margin');
  const elLoss = document.getElementById('pos-m-loss');
  const elProfit = document.getElementById('pos-m-profit');
  const elRR = document.getElementById('pos-m-rr');
  const elCapRatio = document.getElementById('pos-m-cap-ratio');

  const lotSuffix = `${isOddLot ? ' (単元未満株)' : ''}${gapCapped ? ' [S安3%上限適用]' : ''}`;
  if (elShares) elShares.textContent = `${shares.toLocaleString()} 株${lotSuffix}`;
  if (elMargin) elMargin.textContent = `${reqMargin.toLocaleString()} 円 (総額: ${totalCost.toLocaleString()}円)`;
  if (elLoss) elLoss.textContent = `-${actualLoss.toLocaleString()} 円 (資金の -${round1(actualLoss / capital * 100)}%)`;
  if (elProfit) elProfit.textContent = `+${profit.toLocaleString()} 円 (資金の +${round1(profit / capital * 100)}%)`;
  if (elRR) elRR.textContent = `1 : ${rr}`;
  if (elCapRatio) elCapRatio.textContent = `${capRatio} %`;
}

document.addEventListener('DOMContentLoaded', () => {
  ['pos-capital', 'pos-risk-pct', 'p-current-price', 'p-target-price', 'p-stop-loss'].forEach(id => {
    document.getElementById(id)?.addEventListener('input', calculateTab2Position);
  });

  document.querySelectorAll('.btn-lev').forEach(btn => {
    btn.addEventListener('click', (e) => {
      document.querySelectorAll('.btn-lev').forEach(b => b.classList.remove('active'));
      e.target.classList.add('active');
      currentTab2Leverage = parseFloat(e.target.dataset.lev || 1.0);
      calculateTab2Position();
    });
  });

  document.querySelectorAll('.btn-lev-m').forEach(btn => {
    btn.addEventListener('click', (e) => {
      document.querySelectorAll('.btn-lev-m').forEach(b => b.classList.remove('active'));
      e.target.classList.add('active');
      currentModalLeverage = parseFloat(e.target.dataset.lev || 1.0);
      recalculateModalPosition();
    });
  });

  ['pos-m-capital', 'pos-m-risk'].forEach(id => {
    document.getElementById(id)?.addEventListener('input', recalculateModalPosition);
  });

  initNetCashControls();
});

// ================================================================
// 💰 東証全銘柄「実質ネットキャッシュ株（現金≧時価総額）」タブ制御
// ================================================================
let netCashPayload = null;
let netCashLoaded = false;
let currentNcFilter = 'all';

function escapeHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function initNetCashControls() {
  document.querySelectorAll('#nc-filter-chips .filter-chip').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('#nc-filter-chips .filter-chip').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      currentNcFilter = btn.dataset.ncFilter || 'all';
      renderNetCashTable();
    });
  });

  document.getElementById('nc-search-input')?.addEventListener('input', renderNetCashTable);
  document.getElementById('nc-sector-select')?.addEventListener('change', renderNetCashTable);
  document.getElementById('nc-sort-select')?.addEventListener('change', renderNetCashTable);
  document.getElementById('btn-nc-export-csv')?.addEventListener('click', exportNetCashCsvClient);
}

async function loadNetCashData() {
  try {
    const res = await fetch(`./data/net_cash_stocks.json?t=${Date.now()}`, { cache: 'no-store' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    netCashPayload = await res.json();
    netCashLoaded = true;
    populateNetCashSummaryAndFilters();
    renderNetCashTable();
  } catch (err) {
    console.warn('Net cash data load skipped or pending:', err);
    const tbody = document.getElementById('net-cash-tbody');
    if (tbody) {
      tbody.innerHTML = `<tr><td colspan="11" style="text-align:center; padding:30px; color:var(--text-dim);">実質ネットキャッシュ株データ (data/net_cash_stocks.json) がまだ生成されていません。<code>実質ネットキャッシュ株スキャン.bat</code> を実行してください。</td></tr>`;
    }
  }
}

function populateNetCashSummaryAndFilters() {
  if (!netCashPayload) return;
  const s = netCashPayload.summary || {};
  const stocks = netCashPayload.stocks || [];

  const badge = document.getElementById('badge-netcash');
  if (badge) badge.textContent = stocks.length;

  const upd = document.getElementById('nc-updated-label');
  if (upd && s.updated_at) upd.textContent = `(最終全件スキャン: ${s.updated_at})`;

  const elScanned = document.getElementById('nc-kpi-scanned');
  const elMatched = document.getElementById('nc-kpi-matched');
  const elProf = document.getElementById('nc-kpi-profitable');
  const elDebtFree = document.getElementById('nc-kpi-debtfree');
  const elPbr = document.getElementById('nc-kpi-pbr');

  if (elScanned) elScanned.textContent = `${(s.valid_evaluated_count || 0).toLocaleString()} 社`;
  if (elMatched) elMatched.textContent = `${stocks.length.toLocaleString()} 社`;
  if (elProf) elProf.textContent = `${(s.pure_and_profitable_count || s.profitable_matched_count || 0).toLocaleString()} 社`;
  if (elDebtFree) elDebtFree.textContent = `${(s.debt_free_matched_count || 0).toLocaleString()} 社`;
  if (elPbr) elPbr.textContent = s.median_pbr !== null && s.median_pbr !== undefined ? `${s.median_pbr} 倍` : '--';

  const secSelect = document.getElementById('nc-sector-select');
  if (secSelect) {
    const prevVal = secSelect.value;
    const secCounts = {};
    stocks.forEach(r => {
      const sec = r.sector || 'その他';
      secCounts[sec] = (secCounts[sec] || 0) + 1;
    });
    const sortedSecs = Object.entries(secCounts).sort((a, b) => b[1] - a[1]);
    secSelect.innerHTML = `<option value="">すべての業種 (${stocks.length}社)</option>` +
      sortedSecs.map(([sec, cnt]) => `<option value="${escapeHtml(sec)}">${escapeHtml(sec)} (${cnt}社)</option>`).join('');
    secSelect.value = prevVal;
  }
}

function getFilteredAndSortedNetCashStocks() {
  const stocks = Array.isArray(netCashPayload?.stocks) ? [...netCashPayload.stocks] : [];
  const q = (document.getElementById('nc-search-input')?.value || '').trim().toLowerCase();
  const sec = document.getElementById('nc-sector-select')?.value || '';
  const sortMode = document.getElementById('nc-sort-select')?.value || 'ratio_desc';

  const filtered = stocks.filter(r => {
    if (currentNcFilter === 'pure' && (!r.is_pure_net_cash || !r.is_profitable)) return false;
    if (currentNcFilter === 'profitable' && !r.is_profitable) return false;
    if (currentNcFilter === 'super15' && (r.net_cash_ratio || 0) < 1.5) return false;
    if (currentNcFilter === 'debtfree' && !r.is_debt_free) return false;
    if (currentNcFilter === 'highdiv' && (r.dividend_yield_pct || 0) < 3.0) return false;
    if (currentNcFilter === 'lowpbr' && (r.pbr === null || r.pbr === undefined || r.pbr >= 0.5)) return false;

    if (sec && r.sector !== sec) return false;
    if (q) {
      const hay = `${r.code} ${r.name} ${r.sector} ${r.market}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  filtered.sort((a, b) => {
    if (sortMode === 'excess_desc') return (b.excess_cash_oku || 0) - (a.excess_cash_oku || 0);
    if (sortMode === 'pbr_asc') return (a.pbr ?? 999) - (b.pbr ?? 999);
    if (sortMode === 'div_desc') return (b.dividend_yield_pct || 0) - (a.dividend_yield_pct || 0);
    if (sortMode === 'mcap_asc') return (a.market_cap_oku || 0) - (b.market_cap_oku || 0);
    if (sortMode === 'mcap_desc') return (b.market_cap_oku || 0) - (a.market_cap_oku || 0);
    return (b.net_cash_ratio || 0) - (a.net_cash_ratio || 0);
  });

  return filtered;
}

function renderNetCashTable() {
  const tbody = document.getElementById('net-cash-tbody');
  if (!tbody) return;

  const list = getFilteredAndSortedNetCashStocks();
  const countSpan = document.getElementById('nc-showing-count');
  if (countSpan && netCashPayload?.stocks) {
    countSpan.textContent = `表示中: ${list.length} / 全 ${netCashPayload.stocks.length} 社`;
  }

  if (list.length === 0) {
    tbody.innerHTML = `<tr><td colspan="11" style="text-align:center; padding:30px; color:var(--text-dim);">条件に一致する実質ネットキャッシュ銘柄はありません。フィルタを変更してください。</td></tr>`;
    return;
  }

  tbody.innerHTML = list.map((r, idx) => {
    const isSuper = (r.net_cash_ratio || 0) >= 1.5;
    const barPct = Math.min(100, Math.round(((r.net_cash_ratio || 1) / 2.5) * 100));
    const debtText = r.is_debt_free
      ? `<span style="color:var(--accent-emerald); font-weight:600;">無借金 (0億)</span>`
      : `負債 ${r.total_debt_oku.toLocaleString()}億`;
    const pbrStr = r.pbr !== null && r.pbr !== undefined ? `${r.pbr.toFixed(2)}倍` : '--';
    const divStr = r.dividend_yield_pct ? `${r.dividend_yield_pct.toFixed(2)}%` : '0.00%';
    const opStr = r.operating_margins_pct !== null && r.operating_margins_pct !== undefined
      ? `${r.operating_margins_pct >= 0 ? '+' : ''}${r.operating_margins_pct.toFixed(1)}%`
      : '--';
    const profBadge = r.is_profitable
      ? `<span class="nc-prof-tag nc-prof-ok">黒字</span>`
      : `<span class="nc-prof-tag nc-prof-warn">赤字注意</span>`;
    const pureNote = r.is_pure_net_cash === false
      ? `<span style="display:inline-block; margin-top:3px; font-size:10px; color:var(--accent-amber);" title="決済代行の預り金・前受金等により負債合計が大きい可能性があります">⚠️預り金/総負債確認</span>`
      : `<span style="display:inline-block; margin-top:3px; font-size:10px; color:var(--accent-emerald);">💎純資産裏付済</span>`;

    return `
      <tr>
        <td style="font-family:var(--font-mono); color:var(--text-dim);">#${idx + 1}</td>
        <td class="stock-clickable-cell" onclick="openChartModal('${escapeHtml(r.code)}')" title="クリックして6ヶ月日足チャート＆テクニカル指標を表示">
          <strong class="stock-jump-link">${escapeHtml(r.code)} 📈</strong>
          <span class="stock-name-label">${escapeHtml(r.name)}</span>
        </td>
        <td>
          <span style="font-size:11px; color:var(--accent-cyan); font-weight:600;">${escapeHtml(r.market)}</span><br>
          <span style="font-size:12px; color:var(--text-muted);">${escapeHtml(r.sector)}</span>
        </td>
        <td style="font-family:var(--font-mono); font-weight:600;">${r.current_price ? `${r.current_price.toLocaleString()}円` : '--'}</td>
        <td style="font-family:var(--font-mono);"><strong>${r.market_cap_oku.toLocaleString()}</strong> 億円</td>
        <td style="font-family:var(--font-mono); font-size:12px;">
          現預金 <strong>${r.total_cash_oku.toLocaleString()}</strong>億<br>
          <span style="color:var(--text-dim);">${debtText}</span>
        </td>
        <td style="font-family:var(--font-mono);">
          <strong style="color:var(--accent-emerald); font-size:14px;">${r.net_cash_oku.toLocaleString()} 億円</strong><br>
          <span style="font-size:11px; color:var(--text-cyan);">(時価総額+${r.excess_cash_oku.toLocaleString()}億超過)</span>
        </td>
        <td>
          <span class="nc-ratio-badge ${isSuper ? 'nc-super' : ''}">${r.net_cash_ratio.toFixed(2)} 倍</span>
          <div class="nc-bar-track"><div class="nc-bar-fill" style="width:${barPct}%;"></div></div>
        </td>
        <td style="font-family:var(--font-mono); font-size:12px;">
          PBR: <strong>${pbrStr}</strong><br>
          配当: <strong style="color:${r.dividend_yield_pct >= 3.0 ? 'var(--accent-amber)' : 'var(--text-main)'};">${divStr}</strong>
        </td>
        <td style="font-family:var(--font-mono); font-size:12px;">
          ${profBadge} <span style="color:var(--text-muted);">営利${opStr}</span><br>
          ${pureNote}
        </td>
        <td>
          <div class="row-action-btns">
            <button class="btn btn-secondary btn-sm" onclick="openChartModal('${escapeHtml(r.code)}')">📈 チャート</button>
            <button class="btn btn-primary btn-sm" onclick="selectStockForPrediction('${escapeHtml(r.code)}')">🎯 分析へ</button>
          </div>
        </td>
      </tr>
    `;
  }).join('');
}

function exportNetCashCsvClient() {
  const list = getFilteredAndSortedNetCashStocks();
  if (list.length === 0) {
    alert('出力対象の銘柄がありません。');
    return;
  }
  const headers = [
    '順位', 'コード', '銘柄名', '市場', '業種', '現在株価(円)',
    '時価総額(億円)', '現預金等(億円)', '有利子負債(億円)',
    '実質ネットキャッシュ(億円)', '超過キャッシュ(億円)', 'NC倍率(倍)',
    '無借金', '損益状態', 'PBR(倍)', 'PER(倍)', '配当利回り(%)', '営業利益率(%)'
  ];
  const csvRows = [headers.join(',')];
  list.forEach((r, i) => {
    const vals = [
      i + 1,
      r.code,
      `"${String(r.name || '').replace(/"/g, '""')}"`,
      r.market,
      `"${String(r.sector || '').replace(/"/g, '""')}"`,
      r.current_price ?? '',
      r.market_cap_oku,
      r.total_cash_oku,
      r.total_debt_oku,
      r.net_cash_oku,
      r.excess_cash_oku,
      r.net_cash_ratio,
      r.is_debt_free ? '無借金' : '',
      r.is_profitable ? '黒字' : '赤字注意',
      r.pbr ?? '',
      r.per ?? '',
      r.dividend_yield_pct ?? 0,
      r.operating_margins_pct ?? ''
    ];
    csvRows.push(vals.join(','));
  });

  const bom = '\uFEFF';
  const blob = new Blob([bom + csvRows.join('\r\n')], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  const today = new Date().toISOString().slice(0, 10).replace(/-/g, '');
  a.href = url;
  a.download = `実質ネットキャッシュ株一覧_${today}.csv`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}
