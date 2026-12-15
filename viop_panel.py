# ==============================================================================
# CANLI VİOP TARAMA, HABER AKIŞI, PORTFÖY TAKİP VE KARAR DESTEK WEB PANELİ
# ==============================================================================
import html
import os
import re
import shutil
import urllib.parse
import warnings
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

warnings.filterwarnings("ignore")

# Windows Türkçe karakterli kullanıcı yolu (SSL sertifika) düzeltmesi
try:
    import certifi
    ascii_cert_dir = os.path.join(os.environ.get("SystemDrive", "C:") + os.sep, "ProgramData", "viop_panel_certs")
    os.makedirs(ascii_cert_dir, exist_ok=True)
    ascii_cert_path = os.path.join(ascii_cert_dir, "cacert.pem")
    if not os.path.exists(ascii_cert_path):
        shutil.copyfile(certifi.where(), ascii_cert_path)
    os.environ["CURL_CA_BUNDLE"] = ascii_cert_path
    os.environ["SSL_CERT_FILE"] = ascii_cert_path
    os.environ["REQUESTS_CA_BUNDLE"] = ascii_cert_path
except Exception:
    pass

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
import streamlit.components.v1 as components
import urllib3
import yfinance as yf

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ------------------------------------------------------------------------------
# 1. SAYFA YAPILANDIRMASI VE ŞİFRE KORUMASI
# ------------------------------------------------------------------------------
st.set_page_config(
    page_title="VİOP Karar Destek ve Portföy Paneli",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded"
)

def check_password():
    try:
        secret_pwd = st.secrets.get("APP_PASSWORD", None)
    except Exception:
        secret_pwd = None

    if not secret_pwd:
        return True

    if st.session_state.get("authenticated", False):
        return True

    st.markdown("## 🔒 VİOP Karar Destek Paneli — Giriş")
    pwd_input = st.text_input("Erişim Şifresi", type="password")
    if st.button("Giriş Yap", type="primary"):
        if pwd_input == secret_pwd:
            st.session_state["authenticated"] = True
            st.rerun()
        else:
            st.error("Hatalı şifre. Lütfen tekrar deneyin.")
    return False

if not check_password():
    st.stop()

# ------------------------------------------------------------------------------
# 2. SABİTLER, HİSSE HAVUZU VE PORTFÖY DOSYA YÖNETİMİ
# ------------------------------------------------------------------------------
TICKERS = {
    "PGSUS.IS": {"ad": "Pegasus",      "hassasiyet": "Brent petrol düşüşü pozitif, yükselişi negatif etkiler; yüksek beta."},
    "AKBNK.IS": {"ad": "Akbank",       "hassasiyet": "TCMB faiz kararları, enflasyon verisi ve tahvil faizlerine yüksek duyarlılık."},
    "FROTO.IS": {"ad": "Ford Otosan",  "hassasiyet": "EUR/TL paritesi, Avrupa ticari araç pazarı ve ihracat verilerine duyarlı."},
    "THYAO.IS": {"ad": "Türk Hava Y.", "hassasiyet": "Brent petrol, jeopolitik haber akışı ve aylık yolcu trafik verilerine duyarlı."},
    "BIMAS.IS": {"ad": "BİM Mağaza",   "hassasiyet": "Defansif perakende; enflasyon ve asgari ücret beklentilerinden etkilenir."},
    "YKBNK.IS": {"ad": "Yapı Kredi",   "hassasiyet": "Bankacılık endeksi (XBANK) öncüsü; faiz ve CDS hareketlerine hızlı tepki verir."}
}

