import datetime as dt
import tempfile
import unittest
from pathlib import Path

from dealhunter import deals as D
from dealhunter import digest, names
from dealhunter.config import ROOT, Config
from dealhunter.kiwi import month_windows
from dealhunter.models import Leg, RoundTrip
from dealhunter.skiplagged import Breaker
from dealhunter.store import Store

CFG = """
[general]
home = "BOD"
nearby = ["PAR"]
[awards]
program = "flyingblue"
cabins = ["economy", "business"]
longhaul_min_km = 3000
mile_value_eur = 0.01
[awards.anomaly]
max_ratio = { economy = 0.42, business = 0.55 }
good_deal_cabins = ["business"]
good_deal_max_ratio = 0.65
good_deal_route_ratio = 0.5
history_ratio = 0.65
min_history_days = 3
fallback_model = { economy = [433.8, 0.494], business = [865.7, 0.520] }
[skyteam_cash]
deal_ratio = 0.65
error_ratio = 0.45
premium_deal_ratio = 0.55
premium_max_vs_economy = 1.6
business_max_vs_economy = 2.0
[xp]
bands_miles = [2000, 3500, 5000]
economy = [5, 8, 10, 12]
business = [15, 24, 30, 36]
[weekend]
destinations = ["LIS"]
out_days = [4]
back_days = [6]
min_nights = 2
max_nights = 2
max_price_eur = 150
min_discount_pct = 35
[fx]
USD = 0.9
[metros]
LON = ["LHR", "LGW"]
BOD = ["BOD"]
PAR = ["CDG", "ORY"]
NYC = ["JFK", "EWR"]
"""
TODAY = dt.date(2026, 11, 26)


def cfg() -> Config:
    p = Path(tempfile.mkdtemp()) / "c.toml"
    p.write_text(CFG)
    return Config(p)


def store() -> Store:
    return Store(Path(tempfile.mkdtemp()) / "h.sqlite")


def award(o, d, date, miles, cabin="business", taxes=300.0, oc=None, dc=None):
    c = cfg()
    return Leg(kind="award", program="flyingblue", origin=o, dest=d, origin_city=oc or c.city_of(o),
               dest_city=dc or c.city_of(d), date=date, miles=miles, taxes_eur=taxes, cabin=cabin,
               carriers=["AF"], url=f"u/{o}{d}{date}")


class AwardTest(unittest.TestCase):
    def test_tahiti_like_business_is_a_real_anomaly(self):
        c = cfg()
        legs = [award("CDG", "PPT", TODAY + dt.timedelta(days=10), 60000)]          # ~15 700 km
        legs += [award("PPT", "CDG", TODAY + dt.timedelta(days=d), 130000) for d in range(20, 26)]
        ds = D.award_deals(c, legs, store(), TODAY)
        self.assertEqual(len(ds), 1)
        self.assertTrue(ds[0].strong)
        self.assertIn("Paris → Papeete (Tahiti) · Business", ds[0].title)
        self.assertIn("Anomalie", ds[0].lines[0])
        self.assertEqual(ds[0].meta["direction"], "out")
        self.assertIsNotNone(ds[0].meta["award_comp"])

    def test_short_haul_and_normal_prices_are_ignored(self):
        c = cfg()
        legs = [award("LHR", "AMS", TODAY + dt.timedelta(days=d), 6000, "economy") for d in range(1, 9)]
        legs += [award("LHR", "JFK", TODAY + dt.timedelta(days=d), 45000) for d in range(1, 9)]   # 0.58: normal
        self.assertEqual(D.award_deals(c, legs, store(), TODAY), [])

    def test_business_good_deal_needs_cheap_vs_other_dates(self):
        c = cfg()
        legs = [award("CDG", "MEX", TODAY + dt.timedelta(days=d), 150000) for d in range(1, 10)]
        legs.append(award("CDG", "MEX", TODAY + dt.timedelta(days=12), 60000))
        ds = D.award_deals(c, legs, store(), TODAY)
        self.assertEqual(len(ds), 1)
        self.assertFalse(ds[0].strong)
        self.assertIn("de 60\u202f000 à", ds[0].lines[0])
        self.assertIn("train jusqu’à Paris", ds[0].lines[-1])

    def test_history_makes_a_route_drop_an_anomaly(self):
        c, st = cfg(), store()
        for i in range(3):
            st.record_min("award", "economy", "BOD", "NYC", 40000, TODAY - dt.timedelta(days=5 - i))
        legs = [award("BOD", "JFK", TODAY + dt.timedelta(days=3), 25000, "economy")]
        ds = D.award_deals(c, legs, st, TODAY)
        self.assertEqual(len(ds), 1)
        self.assertIn("depuis 3 jours", " ".join(ds[0].lines))


