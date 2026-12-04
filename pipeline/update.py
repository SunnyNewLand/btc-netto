"""BTC Netto - data updater.

Scarica i dati, ricalcola il modello "Bitcoin al netto del rumore" e scrive docs/data.js.
Pensato per girare ogni giorno su GitHub Actions (vedi .github/workflows/update.yml),
ma funziona anche in locale:  python pipeline/update.py

Fonti: FRED (BTC, S&P 500, dollaro, rendimenti reali), Yahoo Finance (oro),
CFTC (future Bitcoin CME), Farside (flussi ETF), BGeometrics (realized price),
Hyperliquid (funding live), DefiLlama (stablecoin).
"""
import io, json, os, re, sys, time, datetime as dt
import numpy as np
import pandas as pd
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
DOCS = os.path.join(ROOT, "docs")
PIPE = os.path.join(ROOT, "pipeline")
UA = {"User-Agent": "BTC-Netto/1.0 (dashboard personale; github actions)"}
WARN = []


def log(*a):
    print("[update]", *a, flush=True)


def warn(code, detail=""):
    WARN.append({"code": code, "detail": str(detail)})
    log("WARNING:", code, detail)


def get(url, **kw):
    kw.setdefault("timeout", 60)
    kw.setdefault("headers", UA)
    for i in range(3):
        try:
            r = requests.get(url, **kw)
            if r.status_code == 200:
                return r
            log(url, "HTTP", r.status_code)
        except Exception as e:  # rete instabile: riprova
            log(url, "errore", e)
        time.sleep(3 * (i + 1))
    return None


# ---------------------------------------------------------------- fonti dati
def fred(series_id):
    r = get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}")
    if r is None:
        raise RuntimeError(f"FRED {series_id} non raggiungibile")
    s = pd.read_csv(io.StringIO(r.text), na_values=".", parse_dates=[0], index_col=0).iloc[:, 0].dropna()
    return s.astype(float)


def btc_daily():
    # La serie Coinbase su FRED è etichettata con un giorno di anticipo rispetto
    # alla chiusura reale (verificato su date note): la riallineiamo.
    s = fred("CBBTCUSD")
    s.index = s.index + pd.Timedelta(days=1)
    return s


def gold_daily():
    path = os.path.join(DATA, "gold.csv")
    cached = pd.read_csv(path, parse_dates=[0], index_col=0).iloc[:, 0] if os.path.exists(path) else pd.Series(dtype=float)
    try:
        import yfinance as yf
        df = yf.download("GC=F", start="2016-12-01", progress=False, auto_adjust=False)
        close = df["Close"]
        if isinstance(close, pd.DataFrame):
            close = close.iloc[:, 0]
        close = close.dropna()
        if len(close) > 1000:
            close.index = pd.to_datetime(close.index).tz_localize(None)
            close.name = "GOLD"
            close.to_frame().to_csv(path, index_label="date")
            return close
        warn("gold_cached", "incomplete data")
    except Exception as e:
        warn("gold_cached", e)
    return cached


def cftc_btc():
    url = ("https://publicreporting.cftc.gov/resource/gpe5-46if.json?cftc_contract_market_code=133741"
           "&$limit=5000&$order=report_date_as_yyyy_mm_dd%20ASC")
    r = get(url)
    path = os.path.join(DATA, "cftc_btc.csv")
    if r is not None:
        df = pd.DataFrame(r.json())
        df = df[["report_date_as_yyyy_mm_dd", "open_interest_all", "lev_money_positions_long", "lev_money_positions_short"]]
        df.to_csv(path, index=False)
    elif os.path.exists(path):
        warn("cftc_cached")
        df = pd.read_csv(path)
    else:
        raise RuntimeError("CFTC non disponibile")
    df["date"] = pd.to_datetime(df.report_date_as_yyyy_mm_dd) + pd.Timedelta(days=3)  # pubblicato il venerdì
    for k in ["open_interest_all", "lev_money_positions_long", "lev_money_positions_short"]:
        df[k] = df[k].astype(float)
    return df.set_index("date").sort_index()