TR_MONTHS = {
    1: "Oca", 2: "Şub", 3: "Mar", 4: "Nis", 5: "May", 6: "Haz",
    7: "Tem", 8: "Ağu", 9: "Eyl", 10: "Eki", 11: "Kas", 12: "Ara"
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, application/xml, text/xml, */*"
}

PORTFOLIO_FILE = "portfoy_kayitlari.csv"
PORTFOLIO_COLS = [
    "ID", "Kontrat", "Yön", "Adet", "Alış Maliyeti", "Alış Zamanı",
    "Satış Maliyeti", "Satış Zamanı", "Son Düzenleme"
]

def load_portfolio():
    if os.path.exists(PORTFOLIO_FILE):
        try:
            df = pd.read_csv(PORTFOLIO_FILE)
            for col in PORTFOLIO_COLS:
                if col not in df.columns:
                    df[col] = "" if "Zaman" in col or "Düzenleme" in col or col in ["Kontrat", "Yön"] else 0.0
            df = df[PORTFOLIO_COLS].copy()
            df["ID"] = pd.to_numeric(df["ID"], errors="coerce").fillna(0).astype(int)
            df["Adet"] = pd.to_numeric(df["Adet"], errors="coerce").fillna(1).astype(int)
            df["Alış Maliyeti"] = pd.to_numeric(df["Alış Maliyeti"], errors="coerce").fillna(0.0)
            df["Satış Maliyeti"] = pd.to_numeric(df["Satış Maliyeti"], errors="coerce").fillna(0.0)
            df["Alış Zamanı"] = df["Alış Zamanı"].fillna("").astype(str)
            df["Satış Zamanı"] = df["Satış Zamanı"].fillna("").astype(str)
            df["Son Düzenleme"] = df["Son Düzenleme"].fillna("").astype(str)
            return df
        except Exception:
            pass
    return pd.DataFrame(columns=PORTFOLIO_COLS)

def save_portfolio(df):
    df[PORTFOLIO_COLS].to_csv(PORTFOLIO_FILE, index=False)

# ------------------------------------------------------------------------------
# 3. CANLI HABER, KAP VE EKONOMİ AKIŞI MOTORU
# ------------------------------------------------------------------------------
NEWS_FEEDS = [
    ("PGSUS",   "Şirket",  'PGSUS OR Pegasus hisse OR KAP'),
    ("AKBNK",   "Şirket",  'AKBNK OR Akbank hisse OR KAP'),
    ("FROTO",   "Şirket",  'FROTO OR "Ford Otosan" hisse OR KAP'),
    ("THYAO",   "Şirket",  'THYAO OR "Türk Hava Yolları" hisse OR KAP'),
    ("BIMAS",   "Şirket",  'BIMAS OR BİM hisse OR KAP'),
    ("YKBNK",   "Şirket",  'YKBNK OR "Yapı Kredi" hisse OR KAP'),
    ("BIST100", "Ekonomi", 'BIST 100 OR TCMB faiz OR enflasyon ekonomi'),
    ("BRENT",   "Enerji",  '"Brent petrol" OR "petrol fiyatları" OR enerji piyasası')
]

def _parse_single_feed(symbol, default_cat, query):
    items = []
    encoded_q = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded_q}&hl=tr&gl=TR&ceid=TR:tr"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=6, verify=False)
        if resp.status_code != 200:
            return items
        root = ET.fromstring(resp.content)
        for item in root.findall(".//item")[:5]:
            raw_title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "#").strip()
            pub_date_str = (item.findtext("pubDate") or "").strip()
            if not raw_title:
                continue

            if " - " in raw_title:
                parts = raw_title.rsplit(" - ", 1)
                clean_title = parts[0].strip()
                source_name = parts[1].strip()
            else:
                clean_title = raw_title
                source_name = ""

            try:
                dt = parsedate_to_datetime(pub_date_str).astimezone(ZoneInfo("Europe/Istanbul"))
            except Exception:
                dt = datetime.now(ZoneInfo("Europe/Istanbul"))

            upper_t = clean_title.upper()
            is_kap = ("KAP" in upper_t or "KAMUYU AYDINLATMA" in upper_t or "BİLDİRİM" in upper_t) and symbol in ["PGSUS", "AKBNK", "FROTO", "THYAO", "BIMAS", "YKBNK"]
            if is_kap:
                cat = "Şirket (KAP)"
                if not clean_title.startswith("KAP:"):
                    clean_title = f"KAP: [{symbol}] {clean_title}"
            else:
                cat = default_cat

            detected_sym = symbol
            if symbol == "BIST100":
                if "DOLAR" in upper_t or "KUR" in upper_t or "USD" in upper_t:
                    detected_sym = "USDTRY"
                elif "TCMB" in upper_t or "FAİZ" in upper_t or "ENFLASYON" in upper_t:
                    detected_sym = "TCMB / MAKRO"

            time_str = f"{dt.day:02d} {TR_MONTHS[dt.month]} {dt.strftime('%H:%M')}"
            items.append({
                "title": clean_title,
                "source": source_name,
                "link": link,
                "symbol": detected_sym,
                "time_str": time_str,
                "category": cat,
                "dt": dt
            })
    except Exception:
        pass
    return items

@st.cache_data(ttl=240, show_spinner=False)
def fetch_live_news_feed(limit=8):
    all_items = []
    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = [
            executor.submit(_parse_single_feed, sym, cat, q)
            for sym, cat, q in NEWS_FEEDS
        ]
        for fut in as_completed(futures):
            try:
                all_items.extend(fut.result())
            except Exception:
                pass

    all_items.sort(key=lambda x: x["dt"], reverse=True)

    unique_items = []
    seen_keys = set()
    for it in all_items:
        norm_key = re.sub(r"[^a-zA-Z0-9ğüşıöçĞÜŞİÖÇ]", "", it["title"].lower())[:42]
        if norm_key and norm_key not in seen_keys:
            seen_keys.add(norm_key)
            unique_items.append(it)
        if len(unique_items) >= limit:
            break

    return unique_items

def render_terminal_news_table(news_items):
    if not news_items:
        st.info("Şu an güncel haber akışı çekilemedi; sonraki yenilemede tekrar kontrol edilecek.")
        return

    rows_html = []
    for it in news_items:
        safe_title = html.escape(it["title"])
        safe_link = html.escape(it["link"], quote=True)
        safe_sym = html.escape(it["symbol"])
        safe_time = html.escape(it["time_str"])
        safe_cat = html.escape(it["category"])
        src_badge = f" <span style='color:#8b949e;font-size:11px;'>({html.escape(it['source'])})</span>" if it["source"] else ""

        if "KAP" in it["category"]:
            cat_color = "#ff7b72"
        elif it["category"] == "Şirket":
            cat_color = "#79c0ff"
        elif it["category"] == "Enerji":
            cat_color = "#ffa657"
        else:
            cat_color = "#7ee787"

        rows_html.append(
            f"<tr style='border-bottom:1px solid #262930;'>"
            f"<td style='padding:7px 10px;'><a href='{safe_link}' target='_blank' style='color:#e6edf3;text-decoration:none;font-weight:500;'>• {safe_title}</a>{src_badge}</td>"
            f"<td style='padding:7px 10px;color:#58a6ff;font-weight:600;white-space:nowrap;'>{safe_sym}</td>"
            f"<td style='padding:7px 10px;color:#c9d1d9;white-space:nowrap;font-family:monospace;'>{safe_time}</td>"
            f"<td style='padding:7px 10px;color:{cat_color};white-space:nowrap;font-weight:500;'>{safe_cat}</td>"
            f"</tr>"
        )

    table_html = f"""
    <div style="background-color:#16181d;border:1px solid #2d3139;border-radius:8px;overflow-x:auto;margin-bottom:12px;">
        <table style="width:100%;border-collapse:collapse;font-size:13px;text-align:left;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;">
            <thead>
                <tr style="background-color:#1f232a;color:#9da7b3;border-bottom:1px solid #30363d;">
                    <th style="padding:8px 10px;">Başlık (Ekonomi, Sektörel &amp; 6 Hisse KAP/Haber Akışı)</th>
                    <th style="padding:8px 10px;width:130px;">İlişkili Sembol</th>
                    <th style="padding:8px 10px;width:110px;">Zaman</th>
                    <th style="padding:8px 10px;width:115px;">Kategori</th>
                </tr>
            </thead>
            <tbody>
                {''.join(rows_html)}
            </tbody>
        </table>
    </div>
    """
    st.markdown(table_html, unsafe_allow_html=True)

# ------------------------------------------------------------------------------
# 4. TEKNİK İNDİKATÖR FONKSİYONLARI
# ------------------------------------------------------------------------------
def wma(series, period):
    weights = np.arange(1, period + 1)
    return series.rolling(period).apply(lambda x: np.dot(x, weights) / weights.sum(), raw=True)

def hma(series, period=55):
    half_len = int(period / 2)
    sqrt_len = int(np.sqrt(period))
    return wma(2 * wma(series, half_len) - wma(series, period), sqrt_len)

def atr(df, period=14):
    high, low, close = df["High"], df["Low"], df["Close"]
    tr = pd.concat([
        high - low,
        (high - close.shift(1)).abs(),
        (low - close.shift(1)).abs()
    ], axis=1).max(axis=1)
    return tr.ewm(alpha=1/period, adjust=False).mean()

def adx(df, period=14):
    high, low = df["High"], df["Low"]
    plus_dm = high.diff()
    minus_dm = -low.diff()
    plus_dm = np.where((plus_dm > minus_dm) & (plus_dm > 0), plus_dm, 0.0)
    minus_dm = np.where((minus_dm > plus_dm) & (minus_dm > 0), minus_dm, 0.0)

    atr_val = atr(df, period)
    plus_di = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1/period, adjust=False).mean() / atr_val
    minus_di = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1/period, adjust=False).mean() / atr_val
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di + 1e-9)
    return dx.ewm(alpha=1/period, adjust=False).mean()

def supertrend(df, period=10, multiplier=3.0):
    hl2 = (df["High"] + df["Low"]) / 2
    atr_val = atr(df, period)
    upper = hl2 + multiplier * atr_val
    lower = hl2 - multiplier * atr_val

    st_val = np.zeros(len(df))
    direction = np.ones(len(df))
    for i in range(1, len(df)):
        if df["Close"].iloc[i] > upper.iloc[i-1]:
            direction[i] = 1
        elif df["Close"].iloc[i] < lower.iloc[i-1]:
            direction[i] = -1
        else:
            direction[i] = direction[i-1]
            if direction[i] == 1 and lower.iloc[i] < lower.iloc[i-1]:
                lower.iloc[i] = lower.iloc[i-1]
            if direction[i] == -1 and upper.iloc[i] > upper.iloc[i-1]:
                upper.iloc[i] = upper.iloc[i-1]
        st_val[i] = lower.iloc[i] if direction[i] == 1 else upper.iloc[i]
    return pd.Series(st_val, index=df.index), pd.Series(direction, index=df.index)

def daily_vwap(df):
    tp = (df["High"] + df["Low"] + df["Close"]) / 3
    vol = df["Volume"].replace(0, 1)
    dates = df.index.date
    return (tp * vol).groupby(dates).cumsum() / vol.groupby(dates).cumsum()

# ------------------------------------------------------------------------------
# 5. ÇOKLU KAYNAKLI PİYASA VERİ ÇEKME MOTORU
# ------------------------------------------------------------------------------
def _fetch_yahoo_direct(ticker, period="60d", interval="30m"):
    last_err = None
    for host in ["query1.finance.yahoo.com", "query2.finance.yahoo.com"]:
        url = f"https://{host}/v8/finance/chart/{ticker}"
        params = {"range": period, "interval": interval, "includePrePost": "false"}
        for verify_ssl in [True, False]:
            try:
                resp = requests.get(url, params=params, headers=HEADERS, timeout=12, verify=verify_ssl)
                if resp.status_code != 200:
                    last_err = f"HTTP {resp.status_code} ({host})"
                    continue
                payload = resp.json()
                chart = payload.get("chart", {})
                if chart.get("error"):
                    last_err = str(chart["error"])
                    continue
                results = chart.get("result") or []
                if not results or "timestamp" not in results[0]:
                    last_err = f"Zaman damgası yok ({host})"
                    continue

                res = results[0]
                ts = res["timestamp"]
                quote = res["indicators"]["quote"][0]
                df = pd.DataFrame({
                    "Open": quote.get("open"),
                    "High": quote.get("high"),
                    "Low": quote.get("low"),
                    "Close": quote.get("close"),
                    "Volume": quote.get("volume"),
                }, index=pd.to_datetime(ts, unit="s", utc=True))
                df.index = df.index.tz_convert("Europe/Istanbul").tz_localize(None)
                df = df.dropna(subset=["Close"])
                df["Volume"] = df["Volume"].fillna(0)
                if not df.empty:
                    return df
            except Exception as e:
                last_err = f"{host} (ssl={verify_ssl}): {type(e).__name__} - {str(e)[:120]}"
    raise RuntimeError(last_err or "Direct API yanıt vermedi")

@st.cache_data(ttl=240, show_spinner=False)
def _cached_history(ticker, period, interval):
    try:
        return _fetch_yahoo_direct(ticker, period, interval)
    except Exception as direct_err:
        try:
            df = yf.Ticker(ticker).history(period=period, interval=interval, auto_adjust=False)
            if df is not None and not df.empty:
                df.index = pd.to_datetime(df.index)
                if df.index.tz is not None:
                    df.index = df.index.tz_convert("Europe/Istanbul").tz_localize(None)
                return df[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
        except Exception as yf_err:
            raise RuntimeError(f"Direct API: {direct_err} | yfinance: {yf_err}")
        raise RuntimeError(f"Direct API: {direct_err} | yfinance: Boş tablo")

def get_history_safe(ticker, period="60d", interval="30m"):
    try:
        df = _cached_history(ticker, period, interval)
        return df, None
    except Exception as e1:
        if interval == "30m":
            try:
                df = _cached_history(ticker, period, "1h")
                return df, None
            except Exception:
                return None, f"{ticker} -> {str(e1)}"
        return None, f"{ticker} -> {str(e1)}"

def fetch_macro_data():
    symbols = {"XU100.IS": "BIST 100", "BZ=F": "Brent Petrol", "USDTRY=X": "Dolar/TL", "^IXIC": "Nasdaq"}
    metrics = []
    macro_flags = {}
    for sym, name in symbols.items():
        df, _ = get_history_safe(sym, period="5d", interval="1d")
        if df is not None and len(df) >= 2:
            val = float(df["Close"].iloc[-1])
            prev = float(df["Close"].iloc[-2])
            chg = (val / prev - 1) * 100
            macro_flags[sym] = chg
            metrics.append({"name": name, "val": val, "chg": chg})
        else:
            macro_flags[sym] = 0.0
    return metrics, macro_flags

@st.cache_data(ttl=600, show_spinner=False)
def fetch_stock_news(ticker, brent_chg):
    notes = [TICKERS[ticker]["hassasiyet"]]
    if ticker in ["THYAO.IS", "PGSUS.IS"] and abs(brent_chg) >= 1.5:
        etki = "POZİTİF katalizör" if brent_chg < 0 else "NEGATİF baskı"
        notes.append(f"Brent petrolde {brent_chg:+.2f}% hareket var -> Havacılık için {etki}!")
    if ticker in ["AKBNK.IS", "YKBNK.IS"]:
        notes.append("Saat 10:00 (Enflasyon) ve 14:00 (TCMB/Rezerv) veri saatlerinde kademe makası açılabilir.")
    try:
        resp = requests.get(
            f"https://query1.finance.yahoo.com/v1/finance/search?q={ticker}&newsCount=3",
            headers=HEADERS, timeout=6, verify=False
        )
        if resp.status_code == 200:
            news_items = resp.json().get("news", [])
            titles = [n.get("title") for n in news_items if n.get("title")]
            if titles:
                notes.append("Haber Akışı: " + " // ".join(titles[:2]))
    except Exception:
        pass
    return notes

def seconds_until_next_trigger(now_tr):
    candidates = []
    for add_h in [0, 1]:
        base = now_tr.replace(minute=0, second=15, microsecond=0) + timedelta(hours=add_h)
        candidates.append(base.replace(minute=15))
        candidates.append(base.replace(minute=45))
    next_run = min([c for c in candidates if c > now_tr])
    return next_run, int((next_run - now_tr).total_seconds())

# ------------------------------------------------------------------------------
# 6. VERİLERİ ÇEK VE PORTFÖY DURUMUNU HESAPLA
# ------------------------------------------------------------------------------
now_tr = datetime.now(ZoneInfo("Europe/Istanbul"))
now_str = now_tr.strftime("%d.%m.%Y %H:%M")
eff_time = now_tr - timedelta(minutes=15)
next_run, wait_sec = seconds_until_next_trigger(now_tr)

# Önce hisse fiyatlarını çek (hem tarama hem portföy anlık değerlemesi için)
raw_data_map = {}
latest_prices = {}
fetch_errors = []

for ticker in TICKERS:
    df, err = get_history_safe(ticker, period="60d", interval="30m")
    if df is None or len(df) < 60:
        fetch_errors.append(err or f"{ticker}: Yetersiz veri satırı ({0 if df is None else len(df)})")
    else:
        raw_data_map[ticker] = df
        latest_prices[ticker.replace(".IS", "")] = float(df["Close"].iloc[-1])

# Portföy verisini yükle ve metriklerini hesapla
port_df = load_portfolio()

def enrich_portfolio_metrics(df_raw, price_lookup, margin_rate=0.15):
    if df_raw.empty:
        return pd.DataFrame(columns=[
            "ID", "Kontrat", "Yön", "Adet", "Alış Maliyeti", "Alış Zamanı",
            "Satış Maliyeti", "Satış Zamanı", "Durum", "Anlık / Çıkış",
            "Net Kâr/Zarar (TL)", "Getiri (%)", "Son Düzenleme"
        ]), 0.0, 0.0, 0

    rows = []
    realized_pnl = 0.0
    unrealized_pnl = 0.0
    open_count = 0

    for _, r in df_raw.iterrows():
        kod = str(r["Kontrat"]).strip().upper()
        yon = str(r["Yön"]).strip().upper()
        adet = int(r["Adet"])
        alis = float(r["Alış Maliyeti"])
        satis = float(r["Satış Maliyeti"])
        direction = 1 if "LONG" in yon else -1

        is_closed = satis > 0.0
        if is_closed:
            ref_price = satis
            durum = "⚪ KAPALI"
        else:
            ref_price = price_lookup.get(kod, alis)
            durum = "🟢 AÇIK"
            open_count += 1

        gross = (ref_price - alis) * direction * adet * 100.0
        comm = (alis + ref_price) * adet * 100.0 * 0.0004
        net = gross - comm

        est_margin = max(1.0, alis * adet * 100.0 * margin_rate)
        ret_pct = (net / est_margin) * 100.0 if alis > 0 else 0.0

        if is_closed:
            realized_pnl += net
        else:
            unrealized_pnl += net

        rows.append({
            "ID": int(r["ID"]),
            "Kontrat": kod,
            "Yön": "LONG" if direction == 1 else "SHORT",
            "Adet": adet,
            "Alış Maliyeti": round(alis, 2),
            "Alış Zamanı": r["Alış Zamanı"],
            "Satış Maliyeti": round(satis, 2),
            "Satış Zamanı": r["Satış Zamanı"],
            "Durum": durum,
            "Anlık / Çıkış": round(ref_price, 2),
            "Net Kâr/Zarar (TL)": round(net, 2),
            "Getiri (%)": round(ret_pct, 2),
            "Son Düzenleme": r["Son Düzenleme"]
        })

    return pd.DataFrame(rows), realized_pnl, unrealized_pnl, open_count

# ------------------------------------------------------------------------------
# 7. YAN MENÜ (KONTROL PANELİ VE RİSK AYARLARI)
# ------------------------------------------------------------------------------
with st.sidebar:
    st.header("⚙️ VİOP Kontrol Paneli")
    if st.button("🔄 Şimdi Tara / Verileri Yenile", type="primary", use_container_width=True):
        st.cache_data.clear()
        st.rerun()

    st.divider()
    st.subheader("💰 Sermaye ve Teminat Durumu")
    base_capital = st.number_input("Başlangıç Sermayesi (TL)", value=100_000, step=5_000)
    max_margin = st.number_input("Maks. Aktif Teminat Tavanı (TL)", value=45_000, step=5_000)
    risk_per_trade = st.number_input("İşlem Başı Maks. Risk (1R - TL)", value=2_000, step=250)
    est_margin_rate = st.slider("Tahmini VİOP Teminat Oranı (%)", 10, 25, 15) / 100.0

    _, real_pnl_sb, unreal_pnl_sb, port_open_cnt = enrich_portfolio_metrics(port_df, latest_prices, est_margin_rate)
    default_open_idx = min(3, port_open_cnt)
    open_pos_count = st.selectbox(
        "Açık Pozisyon Sayısı (Portföyden Otomatik)",
        [0, 1, 2, 3],
        index=default_open_idx
    )

    current_capital = base_capital + real_pnl_sb
    remaining_margin = max(0, max_margin - (open_pos_count * 15_000))
    st.info(
        f"**Güncel Bakiye (Realize):** {current_capital:,.0f} TL\n\n"
        f"**Kalan Kullanılabilir Teminat:** {remaining_margin:,.0f} TL\n\n"
        f"**Açılabilir Yeni Pozisyon Hakkı:** {max(0, 3 - open_pos_count)} Adet"
    )

    st.divider()
    st.subheader("📰 Haber Akışı & Zamanlayıcı")
    news_limit = st.slider("Üst Akışta Gösterilecek Haber Sayısı", 5, 10, 8)
    auto_refresh = st.checkbox("xx:15 ve xx:45'te Otomatik Yenile", value=True)
    sound_alert = st.checkbox("GİR Sinyalinde Sesli Uyarı Çal", value=True)
    adx_threshold = st.slider("ADX Trend Eşiği", 20.0, 30.0, 25.0, 0.5)

# ------------------------------------------------------------------------------
# 8. ANA EKRAN BAŞLIĞI, CANLI HABER AKIŞI VE MAKRO GÖSTERGELER
# ------------------------------------------------------------------------------
st.title("📈 VİOP Canlı Tarama, Portföy ve Emir Asistanı")
st.caption(
    f"Son Tarama: **{now_tr.strftime('%d.%m.%Y %H:%M:%S')} (TSİ)** | "
    f"Kapanmış Mum Sınırı (~15dk gecikmeli): **{eff_time.strftime('%H:%M')}** | "
    f"Sonraki Otomatik Tarama: **{next_run.strftime('%H:%M')}**"
)

# EN ÜSTTE CANLI HABER / KAP / EKONOMİ AKIŞI
with st.spinner("Ekonomi, KAP ve şirket haberleri güncelleniyor..."):
    live_news = fetch_live_news_feed(limit=news_limit)
render_terminal_news_table(live_news)

# MAKRO GÖSTERGELER
with st.spinner("Makro göstergeler çekiliyor..."):
    macro_metrics, macro_flags = fetch_macro_data()

if macro_metrics:
    cols = st.columns(len(macro_metrics))
    for col, m in zip(cols, macro_metrics):
        col.metric(label=m["name"], value=f"{m['val']:,.2f}", delta=f"{m['chg']:+.2f}%")

st.divider()

# ------------------------------------------------------------------------------
# 9. PORTFÖY VE İŞLEM TAKİP ALANI (OTOMATİK ZAMAN DAMGALI)
# ------------------------------------------------------------------------------
st.subheader("💼 Portföy ve İşlem Takip Alanı")

enriched_df, realized_pnl, unrealized_pnl, open_pos_total = enrich_portfolio_metrics(
    port_df, latest_prices, est_margin_rate
)
total_pnl = realized_pnl + unrealized_pnl

p_col1, p_col2, p_col3, p_col4 = st.columns(4)
p_col1.metric("Realize Kâr / Zarar (Kapalı)", f"{realized_pnl:+,.2f} TL")
p_col2.metric("Anlık Kâr / Zarar (Açık)", f"{unrealized_pnl:+,.2f} TL")
p_col3.metric("Toplam Net Kâr / Zarar", f"{total_pnl:+,.2f} TL", f"Bakiye: {base_capital + realized_pnl:,.0f} TL")
p_col4.metric("Açık Pozisyon Adedi", f"{open_pos_total} / 3", f"Toplam İşlem: {len(port_df)}")

# Yeni İşlem Ekleme Formu
with st.expander("➕ Yeni İşlem / Pozisyon Ekle (Zaman Bilgisi Otomatik İşlenir)", expanded=port_df.empty):
    with st.form("new_trade_form", clear_on_submit=True):
        f1, f2, f3, f4 = st.columns([1.2, 1.1, 1.0, 1.3])
        new_kontrat = f1.selectbox("Kontrat / Hisse", ["PGSUS", "AKBNK", "FROTO", "THYAO", "BIMAS", "YKBNK", "XU030", "DİĞER"])
        new_yon = f2.selectbox("İşlem Yönü", ["LONG", "SHORT"])
        new_adet = f3.number_input("Kontrat Adedi", min_value=1, value=1, step=1)
        default_px = latest_prices.get(new_kontrat, 0.0)
        new_alis = f4.number_input("Alış / Giriş Maliyeti (TL)", min_value=0.0, value=round(default_px, 2), step=0.05, format="%.2f")

        f5, f6, f7 = st.columns([1.5, 1.3, 1.5])
        new_alis_zaman = f5.text_input("Alış / Giriş Zamanı (Otomatik TSİ)", value=now_str)
        new_satis = f6.number_input("Satış / Çıkış Maliyeti (Açık ise 0 bırakın)", min_value=0.0, value=0.0, step=0.05, format="%.2f")
        new_satis_zaman = f7.text_input("Satış / Çıkış Zamanı (Kapanış girilirse otomatik atanır)", value="")

        submitted = st.form_submit_button("✅ Portföye Kaydet", type="primary")
        if submitted:
            if new_alis <= 0:
                st.error("Lütfen geçerli bir Alış / Giriş Maliyeti girin.")
            else:
                edit_ts = datetime.now(ZoneInfo("Europe/Istanbul")).strftime("%d.%m.%Y %H:%M")
                final_alis_zaman = new_alis_zaman.strip() if new_alis_zaman.strip() else edit_ts
                if new_satis > 0:
                    final_satis_zaman = new_satis_zaman.strip() if new_satis_zaman.strip() else edit_ts
                else:
                    final_satis_zaman = ""

                next_id = int(port_df["ID"].max()) + 1 if not port_df.empty else 1
                new_row = pd.DataFrame([{
                    "ID": next_id,
                    "Kontrat": new_kontrat,
                    "Yön": new_yon,
                    "Adet": int(new_adet),
                    "Alış Maliyeti": round(float(new_alis), 2),
                    "Alış Zamanı": final_alis_zaman,
                    "Satış Maliyeti": round(float(new_satis), 2),
                    "Satış Zamanı": final_satis_zaman,
                    "Son Düzenleme": edit_ts
                }])
                updated_df = pd.concat([port_df, new_row], ignore_index=True)
                save_portfolio(updated_df)
                st.rerun()

# Düzenlenebilir Portföy Tablosu (Satış/Alış edit edildiği an zaman damgası otomatik güncellenir)
if not enriched_df.empty:
    st.caption("💡 **İpucu:** Açık bir pozisyonu kapatmak veya düzenlemek için tablodaki **Satış Maliyeti** hücresine çıkış fiyatını yazıp Enter'a basın; **Satış Zamanı** düzenleme yaptığınız anın TSİ saatiyle otomatik dolacaktır.")

    edited_df = st.data_editor(
        enriched_df,
        use_container_width=True,
        hide_index=True,
        key="portfolio_editor",
        disabled=["ID", "Durum", "Anlık / Çıkış", "Net Kâr/Zarar (TL)", "Getiri (%)", "Son Düzenleme"],
        column_config={
            "ID": st.column_config.NumberColumn("No", width="small"),
            "Kontrat": st.column_config.SelectboxColumn("Kontrat", options=["PGSUS", "AKBNK", "FROTO", "THYAO", "BIMAS", "YKBNK", "XU030", "DİĞER"]),
            "Yön": st.column_config.SelectboxColumn("Yön", options=["LONG", "SHORT"]),
            "Adet": st.column_config.NumberColumn("Adet", min_value=1, step=1, format="%d"),
            "Alış Maliyeti": st.column_config.NumberColumn("Alış Maliyeti (TL)", min_value=0.0, step=0.05, format="%.2f"),
            "Alış Zamanı": st.column_config.TextColumn("Alış Zamanı"),
            "Satış Maliyeti": st.column_config.NumberColumn("Satış Maliyeti (TL)", min_value=0.0, step=0.05, format="%.2f"),
            "Satış Zamanı": st.column_config.TextColumn("Satış Zamanı"),
            "Durum": st.column_config.TextColumn("Durum"),
            "Anlık / Çıkış": st.column_config.NumberColumn("Anlık / Çıkış (TL)", format="%.2f"),
            "Net Kâr/Zarar (TL)": st.column_config.NumberColumn("Net Kâr/Zarar (TL)", format="%+.2f"),
            "Getiri (%)": st.column_config.NumberColumn("Getiri (%)", format="%+.2f%%"),
            "Son Düzenleme": st.column_config.TextColumn("Son Düzenleme")
        }
    )

    # Tablo üzerinde yapılan değişiklikleri yakala ve edit zamanını otomatik işle
    edit_now = datetime.now(ZoneInfo("Europe/Istanbul")).strftime("%d.%m.%Y %H:%M")
    rebuilt_rows = []
    has_changes = False

    for idx in range(len(edited_df)):
        ed_row = edited_df.iloc[idx]
        orig_row = port_df.iloc[idx]

        new_k = str(ed_row["Kontrat"]).strip().upper()
        new_y = str(ed_row["Yön"]).strip().upper()
        new_a = int(ed_row["Adet"])
        new_buy = round(float(ed_row["Alış Maliyeti"]), 2)
        new_buy_t = str(ed_row["Alış Zamanı"]).strip()
        new_sell = round(float(ed_row["Satış Maliyeti"]), 2)
        new_sell_t = str(ed_row["Satış Zamanı"]).strip()
        last_mod = str(orig_row["Son Düzenleme"])

        orig_buy = round(float(orig_row["Alış Maliyeti"]), 2)
        orig_buy_t = str(orig_row["Alış Zamanı"]).strip()
        orig_sell = round(float(orig_row["Satış Maliyeti"]), 2)
        orig_sell_t = str(orig_row["Satış Zamanı"]).strip()

        row_modified = (
            new_k != str(orig_row["Kontrat"]).strip().upper()
            or new_y != str(orig_row["Yön"]).strip().upper()
            or new_a != int(orig_row["Adet"])
            or abs(new_buy - orig_buy) > 1e-6
            or new_buy_t != orig_buy_t
            or abs(new_sell - orig_sell) > 1e-6
            or new_sell_t != orig_sell_t
        )

        if row_modified:
            has_changes = True
            last_mod = edit_now
            # Alış maliyeti değiştiyse ve kullanıcı saati elle değiştirmediyse edit anını yaz
            if abs(new_buy - orig_buy) > 1e-6 and new_buy_t == orig_buy_t:
                new_buy_t = edit_now
            # Satış maliyeti girildiyse veya değiştiyse ve kullanıcı saati elle değiştirmediyse edit anını yaz
            if abs(new_sell - orig_sell) > 1e-6 and new_sell_t == orig_sell_t:
                if new_sell > 0:
                    new_sell_t = edit_now
                else:
                    new_sell_t = ""

        rebuilt_rows.append({
            "ID": int(orig_row["ID"]),
            "Kontrat": new_k,
            "Yön": new_y,
            "Adet": new_a,
            "Alış Maliyeti": new_buy,
            "Alış Zamanı": new_buy_t,
            "Satış Maliyeti": new_sell,
            "Satış Zamanı": new_sell_t,
            "Son Düzenleme": last_mod
        })

    if has_changes:
        save_portfolio(pd.DataFrame(rebuilt_rows))
        st.rerun()

    # Satır Silme ve CSV Yedekleme Araç Çubuğu
    b1, b2, b3 = st.columns([1.4, 1.2, 1.8])
    with b1:
        del_id = st.selectbox(
            "Silinecek İşlem No",
            options=port_df["ID"].tolist(),
            format_func=lambda x: f"İşlem #{x} ({port_df.loc[port_df['ID']==x, 'Kontrat'].values[0]})",
            label_visibility="collapsed"
        )
    with b2:
        if st.button("🗑️ Seçili İşlemi Sil", use_container_width=True):
            filtered = port_df[port_df["ID"] != del_id].reset_index(drop=True)
            save_portfolio(filtered)
            st.rerun()
    with b3:
        csv_bytes = port_df.to_csv(index=False).encode("utf-8-sig")
        st.download_button(
            "📥 Portföy Yedeği İndir (CSV)",
            data=csv_bytes,
            file_name=f"viop_portfoy_{now_tr.strftime('%Y%m%d_%H%M')}.csv",
            mime="text/csv",
            use_container_width=True
        )
else:
    st.info("Portföyünüzde henüz kayıtlı işlem bulunmuyor. Yukarıdaki **'Yeni İşlem / Pozisyon Ekle'** bölümünden ilk kaydınızı girebilirsiniz.")

with st.expander("📤 Yedekten Portföy Geri Yükle (CSV)"):
    uploaded_csv = st.file_uploader("Daha önce indirdiğiniz portföy CSV dosyasını seçin:", type=["csv"])
    if uploaded_csv is not None:
        try:
            restored = pd.read_csv(uploaded_csv)
            if set(PORTFOLIO_COLS).issubset(set(restored.columns)):
                save_portfolio(restored[PORTFOLIO_COLS])
                st.success("Portföy yedeği başarıyla geri yüklendi!")
                st.rerun()
            else:
                st.error("CSV dosya formatı uyumlu değil.")
        except Exception as ex:
            st.error(f"Dosya okuma hatası: {ex}")

st.divider()

# ------------------------------------------------------------------------------
# 10. TÜM HİSSELERİ TARA VE SINIFLANDIR
# ------------------------------------------------------------------------------
gir_list, hazirlan_list, pasif_list = [], [], []
chart_data_map = {}

with st.spinner("6 VİOP kontratı analiz ediliyor..."):
    for ticker, info in TICKERS.items():
        if ticker not in raw_data_map:
            continue
        df = raw_data_map[ticker]

        now_naive = now_tr.replace(tzinfo=None)
        cutoff_bar_start = now_naive - timedelta(minutes=45)
        df_closed = df[df.index <= cutoff_bar_start].copy()
        if len(df_closed) < 60:
            df_closed = df.iloc[:-1].copy()

        df_2h = df_closed.resample("2h").agg({
            "Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"
        }).dropna()
        df_2h["EMA200_2H"] = df_2h["Close"].ewm(span=200, adjust=False).mean()
        df_2h["ADX_2H"] = adx(df_2h, 14)

        df_closed["HMA55"] = hma(df_closed["Close"], 55)
        df_closed["VWAP"] = daily_vwap(df_closed)
        df_closed["ST_VAL"], df_closed["ST_DIR"] = supertrend(df_closed, 10, 3.0)
        df_closed["ATR"] = atr(df_closed, 14)
        chart_data_map[ticker] = df_closed

        last = df_closed.iloc[-1]
        bar_time_str = df_closed.index[-1].strftime("%d.%m %H:%M")
        latest_tick = float(df["Close"].iloc[-1])

        ema200_2h = float(df_2h["EMA200_2H"].iloc[-1])
        adx_2h = float(df_2h["ADX_2H"].iloc[-1])
        close_2h = float(df_2h["Close"].iloc[-1])

        price = float(last["Close"])
        high = float(last["High"])
        low = float(last["Low"])
        hma55 = float(last["HMA55"])
        vwap = float(last["VWAP"])
        st_val = float(last["ST_VAL"])
        st_dir = int(last["ST_DIR"])
        atr_val = float(last["ATR"])

        if adx_2h <= adx_threshold:
            pasif_list.append({
                "Kod": ticker.replace(".IS", ""),
                "Şirket": info["ad"],
                "Son Spot (TL)": round(latest_tick, 2),
                "2s ADX": round(adx_2h, 1),
                "2s 200 EMA": round(ema200_2h, 2),
                "Durum": f"ADX ({adx_2h:.1f}) <= {adx_threshold} — Yatay/Testere Piyasa (Nakitte Bekle)"
            })
            continue

        trend_dir = 1 if close_2h > ema200_2h else -1
        yon_str = "LONG (ALIŞ / UZUN)" if trend_dir == 1 else "SHORT (SATIŞ / KISA)"
        zone_top = max(hma55, vwap)
        zone_bot = min(hma55, vwap)
        planned_entry = zone_top if trend_dir == 1 else zone_bot

        is_gir = False
        if trend_dir == 1:
            if st_dir == 1 and price >= hma55 and low <= zone_top * 1.005:
                is_gir = True
                planned_entry = price
                durum_notu = f"2s Trend YUKARI + 30d SuperTrend YEŞİL + {bar_time_str} mumu HMA55/VWAP desteğinden onaylı kapandı."
            elif st_dir == 1:
                durum_notu = f"Trend ve SuperTrend YEŞİL; fiyat ({price:.2f}) pullback bölgesinin ({zone_bot:.2f} - {zone_top:.2f}) üzerinde. Geri çekilme bekleniyor."
            else:
                durum_notu = f"2s Ana yön YUKARI ancak 30d SuperTrend henüz KIRMIZI ({st_val:.2f}). SuperTrend yeşile dönünce tetiklenir."
        else:
            if st_dir == -1 and price <= hma55 and high >= zone_bot * 0.995:
                is_gir = True
                planned_entry = price
                durum_notu = f"2s Trend AŞAĞI + 30d SuperTrend KIRMIZI + {bar_time_str} mumu HMA55/VWAP direncinden reddedilip kapandı."
            elif st_dir == -1:
                durum_notu = f"Trend ve SuperTrend KIRMIZI; fiyat ({price:.2f}) tepki bölgesinin ({zone_bot:.2f} - {zone_top:.2f}) altında. Pullback bekleniyor."
            else:
                durum_notu = f"2s Ana yön AŞAĞI ancak 30d SuperTrend henüz YEŞİL ({st_val:.2f}). SuperTrend kırmızıya dönünce tetiklenir."

        stop_dist = 2.0 * atr_val
        contract_margin = planned_entry * 100 * est_margin_rate
        qty_risk = int(risk_per_trade // (stop_dist * 100))
        qty_margin = int(min(15_000, remaining_margin) // contract_margin) if remaining_margin > 0 else 0
        qty = max(1, min(qty_risk, max(1, qty_margin)))

        stop_level = planned_entry - (stop_dist * trend_dir)
        tp1_1r = planned_entry + (1.0 * stop_dist * trend_dir)
        tp2_15r = planned_entry + (1.5 * stop_dist * trend_dir)
        tp3_25r = planned_entry + (2.5 * stop_dist * trend_dir)

        haberler = fetch_stock_news(ticker, macro_flags.get("BZ=F", 0.0))

        rec = {
            "ticker": ticker,
            "kod": ticker.replace(".IS", ""),
            "ad": info["ad"],
            "bar_time": bar_time_str,
            "latest_tick": latest_tick,
            "yon": yon_str,
            "dir": trend_dir,
            "adx": adx_2h,
            "ema200": ema200_2h,
            "hma55": hma55,
            "vwap": vwap,
            "st_val": st_val,
            "atr": atr_val,
            "entry": planned_entry,
            "stop_dist": stop_dist,
            "stop": stop_level,
            "qty": qty,
            "risk_tl": qty * stop_dist * 100,
            "margin_tl": qty * contract_margin,
            "tp1": tp1_1r,
            "tp2": tp2_15r,
            "tp3": tp3_25r,
            "durum_notu": durum_notu,
            "haberler": haberler
        }

        if is_gir:
            gir_list.append(rec)
        else:
            hazirlan_list.append(rec)

if fetch_errors:
    with st.expander("⚠️ Veri Bağlantı Uyarıları (Detay için tıklayın)", expanded=True):
        st.warning("Bazı hisseler için veri alınamadı. Aşağıdaki teknik hata detayını kontrol edin:")
        for e in fetch_errors:
            st.code(e, language="text")

# ------------------------------------------------------------------------------
# 11. BÖLÜM 1: [GİR] KARTLARI
# ------------------------------------------------------------------------------
st.subheader(f"🟢 1. [GİR] — Aktif Sinyal Oluşan Kontratlar ({len(gir_list)})")
if not gir_list:
    st.success("Şu an kapanmış 30dk mumda tüm şartları aynı anda sağlayan aktif GİR sinyali yok. Disiplini koruyun.")
else:
    if open_pos_count >= 3:
        st.warning("⚠️ Dikkat: Maksimum açık pozisyon sınırına (3/3) ulaştınız. Mevcut pozisyonlardan biri kapanmadan yeni işlem açmayın.")

    for r in gir_list:
        box = st.container(border=True)
        with box:
            c1, c2, c3, c4 = st.columns([2, 1.5, 1.5, 1.5])
            c1.markdown(f"### {'🟢' if r['dir']==1 else '🔴'} {r['kod']} ({r['ad']})")
            c1.markdown(f"**Yön:** `{r['yon']}` | **Mum:** `{r['bar_time']}`")
            c2.metric("Spot Giriş Bölgesi", f"{r['entry']:.2f} TL", f"Son: {r['latest_tick']:.2f} TL")
            c3.metric("Kontrat Adedi", f"{r['qty']} Adet", f"Teminat: ~{r['margin_tl']:,.0f} TL")
            c4.metric("Spot Stop-Loss", f"{r['stop']:.2f} TL", f"Risk: {r['risk_tl']:,.0f} TL")

            st.markdown(
                f"**🎯 Kâr Takip ve İz Süren Planı:**\n"
                f"- **1. Kademe (1.0R = `{r['tp1']:.2f} TL`):** Fiyat buraya gelince `Zarar Durdur` emrini **giriş maliyetinize** çekin (Pozisyon risksiz hale gelir).\n"
                f"- **2. Kademe (1.5R = `{r['tp2']:.2f} TL`):** Fiyat burayı geçince stopu **+0.5R kâra** veya 30d **SuperTrend (`{r['st_val']:.2f} TL`)** çizgisine taşıyın.\n"
                f"- **3. Kademe (2.5R+ = `{r['tp3']:.2f} TL` ve üzeri):** Sabit kâr al emri koymayın; her 30dk mum kapanışında **SuperTrend (`{r['st_val']:.2f} TL`)** çizgisini takip edin, ters kırılımda kapatın."
            )

            emir_ozeti = (
                f"KONTRAT: F_{r['kod']}1226 (Veya Aktif Yakın Vade) | YÖN: {'ALIŞ (UZUN)' if r['dir']==1 else 'SATIŞ (KISA)'} | "
                f"ADET: {r['qty']} | VADELİ STOP MESAFESİ: {'-' if r['dir']==1 else '+'}{r['stop_dist']:.2f} TL (2.0 x ATR)"
            )
            st.code(emir_ozeti, language="text")

            with st.expander("📰 Teknik Onay ve Şirket / Makro Notları", expanded=True):
                st.write(f"- **Teknik:** {r['durum_notu']} *(2s ADX: {r['adx']:.1f} | 2s 200 EMA: {r['ema200']:.2f})*")
                for n in r["haberler"]:
                    st.write(f"- {n}")

# ------------------------------------------------------------------------------
# 12. BÖLÜM 2: [HAZIRLAN] KARTLARI
# ------------------------------------------------------------------------------
st.subheader(f"🟡 2. [HAZIRLAN] — Trend Güçlü (ADX > {adx_threshold}), Tetik Beklenenler ({len(hazirlan_list)})")
if not hazirlan_list:
    st.info("Şu an hazırlık aşamasında kontrat bulunmuyor.")
else:
    for r in hazirlan_list:
        box = st.container(border=True)
        with box:
            c1, c2, c3, c4 = st.columns([2, 1.5, 1.5, 1.5])
            c1.markdown(f"#### 🟡 {r['kod']} ({r['ad']})")
            c1.markdown(f"**Beklenen Yön:** `{r['yon']}` | **2s ADX:** `{r['adx']:.1f}`")
            c2.metric("Planlanan Giriş", f"{r['entry']:.2f} TL", f"Son: {r['latest_tick']:.2f} TL")
            c3.metric("Planlanan Adet", f"{r['qty']} Adet", f"Teminat: ~{r['margin_tl']:,.0f} TL")
            c4.metric("Planlanan Stop", f"{r['stop']:.2f} TL", f"Mesafe: {r['stop_dist']:.2f} TL")

            st.markdown(f"**Durum:** {r['durum_notu']}")
            st.markdown(
                f"**Kâr Takip Özeti:** `1.0R ({r['tp1']:.2f} TL)` -> Maliyete Stop | "
                f"`1.5R ({r['tp2']:.2f} TL)` -> SuperTrend (`{r['st_val']:.2f} TL`) İz Süren"
            )
            with st.expander("📰 Şirket ve Makro Notları"):
                for n in r["haberler"]:
                    st.write(f"- {n}")

# ------------------------------------------------------------------------------
# 13. BÖLÜM 3: [PASİF / NAKİT] TABLOSU
# ------------------------------------------------------------------------------
st.subheader(f"⚪ 3. [PASİF / NAKİT] — Trend Zayıf (ADX <= {adx_threshold})")
if pasif_list:
    st.dataframe(pd.DataFrame(pasif_list), use_container_width=True, hide_index=True)

# ------------------------------------------------------------------------------
# 14. İNTERAKTİF 30DK TEKNİK GRAFİK İNCELEME
# ------------------------------------------------------------------------------
st.divider()
st.subheader("📊 İnteraktif 30 Dakikalık Grafik Kontrolü")
selected_ticker = st.selectbox(
    "Grafiğini incelemek istediğiniz hisseyi seçin:",
    options=list(TICKERS.keys()),
    format_func=lambda x: f"{x.replace('.IS', '')} — {TICKERS[x]['ad']}"
)

if selected_ticker in chart_data_map:
    cdf = chart_data_map[selected_ticker].tail(80)
    fig = go.Figure()
    fig.add_trace(go.Candlestick(
        x=cdf.index, open=cdf["Open"], high=cdf["High"], low=cdf["Low"], close=cdf["Close"],
        name="Fiyat (30dk)"
    ))
    fig.add_trace(go.Scatter(x=cdf.index, y=cdf["HMA55"], line=dict(color="#1f77b4", width=2), name="55 HMA"))
    fig.add_trace(go.Scatter(x=cdf.index, y=cdf["VWAP"], line=dict(color="#9467bd", width=2), name="Günlük VWAP"))

    st_green = cdf["ST_VAL"].where(cdf["ST_DIR"] == 1)
    st_red = cdf["ST_VAL"].where(cdf["ST_DIR"] == -1)
    fig.add_trace(go.Scatter(x=cdf.index, y=st_green, line=dict(color="#2ca02c", width=2), name="SuperTrend (Al)"))
    fig.add_trace(go.Scatter(x=cdf.index, y=st_red, line=dict(color="#d62728", width=2), name="SuperTrend (Sat)"))

    fig.update_layout(
        height=480,
        xaxis_rangeslider_visible=False,
        template="plotly_dark",
        margin=dict(l=10, r=10, t=30, b=10)
    )
    st.plotly_chart(fig, use_container_width=True)

# ------------------------------------------------------------------------------
# 15. OTOMATİK YENİLEME VE SESLİ UYARI SCRİPTİ
# ------------------------------------------------------------------------------
js_parts = ["<script>"]
if sound_alert and len(gir_list) > 0:
    js_parts.append("""
    try {
        const ctx = new (window.AudioContext || window.webkitAudioContext)();
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = 'sine';
        osc.frequency.setValueAtTime(880, ctx.currentTime);
        gain.gain.setValueAtTime(0.15, ctx.currentTime);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start();
        osc.stop(ctx.currentTime + 0.35);
    } catch(e) {}
    """)

if auto_refresh and wait_sec > 5:
    js_parts.append(f"""
    setTimeout(function() {{
        window.parent.location.reload();
    }}, {wait_sec * 1000});
    """)
js_parts.append("</script>")
components.html("\n".join(js_parts), height=0)
