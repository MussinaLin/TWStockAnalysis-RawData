"""prepare_twse_3insti：T86 欄位對應（2026-11-20 實際回應的欄位與數值）。"""

import pandas as pd

from tw_stock_rawdata.prepare import prepare_twse_3insti

# T86 現行 19 欄，順序照實際回應。「外資自營商買賣超股數」（第 8 欄）排在
# 「自營商買賣超股數」（第 12 欄）前面，且字面上也含「自營商買賣超」。
T86_FIELDS = [
    "證券代號", "證券名稱",
    "外陸資買進股數(不含外資自營商)", "外陸資賣出股數(不含外資自營商)", "外陸資買賣超股數(不含外資自營商)",
    "外資自營商買進股數", "外資自營商賣出股數", "外資自營商買賣超股數",
    "投信買進股數", "投信賣出股數", "投信買賣超股數",
    "自營商買賣超股數",
    "自營商買進股數(自行買賣)", "自營商賣出股數(自行買賣)", "自營商買賣超股數(自行買賣)",
    "自營商買進股數(避險)", "自營商賣出股數(避險)", "自營商買賣超股數(避險)",
    "三大法人買賣超股數",
]


def _t86(rows: list[list[str]]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=T86_FIELDS)


def test_dealer_net_is_total_dealer_not_foreign_dealer():
    df = _t86([
        ["00981A", "主動統一台股增長", "107,321,721", "119,979,933", "-12,658,212",
         "0", "0", "0", "0", "0", "0", "34,808,814",
         "717,000", "12,504,000", "-11,787,000", "69,161,782", "22,565,968", "46,595,814",
         "22,150,602"],
        ["1514", "亞力", "1,098,151", "593,512", "504,639",
         "0", "0", "0", "0", "0", "0", "-6,074",
         "2,000", "1,000", "1,000", "10,369", "17,443", "-7,074", "498,565"],
    ])

    out = prepare_twse_3insti(df).set_index("symbol")

    assert out.loc["00981A", "dealer_net"] == 34_808_814
    assert out.loc["1514", "dealer_net"] == -6_074
    assert out.loc["00981A", "foreign_net"] == -12_658_212
    assert out.loc["1514", "trust_net"] == 0


def test_dealer_net_ignores_nonzero_foreign_dealer():
    """外資自營商有值時，dealer_net 仍取自營商合計，foreign_net 仍不含外資自營商。"""
    df = _t86([
        ["2330", "台積電", "10,000", "4,000", "6,000",
         "500", "200", "300", "0", "0", "0", "-1,234",
         "0", "0", "0", "0", "1,234", "-1,234", "5,066"],
    ])

    out = prepare_twse_3insti(df).set_index("symbol")

    assert out.loc["2330", "dealer_net"] == -1_234
    assert out.loc["2330", "foreign_net"] == 6_000