def _parse_farside_markdown(md):
    rows = []
    for line in md.splitlines():
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        if len(c) > 5 and re.match(r"\d{2} \w{3} \d{4}", c[0]):
            t = c[-1].replace(",", "")
            v = -float(t[1:-1]) if t.startswith("(") else (0.0 if t in ("-", "") else float(t))
            rows.append((pd.Timestamp(c[0]), v))
    return pd.Series(dict(rows)).sort_index()


def _parse_farside_html(html):
    tables = pd.read_html(io.StringIO(html))
    for t in tables:
        first = t.columns[0] if not isinstance(t.columns, pd.MultiIndex) else t.columns[0][0]
        if "Date" in str(first) or t.shape[1] > 8:
            rows = []
            for _, row in t.iterrows():
                d = str(row.iloc[0])
                if re.match(r"\d{2} \w{3} \d{4}", d):
                    v = str(row.iloc[-1]).replace(",", "")
                    v = -float(v[1:-1]) if v.startswith("(") else (0.0 if v in ("-", "nan", "") else float(v))
                    rows.append((pd.Timestamp(d), v))
            if rows:
                return pd.Series(dict(rows)).sort_index()
    return pd.Series(dtype=float)


def etf_flows():
    path = os.path.join(DATA, "etf_flows.csv")
    cached = pd.read_csv(path, index_col=0, parse_dates=True).iloc[:, 0]
    url = "https://farside.co.uk/bitcoin-etf-flow-all-data/"
    fresh = pd.Series(dtype=float)
    r = get(url)
    if r is not None:
        try:
            fresh = _parse_farside_html(r.text)
        except Exception as e:
            log("parsing Farside HTML fallito", e)
    key = os.environ.get("FIRECRAWL_API_KEY")
    if fresh.empty and key:
        try:
            rr = requests.post("https://api.firecrawl.dev/v1/scrape", timeout=120,
                               headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                               json={"url": url, "formats": ["markdown"], "onlyMainContent": True})
            fresh = _parse_farside_markdown(rr.json()["data"]["markdown"])
        except Exception as e:
            log("Firecrawl fallito", e)
    if fresh.empty:
        warn("etf_stale")
        return cached, False
    merged = pd.concat([cached[~cached.index.isin(fresh.index)], fresh]).sort_index()
    merged.name = "flow_musd"
    merged.to_csv(path, header=True)
    return merged, True


def realized_price():
    path = os.path.join(DATA, "realized_price.csv")
    cached = pd.read_csv(path, parse_dates=[0], index_col=0).iloc[:, 0]
    r = get("https://bitcoin-data.com/v1/realized-price")
    if r is not None:
        try:
            fresh = pd.Series({pd.Timestamp(x["d"]): float(x["realizedPrice"]) for x in r.json()})
            cached = pd.concat([cached[~cached.index.isin(fresh.index)], fresh]).sort_index()
            cached.name = "realized_price"
            cached.to_csv(path, index_label="date", header=True)
        except Exception as e:
            warn("rp_cached", e)
    else:
        warn("rp_cached")
    return cached


def live_derivatives():
    try:
        r = requests.post("https://api.hyperliquid.xyz/info", json={"type": "metaAndAssetCtxs"}, timeout=30)
        meta, ctx = r.json()
        i = [u["name"] for u in meta["universe"]].index("BTC")
        f = float(ctx[i]["funding"])
        return {"funding_annual_pct": round(f * 24 * 365 * 100, 1), "open_interest_btc": round(float(ctx[i]["openInterest"]))}
    except Exception as e:
        warn("funding_missing", e)
        return None


def fear_greed():
    r = get("https://api.alternative.me/fng/?limit=31&format=json")
    if r is None:
        return None
    try:
        d = r.json()["data"]
        return {"value": int(d[0]["value"]), "value_30d_ago": int(d[-1]["value"]),
                "date": pd.Timestamp(int(d[0]["timestamp"]), unit="s").strftime("%Y-%m-%d")}
    except Exception:
        return None


