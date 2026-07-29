"""AkShare A-share vendor + market-aware routing (design 01)."""

from __future__ import annotations

import copy
import unittest
from unittest import mock

import pandas as pd
import pytest

import tradingagents.dataflows.config as config_module
import tradingagents.default_config as default_config
from tradingagents.dataflows import akshare_china, interface
from tradingagents.dataflows.config import set_config
from tradingagents.dataflows.errors import NoMarketDataError, VendorNotConfiguredError
from tradingagents.dataflows.symbol_utils import normalize_symbol


def _reset_config():
    config_module._config = copy.deepcopy(default_config.DEFAULT_CONFIG)


def _ohlcv_frame():
    dates = pd.date_range("2026-07-01", periods=5, freq="B")
    return pd.DataFrame(
        {
            "Date": dates,
            "Open": [100.0, 101.0, 102.0, 103.0, 104.0],
            "High": [101.0, 102.0, 103.0, 104.0, 105.0],
            "Low": [99.0, 100.0, 101.0, 102.0, 103.0],
            "Close": [100.5, 101.5, 102.5, 103.5, 104.5],
            "Volume": [1000, 1100, 1200, 1300, 1400],
            "Adj Close": [100.5, 101.5, 102.5, 103.5, 104.5],
        }
    )


@pytest.mark.unit
class TestAkshareVendorGuards(unittest.TestCase):
    def test_non_a_share_raises_no_market_data(self):
        with self.assertRaises(NoMarketDataError) as ctx:
            akshare_china.get_stock_data("AAPL", "2026-07-01", "2026-07-10")
        self.assertIn("not a mainland A-share", str(ctx.exception))

    def test_missing_akshare_is_vendor_not_configured(self):
        with mock.patch.dict("sys.modules", {"akshare": None}):
            with mock.patch(
                "tradingagents.dataflows.akshare_china._require_akshare",
                side_effect=VendorNotConfiguredError("akshare is not installed"),
            ):
                with self.assertRaises(VendorNotConfiguredError):
                    akshare_china.fetch_a_share_ohlcv("600519.SS", "2026-07-01", "2026-07-10")


@pytest.mark.unit
class TestAkshareStockData(unittest.TestCase):
    @mock.patch.object(akshare_china, "fetch_a_share_ohlcv", return_value=_ohlcv_frame())
    def test_stock_data_header_names_akshare(self, _fetch):
        text = akshare_china.get_stock_data("600519.SH", "2026-07-01", "2026-07-10")
        self.assertIn("Vendor: akshare", text)
        self.assertIn("600519.SS", text)
        self.assertIn("Close", text)


@pytest.mark.unit
class TestAShareVendorRouting(unittest.TestCase):
    def setUp(self):
        _reset_config()

    def tearDown(self):
        _reset_config()

    def test_a_share_prefers_akshare_before_yfinance(self):
        set_config(
            {
                "data_vendors": {"core_stock_apis": "yfinance"},
                "prefer_akshare_for_a_shares": True,
            }
        )
        ak = mock.Mock(return_value="AK_DATA")
        yf = mock.Mock(return_value="YF_DATA")
        with mock.patch.dict(
            interface.VENDOR_METHODS,
            {"get_stock_data": {"akshare": ak, "yfinance": yf}},
            clear=False,
        ):
            result = interface.route_to_vendor(
                "get_stock_data", "600519.SS", "2026-07-01", "2026-07-10"
            )
        self.assertEqual(result, "AK_DATA")
        ak.assert_called_once()
        yf.assert_not_called()

    def test_us_symbol_does_not_prepend_akshare(self):
        set_config(
            {
                "data_vendors": {"core_stock_apis": "yfinance"},
                "prefer_akshare_for_a_shares": True,
            }
        )
        ak = mock.Mock(return_value="AK_DATA")
        yf = mock.Mock(return_value="YF_DATA")
        with mock.patch.dict(
            interface.VENDOR_METHODS,
            {"get_stock_data": {"akshare": ak, "yfinance": yf}},
            clear=False,
        ):
            result = interface.route_to_vendor(
                "get_stock_data", "AAPL", "2026-07-01", "2026-07-10"
            )
        self.assertEqual(result, "YF_DATA")
        ak.assert_not_called()

    def test_prefer_flag_off_respects_yfinance_only(self):
        set_config(
            {
                "data_vendors": {"core_stock_apis": "yfinance"},
                "prefer_akshare_for_a_shares": False,
            }
        )
        ak = mock.Mock(return_value="AK_DATA")
        yf = mock.Mock(return_value="YF_DATA")
        with mock.patch.dict(
            interface.VENDOR_METHODS,
            {"get_stock_data": {"akshare": ak, "yfinance": yf}},
            clear=False,
        ):
            result = interface.route_to_vendor(
                "get_stock_data", "600519.SS", "2026-07-01", "2026-07-10"
            )
        self.assertEqual(result, "YF_DATA")
        ak.assert_not_called()

    def test_akshare_fallback_to_configured_yfinance(self):
        set_config(
            {
                "data_vendors": {"core_stock_apis": "yfinance"},
                "prefer_akshare_for_a_shares": True,
            }
        )
        ak = mock.Mock(side_effect=NoMarketDataError("600519.SS", "600519.SS", "boom"))
        yf = mock.Mock(return_value="YF_DATA")
        with mock.patch.dict(
            interface.VENDOR_METHODS,
            {"get_stock_data": {"akshare": ak, "yfinance": yf}},
            clear=False,
        ):
            result = interface.route_to_vendor(
                "get_stock_data", "600519", "2026-07-01", "2026-07-10"
            )
        self.assertEqual(result, "YF_DATA")
        self.assertEqual(normalize_symbol("600519"), "600519.SS")


@pytest.mark.unit
class TestAShareIdentity(unittest.TestCase):
    def setUp(self):
        _reset_config()
        from tradingagents.agents.utils.agent_utils import resolve_instrument_identity

        resolve_instrument_identity.cache_clear()

    def tearDown(self):
        _reset_config()
        from tradingagents.agents.utils.agent_utils import resolve_instrument_identity

        resolve_instrument_identity.cache_clear()

    def test_identity_uses_akshare_for_a_shares(self):
        set_config({"prefer_akshare_for_a_shares": True})
        from tradingagents.agents.utils import agent_utils

        with mock.patch.object(
            agent_utils,
            "yf",
        ) as yf_mod, mock.patch(
            "tradingagents.dataflows.akshare_china.resolve_a_share_identity",
            return_value={
                "company_name": "贵州茅台",
                "industry": "白酒Ⅱ",
                "exchange": "SSE",
                "quote_type": "EQUITY",
            },
        ):
            identity = agent_utils.resolve_instrument_identity("600519.SS")
        self.assertEqual(identity["company_name"], "贵州茅台")
        yf_mod.Ticker.assert_not_called()
