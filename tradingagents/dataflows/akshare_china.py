"""AkShare-backed market data for mainland China A-shares.

Implements the same tool signatures as the yfinance vendor so it can be
registered in ``VENDOR_METHODS``. Non-A-share symbols raise
``NoMarketDataError`` immediately so the router can fall through to the next
configured vendor (typically yfinance).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated

import pandas as pd

from .errors import NoMarketDataError, VendorNotConfiguredError
from .stockstats_utils import _assert_ohlcv_not_stale
from .symbol_utils import (
    a_share_akshare_symbol,
    a_share_code,
    is_a_share_index,
    normalize_a_share_symbol,
    normalize_symbol,
)

logger = logging.getLogger(__name__)


def _require_akshare():
    """Import akshare lazily so non-A-share installs stay lean."""
    try:
        import akshare as ak
    except ImportError as exc:
        raise VendorNotConfiguredError(
            "akshare is not installed. Install with: pip install 'tradingagents[ashare]'"
        ) from exc
    return ak


def _require_a_share(symbol: str) -> str:
    """Return canonical Yahoo-style A-share symbol or raise NoMarketDataError."""
    canonical = normalize_a_share_symbol(symbol)
    if canonical is None:
        # Cover already-normalized forms and case variants.
        canonical = normalize_a_share_symbol(normalize_symbol(symbol))
    if canonical is None:
        raise NoMarketDataError(
            symbol, normalize_symbol(symbol), "not a mainland A-share symbol"
        )
    return canonical


def _to_ohlcv_frame(raw: pd.DataFrame, *, index_mode: bool) -> pd.DataFrame:
    """Normalize akshare hist/index frames to Yahoo-like OHLCV columns."""
    if raw is None or raw.empty:
        return pd.DataFrame()

    df = raw.copy()
    if index_mode:
        rename = {
            "date": "Date",
            "open": "Open",
            "high": "High",
            "low": "Low",
            "close": "Close",
            "volume": "Volume",
        }
    else:
        rename = {
            "日期": "Date",
            "开盘": "Open",
            "最高": "High",
            "最低": "Low",
            "收盘": "Close",
            "成交量": "Volume",
        }
    df = df.rename(columns=rename)
    keep = [c for c in ("Date", "Open", "High", "Low", "Close", "Volume") if c in df.columns]
    df = df[keep]
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df = df.dropna(subset=["Date", "Close"])
    for col in ("Open", "High", "Low", "Close", "Volume"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    # Asset-adjusted close is already qfq for equities; mirror Yahoo's Adj Close.
    df["Adj Close"] = df["Close"]
    return df.sort_values("Date").reset_index(drop=True)


def fetch_a_share_ohlcv(
    symbol: str,
    start_date: str,
    end_date: str,
    *,
    adjust: str = "qfq",
) -> pd.DataFrame:
    """Download A-share (or A-share index) OHLCV via akshare.

    ``start_date`` / ``end_date`` are ``YYYY-MM-DD`` and treated as inclusive.
    """
    ak = _require_akshare()
    canonical = _require_a_share(symbol)
    ak_symbol = a_share_akshare_symbol(canonical)
    if ak_symbol is None:
        raise NoMarketDataError(symbol, canonical, "could not map to akshare symbol")

    start_compact = start_date.replace("-", "")
    end_compact = end_date.replace("-", "")

    try:
        if is_a_share_index(canonical):
            raw = ak.stock_zh_index_daily_em(symbol=ak_symbol)
            if raw is None or raw.empty:
                raise NoMarketDataError(symbol, canonical, "akshare index returned no rows")
            raw = raw.copy()
            raw["date"] = pd.to_datetime(raw["date"], errors="coerce")
            start_ts = pd.Timestamp(start_date)
            end_ts = pd.Timestamp(end_date)
            raw = raw[(raw["date"] >= start_ts) & (raw["date"] <= end_ts)]
            frame = _to_ohlcv_frame(raw, index_mode=True)
        else:
            raw = ak.stock_zh_a_hist(
                symbol=ak_symbol,
                period="daily",
                start_date=start_compact,
                end_date=end_compact,
                adjust=adjust,
            )
            frame = _to_ohlcv_frame(raw, index_mode=False)
    except NoMarketDataError:
        raise
    except Exception as exc:
        logger.warning("akshare OHLCV failed for %s: %s", canonical, exc)
        raise NoMarketDataError(symbol, canonical, f"akshare error: {exc}") from exc

    if frame.empty:
        raise NoMarketDataError(
            symbol, canonical, f"no rows between {start_date} and {end_date}"
        )
    return frame


def get_stock_data(
    symbol: Annotated[str, "ticker symbol of the company"],
    start_date: Annotated[str, "Start date in yyyy-mm-dd format"],
    end_date: Annotated[str, "End date in yyyy-mm-dd format"],
) -> str:
    """A-share OHLCV as a CSV string with a provenance header."""
    datetime.strptime(start_date, "%Y-%m-%d")
    datetime.strptime(end_date, "%Y-%m-%d")
    canonical = _require_a_share(symbol)

    data = fetch_a_share_ohlcv(symbol, start_date, end_date)
    _assert_ohlcv_not_stale(data, end_date, symbol, canonical)

    for col in ("Open", "High", "Low", "Close", "Adj Close"):
        if col in data.columns:
            data[col] = data[col].round(2)

    csv_string = data.to_csv(index=False)
    label = canonical if canonical == symbol.upper() else f"{canonical} (from {symbol})"
    header = f"# Stock data for {label} from {start_date} to {end_date}\n"
    header += f"# Vendor: akshare (Eastmoney)\n"
    header += f"# Total records: {len(data)}\n"
    header += f"# Data retrieved on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
    return header + csv_string


def get_indicators(
    symbol: Annotated[str, "ticker symbol of the company"],
    indicator: Annotated[str, "technical indicator to get the analysis and report of"],
    curr_date: Annotated[str, "The current trading date you are trading on, YYYY-mm-dd"],
    look_back_days: Annotated[int, "how many days to look back"],
) -> str:
    """Technical indicators for A-shares, computed via stockstats on akshare OHLCV."""
    # Local import keeps the yfinance indicator catalog as the single source of
    # supported names / tip text without circular import at module load.
    from .y_finance import get_stock_stats_indicators_window

    _require_a_share(symbol)
    _require_akshare()
    # get_stock_stats_indicators_window → load_ohlcv, which routes A-shares to
    # akshare when prefer_akshare_for_a_shares is enabled (see stockstats_utils).
    return get_stock_stats_indicators_window(symbol, indicator, curr_date, look_back_days)


def _info_map(symbol_code: str) -> dict:
    ak = _require_akshare()
    info = ak.stock_individual_info_em(symbol=symbol_code)
    if info is None or info.empty:
        return {}
    # Columns are typically item / value
    item_col = "item" if "item" in info.columns else info.columns[0]
    value_col = "value" if "value" in info.columns else info.columns[1]
    return {
        str(row[item_col]).strip(): row[value_col]
        for _, row in info.iterrows()
        if pd.notna(row[item_col])
    }


def get_fundamentals(
    ticker: Annotated[str, "ticker symbol of the company"],
    curr_date: Annotated[str, "current date (not used for snapshot APIs)"] = None,
) -> str:
    """Company snapshot + latest financial-analysis indicators from Eastmoney."""
    ak = _require_akshare()
    canonical = _require_a_share(ticker)
    if is_a_share_index(canonical):
        raise NoMarketDataError(ticker, canonical, "indexes have no company fundamentals")

    code = a_share_code(canonical)
    try:
        mapping = _info_map(code)
    except Exception as exc:
        raise NoMarketDataError(ticker, canonical, f"akshare info error: {exc}") from exc

    if not mapping:
        raise NoMarketDataError(ticker, canonical, "no fundamentals returned")

    field_map = [
        ("Name", "股票简称"),
        ("Code", "股票代码"),
        ("Industry", "行业"),
        ("Listing Date", "上市时间"),
        ("Latest Price", "最新"),
        ("Total Shares", "总股本"),
        ("Float Shares", "流通股"),
        ("Market Cap", "总市值"),
        ("Float Cap", "流通市值"),
    ]
    lines = [f"{label}: {mapping[key]}" for label, key in field_map if key in mapping]

    try:
        indicators = ak.stock_financial_analysis_indicator(symbol=code)
        if indicators is not None and not indicators.empty:
            latest = indicators.iloc[-1]
            date_label = latest.get("日期", "")
            lines.append(f"Financial Indicator Date: {date_label}")
            for col in indicators.columns:
                if col == "日期":
                    continue
                val = latest.get(col)
                if pd.notna(val):
                    lines.append(f"{col}: {val}")
    except Exception as exc:
        logger.warning("akshare financial indicators failed for %s: %s", canonical, exc)

    if not lines:
        raise NoMarketDataError(ticker, canonical, "no fundamental fields returned")

    header = f"# Company Fundamentals for {canonical}\n"
    header += "# Vendor: akshare (Eastmoney)\n"
    header += f"# Data retrieved on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
    return header + "\n".join(lines)


def _financial_abstract_csv(
    ticker: str,
    *,
    title: str,
    curr_date: str | None = None,
    max_periods: int = 8,
) -> str:
    ak = _require_akshare()
    canonical = _require_a_share(ticker)
    if is_a_share_index(canonical):
        raise NoMarketDataError(ticker, canonical, "indexes have no financial statements")

    code = a_share_code(canonical)
    try:
        data = ak.stock_financial_abstract(symbol=code)
    except Exception as exc:
        raise NoMarketDataError(
            ticker, canonical, f"akshare financial abstract error: {exc}"
        ) from exc

    if data is None or data.empty:
        raise NoMarketDataError(ticker, canonical, "no financial abstract data")

    # Columns after the metric labels are period dates like 20260331.
    meta_cols = [c for c in data.columns if not str(c).isdigit()]
    period_cols = [c for c in data.columns if str(c).isdigit()]
    period_cols = sorted(period_cols, reverse=True)

    if curr_date:
        cutoff = pd.Timestamp(curr_date).strftime("%Y%m%d")
        period_cols = [c for c in period_cols if str(c) <= cutoff]

    period_cols = period_cols[:max_periods]
    if not period_cols:
        raise NoMarketDataError(ticker, canonical, "no financial periods on or before curr_date")

    view = data[meta_cols + period_cols]
    csv_string = view.to_csv(index=False)
    header = f"# {title} for {canonical}\n"
    header += "# Vendor: akshare financial abstract (Eastmoney)\n"
    header += "# Note: P0 summary metrics by report period — not a full statutory filing.\n"
    header += f"# Data retrieved on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
    return header + csv_string


def get_balance_sheet(
    ticker: Annotated[str, "ticker symbol of the company"],
    freq: Annotated[str, "frequency of data: 'annual' or 'quarterly'"] = "quarterly",
    curr_date: Annotated[str, "current date in YYYY-MM-DD format"] = None,
) -> str:
    del freq  # abstract API is mixed-period; filter by curr_date only
    return _financial_abstract_csv(
        ticker, title="Balance Sheet / Financial Abstract", curr_date=curr_date
    )


def get_cashflow(
    ticker: Annotated[str, "ticker symbol of the company"],
    freq: Annotated[str, "frequency of data: 'annual' or 'quarterly'"] = "quarterly",
    curr_date: Annotated[str, "current date in YYYY-MM-DD format"] = None,
) -> str:
    del freq
    return _financial_abstract_csv(
        ticker, title="Cash Flow / Financial Abstract", curr_date=curr_date
    )


def get_income_statement(
    ticker: Annotated[str, "ticker symbol of the company"],
    freq: Annotated[str, "frequency of data: 'annual' or 'quarterly'"] = "quarterly",
    curr_date: Annotated[str, "current date in YYYY-MM-DD format"] = None,
) -> str:
    del freq
    return _financial_abstract_csv(
        ticker, title="Income Statement / Financial Abstract", curr_date=curr_date
    )


def get_news(
    ticker: Annotated[str, "ticker symbol of the company"],
    start_date: Annotated[str, "Start date in yyyy-mm-dd format"],
    end_date: Annotated[str, "End date in yyyy-mm-dd format"],
) -> str:
    """Eastmoney news headlines for an A-share ticker."""
    ak = _require_akshare()
    canonical = _require_a_share(ticker)
    if is_a_share_index(canonical):
        # Index pages often lack per-symbol news; signal no-data for fallback.
        raise NoMarketDataError(ticker, canonical, "no per-index news via akshare")

    code = a_share_code(canonical)
    try:
        news = ak.stock_news_em(symbol=code)
    except Exception as exc:
        raise NoMarketDataError(ticker, canonical, f"akshare news error: {exc}") from exc

    if news is None or news.empty:
        raise NoMarketDataError(ticker, canonical, "no news returned")

    df = news.copy()
    time_col = "发布时间" if "发布时间" in df.columns else None
    if time_col:
        parsed = pd.to_datetime(df[time_col], errors="coerce")
        start_ts = pd.Timestamp(start_date)
        end_ts = pd.Timestamp(end_date) + pd.Timedelta(days=1) - pd.Timedelta(seconds=1)
        mask = (parsed >= start_ts) & (parsed <= end_ts)
        # If the vendor only returns a recent window with no overlap, keep the
        # recent rows rather than emitting empty — still better than Yahoo CN news.
        if mask.any():
            df = df.loc[mask]

    rows = []
    for _, row in df.head(30).iterrows():
        title = row.get("新闻标题", "")
        content = row.get("新闻内容", "")
        published = row.get("发布时间", "")
        source = row.get("文章来源", "")
        link = row.get("新闻链接", "")
        rows.append(
            f"### {title}\n"
            f"- Published: {published}\n"
            f"- Source: {source}\n"
            f"- URL: {link}\n"
            f"- Summary: {content}\n"
        )

    if not rows:
        raise NoMarketDataError(ticker, canonical, "no news in requested window")

    header = f"# News for {canonical} ({start_date} → {end_date})\n"
    header += "# Vendor: akshare (Eastmoney)\n\n"
    return header + "\n".join(rows)


def get_insider_transactions(
    ticker: Annotated[str, "ticker symbol of the company"],
) -> str:
    """A-shares do not use US Form-4 insider feeds; return an explicit notice."""
    canonical = _require_a_share(ticker)
    return (
        f"No US-style insider transactions feed for A-share '{canonical}'. "
        "Mainland disclosure uses executive/major-shareholder holding-change reports; "
        "that adapter is not wired in P0. Do not fabricate insider activity."
    )


def resolve_a_share_identity(ticker: str) -> dict:
    """Best-effort identity dict for ``resolve_instrument_identity``."""
    try:
        canonical = _require_a_share(ticker)
    except NoMarketDataError:
        return {}
    if is_a_share_index(canonical):
        return {
            "company_name": f"Index {canonical}",
            "exchange": "SSE" if canonical.endswith(".SS") else "SZSE",
            "quote_type": "INDEX",
            "industry": "Index",
        }

    code = a_share_code(canonical)
    try:
        mapping = _info_map(code)
    except Exception as exc:
        logger.debug("akshare identity lookup failed for %s: %s", ticker, exc)
        return {}

    identity: dict[str, str] = {}
    name = mapping.get("股票简称")
    if name:
        identity["company_name"] = str(name)
    industry = mapping.get("行业")
    if industry:
        identity["industry"] = str(industry)
        identity["sector"] = str(industry)
    identity["exchange"] = "SSE" if canonical.endswith(".SS") else "SZSE"
    identity["quote_type"] = "EQUITY"
    return identity


def fetch_close_series(symbol: str, start_date: str, end_date: str) -> pd.Series:
    """Close prices indexed by date for reflection / alpha calculations."""
    frame = fetch_a_share_ohlcv(symbol, start_date, end_date)
    series = frame.set_index("Date")["Close"].sort_index()
    series.index = pd.to_datetime(series.index).tz_localize(None)
    return series
