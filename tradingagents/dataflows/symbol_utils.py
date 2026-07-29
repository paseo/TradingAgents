"""Symbol normalization and market-data error types for vendor calls.

Yahoo Finance (the default vendor) uses specific ticker conventions that
differ from the broker / TradingView / MT5 style symbols users often type:

    user types        Yahoo wants       why
    ---------------   ---------------   -----------------------------------
    XAUUSD, XAUUSD+   GC=F              gold has no forex pair on Yahoo;
                                        it is quoted as a COMEX future
    EURUSD            EURUSD=X          spot forex pairs take a ``=X`` suffix
    BTCUSD            BTC-USD           crypto pairs use a ``-`` separator
    SPX500, US500     ^GSPC             index CFDs map to Yahoo index symbols
    600519 / .SH      600519.SS         A-shares: Shanghai uses Yahoo ``.SS``
    000001.SZ         000001.SZ         Shenzhen keeps ``.SZ``

Passing the raw broker symbol to Yahoo returns an empty result, which the
agents previously received as free text and could hallucinate a price
around (see issue #781). Centralizing the mapping here means every yfinance
entry point resolves symbols the same way, and new instruments are added by
appending a table row rather than editing call sites.
"""

from __future__ import annotations

import logging
import re

# NoMarketDataError lives in the vendor-error taxonomy (errors.py); re-exported
# here for the many call sites that import it alongside normalize_symbol.
from .errors import NoMarketDataError as NoMarketDataError

logger = logging.getLogger(__name__)

# Pure 6-digit A-share / A-share-index codes (SSE / SZSE). Beijing (.BJ) is
# recognized when an explicit suffix is present but not auto-inferred from the
# bare code in P0 (see design 01).
_A_SHARE_CODE = re.compile(r"^\d{6}$")

# Shanghai-listed stock code prefixes (main + STAR). Index 000001 is SSE
# Composite when suffixed .SS, but the bare code 000001 is Ping An Bank (SZ) —
# bare-code inference therefore uses listing prefixes only.
_SSE_STOCK_PREFIXES = ("60", "68", "90")  # 90 = SSE B-shares (rare)
_SZSE_STOCK_PREFIXES = ("00", "30", "20")  # 20 = SZSE B-shares (rare)

# Well-known mainland index codes → (yahoo_suffix, akshare em symbol).
_A_SHARE_INDEXES = {
    "000001": (".SS", "sh000001"),  # SSE Composite (only with .SS/.SH)
    "399001": (".SZ", "sz399001"),  # SZSE Component
    "399006": (".SZ", "sz399006"),  # ChiNext
    "000300": (".SS", "sh000300"),  # CSI 300
    "000016": (".SS", "sh000016"),  # SSE 50
    "000688": (".SS", "sh000688"),  # STAR 50
}


# ISO-4217 codes common enough to appear in retail forex pairs. A bare
# six-letter symbol whose halves are BOTH in this set is treated as a spot
# forex pair and given Yahoo's ``=X`` suffix.
_FOREX_CURRENCIES = frozenset(
    {
        "USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD",
        "CNY", "CNH", "HKD", "SGD", "SEK", "NOK", "DKK", "PLN",
        "MXN", "ZAR", "TRY", "INR", "KRW", "BRL", "RUB", "THB",
    }
)

# Crypto bases that brokers quote against USD without a separator.
_CRYPTO_BASES = frozenset(
    {"BTC", "ETH", "SOL", "XRP", "ADA", "DOGE", "LTC", "BCH", "DOT", "AVAX", "LINK"}
)