def stablecoins():
    r = get("https://stablecoins.llama.fi/stablecoincharts/all")
    if r is None:
        return None
    s = pd.Series({pd.Timestamp(int(x["date"]), unit="s"): x["totalCirculatingUSD"].get("peggedUSD", 0) for x in r.json()})
    return {"total_bn": round(s.iloc[-1] / 1e9, 1), "change_30d_pct": round((s.iloc[-1] / s.iloc[-31] - 1) * 100, 2)}


# ---------------------------------------------------------------- modello
def weekly(s):
    return s.sort_index().resample("W-FRI").last()


def build_model(btc, spx, gold, dxy, ry, cftc, flows, rp):
    P = pd.DataFrame({"BTC": weekly(btc), "SPX": weekly(spx), "GOLD": weekly(gold), "DXY": weekly(dxy), "RY": weekly(ry)}).ffill()
    P["OI"] = weekly(cftc.open_interest_all * 5)  # contratti CME da 5 BTC
    P["LEVNET"] = weekly((cftc.lev_money_positions_long - cftc.lev_money_positions_short) / cftc.open_interest_all)
    P["ETF"] = flows.resample("W-FRI").sum() / 1000
    P["RP"] = weekly(rp)
    P = P.loc["2017-06-01":]
    X = pd.DataFrame(index=P.index)
    X["btc"] = np.log(P.BTC).diff()
    X["spx"] = np.log(P.SPX).diff()
    X["gold"] = np.log(P.GOLD).diff()
    X["oi"] = np.log(P.OI).diff()
    X["levnet"] = P.LEVNET.diff()
    X["etf"] = P.ETF.where(P.index >= "2024-01-12").fillna(0)
    # l'ultima settimana può essere incompleta per CFTC: usiamo i fattori disponibili
    X[["oi", "levnet"]] = X[["oi", "levnet"]].fillna(0)
    X[["spx", "gold"]] = X[["spx", "gold"]].fillna(0)
    cols = ["spx", "gold", "oi", "levnet", "etf"]
    D = X.loc["2018-01-01":, ["btc"] + cols].dropna()
    WIN = 104
    rec = []
    for i in range(WIN, len(D)):
        tr = D.iloc[i - WIN:i]
        use = [c for c in cols if tr[c].std() > 0]
        Z = np.c_[np.ones(len(tr)), tr[use].values]
        b = dict(zip(use, np.linalg.lstsq(Z, tr.btc.values, rcond=None)[0][1:]))
        t = D.iloc[i]
        rec.append((D.index[i], t.btc, b.get("spx", 0) * t.spx + b.get("gold", 0) * t.gold,
                    b.get("oi", 0) * t.oi + b.get("levnet", 0) * t.levnet, b.get("etf", 0) * t.etf))
    C = pd.DataFrame(rec, columns=["date", "btc", "macro", "leva", "etf"]).set_index("date")
    C["noise"] = C.macro + C.leva
    C["price"] = P.BTC.reindex(C.index)
    C["rp"] = P.RP.reindex(C.index)
    # varianza spiegata dal 2024
    c24 = C.loc["2024-01-12":]
    expl = 1 - (c24.btc - c24.noise - c24.etf).var() / c24.btc.var()
    return P, X, C, float(expl)


def climate(P):
    """Dollaro e rendimenti reali sugli ultimi 13 settimane e cosa è successo dopo in passato."""
    W = P[["BTC", "DXY", "RY"]].dropna().loc["2018":]
    d13 = np.log(W.DXY).diff(13) * 100
    r13 = (W.RY.diff(13)) * 100  # punti base
    fwd = (np.log(W.BTC).shift(-13) - np.log(W.BTC)) * 100

    def cond(sig, hi, lo):
        out = {}
        for lab, m in (("su", sig > hi), ("giu", sig < lo), ("neutro", (sig <= hi) & (sig >= lo))):
            x = fwd[m].dropna()
            out[lab] = {"n": int(len(x)), "btc_next13w_avg_pct": round(float(np.expm1(x / 100).mean() * 100), 1),
                        "btc_next13w_up_pct": round(float((x > 0).mean() * 100))}
        return out

    now_d, now_r = float(d13.iloc[-1]), float(r13.iloc[-1])
    hist_d, hist_r = cond(d13, 2, -2), cond(r13, 25, -25)
    sd = "su" if now_d > 2 else ("giu" if now_d < -2 else "neutro")
    sr = "su" if now_r > 25 else ("giu" if now_r < -25 else "neutro")
    score = (-1 if sd == "su" else 1 if sd == "giu" else 0) + (-1 if sr == "su" else 1 if sr == "giu" else 0)
    return {"dxy_13w_pct": round(now_d, 1), "real_yield_13w_bp": round(now_r), "dxy_state": sd, "ry_state": sr,
            "dxy_hist": hist_d, "ry_hist": hist_r, "score": score,
            }


