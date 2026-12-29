"""핵심 서버 로직 단위 테스트 (서버·키 없이 실행): python -m unittest discover -s tests -v"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import alert_notifier as A
import backup
import kb_client


def _write(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


def _read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _left(path):
    return [(i["code"], {k: i[k] for k in ("alertUp", "alertDown") if k in i}) for g in _read(path)["groups"] for i in g["items"]]


class AlertTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.f = os.path.join(self.dir, "w.json")
        self.data = {"groups": [
            {"name": "a", "items": [{"code": "005930", "name": "삼성전자", "alertUp": 100000, "alertDown": 50000},
                                    {"code": "CR.KRW-BTC", "name": "비트코인", "alertUp": 200000000}]},
            {"name": "b", "items": [{"code": "005930", "name": "삼성전자", "alertUp": 100000},
                                    {"code": "US.AAPL", "name": "애플", "alertDown": 150.5}]}], "active": 0}
        _write(self.f, self.data)
        self.prices = {"005930": ("삼성전자", 101000), "CR.KRW-BTC": ("비트코인", 150000000), "US.AAPL": ("애플", 149)}
        A._fired.clear()

    def test_fires_once_and_clears_only_reached(self):
        msgs = []
        n = A.scan_once(self.f, lambda c: self.prices, msgs.append, now=1000)
        self.assertEqual(n, 2)   # 삼성전자 목표가(두 그룹이어도 한 번), 애플 손절가
        left = dict(_left(self.f)[1:2])   # 비트코인은 아직 안 닿아 유지
        self.assertEqual(left["CR.KRW-BTC"], {"alertUp": 200000000})
        self.assertEqual(_left(self.f)[0][1], {"alertDown": 50000})

    def test_resave_does_not_refire(self):
        A.scan_once(self.f, lambda c: self.prices, lambda t: None, now=1000)
        _write(self.f, self.data)   # 화면이 예전 목록을 다시 저장
        msgs = []
        self.assertEqual(A.scan_once(self.f, lambda c: self.prices, msgs.append, now=1100), 0)
        self.assertEqual(msgs, [])
        self.assertNotIn("alertUp", _left(self.f)[0][1])   # 재알림 없이 다시 지움

    def test_send_failure_keeps_alerts(self):
        def bad(_):
            raise OSError("net")
        self.assertEqual(A.scan_once(self.f, lambda c: self.prices, bad, now=2000), 0)
        self.assertEqual(_read(self.f), self.data)


class BackupTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.f = os.path.join(self.dir, "w.json")
        self.b = os.path.join(self.dir, "backups")

    def test_snapshot_and_keep_limit(self):
        _write(self.f, {"groups": [{"name": "a", "items": []}]})
        for d in range(1, 10):
            self.assertTrue(backup.snapshot(self.f, self.b, today=f"2026120{d}", keep=7))
        self.assertEqual(len(os.listdir(self.b)), 7)
        self.assertNotIn("watchlists-20261201.json", os.listdir(self.b))   # 가장 오래된 것부터 지워짐

    def test_same_day_same_content_skips(self):
        _write(self.f, {"groups": [{"name": "a", "items": []}]})
        self.assertTrue(backup.snapshot(self.f, self.b, today="20261207"))
        self.assertIsNone(backup.snapshot(self.f, self.b, today="20261207"))

    def test_empty_or_broken_source_does_not_overwrite(self):
        _write(self.f, {"groups": [{"name": "a", "items": []}]})
        backup.snapshot(self.f, self.b, today="20261207")
        _write(self.f, {})
        self.assertIsNone(backup.snapshot(self.f, self.b, today="20261207"))
        self.assertTrue(_read(os.path.join(self.b, "watchlists-20261207.json"))["groups"])
        with open(self.f, "w") as f:
            f.write("{깨진")
        self.assertIsNone(backup.snapshot(self.f, self.b, today="20261207"))


class KbMergeTest(unittest.TestCase):
    def _part(self, holdings):
        cost = sum(h["qty"] * h["avg"] for h in holdings)
        val = sum(h["val"] for h in holdings)
        p = {k: 0 for k in kb_client._SUM_KEYS}
        p.update({"total": val, "stock_val": val, "cost": cost, "pnl": val - cost,
                  "rate": 0, "cash_d2": 0, "holdings": holdings})
        return p

    def test_same_stock_sums_qty_and_weighted_avg(self):
        h1 = {"code": "005930", "name": "삼성전자", "kind": "ST", "qty": 10, "avg": 100.0, "price": 120.0, "val": 1200.0, "pnl": 200.0}
        h2 = {"code": "005930", "name": "삼성전자", "kind": "ST", "qty": 30, "avg": 200.0, "price": 120.0, "val": 3600.0, "pnl": -2400.0}
        h3 = {"code": "005380", "name": "현대차", "kind": "ST", "qty": 5, "avg": 50.0, "price": 60.0, "val": 300.0, "pnl": 50.0}
        out = kb_client.merge_accounts([("A", self._part([h1])), ("B", self._part([h2, h3]))])
        by = {h["code"]: h for h in out["holdings"]}
        self.assertEqual(by["005930"]["qty"], 40)
        self.assertEqual(by["005930"]["avg"], 175.0)   # (10*100 + 30*200) / 40
        self.assertEqual(len(by["005930"]["accs"]), 2)
        self.assertEqual(by["005380"]["qty"], 5)   # 한 계좌에만 있는 종목은 그대로


class NqFuturesParseTest(unittest.TestCase):
    def _j(self, **meta):
        m = {"regularMarketPrice": 26427.5, "chartPreviousClose": 26322.5, "regularMarketTime": 1000}
        m.update(meta)
        return {"chart": {"result": [{"meta": m}]}}

    def test_change_rate_delay(self):
        import futures_client
        d = futures_client.parse_chart(self._j(), 1611)
        self.assertEqual(d["change"], 105.0)
        self.assertEqual(d["rate"], 0.4)
        self.assertEqual(d["delay"], 611)

    def test_missing_value_raises(self):
        import futures_client
        with self.assertRaises(ValueError):
            futures_client.parse_chart(self._j(regularMarketPrice=None), 2000)


class KbOrdersTest(unittest.TestCase):
    def test_parse_orders(self):
        body = {"Record1": [{"ordr_no": "0060000714", "orgn_ordr_no": "0000000000", "stnd_is_no": "A005930", "hngl_shrt_nm": "삼성전자 ",
                             "trd_dl_ccd_nm": "매수", "ordr_ccd": "지정가", "ordr_uprc": "000000000000220000", "ordr_q": "000000000000000001",
                             "tl_ccls_q": "000000000000000000", "nccls_q": "000000000000000001", "ccls_uprc": "000000000000000000",
                             "ordr_tm": "153015", "crct_cncl_ccd": "               ", "rfsl_rsn_nm": "        "}]}
        o = kb_client.parse_orders(body, "주계좌")[0]
        self.assertEqual((o["code"], o["name"], o["side"], o["price"], o["qty"], o["remain"], o["amend"]),
                         ("005930", "삼성전자", "buy", 220000.0, 1.0, 1.0, ""))


class KbAmendTest(unittest.TestCase):
    """정정·일부취소: 가짜 KB 응답으로 보내는 값과 거절 규칙만 확인 (실제 호출 없음)"""
    def setUp(self):
        import kb_client as k
        self.k, self.calls = k, []
        self._saved = (k.ACCOUNTS, k._call, k._order_log, os.environ.get("KB_ORDER_ENABLED"))
        k.ACCOUNTS = [{"id": "1", "name": "T"}]
        os.environ["KB_ORDER_ENABLED"] = "1"
        row = {"ordr_no": "0000000005", "orgn_ordr_no": "", "stnd_is_no": "A005930", "hngl_shrt_nm": "삼성", "trd_dl_ccd_nm": "매수",
               "ordr_ccd": "지정가", "ordr_uprc": "76000", "ordr_q": "10", "nccls_q": "10", "tl_ccls_q": "0", "crct_cncl_ccd": "", "ordr_tm": "100000"}
        def fake(acc, api, params):
            self.calls.append((api, params))
            return {"Record1": [row]} if api == "ssqm2341" else {"o_msg": "ok", "ordr_no": "6"}
        k._call, k._order_log = fake, lambda r: None

    def tearDown(self):
        k = self.k
        k.ACCOUNTS, k._call, k._order_log = self._saved[:3]
        if self._saved[3] is None: os.environ.pop("KB_ORDER_ENABLED", None)
        else: os.environ["KB_ORDER_ENABLED"] = self._saved[3]

    def sent(self):
        return [c for c in self.calls if c[0] != "ssqm2341"]

    def test_amend_all_and_part(self):
        self.k.amend_order("1", "0000000005", "005930", 77000)
        self.assertEqual(self.sent()[-1], ("ssam1805", {"mkt_tm_clsf": "1", "is_cd": "005930", "ordr_q": "", "ordr_uprc": "77000", "ordr_ccd": "00", "crct_clsf": "2", "orgn_ordr_no": "0000000005"}))
        self.k.amend_order("1", "0000000005", "005930", 77000, 4, "part")
        p = self.sent()[-1][1]
        self.assertEqual((p["crct_clsf"], p["ordr_q"]), ("1", "4"))

    def test_amend_refused(self):
        for args in [("1", "0000000005", "005930", 90000), ("1", "0000000005", "005930", 76000), ("1", "0000000005", "005930", 77000, 10, "part"),
                     ("1", "0000000005", "005930", 77000, 0, "part"), ("1", "0000000005", "000660", 77000), ("9", "0000000005", "005930", 77000)]:
            with self.assertRaises(RuntimeError):
                self.k.amend_order(*args)
        self.assertEqual(self.sent(), [])

    def test_amend_limits(self):
        self.k.amend_order("1", "0000000005", "005930", 90000, limits=(53000, 98000))   # 상·하한가 안이면 원래 가격에서 많이 벗어나도 허용
        self.assertEqual(self.sent()[-1][1]["ordr_uprc"], "90000")
        for bad in (99000, 52000):
            with self.assertRaises(RuntimeError):
                self.k.amend_order("1", "0000000005", "005930", bad, limits=(53000, 98000))

    def test_cancel_part_and_disabled(self):
        self.k.cancel_order("1", "0000000005", "005930", 3)
        self.assertEqual(self.sent()[-1][1]["crct_clsf"], "1")
        self.k.cancel_order("1", "0000000005", "005930", 10)   # 미체결 이상이면 전부취소
        self.assertEqual(self.sent()[-1][1]["crct_clsf"], "2")
        os.environ["KB_ORDER_ENABLED"] = "0"
        n = len(self.sent())
        with self.assertRaises(RuntimeError):
            self.k.amend_order("1", "0000000005", "005930", 77000)
        self.assertEqual(len(self.sent()), n)


class FeatureRankTest(unittest.TestCase):
    """특징 순위(신고가·외국인 순매수 등)와 실현손익 파싱 (KIS·KB 호출은 가짜로 바꿔 시험)"""
    def setUp(self):
        import kis_client
        self.K = kis_client
        self.old = kis_client._kis_get
        kis_client._EXTRA_CACHE.clear()

    def tearDown(self):
        self.K._kis_get = self.old
        self.K._EXTRA_CACHE.clear()

    def test_frgn_sorted_by_amount_and_fields(self):
        rows = [{"mksc_shrn_iscd": "000001", "hts_kor_isnm": "A", "stck_prpr": "1000", "prdy_vrss": "10", "prdy_vrss_sign": "2", "prdy_ctrt": "1.0", "acml_vol": "5", "frgn_ntby_qty": "10", "frgn_ntby_tr_pbmn": "5"},
                {"mksc_shrn_iscd": "000002", "hts_kor_isnm": "B", "stck_prpr": "2000", "prdy_vrss": "20", "prdy_vrss_sign": "5", "prdy_ctrt": "2.0", "acml_vol": "6", "frgn_ntby_qty": "20", "frgn_ntby_tr_pbmn": "50"}]
        seen = {}
        def fake(tr, path, params):
            seen["tr"], seen["p"] = tr, params
            return 200, {"rt_cd": "0", "output": rows}
        self.K._kis_get = fake
        out = self.K.get_feature_rank("frgn", "kospi")["rows"]
        self.assertEqual(seen["tr"], "FHPTJ04400000")
        self.assertEqual(seen["p"]["FID_ETC_CLS_CODE"], "1")
        self.assertEqual(seen["p"]["FID_INPUT_ISCD"], "0001")
        self.assertEqual([x["code"] for x in out], ["000002", "000001"])   # 순매수 대금 큰 순
        self.assertEqual(out[0]["rate"], -2.0)   # 하락 부호(5)는 음수
        self.assertEqual(out[0]["rank"], "1")

    def test_high_low_and_exp_params(self):
        calls = []
        def fake(tr, path, params):
            calls.append((tr, params))
            return 200, {"rt_cd": "0", "output": [{"mksc_shrn_iscd": "000001", "hts_kor_isnm": "A", "stck_prpr": "10", "new_hgpr": "11", "hprc_near_rate": "99.1", "new_lwpr": "9", "lwpr_near_rate": "101", "prdy_ctrt": "0", "prdy_vrss": "0", "cntg_vol": "7", "antc_tr_pbmn": "70"}]}
        self.K._kis_get = fake
        hi = self.K.get_feature_rank("high")["rows"][0]
        lo = self.K.get_feature_rank("low")["rows"][0]
        up = self.K.get_feature_rank("expup")["rows"][0]
        dn = self.K.get_feature_rank("expdown")["rows"][0]
        self.assertEqual((hi["m1"], hi["m2"]), (11.0, 99.1))
        self.assertEqual((lo["m1"], lo["m2"]), (9.0, 101.0))
        self.assertEqual((up["m1"], up["m2"]), (7.0, 70.0))
        self.assertEqual([c[1].get("fid_prc_cls_code") for c in calls[:2]], ["0", "1"])
        self.assertEqual([c[1].get("fid_rank_sort_cls_code") for c in calls[2:]], ["0", "3"])

    def test_power_drops_thin_products(self):
        """체결강도 순위: 거래가 거의 없는 상품(ETN 등)은 빼고, 서버 조회에도 거래량 하한을 건다"""
        mk = lambda c, price, vol, rt: {"stck_shrn_iscd": c, "hts_kor_isnm": c, "stck_prpr": str(price), "prdy_vrss": "0", "prdy_vrss_sign": "3", "prdy_ctrt": "0", "acml_vol": str(vol), "tday_rltv": str(rt)}
        etf = mk("KODEX 국고채3년", 61530, 60000, 135.0); etf["hts_kor_isnm"] = "KODEX 국고채3년"   # ETF(거래대금 충분)
        capped = mk("CAP001", 10000, 500000, 1000)   # 상한(1000%)에 붙은 것
        hk = mk("HK001", 70000, 100000, 118.0); hk["hts_kor_isnm"] = "HK이노엔"   # 이름이 HK로 시작해도 일반 종목
        rows = [mk("ETN001", 100905, 2587, 1000), mk("BIG001", 182300, 24000000, 135.2), mk("MID001", 5000, 120000, 120.0), etf, capped, hk]
        seen = {}
        def fake(tr, path, params):
            seen["p"] = params
            return 200, {"rt_cd": "0", "output": rows}
        self.K._kis_get = fake
        out = self.K.get_feature_rank("power")["rows"]
        self.assertEqual([x["code"] for x in out], ["BIG001", "MID001", "HK001"])   # ETF·ETN·상한(1000%)·거래 적은 것 제외
        self.assertEqual([x["rank"] for x in out], ["1", "2", "3"])
        self.assertEqual(seen["p"]["fid_vol_cnt"], str(self.K.FEAT_POWER_MIN_VOL))

    def test_power_excl_code_falls_back(self):
        """ETF·ETN 제외 코드를 KIS가 거부하면 예전 방식("0")으로 다시 요청한다"""
        calls = []
        def fake(tr, path, params):
            calls.append(params["fid_trgt_exls_cls_code"])
            if params["fid_trgt_exls_cls_code"] != "0":
                return 200, {"rt_cd": "1", "msg1": "bad param"}
            return 200, {"rt_cd": "0", "output": [{"stck_shrn_iscd": "000001", "hts_kor_isnm": "A", "stck_prpr": "100000", "prdy_vrss": "0", "prdy_vrss_sign": "3", "prdy_ctrt": "0", "acml_vol": "100000", "tday_rltv": "120"}]}
        self.K._kis_get = fake
        out = self.K.get_feature_rank("power")["rows"]
        self.assertEqual(calls, [self.K.FEAT_POWER_EXCL, "0"])
        self.assertEqual(len(out), 1)

    def test_realized_keeps_only_sells(self):
        old_call, old_acc = kb_client._call, kb_client.ACCOUNTS
        kb_client.ACCOUNTS = [{"id": "1", "name": "개인"}]
        buy = {"trd_dt": "20260105", "is_nm": "HPSP", "trd_dl_ccd": "02", "ccls_q": "000000005", "s_amt": "0", "rlztn_pl": "0", "shrt_is_cd": "A403870"}
        sell = {"trd_dt": "20260126", "is_nm": "HPSP", "trd_dl_ccd": "01", "ccls_q": "000000005", "ccls_uprc": "000036100", "b_uprc": "000034750",
                "b_amt": "0000000173750", "s_amt": "0000000180500", "fee": "000000410", "svrl_tx": "000000361", "rlztn_pl": "0000000005979", "yld": "000003.44", "shrt_is_cd": "A403870"}
        kb_client._call = lambda acc, api, body: {"Record1": [buy, sell], "nxt_key": "", "o_msg": "정상"}
        try:
            d = kb_client.get_realized("20260101", "20261231")
        finally:
            kb_client._call, kb_client.ACCOUNTS = old_call, old_acc
        self.assertEqual(len(d["items"]), 1)
        x = d["items"][0]
        self.assertEqual((x["pl"], x["yld"], x["qty"], x["sellPrice"], x["code"]), (5979.0, 3.44, 5.0, 36100.0, "403870"))
        with self.assertRaises(RuntimeError):
            kb_client.get_realized("20261231", "20260101")

class StockMinuteTest(unittest.TestCase):
    """국내 종목 당일 분 차트: 1분 행 -> 5분 봉, 쪽 이어 받기(캐시 이어붙임)"""

    @staticmethod
    def _row(h, px, vol=10, d="20261223"):
        return {"stck_bsop_date": d, "stck_cntg_hour": h, "stck_prpr": str(px), "stck_oprc": str(px - 1), "stck_hgpr": str(px + 2),
                "stck_lwpr": str(px - 2), "cntg_vol": str(vol)}

    def test_bars_group_into_five_minutes(self):
        import kis_client as K
        rows = {("20261223", f"09{m:02d}00"): self._row(f"09{m:02d}00", 100 + m) for m in range(0, 11)}
        rows[("20261223", "153000")] = self._row("153000", 120)
        rows[("20261223", "153500")] = self._row("153500", 999)      # 15:30 이후(시간외)는 제외
        bars = K._stock_min_bars(rows, "20261223")
        self.assertEqual([b["t"] for b in bars], ["09:00", "09:05", "09:10", "15:30"])
        self.assertEqual(bars[0]["open"], 99)            # 09:00 행의 시가
        self.assertEqual(bars[0]["close"], 104)          # 09:04 행의 종가
        self.assertEqual(bars[0]["volume"], 50)
        self.assertEqual(bars[3]["close"], 120)

    def test_pages_back_to_open_then_only_latest_page(self):
        import kis_client as K
        K.STOCK_MIN_CACHE.clear()
        minutes = [m for m in range(9 * 60, 12 * 60)]          # 09:00~11:59
        calls = []

        def fake(code, hour):
            calls.append(hour)
            hh = int(hour[:2]) * 60 + int(hour[2:4])
            got = [m for m in minutes if m <= hh][-30:][::-1]
            rows = [self._row(f"{m // 60:02d}{m % 60:02d}00", 1000 + m) for m in got]
            return 200, {"rt_cd": "0", "output1": {"stck_prdy_clpr": "990"}, "output2": rows}

        oldpre, K._is_preopen = K._is_preopen, lambda: False
        old, oldsleep, oldanc = K._fetch_stock_min_raw, K.time.sleep, K._stock_min_anchor
        K._fetch_stock_min_raw, K.time.sleep, K._stock_min_anchor = fake, lambda s: None, lambda: "153000"
        try:
            d = K.get_stock_minutes("005930")
            self.assertEqual(len(calls), 6)                     # 180분 / 30 = 6쪽
            self.assertEqual(d["bars"][0]["t"], "09:00")
            self.assertEqual(d["bars"][-1]["t"], "11:55")
            self.assertEqual(d["prev"], 990)
            minutes.extend(range(12 * 60, 12 * 60 + 5))        # 5분 더 지남 -> 캐시 만료 후 최신 쪽만
            K.STOCK_MIN_CACHE["005930"]["fetched_at"] = 0
            calls.clear()
            d = K.get_stock_minutes("005930")
            self.assertEqual(len(calls), 1)
            self.assertEqual(d["bars"][-1]["t"], "12:00")
        finally:
            K._fetch_stock_min_raw, K.time.sleep, K._stock_min_anchor = old, oldsleep, oldanc
            K.STOCK_MIN_CACHE.clear()
            K._is_preopen = oldpre

    def test_past_holidays_kept(self):
        import kis_client as K, tempfile, os
        old = (K._HOLIDAY_FILE, K._kis_get, K.today_kst)
        with tempfile.TemporaryDirectory() as td:
            K._HOLIDAY_FILE, K.today_kst = os.path.join(td, "h.json"), lambda: "20261228"
            K._kis_get = lambda *a: (200, {"rt_cd": "0", "output": [{"bass_dt": "20270101", "opnd_yn": "N"}]})
            try:
                K._save_json(K._HOLIDAY_FILE, {"fetched": "20261227", "days": ["20260925", "20261225"]})
                self.assertEqual(K.get_holidays()["days"], ["20261225", "20270101"])
            finally:
                K._HOLIDAY_FILE, K._kis_get, K.today_kst = old

    def test_future_rows_dropped(self):
        import kis_client as K
        from datetime import datetime
        rows = [self._row(h, 100, 0, "20261228") for h in ("090000", "110000", "153000")] + [self._row("153000", 100, 5, "20261224")]
        at = lambda h, m: datetime(2026, 12, 28, h, m, tzinfo=K.KST)
        left = lambda n: [(r["stck_bsop_date"][-2:], r["stck_cntg_hour"]) for r in K._drop_future_rows(rows, n)]
        self.assertEqual(left(at(7, 43)), [("24", "153000")])                      # 개장 전: 오늘 날짜 가짜 봉은 모두 버림
        self.assertEqual(left(at(11, 2)), [("28", "090000"), ("28", "110000"), ("24", "153000")])
        self.assertEqual(len(left(at(16, 0))), 4)
        self.assertTrue(K._is_preopen(at(7, 43)))
        self.assertFalse(K._is_preopen(at(9, 0)))

    def test_preopen_then_open(self):
        """개장 전 가짜 봉(오늘, 거래량 0) -> 지난 거래일 하루와 꼬리 저장, 09시 이후 -> 오늘 봉만 + 꼬리"""
        import kis_client as K, tempfile, os
        from datetime import datetime as real
        clock = {"now": real(2026, 12, 28, 7, 43, tzinfo=K.KST)}

        class Fake(real):
            @classmethod
            def now(cls, tz=None):
                return clock["now"]
        hm = lambda m: f"{m // 60:02d}{m % 60:02d}00"

        def minute(code, hour):
            live = clock["now"].hour >= 9
            end = clock["now"].hour * 60 + clock["now"].minute if live else 930
            rows = [self._row(hm(m), 183700, 7 if live else 0, "20261228") for m in range(max(540, end - 29), end + 1)][::-1]
            return 200, {"rt_cd": "0", "output1": {"stck_prdy_clpr": "183700"}, "output2": rows}

        def kis(tr, path, params):
            if tr != "FHKST03010230":
                raise RuntimeError("x")
            if params["FID_INPUT_DATE_1"] != "20261224":       # 휴장일 목록에서 빠진 12/25는 빈 응답 -> 하루 더 앞으로
                return 200, {"rt_cd": "0", "output2": []}
            e = int(params["FID_INPUT_HOUR_1"][:2]) * 60 + int(params["FID_INPUT_HOUR_1"][2:4])
            return 200, {"rt_cd": "0", "output2": [self._row(hm(m), 180000 + m, 9, "20261224") for m in range(max(540, e - 119), e + 1)][::-1]}
        with tempfile.TemporaryDirectory() as td:
            import json
            hol = os.path.join(td, "h.json")
            with open(hol, "w") as f:
                json.dump({"days": []}, f)
            names = ("datetime", "_fetch_stock_min_raw", "_kis_get", "_STOCK_TAIL_FILE", "_HOLIDAY_FILE", "_close_before")
            old, oldsleep = {n: getattr(K, n) for n in names}, K.time.sleep
            for n, v in zip(names, (Fake, minute, kis, os.path.join(td, "t.json"), hol, lambda c, d: 180800)):
                setattr(K, n, v)
            K.time.sleep = lambda s: None
            K.STOCK_MIN_CACHE.clear()
            try:
                d = K.get_stock_minutes("005930")
                self.assertEqual((d["date"], d["prev"], len(d["bars"])), ("2026-12-24", 180800, 79))
                self.assertTrue(all(b["volume"] for b in d["bars"]))
                clock["now"] = real(2026, 12, 28, 9, 12, tzinfo=K.KST)
                K.STOCK_MIN_CACHE["005930"]["fetched_at"] = 0
                d = K.get_stock_minutes("005930")
                self.assertEqual((d["date"], d["bars"][-1]["t"], d["prev"]), ("2026-12-28", "09:10", 183700))   # 15:30까지 직선이 남지 않음
                self.assertEqual((d["prev_tail"]["date"], d["prev_tail"]["bars"][0]["t"]), ("2026-12-24", "12:30"))
                # 서버를 새로 켰고 일별분봉이 안 되면 저장된 꼬리로 대신함
                clock["now"] = real(2026, 12, 28, 8, 30, tzinfo=K.KST)
                K.STOCK_MIN_CACHE.clear()
                K._kis_get = lambda *a: (_ for _ in ()).throw(RuntimeError("x"))
                d = K.get_stock_minutes("005930")
                self.assertEqual((d["date"], d["bars"][0]["t"]), ("2026-12-24", "12:30"))
            finally:
                for n, v in old.items():
                    setattr(K, n, v)
                K.time.sleep = oldsleep
                K.STOCK_MIN_CACHE.clear()

    def test_stock_prev_tail_saved_and_used_next_day(self):
        import kis_client
        K = kis_client
        old = K._STOCK_TAIL_FILE
        K._STOCK_TAIL_FILE = os.path.join(tempfile.mkdtemp(), "stock_tail.json")
        try:
            def day(d, last="15:30"):
                ts = ["12:30", "13:00", "13:30", "14:00", "14:30", "15:00", "15:30"]
                if last != "15:30":
                    ts = [x for x in ts if x < last]
                return {"date": d, "bars": [{"t": "09:00", "d": d, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}] +
                        [{"t": x, "d": d, "open": 1, "high": 2, "low": 1, "close": 2, "volume": 1} for x in ts]}
            self.assertIsNone(K._stock_prev_tail("005930", day("2026-12-23")))      # 처음엔 전일 꼬리 없음 (오늘 것을 저장)
            self.assertEqual(K._stock_prev_tail("005930", day("2026-12-24", "14:00"))["date"], "2026-12-23")   # 장중 데이터는 저장 안 함, 전일 꼬리는 줌
            self.assertNotIn("2026-12-24", json.load(open(K._STOCK_TAIL_FILE, encoding="utf-8"))["005930"])
            t = K._stock_prev_tail("005930", day("2026-12-28"))
            self.assertEqual(t["date"], "2026-12-23")
            self.assertEqual(t["bars"][0]["t"], "12:30")
            self.assertIsNone(K._stock_prev_tail("000660", day("2026-12-28")))
        finally:
            K._STOCK_TAIL_FILE = old

    def test_us_minutes_regular_only_with_tail_and_prev(self):
        import kis_client
        K = kis_client
        saved = (K._us_min_page, K.US_EXCD_FOUND.get("TST"), dict(K.US_MIN_CACHE))
        K.US_EXCD_FOUND["TST"] = "NAS"
        K.US_MIN_CACHE.clear()

        def row(xd, xh, px):    # 겨울: 한국 = 현지 + 14시간
            from datetime import datetime, timedelta
            k = datetime.strptime(xd + xh, "%Y%m%d%H%M%S") + timedelta(hours=14)
            return {"tymd": xd, "xymd": xd, "xhms": xh, "kymd": k.strftime("%Y%m%d"), "khms": k.strftime("%H%M%S"),
                    "open": str(px), "high": str(px + 1), "low": str(px - 1), "last": str(px), "evol": "10"}

        def mins(xd, a, b):
            out, m = [], a
            while m <= b:
                out.append((xd, f"{m // 60:02d}{m % 60:02d}00"))
                m += 5
            return out
        allrows = [row(d, h, 100 + i) for d, a, b in (("20261223", 4 * 60, 19 * 60 + 55), ("20261224", 4 * 60, 19 * 60 + 55), ("20261228", 4 * 60, 17 * 60)) for i, (d, h) in enumerate(mins(d, a, b))]
        allrows.sort(key=lambda r: (r["xymd"], r["xhms"]), reverse=True)    # 최신이 먼저
        pages = [allrows[i:i + 120] for i in range(0, len(allrows), 120)]
        calls = []

        def fake(excd, symb, key):
            calls.append(key)
            return 200, {"rt_cd": "0", "output2": pages[len(calls) - 1] if len(calls) <= len(pages) else []}
        K._us_min_page = fake
        try:
            d = K.get_us_minutes("TST")
            self.assertEqual(d["date"], "2026-12-28")
            self.assertEqual(d["bars"][0]["t"], "23:30")        # 현지 09:30 = 한국 23:30(겨울)
            self.assertEqual(d["bars"][0]["d"], "2026-12-28")
            self.assertEqual(d["sess"], {"d": "2026-12-28", "t": "23:30", "len": 385})
            self.assertTrue(all(b["t"] != "22:00" for b in d["bars"]))    # 프리·애프터 봉은 빠짐
            self.assertEqual(len(d["prev_tail"]["bars"]), 36)
            self.assertEqual(d["prev_tail"]["date"], "2026-12-24")
            self.assertEqual(d["prev_tail"]["bars"][-1]["t"], "02:55")     # 12/24는 조기 폐장: 마지막 정규장 봉 현지 12:55 = 한국 다음 날 02:55
            self.assertEqual(d["prev"], d["prev_tail"]["bars"][-1]["close"])
            # 12/24는 조기 폐장(현지 13:00): 정규장은 12:55까지
            e = K._us_regular({(r["xymd"], r["xhms"]): r for r in allrows})
            self.assertEqual(e["20261224"][-1]["xhms"], "125500")
            self.assertTrue(K._us_early_close("20261224") and not K._us_early_close("20261223") and K._us_early_close("20261127"))
        finally:
            K._us_min_page = saved[0]
            if saved[1] is None:
                K.US_EXCD_FOUND.pop("TST", None)
            K.US_MIN_CACHE.clear(); K.US_MIN_CACHE.update(saved[2])

    def test_us_index_yahoo_parse_and_kis_fallback(self):
        import kis_client, us_index_client
        from datetime import datetime, timedelta, timezone

        def utc(day, h, mi):
            return int(datetime(int(day[:4]), int(day[5:7]), int(day[8:]), h, mi, tzinfo=timezone.utc).timestamp())
        ts, close = [], []
        for day, last in (("2026-12-23", None), ("2026-12-24", 13 * 60)):     # 현지 09:30(=UTC 14:30)부터 5분
            m = 9 * 60 + 30
            while m <= (last or 15 * 60 + 55):
                ts.append(utc(day, (m + 300) // 60, (m + 300) % 60)); close.append(100.0 + len(ts) / 10)
                m += 5
        j = {"chart": {"result": [{"meta": {"gmtoffset": -18000, "previousClose": 99.5},
                                   "timestamp": ts, "indicators": {"quote": [{"open": close, "high": close, "low": close, "close": close, "volume": [5] * len(ts)}]}}]}}
        d = us_index_client.parse_chart(j, now=utc("2026-12-24", 20, 0))
        self.assertEqual(d["date"], "2026-12-24")
        self.assertEqual(d["bars"][0]["t"], "23:30")                   # 현지 09:30 = 한국 23:30
        self.assertEqual(d["sess"], {"d": "2026-12-24", "t": "23:30", "len": 205})    # 조기 폐장(마지막 봉 13:00은 앞 봉에 합침)
        self.assertEqual(len(d["bars"]), 42)
        self.assertEqual(d["bars"][-1]["t"], "02:55")
        self.assertEqual(d["prev"], 99.5)
        self.assertEqual(d["prev_tail"]["date"], "2026-12-23")
        self.assertEqual(len(d["prev_tail"]["bars"]), 36)
        self.assertEqual(d["prev_tail"]["bars"][-1]["t"], "05:55")    # 현지 15:55 = 한국 다음 날 05:55
        self.assertFalse(d["live"])
        self.assertTrue(kis_client._us_dst(datetime(2026, 7, 1)) and not kis_client._us_dst(datetime(2026, 12, 24)))
        saved = kis_client._fetch_us_index_min_raw
        rows = [{"stck_bsop_date": "20261223", "stck_cntg_hour": f"{m // 60:02d}{m % 60:02d}00", "optn_prpr": str(100 + m % 7), "optn_oprc": "100", "optn_hgpr": "108", "optn_lwpr": "95", "cntg_vol": "0"}
                for m in range(15 * 60 + 59, 15 * 60 + 59 - 70, -1)]
        kis_client._fetch_us_index_min_raw = lambda sym: (200, {"rt_cd": "0", "output1": {"ovrs_nmix_prdy_clpr": "99"}, "output2": rows})
        try:
            f = kis_client._us_index_min_kis("spx")
            self.assertEqual(f["prev"], 99.0)
            self.assertEqual(f["bars"][-1]["t"], "05:55")
            self.assertTrue(all(b["t"] >= "04:50" or b["t"] < "06:00" for b in f["bars"]))
        finally:
            kis_client._fetch_us_index_min_raw = saved

    def test_staking_merged_into_balance(self):
        import upbit_client as U
        saved = (U.STAKING_FILE, U._accounts, U.markets, U.get_quotes, dict(U._bal_cache))
        U.STAKING_FILE = os.path.join(tempfile.mkdtemp(), "staking.json")
        U.markets = lambda: [{"market": m, "name": m, "en": m} for m in ("KRW-BTC", "KRW-ETH", "KRW-SOL")]
        U._accounts = lambda: [{"currency": "KRW", "balance": "1000", "locked": "0"}, {"currency": "ETH", "balance": "1", "locked": "0", "avg_buy_price": "100", "unit_currency": "KRW"}]
        U.get_quotes = lambda codes: {c: {"price": 300.0, "rate": 1.0} for c in codes}
        try:
            self.assertEqual(U.get_balance(force=True)["total"], 1300)
            U.set_staking([{"sym": "eth", "qty": 3, "avg": 200}, {"sym": "SOL", "qty": 2, "avg": None}])
            d = U.get_balance()                      # 저장하면 캐시가 비워져 바로 반영
            h = {x["sym"]: x for x in d["holdings"]}
            self.assertEqual((h["ETH"]["qty"], h["ETH"]["avg"], h["ETH"]["staked"]), (4, 175, 3))   # (1*100 + 3*200) / 4
            self.assertEqual((h["SOL"]["qty"], h["SOL"]["avg"], h["SOL"]["staked"]), (2, 0, 2))      # 일반 잔고에 없던 코인
            self.assertEqual(d["total"], 1000 + 6 * 300)
            self.assertEqual(d["pnl"], 4 * 300 - 700)   # 평단 모르는 SOL은 손익에서 빠짐
            for bad in ([{"sym": "XXX", "qty": 1}], [{"sym": "ETH", "qty": 0}], [{"sym": "ETH", "qty": float("nan")}], [{"sym": "ETH", "qty": 1}, {"sym": "eth", "qty": 2}], "x"):
                with self.assertRaises(ValueError):
                    U.set_staking(bad)
            self.assertEqual(len(U.get_staking()), 2)   # 잘못된 저장은 기존 값을 건드리지 않음
            U.set_staking([])
            self.assertEqual(U.get_balance()["total"], 1300)
            with open(U.STAKING_FILE, "w") as f:
                f.write("{깨짐")
            self.assertEqual(U.get_staking(), {})
        finally:
            U.STAKING_FILE, U._accounts, U.markets, U.get_quotes = saved[:4]
            U._bal_cache.update(saved[4])

    def test_anchor_is_now_during_session(self):
        import kis_client as K
        from datetime import datetime
        mk = lambda h, m: datetime(2026, 12, 24, h, m, tzinfo=K.KST)
        self.assertEqual(K._stock_min_anchor(mk(9, 58)), "095800")
        self.assertEqual(K._stock_min_anchor(mk(15, 29)), "152900")
        self.assertEqual(K._stock_min_anchor(mk(15, 45)), "153000")
        self.assertEqual(K._stock_min_anchor(mk(8, 10)), "153000")
        self.assertEqual(K._stock_min_anchor(datetime(2026, 12, 26, 11, 0, tzinfo=K.KST)), "153000")   # 토요일은 장중 시각이어도 15:30 기준
        old = K._load_json
        K._load_json = lambda p, d=None: {"days": ["20261225"]}
        try:
            self.assertEqual(K._stock_min_anchor(datetime(2026, 12, 25, 11, 0, tzinfo=K.KST)), "153000")   # 평일 휴장(크리스마스)도 마찬가지
            self.assertEqual(K._stock_min_anchor(mk(9, 58)), "095800")
        finally:
            K._load_json = old

    def test_rejects_bad_code(self):
        import kis_client as K
        with self.assertRaises(ValueError):
            K.get_stock_minutes("../x")


if __name__ == "__main__":
    unittest.main()


class KbNewOrderTest(unittest.TestCase):
    def setUp(self):
        import kb_client as k
        self.k = k
        self.saved = (k.ACCOUNTS, k._call, k.ORDER_LOG, dict(os.environ))
        k.ACCOUNTS = [{"id": "1", "name": "주계좌", "key": "x", "secret": "y"}]
        self.tmp = tempfile.mkdtemp()
        k.ORDER_LOG = os.path.join(self.tmp, "order_log.jsonl")
        k._recent_new.clear(); k._pin_fail.update(n=0, until=0.0)
        os.environ.update(KB_ORDER_ENABLED="1", KB_NEW_ORDER_ENABLED="1")
        os.environ.pop("KB_ORDER_PIN", None); os.environ.pop("KB_ORDER_MAX_AMT", None); os.environ.pop("KB_ORDER_DAY_MAX_AMT", None)
        self.sent = []

        def fake(acc, api, body):
            if api == "ssqm1802":
                return {"ordr_psbl_csh": "000000001000000"}
            if api == "ssqm1801":
                return {"ordr_psbl_q": "10"}
            self.sent.append((api, body))
            return {"ordr_no": "0000000123", "o_msg": "정상 접수"}
        k._call = fake

    def tearDown(self):
        k = self.k
        k.ACCOUNTS, k._call, k.ORDER_LOG = self.saved[0], self.saved[1], self.saved[2]
        os.environ.clear(); os.environ.update(self.saved[3])

    def go(self, side="buy", price=100000, qty=5, nonce="n1", **kw):
        a = dict(ref_price=100000, limits=(70000, 130000), trading_ok=True)
        a.update(kw)
        return self.k.place_order("1", side, "005930", price, qty, nonce, **a)

    def test_buy_ok_and_params(self):
        self.assertTrue(self.go()["ok"])
        api, body = self.sent[0]
        self.assertEqual(api, "ssam1802"); self.assertEqual(body["ordr_q"], "5"); self.assertEqual(body["ordr_ccd"], "00")

    def test_sell_uses_ssam1801(self):
        self.go("sell", qty=3)
        self.assertEqual(self.sent[0][0], "ssam1801")

    def test_disabled(self):
        os.environ.pop("KB_NEW_ORDER_ENABLED")
        with self.assertRaises(RuntimeError):
            self.go()
        self.assertFalse(self.sent)

    def test_limits(self):
        os.environ["KB_ORDER_MAX_AMT"] = "400000"
        with self.assertRaises(RuntimeError):
            self.go(qty=5)                                   # 50만 > 40만
        with self.assertRaises(RuntimeError):
            self.go(price=140000, qty=1)                     # 상한가 밖
        with self.assertRaises(RuntimeError):
            self.go(price=115000, qty=1, limits=None)        # 현재가 ±10% 밖
        with self.assertRaises(RuntimeError):
            self.go(trading_ok=False)
        self.assertFalse(self.sent)

    def test_cash_and_sell_capacity(self):
        with self.assertRaises(RuntimeError):
            self.go(price=100000, qty=11)                    # 현금 100만 원 < 110만 원
        with self.assertRaises(RuntimeError):
            self.go("sell", qty=11)                          # 매도가능 10주
        self.assertFalse(self.sent)

    def test_duplicate_blocked(self):
        self.go(nonce="a")
        with self.assertRaises(RuntimeError):
            self.go(nonce="a")                               # 같은 nonce
        with self.assertRaises(RuntimeError):
            self.go(nonce="b")                               # 같은 내용 30초 안
        self.assertEqual(len(self.sent), 1)

    def test_day_limit(self):
        os.environ["KB_ORDER_DAY_MAX_AMT"] = "700000"
        self.go(qty=5, nonce="a")                            # 50만
        with self.assertRaises(RuntimeError):
            self.go(qty=3, nonce="b")                        # 누적 80만 > 70만

    def test_pin(self):
        os.environ["KB_ORDER_PIN"] = "1234"
        with self.assertRaises(RuntimeError):
            self.go(pin="0000")
        self.assertTrue(self.go(pin="1234")["ok"])

    def test_no_retry_on_uncertain(self):
        def boom(acc, api, body):
            if api.startswith("ssam"):
                self.sent.append(api); raise TimeoutError("timeout")
            return {"ordr_psbl_csh": "1000000"}
        self.k._call = boom
        with self.assertRaises(RuntimeError) as cm:
            self.go(nonce="t")
        self.assertIn("확인되지 않았어요", str(cm.exception))
        with self.assertRaises(RuntimeError):
            self.go(nonce="t2")                              # 같은 내용 재시도 막힘
        self.assertEqual(len(self.sent), 1)

    def test_kb_reject(self):
        self.k._call = lambda acc, api, body: ({"ordr_psbl_csh": "1000000"} if api == "ssqm1802" else {"ordr_no": "", "o_msg": "호가단위 오류"})
        with self.assertRaises(RuntimeError) as cm:
            self.go()
        self.assertIn("거절", str(cm.exception))
        self.k._call = lambda acc, api, body: ({"ordr_psbl_csh": "1000000"} if api == "ssqm1802" else {"ordr_no": "1", "o_msg": "정상"})
        self.assertTrue(self.go()["ok"])   # 거절된 주문은 같은 내용으로 바로 재시도 가능

    def test_tick(self):
        t = self.k.tick_size
        self.assertEqual((t(1500), t(4999), t(15000), t(30000), t(100000), t(300000), t(600000)), (1, 5, 10, 50, 100, 500, 1000))


class FillNotifierTest(unittest.TestCase):
    def setUp(self):
        import fill_notifier as F
        self.F = F
        F._state.update(date=None, filled={}, accs=set(), seen=set(), near=set(), summary=False)
        F.events.clear()

    @staticmethod
    def _o(no, filled, qty=10, acc="1", **kw):
        o = {"accId": acc, "no": no, "name": "삼성전자", "side": "buy", "sideNm": "매수", "qty": float(qty), "filled": float(filled),
             "remain": float(qty - filled), "fillPrice": 184800.0 if filled else 0.0, "amend": "", "reject": ""}
        o.update(kw)
        return o

    def _scan(self, orders, sent, acc_ok=("1",)):
        return self.F.scan_once(lambda: {"date": "20261216", "orders": orders, "okAccIds": list(acc_ok)}, sent.append, now=1.0)

    def test_baseline_then_partial_then_full(self):
        sent = []
        self.assertEqual(self._scan([self._o("1", 0)], sent), (0, True))
        self.assertEqual(self._scan([self._o("1", 4)], sent)[0], 1)
        self.assertIn("일부 체결", sent[0]); self.assertIn("4주 체결", sent[0])
        self.assertEqual(self._scan([self._o("1", 4)], sent)[0], 0)   # 변화 없으면 알리지 않음
        n, pending = self._scan([self._o("1", 10)], sent)
        self.assertEqual((n, pending), (1, False))
        self.assertIn("전량 체결", sent[1]); self.assertIn("6주 체결", sent[1])
        self.assertEqual(len(self.F.get_events(0)["events"]), 2)

    def test_existing_fills_not_announced_on_first_scan(self):
        sent = []
        self.assertEqual(self._scan([self._o("1", 10)], sent)[0], 0)
        self.assertEqual(sent, [])

    def test_new_order_filled_immediately_is_announced(self):
        sent = []
        self._scan([], sent)
        self.assertEqual(self._scan([self._o("2", 10)], sent)[0], 1)

    def test_cancel_row_and_late_account_ignored(self):
        sent = []
        self._scan([self._o("1", 0)], sent)
        self.assertEqual(self._scan([self._o("1", 0), self._o("9", 5, amend="5주취완")], sent)[0], 1)   # 새 취소 행 → 취소 알림(체결 알림은 아님)
        self.assertIn("주문 취소", sent[-1])
        self.assertEqual(self._scan([self._o("7", 3, acc="2")], sent, ("1", "2"))[0], 0)   # 2번 계좌는 처음 보는 것 → 기억만
        self.assertEqual(self._scan([self._o("7", 6, acc="2")], sent, ("1", "2"))[0], 1)

    def test_events_since(self):
        sent = []
        self._scan([self._o("1", 0)], sent); self._scan([self._o("1", 5)], sent)
        self.assertEqual(self.F.get_events()["events"], [])
        last = self.F.get_events()["last"]
        self._scan([self._o("1", 8)], sent)
        self.assertEqual(len(self.F.get_events(last)["events"]), 1)

    def test_new_order_reject_and_amend_messages(self):
        sent = []
        self._scan([], sent)
        self._scan([self._o("1", 0, price=220000.0)], sent)
        self.assertIn("주문 접수", sent[-1]); self.assertIn("220,000원", sent[-1])
        self._scan([self._o("1", 0), self._o("2", 0, reject="증거금 부족")], sent)
        self.assertIn("주문 거부", sent[-1]); self.assertIn("증거금 부족", sent[-1])
        self._scan([self._o("1", 0), self._o("2", 0), self._o("3", 0, amend="10주정완", price=219000.0, orgNo="1")], sent)
        self.assertIn("주문 정정", sent[-1])

    def test_near_price_alert_once(self):
        sent = []
        px = {"v": 200000.0}
        fn = lambda codes: {"005930": ("삼성전자", px["v"])}
        o = self._o("1", 0, price=220000.0, code="005930")
        run = lambda: self.F.scan_once(lambda: {"date": "20261216", "orders": [o], "okAccIds": ["1"]}, sent.append, now=1.0, price_fn=fn, near_pct=3)
        run(); self.assertEqual(sent, [])   # 첫 조회(기억만) + 9% 차이
        px["v"] = 214000.0; run(); self.assertEqual(len(sent), 1); self.assertIn("체결 임박", sent[0])
        run(); self.assertEqual(len(sent), 1)   # 같은 주문은 한 번만
        px["v"] = 190000.0; run(); px["v"] = 215000.0; run(); self.assertEqual(len(sent), 2)   # 멀어졌다 다시 가까워지면 또

    def test_close_summary_once(self):
        import calendar
        sent = []
        t = calendar.timegm((2026, 12, 16, 6, 31, 0)) - 0   # 15:31 KST (수요일)
        o = self._o("1", 4, qty=10, price=220000.0, code="005930")
        run = lambda: self.F.scan_once(lambda: {"date": "20261216", "orders": [o], "okAccIds": ["1"]}, sent.append, now=t)
        run(); self.assertEqual(len(sent), 1); self.assertIn("장 마감: 미체결 1건", sent[0]); self.assertIn("6주", sent[0])
        run(); self.assertEqual(len(sent), 1)
        done = self._o("1", 10)
        self.F._state["summary"] = False
        sent.clear()
        self.F.scan_once(lambda: {"date": "20261216", "orders": [done], "okAccIds": ["1"]}, sent.append, now=t)
        self.assertFalse(any("장 마감" in x for x in sent))   # 미체결이 없으면 요약 안 보냄


class DailyReportTest(unittest.TestCase):
    ACCS = [{"name": "KB 주계좌", "holdings": [{"code": "005930", "name": "삼성전자", "qty": 10, "avg": 100000.0, "rate": 10.0}, {"code": "000660", "name": "SK하이닉스", "qty": 2}], "cost": 1000000.0, "rate": 7.5},
            {"name": "KB 가족계좌", "holdings": [{"code": "005930", "name": "삼성전자", "qty": 5}, {"code": "999999", "name": "없는종목", "qty": 1}]}]
    Q = {"005930": {"price": 110000, "change": 10000}, "000660": {"price": 190000, "change": -10000}}

    def test_message_short_summary(self):
        import daily_report as D
        m = D.build_message(self.ACCS, self.Q, stamp="12/18 15:40")
        self.assertTrue(m.startswith("📊 장 마감 12/18 15:40"))
        self.assertIn("전체\n🔺 +130,000원 (+6.84%)", m)             # 80,000 + 50,000, 기준 = 전일 종가 평가 190만
        self.assertIn("KB 주계좌\n🔺 +80,000원 (+5.71%)\n   총수익률 +7.5%", m)
        self.assertIn("KB 가족계좌\n🔺 +50,000원 (+10.00%)", m)       # 시세 없는 종목은 합계에서 제외
        self.assertIn("최고 삼성전자\n🔺 +150,000원", m)              # 두 계좌 합침
        self.assertIn("최저 SK하이닉스\n🔽 -20,000원 (-5.00%)", m)     # 하락은 🔽 (🔻는 빨강이라 안 씀)
        self.assertIn("상세는 첨부 PDF 참고", m)
        self.assertNotIn("10주", m)                                      # 종목별 상세는 PDF로
        self.assertIn("※ 오늘 산 종목은 실제와 다를 수 있음", m)

    def test_analyze_rows(self):
        import daily_report as D
        an = D.analyze(self.ACCS, self.Q)
        a = an[0]
        self.assertEqual([r["code"] for r in a["rows"]], ["005930", "000660"])   # 손익 큰 순
        r = a["rows"][0]
        self.assertEqual((r["day"], r["chg"], round(r["rate"], 2), r["total_rate"]), (100000, 10000, 10.0, 10.0))
        self.assertIsNone(a["rows"][1]["total_rate"])                                # 평단 없으면 총수익률 없음
        self.assertIsNone(an[1]["rows"][-1]["day"])                                  # 시세 없는 종목은 맨 아래
        self.assertEqual(a["day_pnl"], 80000)

    def test_pdf_renders(self):
        import daily_report as D
        import report_pdf
        try:
            report_pdf.find_font()
            import fpdf  # noqa: F401
        except (RuntimeError, ImportError):
            self.skipTest("글꼴 또는 fpdf2 없음")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "r.pdf")
            data = {"stamp": "12/18 15:40", "accounts": D.analyze(self.ACCS, self.Q), "coin": None, "history": [], "w52": {"005930": {"high": 120000, "low": 60000}},
                    "orders": [], "notes": ["메모"], "errors": []}
            report_pdf.render(path, data)
            with open(path, "rb") as f:
                self.assertEqual(f.read(5), b"%PDF-")

    def test_pdf_failure_still_sends_summary(self):
        import calendar
        import daily_report as D
        now = calendar.timegm((2026, 12, 18, 15, 41, 0)) - 9 * 3600
        with tempfile.TemporaryDirectory() as d:
            sent = []
            def boom(*a):
                raise RuntimeError("글꼴 없음")
            self.assertTrue(D.run_once(lambda: {"accounts": self.ACCS}, lambda c: self.Q, sent.append, os.path.join(d, "r.json"), now=now, pdf_fn=boom, doc_fn=lambda p, c: None))
            self.assertEqual(len(sent), 1)   # 요약은 나감, 오늘 몫도 기록됨

    def test_pdf_sent_after_summary_and_kept(self):
        import calendar
        import daily_report as D
        now = calendar.timegm((2026, 12, 18, 15, 41, 0)) - 9 * 3600
        with tempfile.TemporaryDirectory() as d:
            pdf = os.path.join(d, "x.pdf")
            with open(pdf, "wb") as f:
                f.write(b"%PDF-")
            order = []
            D.run_once(lambda: {"accounts": self.ACCS}, lambda c: self.Q, lambda t: order.append("text"), os.path.join(d, "r.json"), now=now,
                       pdf_fn=lambda bal, q, stamp: pdf, doc_fn=lambda p, c: order.append("doc"))
            self.assertEqual(order, ["text", "doc"])
            self.assertTrue(os.path.exists(pdf))    # 보낸 뒤에도 서버에 남김

    def test_empty_and_error_note(self):
        import daily_report as D
        self.assertIsNone(D.build_message([{"name": "A", "holdings": []}], {}))
        m = D.build_message(self.ACCS[:1], self.Q, errors=[{"name": "KB 가족계좌", "error": "x"}])
        self.assertIn("※ KB 가족계좌 조회 실패", m)

    def test_analyze_uses_kb_valuation_basis(self):
        """KB 평가금액이 있으면 현재가=평가금액/수량, 오늘 손익=평가금액-수량×전일 종가 (KIS 시세가 달라도 표가 맞음)"""
        import daily_report as D
        acc = [{"name": "A", "holdings": [{"code": "005380", "name": "현대차", "qty": 18, "avg": 200000.0, "val": 4950000.0, "pnl": 1.0, "rate": 3.0}]}]
        r = D.analyze(acc, {"005380": {"price": 274500, "change": 2000}})[0]["rows"][0]   # 전일 종가 272,500
        self.assertEqual(r["price"], 275000)                      # 4,950,000 / 18
        self.assertEqual(r["chg"], 2500)
        self.assertEqual(r["day"], 4950000 - 18 * 272500)         # 45,000
        self.assertAlmostEqual(r["rate"], 2500 / 272500 * 100)
        self.assertEqual(r["val"], 4950000)
        r2 = D.analyze([{"name": "A", "holdings": [{"code": "005380", "name": "현대차", "qty": 18}]}], {"005380": {"price": 274500, "change": 2000}})[0]["rows"][0]
        self.assertEqual((r2["day"], r2["val"]), (36000, 18 * 274500))   # 평가금액이 없으면 시세 기준

    def test_summary_with_coin(self):
        import daily_report as D
        accs = [{**self.ACCS[0], "total": 5000000.0, "pnl": 100000.0}]
        coin = {"total": 10000000.0, "rate": 5.0, "pnl": 400000.0, "holdings": [{"val": 10000000.0, "day_rate": 10.0}]}
        sm = D.summary(accs, self.Q, coin=coin)
        d24 = 10000000 - 10000000 / 1.1
        names = [g["name"] for g in sm["groups"]]
        self.assertEqual(names[0], "전체")                       # 계좌가 하나여도 코인이 있으면 전체 카드
        self.assertTrue(names[-1].startswith("코인"))
        self.assertAlmostEqual(sm["groups"][0]["pnl"], 80000 + d24)
        self.assertAlmostEqual(sm["groups"][-1]["pnl"], d24)
        self.assertEqual(sm["groups"][-1]["total_pnl"], 400000.0)
        self.assertEqual(sm["groups"][0]["sub"], "총자산 15,000,000원 (주식 5,000,000 · 코인 10,000,000)")
        self.assertEqual(sm["groups"][1]["total_pnl"], 100000.0)  # 계좌 카드의 총수익금(KB 평가손익)
        self.assertNotIn("코인", D.build_message(accs, self.Q))   # 글자 요약에는 코인 없음

    def test_summary_without_coin_and_best_worst_qty(self):
        import daily_report as D
        sm = D.summary(self.ACCS, self.Q)
        self.assertEqual([g["name"] for g in sm["groups"]], ["전체", "KB 주계좌", "KB 가족계좌"])
        self.assertNotIn("sub", sm["groups"][0])                  # 총자산 값이 없으면 줄 없음
        self.assertEqual((sm["best"]["name"], sm["best"]["pnl"], sm["best"]["qty"]), ("삼성전자", 150000, 15))   # 설명용: 주당 변동 × 수량(합산)
        self.assertEqual((sm["worst"]["name"], sm["worst"]["qty"]), ("SK하이닉스", 2))
        single = D.summary(self.ACCS[:1], {"005930": {"price": 110000, "change": 10000}})
        self.assertEqual([g["name"] for g in single["groups"]], ["KB 주계좌"])   # 계좌 하나·코인 없음이면 전체 카드 없음
        self.assertIsNone(single["worst"])                         # 종목이 하나뿐이면 최저는 안 보임

    def test_card_caption(self):
        import daily_report as D
        sm = D.summary(self.ACCS, self.Q, stamp="12/18 15:40")
        self.assertEqual(D.card_caption(sm), "장 마감 12/18 15:40 · 전체 +130,000원 (+6.84%)")

    def test_card_renders_png(self):
        import daily_report as D
        import report_card
        import report_pdf
        try:
            report_pdf.find_font()
            import PIL  # noqa: F401
        except (RuntimeError, ImportError):
            self.skipTest("글꼴 또는 Pillow 없음")
        coin = {"total": 10000000.0, "rate": 5.0, "pnl": 400000.0, "holdings": [{"val": 10000000.0, "day_rate": -3.0}]}
        sm = D.summary(self.ACCS, self.Q, errors=[{"name": "KB 가족계좌", "error": "x"}], stamp="12/18 15:40", coin=coin)
        with tempfile.TemporaryDirectory() as d:
            path = report_card.render(sm, os.path.join(d, "c.png"))
            from PIL import Image
            with Image.open(path) as im:
                self.assertEqual(im.format, "PNG")
                self.assertEqual(im.width, report_card.W)
                self.assertGreater(im.height, 600)               # 카드 여러 장 + 안내 줄

    def test_run_once_sends_card_then_pdf_not_text(self):
        import calendar
        import daily_report as D
        now = calendar.timegm((2026, 12, 18, 15, 41, 0)) - 9 * 3600
        with tempfile.TemporaryDirectory() as d:
            pdf = os.path.join(d, "x.pdf")
            with open(pdf, "wb") as f:
                f.write(b"%PDF-")
            order, seen = [], {}
            def card(sm):
                seen["sm"] = sm
                return "card.png"
            ok = D.run_once(lambda: {"accounts": self.ACCS}, lambda c: self.Q, lambda t: order.append("text"), os.path.join(d, "r.json"), now=now,
                            pdf_fn=lambda bal, q, stamp: pdf, doc_fn=lambda p, c: order.append("doc"),
                            card_fn=card, photo_fn=lambda p, cap: order.append("photo:" + cap), coin_fn=lambda: {"total": 1.0, "holdings": []})
            self.assertTrue(ok)
            self.assertEqual(order, ["photo:장 마감 12/18 15:41 · 전체 +130,000원 (+6.84%)", "doc"])   # 글자 요약은 안 보냄
            self.assertEqual(seen["sm"]["stamp"], "12/18 15:41")

    def test_card_failure_falls_back_to_text(self):
        import calendar
        import daily_report as D
        now = calendar.timegm((2026, 12, 18, 15, 41, 0)) - 9 * 3600
        with tempfile.TemporaryDirectory() as d:
            order = []
            def boom(sm):
                raise RuntimeError("글꼴 없음")
            state = os.path.join(d, "r.json")
            self.assertTrue(D.run_once(lambda: {"accounts": self.ACCS}, lambda c: self.Q, lambda t: order.append(t[:6]), state, now=now,
                                       card_fn=boom, photo_fn=lambda p, c: order.append("photo")))
            self.assertEqual(order, ["📊 장 마감"])                  # 사진은 안 나가고 글자만
            self.assertFalse(D.due(now + 60, D._read_state(state)))   # 그래도 오늘 몫은 기록

    def test_photo_send_failure_falls_back_to_text(self):
        import calendar
        import daily_report as D
        now = calendar.timegm((2026, 12, 18, 15, 41, 0)) - 9 * 3600
        with tempfile.TemporaryDirectory() as d:
            order = []
            def bad_photo(p, c):
                raise OSError("net")
            D.run_once(lambda: {"accounts": self.ACCS}, lambda c: self.Q, lambda t: order.append("text"), os.path.join(d, "r.json"), now=now,
                       card_fn=lambda sm: "c.png", photo_fn=bad_photo)
            self.assertEqual(order, ["text"])

    def test_coin_failure_still_sends_card_without_coin(self):
        import calendar
        import daily_report as D
        now = calendar.timegm((2026, 12, 18, 15, 41, 0)) - 9 * 3600
        with tempfile.TemporaryDirectory() as d:
            seen = {}
            def coin_boom():
                raise RuntimeError("업비트 오류")
            def card(sm):
                seen["names"] = [g["name"] for g in sm["groups"]]
                return "c.png"
            D.run_once(lambda: {"accounts": self.ACCS}, lambda c: self.Q, lambda t: None, os.path.join(d, "r.json"), now=now,
                       card_fn=card, photo_fn=lambda p, c: None, coin_fn=coin_boom)
            self.assertFalse(any(n.startswith("코인") for n in seen["names"]))

    def test_due_window_and_once_per_day(self):
        import calendar
        import daily_report as D
        def ts(h, mi, d=18):   # 2026-12-18은 금요일 (KST)
            return calendar.timegm((2026, 12, d, h, mi, 0)) - 9 * 3600
        self.assertFalse(D.due(ts(15, 39), {}))
        self.assertTrue(D.due(ts(15, 40), {}))
        self.assertFalse(D.due(ts(20, 10), {}))
        self.assertFalse(D.due(ts(16, 0), {"date": "20261218"}))   # 오늘 이미 보냄
        self.assertFalse(D.due(ts(16, 0, d=19), {}))               # 토요일
        self.assertFalse(D.due(ts(16, 0), {}, trade_day=False))    # 휴장일

    def test_run_once_sends_and_remembers(self):
        import calendar
        import daily_report as D
        now = calendar.timegm((2026, 12, 18, 15, 41, 0)) - 9 * 3600
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "r.json")
            sent = []
            bal = {"accounts": self.ACCS, "errors": []}
            self.assertTrue(D.run_once(lambda: bal, lambda codes: self.Q, sent.append, path, now=now))
            self.assertEqual(len(sent), 1)
            self.assertFalse(D.run_once(lambda: bal, lambda codes: self.Q, sent.append, path, now=now + 60))   # 같은 날 두 번째는 안 보냄
            self.assertEqual(len(sent), 1)

    def test_send_failure_does_not_mark_sent(self):
        import calendar
        import daily_report as D
        now = calendar.timegm((2026, 12, 18, 15, 41, 0)) - 9 * 3600
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "r.json")
            def boom(_):
                raise OSError("net")
            with self.assertRaises(OSError):
                D.run_once(lambda: {"accounts": self.ACCS}, lambda c: self.Q, boom, path, now=now)
            self.assertTrue(D.run_once(lambda: {"accounts": self.ACCS}, lambda c: self.Q, lambda t: None, path, now=now + 300))


class UpbitGapTest(unittest.TestCase):
    def bars(self, *ts):
        return [{"time": s, "d": "x", "open": 1, "high": 2, "low": 0.5, "close": float(i + 10), "volume": 5} for i, s in enumerate(ts)]

    def test_fills_minutes_with_flat_bars(self):
        import upbit_client
        out = upbit_client._fill_gaps(self.bars(0, 240), 1)
        self.assertEqual([b["time"] for b in out], [0, 60, 120, 180, 240])
        for b in out[1:4]:
            self.assertEqual((b["open"], b["high"], b["low"], b["close"], b["volume"]), (10.0, 10.0, 10.0, 10.0, 0))   # 직전 종가로 평평하게
        self.assertEqual(out[4]["close"], 11.0)                       # 원래 봉은 그대로
        self.assertEqual(out[1]["d"], "1970-01-01")

    def test_unit_step_and_no_gap(self):
        import upbit_client
        out = upbit_client._fill_gaps(self.bars(0, 900, 1800), 15)
        self.assertEqual([b["time"] for b in out], [0, 900, 1800])    # 빈칸 없으면 그대로
        out = upbit_client._fill_gaps(self.bars(0, 2700), 15)
        self.assertEqual([b["time"] for b in out], [0, 900, 1800, 2700])

    def test_hour_bars_and_short_lists_untouched(self):
        import upbit_client
        b = self.bars(0, 7200)
        self.assertEqual(upbit_client._fill_gaps(b, 60), b)           # 1시간 이상은 안 채움
        self.assertEqual(upbit_client._fill_gaps(b[:1], 1), b[:1])
        self.assertEqual(upbit_client._fill_gaps([], 1), [])


class UpbitNoticeTest(unittest.TestCase):
    def setUp(self):
        import upbit_notice
        upbit_notice._seen.clear()
        upbit_notice.status.update(last_msg=None, last_error=None, sent=0)
        self.N = upbit_notice

    def msg(self, **kw):
        m = {"type": "announcement", "event_type": "CREATED", "uuid": "u1", "category": "trade", "title": "ABC 거래지원 종료 안내",
             "url": "https://upbit.com/service_center/notice?id=1", "listed_at": "2026-12-20T10:51:32.000+09:00"}
        m.update(kw)
        return json.dumps(m)

    def test_categories_default_and_env(self):
        from unittest import mock
        with mock.patch.dict(os.environ, {"UPBIT_NOTICE_CATEGORIES": ""}):
            self.assertEqual(self.N.categories(), ["notice", "trade", "wallet", "maintenance", "digital_asset"])
        with mock.patch.dict(os.environ, {"UPBIT_NOTICE_CATEGORIES": "trade, event ,foo"}):
            self.assertEqual(self.N.categories(), ["trade", "event"])          # 모르는 값은 거름
        with mock.patch.dict(os.environ, {"UPBIT_NOTICE_CATEGORIES": "foo"}):
            self.assertEqual(self.N.categories(), self.N.DEFAULT_CATEGORIES)    # 전부 틀리면 기본값
        sub = json.loads(self.N.subscribe_message(["trade"]))
        self.assertEqual(sub[1], {"type": "announcement", "categories": ["trade"], "include_body": False})

    def test_format_notice(self):
        text = self.N.format_notice(json.loads(self.msg()))
        self.assertEqual(text.splitlines(), ["📢 업비트 공지 · 거래", "ABC 거래지원 종료 안내", "https://upbit.com/service_center/notice?id=1", "게시 12/20 10:51"])
        self.assertIsNone(self.N.format_notice({"type": "ticker"}))
        self.assertIsNone(self.N.format_notice(json.loads(self.msg(event_type="DELETED"))))
        self.assertIn("(제목 없음)", self.N.format_notice(json.loads(self.msg(title=" "))))

    def test_updated_only_when_enabled(self):
        from unittest import mock
        m = json.loads(self.msg(event_type="UPDATED"))
        with mock.patch.dict(os.environ, {"UPBIT_NOTICE_UPDATED": "0"}):
            self.assertIsNone(self.N.format_notice(m))
        with mock.patch.dict(os.environ, {"UPBIT_NOTICE_UPDATED": "1"}):
            self.assertIn("(수정)", self.N.format_notice(m))

    def test_handle_sends_once_and_records_errors(self):
        sent = []
        self.assertTrue(self.N.handle(self.msg(), sent.append, now=1000))
        self.assertFalse(self.N.handle(self.msg(), sent.append, now=1010))       # 같은 공지(재연결 직후)는 한 번만
        self.assertTrue(self.N.handle(self.msg(uuid="u2"), sent.append, now=1020))
        self.assertEqual(len(sent), 2)
        self.assertEqual(self.N.status["sent"], 2)
        self.assertTrue(self.N.handle(self.msg(uuid="u3"), sent.append, now=1000 + 86401 + 1))   # 하루 지난 뒤 새 공지가 오면 옛 기록 정리
        self.assertTrue(self.N.handle(self.msg(), sent.append, now=1000 + 86401 + 2))             # 정리된 공지는 다시 오면 알림
        self.assertFalse(self.N.handle("not json", sent.append))
        self.assertFalse(self.N.handle(json.dumps({"error": {"name": "INVALID_AUTH", "message": "bad"}}), sent.append, now=5))
        self.assertEqual(self.N.status["last_error"], "INVALID_AUTH: bad")
        self.assertEqual(len(sent), 4)


class EventNotifierTest(unittest.TestCase):
    def setUp(self):
        import event_notifier as E
        self.E = E
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "seen.json")
        self.sent = []
        self.names = {"005930": "삼성전자", "000660": "SK하이닉스"}

    def news(self, *titles):
        return lambda c: [{"key": f"{c}|{t}", "time": "12/23 09:00", "title": t, "source": "공시"} for t in titles]

    def test_news_first_scan_only_remembers(self):
        st = self.E.Store(self.path)
        sleep = lambda s: None
        self.E.scan_news(st, ["005930"], [], self.names, self.news("A", "B"), self.sent.append, sleep)
        self.assertEqual(self.sent, [])   # 처음엔 기억만
        self.E.scan_news(st, ["005930"], [], self.names, self.news("C", "A", "B"), self.sent.append, sleep)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("삼성전자", self.sent[0])
        self.assertIn("C", self.sent[0])
        st2 = self.E.Store(self.path)   # 파일에서 다시 읽어도 중복 알림 없음
        self.E.scan_news(st2, ["005930"], [], self.names, self.news("C", "A", "B"), self.sent.append, sleep)
        self.assertEqual(len(self.sent), 1)

    def test_news_watch_only_when_enabled(self):
        st = self.E.Store(self.path)
        sleep = lambda s: None
        self.E.scan_news(st, [], ["000660"], self.names, self.news("A"), self.sent.append, sleep, include_watch=True)
        self.E.scan_news(st, [], ["000660"], self.names, self.news("A", "B"), self.sent.append, sleep, include_watch=True)
        self.assertIn("관심", self.sent[0])
        n = len(self.sent)
        self.E.scan_news(st, [], ["000660"], self.names, self.news("A", "B", "C"), self.sent.append, sleep)   # 옵션 꺼짐: 조회 안 함
        self.assertEqual(len(self.sent), n)

    def test_status_change_added_and_removed(self):
        st = self.E.Store(self.path)
        sleep = lambda s: None
        self.E.scan_status(st, ["005930"], [], self.names, lambda c: ["투자주의", "VI"], self.sent.append, sleep)
        self.assertEqual(self.sent, [])
        self.E.scan_status(st, ["005930"], [], self.names, lambda c: ["투자주의", "VI"], self.sent.append, sleep)
        self.assertEqual(self.sent, [])   # 그대로면 알림 없음
        self.E.scan_status(st, ["005930"], [], self.names, lambda c: ["투자경고"], self.sent.append, sleep)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("지정: 투자경고", self.sent[0])
        self.assertIn("해제: 투자주의", self.sent[0])
        self.assertNotIn("VI", self.sent[0])   # VI 는 무시

    def test_schedule_new_and_imminent(self):
        import time as _t
        st = self.E.Store(self.path)
        sleep = lambda s: None
        now = _t.mktime(_t.strptime("20261222120000", "%Y%m%d%H%M%S")) - 9 * 3600 + 9 * 3600
        ev = lambda date: [{"key": f"dividend|005930|{date}|x", "kind": "dividend", "label": "배당", "code": "005930", "date": date, "detail": "현금배당 361"}]
        calls = {"d": "20261230"}
        fetch = lambda kind, c, s, e: ev(calls["d"]) if kind == "dividend" else []
        self.E.scan_schedule(st, ["005930"], [], self.names, fetch, self.sent.append, now=now, sleep=sleep)
        self.assertEqual(self.sent, [])
        calls["d"] = "20261231"   # 새 일정이 잡힘
        self.E.scan_schedule(st, ["005930"], [], self.names, fetch, self.sent.append, now=now, sleep=sleep)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("배당 일정", self.sent[0])
        self.assertIn("현금배당 361", self.sent[0])
        calls["d"] = "20261223"   # 내일이 기준일이면 임박 알림 한 번
        self.E.scan_schedule(st, ["005930"], [], self.names, fetch, self.sent.append, now=now, sleep=sleep)
        self.assertEqual(len(self.sent), 3)   # 새 키(날짜 변경) 알림 + 임박
        self.assertIn("임박", self.sent[2])
        self.E.scan_schedule(st, ["005930"], [], self.names, fetch, self.sent.append, now=now, sleep=sleep)
        self.assertEqual(len(self.sent), 3)

    def test_kb_rights_and_deposits(self):
        st = self.E.Store(self.path)
        rights = {"items": [], "errors": []}
        deposits = {"items": [], "errors": []}
        self.E.scan_kb(st, lambda: rights, lambda: deposits, self.sent.append)
        rights["items"].append({"key": "rt|1|005930|배당|20261230", "accName": "개인", "code": "005930", "name": "삼성전자", "kind": "배당",
                                "base": "20261230", "hold": 100, "alloc": 0, "expect": 36100, "fixed": 0, "payDt": ""})
        deposits["items"].append({"key": "dv|1|20261227|1", "accName": "개인", "date": "20261227", "name": "삼성전자", "amount": 36100})
        self.E.scan_kb(st, lambda: rights, lambda: deposits, self.sent.append)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("예정 36,100원", self.sent[0])
        self.assertIn("배당금 입금", self.sent[1])
        self.E.scan_kb(st, lambda: rights, lambda: deposits, self.sent.append)
        self.assertEqual(len(self.sent), 2)

    def test_kb_first_scan_failure_keeps_priming(self):
        st = self.E.Store(self.path)
        bad = {"items": [], "errors": [{"name": "개인", "error": "x"}]}
        self.E.scan_kb(st, lambda: bad, lambda: bad, self.sent.append)
        self.assertNotIn("kb", st.primed)   # 실패한 첫 조회는 기억 완료로 치지 않음
        ok = {"items": [{"key": "dv|1|20261201|1", "accName": "개인", "date": "20261201", "name": "A", "amount": 1}], "errors": []}
        self.E.scan_kb(st, lambda: {"items": [], "errors": []}, lambda: ok, self.sent.append)
        self.assertEqual(self.sent, [])   # 성공한 첫 조회는 기억만
        self.assertIn("kb", st.primed)


class FinOpinionTest(unittest.TestCase):
    """정보 탭 실적·의견: 추정실적 줄 순서·단위, 증권사별 최신 의견"""
    def setUp(self):
        import kis_client
        self.K = kis_client
        kis_client.FIN_CACHE.clear()

    def body(self, n3=8):   # 삼성전자 실제 응답(2026-12-27)
        rows = lambda *xs: [{f"data{i + 1}": str(float(v)) for i, v in enumerate(x)} for x in xs]
        return {"rt_cd": "0", "output1": {"estdate": "20261118"},
                "output2": rows((2589355, 3008709, 3336059, 7165869, 10001791), (-143, 162, 109, 1148, 396), (65670, 327260, 436011, 3770192, 6300433),
                                (-849, 3983, 332, 7647, 671), (144734, 336214, 442610, 2825325, 4790510), (-736, 1323, 316, 5383, 696)),
                "output3": rows((452335, 753568, 905276, 4243272, 6786130), (21310, 49500, 66050, 427027, 728367), (-736, 1323, 334, 5465, 706), (368, 107, 182, 53, 31),
                                (100, 36, 76, 30, 13), (41, 90, 108, 541, 575), (254, 279, 299, 218, 143), (71, 362, 720, 0, 0))[:n3],
                "output4": [{"dt": d} for d in ("2023.12", "2024.12", "2025.12", "2026.12E", "2027.12E")]}

    def test_estimate(self):
        e = self.K.parse_estimate(self.body())
        self.assertEqual([y["est"] for y in e["years"]], [False, False, False, True, True])
        self.assertEqual((e["rows"]["sales"][2], e["rows"]["op"][0], e["rows"]["eps"][0]), (3336059, 65670, 2131))
        self.assertEqual((e["rows"]["per"][1], e["rows"]["roe"][0], e["rows"]["debt"][0]), (10.7, 4.1, 25.4))

    def test_estimate_partial_and_empty(self):
        e = self.K.parse_estimate(self.body(3))                    # SK하이닉스처럼 지표가 3줄만 오는 종목
        self.assertEqual(set(e["rows"]), {"sales", "op", "net", "eps"})
        self.assertIsNone(self.K.parse_estimate({"output1": {"estdate": ""}, "output2": [], "output3": [], "output4": []}))

    def test_estimate_drops_mismatched_row(self):
        b = self.body()
        b["output3"][1], b["output3"][3] = b["output3"][3], b["output3"][1]   # 줄 순서가 바뀌면 틀린 EPS를 보여주지 않음
        self.assertNotIn("eps", self.K.parse_estimate(b)["rows"])

    def test_opinions(self):
        row = lambda d, f, o, g: {"stck_bsop_date": d, "mbcr_name": f, "invt_opnn": o, "hts_goal_prc": g}
        r = self.K.parse_opinions([row("20261116", "키움", "BUY", "290000"), row("20261214", "키움", "BUY", "270000"),
                                   row("20261207", "LS증권", "NotRated", "0"), row("20261201", "현대차", "Marketperform", "300000")])
        self.assertEqual([(x["firm"], x["kind"], x["goal"], x["prev"]) for x in r],
                         [("키움증권", "buy", 270000, 290000), ("LS증권", "none", None, None), ("현대차증권", "hold", 300000, None)])

    def test_cache_only_when_complete(self):
        calls, ok = [], {"op": False}

        def fake(tr, path, params):
            calls.append(tr)
            if tr == "FHKST663300C0" and not ok["op"]:
                raise RuntimeError("x")
            return 200, (self.body() if tr == "HHKST668300C0" else {"rt_cd": "0", "output": []})
        old, self.K._kis_get = self.K._kis_get, fake
        try:
            self.assertEqual(self.K.get_fin_opinion("005930")["partial"], ["invest-opinion"])
            ok["op"] = True
            self.assertEqual(self.K.get_fin_opinion("005930")["partial"], [])
            self.K.get_fin_opinion("005930")
            self.assertEqual(len(calls), 4)     # 일부 실패는 저장하지 않고, 다 받은 뒤에는 다시 묻지 않음
        finally:
            self.K._kis_get = old


class NxtPanelTest(unittest.TestCase):
    """호가·체결·거래원을 NXT(NX)로 조회: 시장 구분값이 KIS까지 가고, KRX 캐시와 섞이지 않음"""
    def test_market_param_and_cache(self):
        import kis_client as K
        asked = []

        class R:
            status_code = 200

            def __init__(self, body):
                self._b = body

            def json(self):
                return self._b

        def get(url, headers=None, params=None, timeout=None):
            mk = params["FID_COND_MRKT_DIV_CODE"]
            asked.append((url.rsplit("/", 1)[-1], mk))
            px = "919000" if mk == "NX" else "940000"
            if "asking" in url:
                return R({"rt_cd": "0", "output1": {"askp1": px, "askp_rsqn1": "10", "bidp1": px, "bidp_rsqn1": "5", "aspr_acpt_hour": "083325"}, "output2": {}})
            if "ccnl" in url:
                return R({"rt_cd": "0", "output": [{"stck_cntg_hour": "083351", "stck_prpr": px, "cntg_vol": "3"}]})
            return R({"rt_cd": "0", "output": [{"seln_mbcr_name1": "키움증권", "total_seln_qty1": "7776" if mk == "NX" else "1"}]})

        class S:
            pass
        s = S(); s.get = get
        old = K._rest_session, K._get_access_token
        K._rest_session, K._get_access_token = s, lambda: "t"
        for c in (K.ASKING_RAW_CACHE, K.TICKS_CACHE, K.MEMBERS_CACHE):
            c.clear()
        try:
            self.assertEqual([K.get_orderbook("009150", m)["asks"][-1]["price"] for m in ("J", "NX", "J")], [940000, 919000, 940000])
            self.assertEqual([K.get_ticks("009150", m)["rows"][0]["price"] for m in ("J", "NX")], [940000, 919000])
            self.assertEqual([K.get_members("009150", m)["sell"][0]["qty"] for m in ("J", "NX")], [1, 7776])
            self.assertEqual(len(asked), 6)
        finally:
            K._rest_session, K._get_access_token = old
            for c in (K.ASKING_RAW_CACHE, K.TICKS_CACHE, K.MEMBERS_CACHE):
                c.clear()



class DividendInfoTest(unittest.TestCase):
    """KB 종목 기본정보(ivm10050)에서 배당수익률·결산월 읽기 (2026-12-29)"""

    def setUp(self):
        kb_client._div_cache.clear()
        self.old = kb_client.ACCOUNTS, kb_client._call
        kb_client.ACCOUNTS = [{"id": "1", "name": "개인"}]

    def tearDown(self):
        kb_client.ACCOUNTS, kb_client._call = self.old
        kb_client._div_cache.clear()

    def test_parse_and_cache(self):
        calls = []

        def fake(acc, api, body):
            calls.append((api, body["is_cd"]))
            return {"dvdnd_yld_p2": "            1.39", "clsac_mm": "12"}
        kb_client._call = fake
        self.assertEqual(kb_client.get_div_info("005930"), {"yield": 1.39, "settle_month": 12})
        kb_client.get_div_info("005930")
        self.assertEqual(calls, [("ivm10050", "005930")])   # 두 번째는 캐시

    def test_zero_yield_and_blank_month_become_none(self):
        kb_client._call = lambda acc, api, body: {"dvdnd_yld_p2": "            0.00", "clsac_mm": "  "}
        self.assertEqual(kb_client.get_div_info("005935"), {"yield": None, "settle_month": None})

    def test_failure_is_remembered_briefly(self):
        n = []

        def boom(acc, api, body):
            n.append(1)
            raise RuntimeError("KB 조회 실패")
        kb_client._call = boom
        for _ in range(3):
            with self.assertRaises(RuntimeError):
                kb_client.get_div_info("005930")
        self.assertEqual(len(n), 1)   # 실패도 잠깐 기억해서 KB를 계속 두드리지 않음

    def test_no_accounts(self):
        kb_client.ACCOUNTS = []
        with self.assertRaises(RuntimeError):
            kb_client.get_div_info("005930")


class CoinMarketTest(unittest.TestCase):
    """코인 '시장' 탭 정보 모음: 부분 실패는 None, 경보·시총·파생 읽기 (2026-12-29)"""

    def setUp(self):
        import coin_market
        import upbit_client
        self.cm, self.up = coin_market, upbit_client
        self.old = coin_market._get, upbit_client._get, coin_market.MOCK
        coin_market._cache.clear()
        coin_market.MOCK = False

    def tearDown(self):
        self.cm._get, self.up._get, self.cm.MOCK = self.old
        self.cm._cache.clear()

    def _fake(self, deriv_ok=True):
        def up_get(path, params=None):
            return [{"market": "KRW-BTC", "market_event": {"warning": False, "caution": {"PRICE_FLUCTUATIONS": False}}},
                    {"market": "KRW-ABC", "market_event": {"warning": True, "caution": {"TRADING_VOLUME_SOARING": True, "DEPOSIT_AMOUNT_SOARING": False}}}]

        def get(url, params=None, timeout=6):
            if "coins/markets" in url:
                if params["page"] == 2:
                    return [{"symbol": "btc", "market_cap": 1, "market_cap_rank": 999}]   # 같은 심볼은 첫 쪽(큰 코인)을 씀
                return [{"symbol": "btc", "market_cap": 1.3e15, "market_cap_rank": 1, "circulating_supply": 2.0e7, "max_supply": 2.1e7,
                         "ath": 1.7e8, "ath_change_percentage": -63.0, "ath_date": "2025-10-06T00:00:00.000Z"}]
            if "premiumIndex" in url:
                if not deriv_ok:
                    raise RuntimeError("400")
                return {"lastFundingRate": "0.00006", "nextFundingTime": 1, "markPrice": "49000"}
            if "openInterest" in url:
                return {"openInterest": "100"}
            if "globalLongShort" in url:
                return [{"longShortRatio": "1.5", "longAccount": "0.6"}]
            if "alternative.me" in url:
                return {"data": [{"value": "13", "value_classification": "Extreme Fear"}]}
            if "global" in url:
                return {"data": {"market_cap_percentage": {"btc": 54.4}, "market_cap_change_percentage_24h_usd": -2.1}}
            raise AssertionError(url)
        self.cm._get, self.up._get = get, up_get

    def test_full(self):
        self._fake()
        d = self.cm.get_info("CR.KRW-BTC")
        self.assertFalse(d["warning"])
        self.assertEqual(d["cap"]["rank"], 1)
        self.assertAlmostEqual(d["deriv"]["funding"], 0.006, places=6)
        self.assertEqual(d["deriv"]["oi_usd"], 100 * 49000)
        self.assertEqual(d["deriv"]["long_pct"], 60.0)
        self.assertEqual(d["market"]["fng"], 13)
        self.assertEqual(d["market"]["btc_dom"], 54.4)

    def test_warning_and_missing_parts(self):
        self._fake(deriv_ok=False)
        d = self.cm.get_info("CR.KRW-ABC")
        self.assertTrue(d["warning"])
        self.assertEqual(d["caution"], ["거래량 급증"])
        self.assertIsNone(d["cap"])      # CoinGecko 상위 목록에 없는 코인
        self.assertIsNone(d["deriv"])    # 바이낸스 선물이 없는 코인

    def test_not_coin(self):
        with self.assertRaises(ValueError):
            self.cm.get_info("005930")



class UpbitTradesTest(unittest.TestCase):
    """내 코인 거래 내역: 체결 평균가·합계·7일 단위 조회·query_hash (2026-12-29)"""

    def setUp(self):
        import upbit_client
        self.u = upbit_client
        self.old = upbit_client.MOCK, upbit_client._closed_orders, upbit_client.name_of
        upbit_client.MOCK = False
        upbit_client.name_of = lambda m: m[4:]
        upbit_client._trade_cache.clear()

    def tearDown(self):
        self.u.MOCK, self.u._closed_orders, self.u.name_of = self.old
        self.u._trade_cache.clear()

    def test_summary(self):
        rows = [
            {"uuid": "a", "market": "KRW-BTC", "side": "bid", "created_at": "2026-12-20T10:00:00+09:00", "executed_volume": "0.002", "executed_funds": "200000", "paid_fee": "100"},
            {"uuid": "b", "market": "KRW-BTC", "side": "ask", "created_at": "2026-12-25T10:00:00+09:00", "executed_volume": "0.001", "executed_funds": "120000", "paid_fee": "60"},
            {"uuid": "c", "market": "BTC-ETH", "side": "bid", "created_at": "2026-12-25T11:00:00+09:00", "executed_volume": "1", "executed_funds": "1", "paid_fee": "0"},
            {"uuid": "d", "market": "KRW-XRP", "side": "bid", "created_at": "2026-12-26T11:00:00+09:00", "executed_volume": "0", "executed_funds": "0", "paid_fee": "0"},
        ]
        self.u._closed_orders = lambda days: rows
        d = self.u.get_trades(30)
        self.assertEqual(len(d["trades"]), 2)                    # 원화 마켓·체결 있는 것만
        self.assertEqual(d["trades"][0]["sym"], "BTC")
        self.assertEqual(d["trades"][0]["time"], "2026-12-25T10:00:00+09:00")   # 최신순
        self.assertEqual(d["trades"][1]["price"], 100000000)        # 평균체결가 = 금액/수량
        s = d["summary"][0]
        self.assertEqual((s["buy"], s["sell"], s["fee"], s["n"]), (200000, 120000, 160, 2))
        self.assertEqual(d["total"]["n"], 2)

    def test_days_clamped(self):
        seen = []
        self.u._closed_orders = lambda days: seen.append(days) or []
        self.u.get_trades(500)
        self.u.get_trades(0)
        self.assertEqual(seen, [365, 1])

    def test_jwt_has_query_hash(self):
        import base64
        os.environ["UPBIT_ACCESS_KEY"], os.environ["UPBIT_SECRET_KEY"] = "ak", "sk"
        tok = self.u._jwt("state=done&limit=1000")
        pad = lambda x: x + "=" * (-len(x) % 4)
        claims = json.loads(base64.urlsafe_b64decode(pad(tok.split(".")[1])))
        import hashlib
        self.assertEqual(claims["query_hash"], hashlib.sha512(b"state=done&limit=1000").hexdigest())
        self.assertEqual(claims["query_hash_alg"], "SHA512")
        self.assertNotIn("query_hash", json.loads(base64.urlsafe_b64decode(pad(self.u._jwt().split(".")[1]))))



class UpbitTransfersTest(unittest.TestCase):
    """입출금 내역: 완료 건만, 기간 거름, 최신순 (2026-12-29)"""

    def test_filter_and_sort(self):
        import upbit_client as u
        from datetime import datetime, timedelta, timezone
        old = u.MOCK, u._transfers, u.name_of, u.markets
        u.MOCK = False
        u.name_of = lambda m: m[4:]
        u.markets = lambda: [{"market": "KRW-IOST"}]
        u._transfer_cache.clear()
        now = datetime.now(timezone(timedelta(hours=9)))
        iso = lambda d: (now - timedelta(days=d)).isoformat(timespec="seconds")
        u._transfers = lambda days: [
            {"type": "deposit", "currency": "IOST", "state": "ACCEPTED", "created_at": iso(5), "amount": "1.03", "fee": "0"},
            {"type": "withdraw", "currency": "XYZ", "state": "DONE", "created_at": iso(2), "done_at": iso(1), "amount": "10", "fee": "0.1"},
            {"type": "deposit", "currency": "KRW", "state": "REJECTED", "created_at": iso(3), "amount": "5", "fee": "0"},
            {"type": "deposit", "currency": "KRW", "state": "ACCEPTED", "created_at": iso(100), "amount": "7", "fee": "0"},
        ]
        try:
            d = u.get_transfers(30)
            self.assertEqual([(r["sym"], r["kind"]) for r in d["rows"]], [("XYZ", "withdraw"), ("IOST", "deposit")])
            self.assertEqual(d["total"], {"deposit": 1, "withdraw": 1})
            self.assertEqual(d["rows"][0]["fee"], 0.1)
        finally:
            u.MOCK, u._transfers, u.name_of, u.markets = old
            u._transfer_cache.clear()



class UpbitOrderActionTest(unittest.TestCase):
    """업비트 미체결 취소·정정: 꺼짐 기본, 서버 재조회, 한도, query_hash 서명 (2026-12-29)"""

    def setUp(self):
        import upbit_client
        self.u = upbit_client
        self.old = (upbit_client.MOCK, upbit_client.get_open_orders, upbit_client._http, upbit_client.ORDER_LOG, upbit_client._jwt)
        upbit_client.MOCK = False
        self.live = [{"uuid": "u1", "code": "CR.KRW-BTC", "side": "bid", "type": "limit", "price": 100000000.0, "remain": 0.001, "cur": 101000000.0},
                     {"uuid": "u2", "code": "CR.KRW-XRP", "side": "bid", "type": "price", "price": 50000.0, "remain": 0, "cur": 3000.0}]
        upbit_client.get_open_orders = lambda: self.live
        upbit_client.ORDER_LOG = os.path.join(tempfile.mkdtemp(), "order_log.jsonl")
        self.signed = []
        upbit_client._jwt = lambda q=None: self.signed.append(q) or "tok"
        self.calls = []

        class R:
            status_code = 200
            def __init__(s, d): s.d = d
            def json(s): return s.d
        outer = self

        class S:
            def delete(s, url, headers=None, timeout=0):
                outer.calls.append(("DELETE", url)); return R({"uuid": "u1", "state": "wait"})
            def post(s, url, headers=None, json=None, timeout=0):
                outer.calls.append(("POST", url, json)); return R({"new_order_uuid": "n1"})
        upbit_client._http = lambda: S()
        os.environ["UPBIT_ORDER_ENABLED"] = "1"

    def tearDown(self):
        (self.u.MOCK, self.u.get_open_orders, self.u._http, self.u.ORDER_LOG, self.u._jwt) = self.old
        os.environ.pop("UPBIT_ORDER_ENABLED", None)

    def test_disabled_by_default(self):
        os.environ.pop("UPBIT_ORDER_ENABLED")
        with self.assertRaises(RuntimeError):
            self.u.cancel_order("u1")
        self.assertEqual(self.calls, [])

    def test_cancel_signs_query_and_checks_live(self):
        self.assertTrue(self.u.cancel_order("u1")["ok"])
        self.assertEqual(self.calls, [("DELETE", self.u.BASE + "/order?uuid=u1")])
        self.assertEqual(self.signed, ["uuid=u1"])
        with self.assertRaises(RuntimeError):
            self.u.cancel_order("gone")                       # 이미 체결·취소된 주문은 보내지 않음
        self.assertEqual(len(self.calls), 1)
        self.assertIn('"act": "cancel"', open(self.u.ORDER_LOG, encoding="utf-8").read())

    def test_amend_rules(self):
        r = self.u.amend_order("u1", 100500000)
        self.assertEqual(r["uuid"], "n1")
        m, url, body = self.calls[0]
        self.assertEqual((m, body["prev_order_uuid"], body["new_price"], body["new_volume"], body["new_ord_type"]), ("POST", "u1", "100500000", "remain_only", "limit"))
        for bad in (150000000, 100000000, "abc", -1):         # 현재가 ±10% 밖, 같은 가격, 숫자 아님
            with self.assertRaises(RuntimeError):
                self.u.amend_order("u1", bad)
        with self.assertRaises(RuntimeError):
            self.u.amend_order("u2", 3000)                    # 시장가성 주문은 정정 불가
        for none in (0, None):                                # 현재가를 못 받았으면 한도를 검사할 수 없어 거절
            self.live[0]["cur"] = none
            with self.assertRaises(RuntimeError):
                self.u.amend_order("u1", 100500000)
        self.assertEqual(len(self.calls), 1)