# Explicit aliases for instruments whose broker symbol does not map to a
# Yahoo symbol by rule. Metals/energy resolve to their front-month future;
# index CFD names resolve to the underlying Yahoo index symbol. Extend by
# adding rows — no call site changes required.
_ALIASES = {
    # Precious metals (spot names -> COMEX/NYMEX futures)
    "XAUUSD": "GC=F", "XAU": "GC=F", "GOLD": "GC=F",
    "XAGUSD": "SI=F", "XAG": "SI=F", "SILVER": "SI=F",
    "XPTUSD": "PL=F", "XPDUSD": "PA=F",
    # Energy
    "WTICOUSD": "CL=F", "USOIL": "CL=F", "WTI": "CL=F",
    "BCOUSD": "BZ=F", "UKOIL": "BZ=F", "BRENT": "BZ=F",
    "NATGAS": "NG=F", "XNGUSD": "NG=F",
    "COPPER": "HG=F", "XCUUSD": "HG=F",
    # Index CFDs -> Yahoo index symbols
    "SPX500": "^GSPC", "US500": "^GSPC", "SPX": "^GSPC",
    "NAS100": "^NDX", "US100": "^NDX", "USTEC": "^NDX",
    "US30": "^DJI", "DJI30": "^DJI", "WS30": "^DJI",
    "GER40": "^GDAXI", "GER30": "^GDAXI", "DE40": "^GDAXI",
    "UK100": "^FTSE", "JP225": "^N225", "JPN225": "^N225",
    "FRA40": "^FCHI", "EU50": "^STOXX50E", "HK50": "^HSI",
}

# Yahoo symbols may contain letters, digits, and these structural characters.
_YAHOO_SAFE = re.compile(r"^[A-Za-z0-9._\-\^=]+$")


# Crypto quote currencies that all map to Yahoo's USD pair. Yahoo lists only
# ``<BASE>-USD`` (not the USDT/USDC stablecoin pairs), so a broker symbol quoted
# in any of these resolves to ``-USD`` (#982). Longest first so ``USDT``/``USDC``
# match before the ``USD`` substring.
_CRYPTO_QUOTES = ("USDT", "USDC", "USD")


def crypto_base(raw: str) -> str | None:
    """Return the crypto base (e.g. ``BTC``) for a known USD/USDT/USDC-quoted
    crypto symbol in any form the pipeline may hold — ``BTC-USD``, ``BTCUSD``,
    ``BTC-USDT`` — or None for non-crypto symbols. Purely syntactic.
    """
    if not isinstance(raw, str):
        return None
    compact = raw.strip().upper().rstrip("+").replace("-", "")
    for quote in _CRYPTO_QUOTES:
        if compact.endswith(quote):
            base = compact[: -len(quote)]
            return base if base in _CRYPTO_BASES else None
    return None


def _normalize_crypto(s: str) -> str | None:
    """Return ``<BASE>-USD`` for a known USD/USDT/USDC-quoted crypto, else None."""
    base = crypto_base(s)
    return f"{base}-USD" if base else None


def _infer_a_share_suffix(code: str) -> str | None:
    """Return ``.SS`` / ``.SZ`` for a bare 6-digit A-share stock code, else None.

    Index codes like ``000001`` are ambiguous without a suffix (SSE Composite
    vs Ping An Bank) and are *not* inferred here — callers must pass ``.SS``
    or ``.SZ`` explicitly for those.
    """
    if not _A_SHARE_CODE.fullmatch(code):
        return None
    if code.startswith(_SSE_STOCK_PREFIXES):
        return ".SS"
    if code.startswith(_SZSE_STOCK_PREFIXES):
        return ".SZ"
    return None


def normalize_a_share_symbol(raw: str) -> str | None:
    """Return canonical Yahoo-style A-share symbol (``.SS``/``.SZ``) or None.

    Accepts ``600519``, ``600519.SS``, ``600519.SH``, ``000001.SZ``, and the
    common mainland index tickers with an explicit exchange suffix. ``.SH`` is
    normalized to Yahoo's ``.SS``. Purely syntactic.
    """
    if not isinstance(raw, str) or not raw.strip():
        return None

    s = raw.strip().upper().rstrip("+")

    if s.endswith(".SH"):
        code = s[:-3]
        if _A_SHARE_CODE.fullmatch(code):
            return f"{code}.SS"
        return None

    if s.endswith(".SS") or s.endswith(".SZ"):
        code, suffix = s[:-3], s[-3:]
        if _A_SHARE_CODE.fullmatch(code):
            return f"{code}{suffix}"
        return None

    # Bare 6-digit stock codes (not ambiguous indexes).
    suffix = _infer_a_share_suffix(s)
    if suffix:
        return f"{s}{suffix}"
    return None