def event_stats(btc):
    hist = json.load(open(os.path.join(PIPE, "event_dates_history.json")))

    def last_fri(y, m):
        e = pd.Timestamp(y, m, 1) + pd.offsets.MonthEnd(0)
        return e - pd.Timedelta(days=(e.weekday() - 4) % 7)

    today = pd.Timestamp.today().normalize()
    hist["OPTQ"] = [last_fri(y, m).strftime("%Y-%m-%d") for y in range(2019, today.year + 1) for m in (3, 6, 9, 12) if last_fri(y, m) < today]
    hist["OPTM"] = [last_fri(y, m).strftime("%Y-%m-%d") for y in range(2019, today.year + 1) for m in range(1, 13) if m not in (3, 6, 9, 12) and last_fri(y, m) < today]
    r = np.log(btc).diff().dropna()
    absr = r.abs()
    base = absr.rolling(60).median().shift(1)
    names = {"FOMC": "Decisione tassi Fed (FOMC)", "CPI": "Inflazione USA (CPI)", "NFP": "Dati lavoro USA (payrolls)",
             "PCE": "Inflazione PCE", "OPTQ": "Scadenza trimestrale opzioni BTC", "OPTM": "Scadenza mensile opzioni BTC"}
    out = {}
    for k, dates in hist.items():
        rows = []
        for ds in dates:
            t = pd.Timestamp(ds)
            if t not in r.index or t < pd.Timestamp("2022-01-01"):
                continue
            p_1 = btc.loc[:t - pd.Timedelta(days=1)].iloc[-1]
            p7 = btc.loc[:t + pd.Timedelta(days=6)].iloc[-1]
            rows.append((r.loc[t], absr.loc[t] / base.loc[t], np.log(p7 / p_1)))
        A = np.array(rows)
        out[k] = {"name": names[k], "n": int(len(A)),
                  "avg_abs_move_pct": round(float(np.expm1(np.abs(A[:, 0])).mean() * 100), 2),
                  "vol_ratio": round(float(np.median(A[:, 1])), 2),
                  "big_move_pct": round(float((A[:, 1] > 2).mean() * 100)),
                  "up_pct": round(float((A[:, 0] > 0).mean() * 100)),
                  "avg7_pct": round(float(np.expm1(A[:, 2]).mean() * 100), 2),
                  "avg_abs7_pct": round(float(np.expm1(np.abs(A[:, 2])).mean() * 100), 1)}
    rr = r.loc["2022":]
    out["_normal"] = {"avg_abs_daily_pct": round(float(np.expm1(rr.abs()).mean() * 100), 2),
                      "avg_abs7_pct": round(float(np.expm1(np.log(btc).diff(7).abs().loc["2022":]).mean() * 100), 1)}
    return out