class CashTest(unittest.TestCase):
    def rt(self, price, window, cabin="economy", out=dt.date(2027, 3, 7)):
        return RoundTrip(cabin, "BOD", "JFK", "BOD", "NYC", out, out + dt.timedelta(days=14), price,
                         ["KL"], [("BOD", "AMS", "KL", cabin), ("AMS", "JFK", "KL", cabin),
                                  ("JFK", "AMS", "KL", cabin), ("AMS", "BOD", "KL", cabin)],
                         "k", window)

    def eco(self):
        return [self.rt(800, "2027-01"), self.rt(820, "2027-04"), self.rt(780, "2027-07")]

    def test_economy_error_fare_with_xp_and_hub(self):
        ds = D.cash_deals(cfg(), self.eco() + [self.rt(300, "2027-10")], store(), TODAY, record=True)
        self.assertEqual(len(ds), 1)
        self.assertIn("Prix exceptionnel", ds[0].lines[0])
        self.assertIn("escale à Amsterdam", ds[0].lines[2])
        self.assertIn("XP Flying Blue", ds[0].lines[2])
        self.assertIn("Air France · KLM", ds[0].badge)
        self.assertIn("google.com/travel/flights", ds[0].links[0][1])

    def test_normal_prices_no_deal(self):
        self.assertEqual(D.cash_deals(cfg(), self.eco(), store(), TODAY, record=False), [])

    def test_premium_only_when_close_to_economy_price(self):
        prem = [self.rt(p, w, "premium") for p, w in [(2400, "a"), (2500, "b"), (2300, "c")]]
        cheap_but_pricey = self.rt(1300, "d", "premium")      # -46 % but 1.6 x eco = 1 280 € -> rejected
        ds = D.cash_deals(cfg(), self.eco() + prem + [cheap_but_pricey], store(), TODAY, record=False)
        self.assertEqual(ds, [])
        bargain = self.rt(1100, "d", "premium")                # -54 % and <= 1 280 € -> kept
        ds = D.cash_deals(cfg(), self.eco() + prem + [bargain], store(), TODAY, record=False)
        self.assertEqual(len(ds), 1)
        self.assertIn("presque le prix d'un billet éco", ds[0].lines[0])

    def test_xp_bands(self):
        c = cfg()
        self.assertEqual(c.xp_for(400, "business"), 15)       # medium haul
        self.assertEqual(c.xp_for(9200, "business"), 36)      # > 5000 miles
        self.assertEqual(c.xp_for(5850, "economy"), 10)       # 3 600 miles


class WeekendTest(unittest.TestCase):
    def test_weekend_far_below_usual(self):
        c = cfg()
        fri = dt.date(2027, 1, 8)
        legs = []
        for w in range(6):
            f = fri + dt.timedelta(weeks=w)
            out = 20 if w == 3 else 90
            legs.append(Leg("cash", "cash", "BOD", "LIS", "BOD", "LIS", f, taxes_eur=out, url="o"))
            legs.append(Leg("cash", "cash", "LIS", "BOD", "LIS", "BOD", f + dt.timedelta(days=2),
                            taxes_eur=25 if w == 3 else 80, url="r"))
        ds = D.weekend_deals(c, legs, store(), TODAY, record=True)
        self.assertEqual(len(ds), 1)
        self.assertIn("45 € aller-retour", ds[0].lines[0])
        self.assertIn("Bordeaux ⇄ Lisbonne", ds[0].title)


class PlumbingTest(unittest.TestCase):
    def test_breaker(self):
        b = Breaker("x", limit=3)
        for _ in range(3):
            b.record(False)
        self.assertTrue(b.open)
        b2 = Breaker("y", limit=3, max_consecutive=4)
        b2.record(True)
        for _ in range(4):
            b2.record(False)
        self.assertTrue(b2.open)

    def test_alert_dedup(self):
        st = store()
        now = dt.datetime(2027, 1, 1)
        self.assertTrue(st.should_alert("k", 100, 10, 7, now))
        st.mark_alerted("k", 100, now)
        self.assertFalse(st.should_alert("k", 95, 10, 7, now))
        self.assertTrue(st.should_alert("k", 89, 10, 7, now))

    def test_month_windows_cover_ten_months(self):
        w = month_windows(dt.date(2026, 11, 26), 10, 2)
        self.assertEqual(len(w), 5)
        self.assertEqual(w[0][0], dt.date(2026, 12, 1))
        self.assertEqual(w[-1][1], dt.date(2027, 9, 30))

    def test_french_dates_and_digest(self):
        self.assertEqual(names.date_list([dt.date(2026, 11, 27), dt.date(2026, 12, 2), dt.date(2026, 12, 3)]),
                         "27 nov. · 2, 3 déc.")
        from dealhunter.models import Deal
        msgs = digest.telegram({"awards": [Deal("awards", "k", 1, 0.5, "A ⇄ B", ["l1"], [("Voir", "u?a=1&b=2")])]},
                               dt.datetime(2026, 11, 26))
        self.assertIn("ANOMALIES FLYING BLUE", msgs[0])
        self.assertIn('href="u?a=1&amp;b=2"', msgs[0])

    def test_shipped_config_loads(self):
        c = Config(ROOT / "config.toml")
        self.assertEqual(c.home, "PAR")
        self.assertEqual(c.home_group, ["PAR"])


if __name__ == "__main__":
    unittest.main()


class LinksTest(unittest.TestCase):
    def test_google_flights_tfs_round_trip(self):
        import base64
        from dealhunter import links as L
        url = L.google_flights("BOD", "VIE", dt.date(2027, 3, 3), dt.date(2027, 3, 7), airlines=["AF", "KL"])
        tfs = url.split("tfs=")[1].split("&")[0]
        raw = base64.urlsafe_b64decode(tfs + "=" * (-len(tfs) % 4))
        for part in (b"2027-03-03", b"2027-03-07", b"BOD", b"VIE", b"AF", b"KL"):
            self.assertIn(part, raw)

    def test_airline_links_carry_dates(self):
        from dealhunter import links as L
        d1, d2 = dt.date(2027, 2, 26), dt.date(2027, 3, 1)
        self.assertIn("dd=2027-02-26", L.easyjet("BOD", "NAP", d1, d2))
        self.assertIn("rd=2027-03-01", L.easyjet("BOD", "NAP", d1, d2))
        self.assertIn("dateIn=2027-03-01", L.ryanair("BOD", "MAD", d1, d2))
        from urllib.parse import unquote
        self.assertIn("BOD:A-20270226>NAP:A-20270301>BOD:A", unquote(L.afkl("BOD", "NAP", d1, d2)))