def is_a_share_symbol(raw: str) -> bool:
    """True when ``raw`` denotes a mainland A-share equity or A-share index."""
    return normalize_a_share_symbol(raw) is not None


def a_share_code(raw: str) -> str | None:
    """Return the 6-digit code for an A-share symbol, or None."""
    canonical = normalize_a_share_symbol(raw)
    if canonical is None:
        return None
    return canonical.split(".")[0]


def a_share_akshare_symbol(raw: str) -> str | None:
    """Return the Eastmoney/akshare symbol for hist/info APIs.

    Equities → bare ``600519``. Known indexes → ``sh000001`` / ``sz399001``.
    """
    canonical = normalize_a_share_symbol(raw)
    if canonical is None:
        return None
    code, suffix = canonical.split(".")
    index = _A_SHARE_INDEXES.get(code)
    if index is not None and f".{suffix}" == index[0]:
        return index[1]
    return code


def a_share_em_prefixed(raw: str) -> str | None:
    """Return ``SH600519`` / ``SZ000001`` form used by some EM report APIs."""
    canonical = normalize_a_share_symbol(raw)
    if canonical is None:
        return None
    code, suffix = canonical.split(".")
    exchange = "SH" if suffix == "SS" else suffix  # SS → SH for Eastmoney
    return f"{exchange}{code}"


def is_a_share_index(raw: str) -> bool:
    """True when ``raw`` is a known mainland index (e.g. ``000001.SS``)."""
    canonical = normalize_a_share_symbol(raw)
    if canonical is None:
        return False
    code, suffix = canonical.split(".")
    index = _A_SHARE_INDEXES.get(code)
    return index is not None and f".{suffix}" == index[0]


def normalize_symbol(raw: str) -> str:
    """Map a user/broker symbol to its canonical Yahoo Finance symbol.

    Resolution order (first match wins):
      1. Explicit alias table (metals, energy, index CFDs).
      2. Crypto rule: a known crypto base quoted in USD/USDT/USDC (dashed or
         not) -> ``BASE-USD``.
      3. A-share rule: ``.SH``→``.SS``, bare SSE/SZSE stock codes get a suffix.
      4. Forex rule: six letters that are two ISO currency codes -> ``PAIR=X``.
      5. Otherwise the upper-cased symbol is returned unchanged (plain
         equities, ETFs, Yahoo-native symbols like ``GC=F`` or ``^GSPC``).

    A trailing ``+`` (broker CFD marker, e.g. ``XAUUSD+``) is stripped before
    matching. The function is purely syntactic — it performs no network
    calls — so it is safe to apply on every request.
    """
    if not isinstance(raw, str) or not raw.strip():
        return raw

    s = raw.strip().upper()
    # Broker CFD/qualifier suffixes Yahoo never uses.
    s = s.rstrip("+")

    crypto = _normalize_crypto(s)
    a_share = normalize_a_share_symbol(s)
    if s in _ALIASES:
        canonical = _ALIASES[s]
    elif crypto is not None:
        canonical = crypto
    elif a_share is not None:
        canonical = a_share
    elif len(s) == 6 and s[:3] in _FOREX_CURRENCIES and s[3:] in _FOREX_CURRENCIES:
        canonical = f"{s}=X"
    else:
        canonical = s

    if canonical != raw.strip().upper():
        logger.info("Resolved symbol %r to Yahoo symbol %r", raw, canonical)
    return canonical


def is_yahoo_safe(symbol: str) -> bool:
    """True when ``symbol`` only contains characters Yahoo symbols use."""
    return bool(symbol) and _YAHOO_SAFE.fullmatch(symbol) is not None