def upcoming_events():
    ev = json.load(open(os.path.join(PIPE, "calendar_upcoming.json")))
    today = pd.Timestamp.today().normalize()

    def last_fri(y, m):
        e = pd.Timestamp(y, m, 1) + pd.offsets.MonthEnd(0)
        return e - pd.Timedelta(days=(e.weekday() - 4) % 7)

    for k in range(0, 9):
        y, m = (today.year + (today.month - 1 + k) // 12), ((today.month - 1 + k) % 12 + 1)
        d = last_fri(y, m)
        q = m in (3, 6, 9, 12)
        ev.append({"date": d.strftime("%Y-%m-%d"), "type": "OPTQ" if q else "OPTM", "source": "rule: last Friday of the month"})
    ev = [e for e in ev if pd.Timestamp(e["date"]) >= today]
    return sorted(ev, key=lambda e: e["date"])


# ---------------------------------------------------------------- main
def main():
    log("downloading data...")
    btc = btc_daily()
    spx, dxy, ry = fred("SP500"), fred("DTWEXBGS"), fred("DFII10")
    gold = gold_daily()
    cftc = cftc_btc()
    flows, flows_fresh = etf_flows()
    rp = realized_price()
    deriv = live_derivatives()
    stab = stablecoins()
    fng = fear_greed()

    log("recomputing the model...")
    P, X, C, expl = build_model(btc, spx, gold, dxy, ry, cftc, flows, rp)
    clim = climate(P)
    ev_stats = event_stats(btc)
    events = upcoming_events()

    last_price = float(btc.iloc[-1])
    rp_last = float(rp.iloc[-1])
    noise = {str(L): {"macro_pct": round(float(C.macro.iloc[-L:].sum() * 100), 1),
                      "leva_pct": round(float(C.leva.iloc[-L:].sum() * 100), 1),
                      "etf_pct": round(float(C.etf.iloc[-L:].sum() * 100), 1),
                      "btc_pct": round(float(C.btc.iloc[-L:].sum() * 100), 1),
                      "noise_log": float(C.noise.iloc[-L:].sum())} for L in (13, 26, 52)}
    f = flows.sort_index()
    flows_info = {"last_date": f.index[-1].strftime("%Y-%m-%d"), "fresh": flows_fresh,
                  "sum_5d_musd": round(float(f.iloc[-5:].sum())), "sum_20d_musd": round(float(f.iloc[-20:].sum())),
                  "monthly_bn": {k.strftime("%Y-%m"): round(float(v) / 1000, 2) for k, v in f.resample("ME").sum().iloc[-24:].items()}}
    # serie per i grafici
    W = C.loc["2020-01-01":]
    chart = {"dates": [d.strftime("%Y-%m-%d") for d in W.index], "price": [round(float(x)) for x in W.price],
             "rp": [None if pd.isna(x) else round(float(x)) for x in W.rp]}
    Wn = C.loc[C.index[-104]:]
    clean_price = [round(float(p * np.exp(-n))) for p, n in zip(Wn.price, Wn.noise.rolling(26, min_periods=1).sum())]
    chart_recent = {"dates": [d.strftime("%Y-%m-%d") for d in Wn.index], "price": [round(float(x)) for x in Wn.price],
                    "clean": clean_price, "rp": [None if pd.isna(x) else round(float(x)) for x in Wn.rp]}
    monthly = C[["macro", "leva", "etf", "btc"]].resample("ME").sum().iloc[-12:] * 100
    contrib = {"months": [d.strftime("%Y-%m") for d in monthly.index],
               **{k: [round(float(v), 1) for v in monthly[k]] for k in ["macro", "leva", "etf", "btc"]}}
    mvrv_hist = (P.BTC / P.RP).dropna()
    out = {
        "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "price_last_close": {"date": btc.index[-1].strftime("%Y-%m-%d"), "usd": round(last_price)},
        "model_week_end": C.index[-1].strftime("%Y-%m-%d"),
        "explained_since_2024_pct": round(expl * 100),
        "noise": noise,
        "realized_price": {"date": rp.index[-1].strftime("%Y-%m-%d"), "usd": round(rp_last),
                           "mvrv_min_2022": round(float(mvrv_hist.min()), 2), "mvrv_max": round(float(mvrv_hist.max()), 2)},
        "flows": flows_info,
        "climate": clim,
        "derivatives_live": deriv,
        "stablecoins": stab,
        "fear_greed": fng,
        "event_stats": ev_stats,
        "events": events,
        "chart": chart, "chart_recent": chart_recent, "contrib": contrib,
        "warnings": WARN,
    }
    os.makedirs(DOCS, exist_ok=True)
    js = "window.APP_DATA = " + json.dumps(out, ensure_ascii=False, separators=(",", ":")) + ";\n"
    open(os.path.join(DOCS, "data.js"), "w", encoding="utf-8").write(js)
    log("done. price", round(last_price), "realized", round(rp_last), "warnings:", len(WARN))


if __name__ == "__main__":
    main()
