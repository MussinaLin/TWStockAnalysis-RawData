"""發行股數：TWSE OpenAPI 公司基本資料，與 `_get_issued_shares` 的每日刷新。"""

import pandas as pd
import pytest
import requests

from tw_stock_rawdata import run, sources
from tw_stock_rawdata.config import AppConfig
from tw_stock_rawdata.prepare import prepare_twse_issued_shares
from tw_stock_rawdata.sources import DataUnavailableError

CONFIG = AppConfig(database_url="postgresql://x", use_db=True)
SESSION = requests.Session()  # 只當參數傳遞，請求都被 monkeypatch 掉

# TWSE OpenAPI t187ap03_L 的實際欄名（2026-12-04 實測，節錄）。
OPENAPI_ROWS = [
    {
        "出表日期": "1151202", "公司代號": "4585", "公司名稱": "達明機器人股份有限公司",
        "公司簡稱": "達明", "普通股每股面額": "新台幣                 10.0000元",
        "實收資本額": "1057820000", "私募股數": "0",
        "已發行普通股數或TDR原股發行股數": "105782000",
    },
    {
        "出表日期": "1151202", "公司代號": "2408", "公司名稱": "南亞科技股份有限公司",
        "公司簡稱": "南亞科", "普通股每股面額": "新台幣                 10.0000元",
        "實收資本額": "34502058940", "私募股數": "351578000",
        "已發行普通股數或TDR原股發行股數": "3450205894",
    },
]


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def test_fetch_twse_company_basic_reads_openapi_json(monkeypatch) -> None:
    seen = {}

    def fake_get(session, url, params=None):
        seen["url"] = url
        return _Resp(OPENAPI_ROWS)

    monkeypatch.setattr(sources, "_http_get", fake_get)
    df = sources.fetch_twse_company_basic(SESSION)

    assert seen["url"].startswith("https://openapi.twse.com.tw/")
    assert list(df["公司代號"]) == ["4585", "2408"]


@pytest.mark.parametrize("payload", [[], {"stat": "error"}])
def test_fetch_twse_company_basic_rejects_empty_or_malformed(monkeypatch, payload) -> None:
    monkeypatch.setattr(sources, "_http_get", lambda session, url, params=None: _Resp(payload))
    with pytest.raises(DataUnavailableError):
        sources.fetch_twse_company_basic(SESSION)


def test_prepare_twse_issued_shares_on_openapi_columns() -> None:
    """已發行普通股數含私募股（2408 南亞科），與玩股網、鉅亨、HiStock 的分母一致。"""
    out = prepare_twse_issued_shares(pd.DataFrame(OPENAPI_ROWS))

    assert dict(zip(out["symbol"], out["issued_shares"])) == {
        "4585": 105_782_000, "2408": 3_450_205_894,
    }
    assert list(out["name"]) == ["達明", "南亞科"]


@pytest.fixture
def no_cache(monkeypatch):
    monkeypatch.setattr(run, "_issued_shares_cache", {})


def _api_df(rows: dict[str, int]) -> pd.DataFrame:
    return pd.DataFrame(
        [{"symbol": s, "name": "", "issued_shares": n} for s, n in rows.items()]
    )


def test_refreshes_from_api_even_when_db_has_values(monkeypatch, no_cache) -> None:
    """DB 有值也要打 API：既有股票的股數要跟著增資、減資更新，新股要補上。"""
    upserted = []
    monkeypatch.setattr(run, "load_stock_shares", lambda url: {"2408": 3_098_627_894, "9999": 5})
    monkeypatch.setattr(
        run, "_fetch_issued_shares_from_api",
        lambda session: _api_df({"2408": 3_450_205_894, "4585": 105_782_000}),
    )
    monkeypatch.setattr(run, "upsert_stock_shares", lambda url, df: upserted.append(len(df)))

    shares = run._get_issued_shares(SESSION, CONFIG)

    assert shares == {"2408": 3_450_205_894, "4585": 105_782_000, "9999": 5}
    assert upserted == [2]


def test_falls_back_to_db_when_api_fails(monkeypatch, no_cache) -> None:
    monkeypatch.setattr(run, "load_stock_shares", lambda url: {"2330": 25_932_364_970})
    monkeypatch.setattr(
        run, "_fetch_issued_shares_from_api",
        lambda session: pd.DataFrame(columns=["symbol", "name", "issued_shares"]),
    )
    monkeypatch.setattr(
        run, "upsert_stock_shares",
        lambda url, df: pytest.fail("API 失敗時不可寫 DB"),
    )

    assert run._get_issued_shares(SESSION, CONFIG) == {"2330": 25_932_364_970}


def test_api_called_once_per_process(monkeypatch, no_cache) -> None:
    calls = []
    monkeypatch.setattr(run, "load_stock_shares", lambda url: {})
    monkeypatch.setattr(
        run, "_fetch_issued_shares_from_api",
        lambda session: calls.append(1) or _api_df({"2330": 1}),
    )
    monkeypatch.setattr(run, "upsert_stock_shares", lambda url, df: None)

    run._get_issued_shares(SESSION, CONFIG)
    run._get_issued_shares(SESSION, CONFIG)

    assert calls == [1]
