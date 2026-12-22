"""Targeted trip: fixed travel window + a region (e.g. South-East Asia, 14 Jan -> 5 Feb).

For each destination: the cheapest round trip (any airline), the cheapest on Air France / KLM /
SkyTeam (Flying Blue), and Flying Blue award round trips when the window is within seats.aero's
60 days. Sent as one e-mail, then re-checked daily until departure (new e-mail only when better).
"""
from __future__ import annotations

import datetime as dt
import logging
import time

from . import links as L
from . import names
from .config import Config
from .kiwi import URL as KIWI_URL
from .mcp import MCPClient, MCPError
from .models import Deal
from .names import SKYTEAM, n
from .seats import SeatsAero
from .skiplagged import Breaker

log = logging.getLogger(__name__)
CABIN_KIWI = {"economy": "M", "premium": "W", "business": "C"}
CABIN_FR = {"economy": "Économie", "premium": "Premium", "business": "Business"}


class TripScan:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.t = cfg.raw.get("trip", {})
        self.start = dt.date.fromisoformat(self.t["start"])
        self.end = dt.date.fromisoformat(self.t["end"])
        self.nmin, self.nmax = int(self.t.get("min_nights", 7)), int(self.t.get("max_nights", 22))
        self.calls = 0
        self.breaker = Breaker("kiwi-trip", limit=3, max_consecutive=8)
        self._k: MCPClient | None = None

    def active(self, today: dt.date) -> bool:
        return bool(self.t.get("enabled", False)) and today < self.start

    # --- cash (Kiwi) ---------------------------------------------------------
    def _kiwi(self, dest: str, cabin: str, skyteam: bool) -> list[dict]:
        last_out = self.end - dt.timedelta(days=self.nmin)
        args = {"flyFrom": self.cfg.home, "flyTo": dest,
                "departureDate": self.start.strftime("%d/%m/%Y"), "departureDateTo": last_out.strftime("%d/%m/%Y"),
                "returnDate": (self.start + dt.timedelta(days=self.nmin)).strftime("%d/%m/%Y"),
                "returnDateTo": self.end.strftime("%d/%m/%Y"),
                "nights_in_dst_from": self.nmin, "nights_in_dst_to": self.nmax,
                "cabinClass": CABIN_KIWI[cabin], "currency": "EUR", "sort": "price",
                "max_sector_stopovers": int(self.t.get("max_stops", 1)), "allow_self_transfer": False}
        if skyteam:
            args["select_airlines"] = ",".join(sorted(SKYTEAM))
        self.calls += 1
        try:
            if self._k is None:
                self._k = MCPClient(KIWI_URL, retries=1)
            res = self._k.call("search-flight", args)
        except MCPError as e:
            self.breaker.record(False)
            log.debug("trip kiwi %s failed: %s", dest, e)
            return []
        self.breaker.record(True)
        out = []
        for it in (res.get("itineraries", []) if isinstance(res, dict) else []):
            ob, ib = it.get("outbound") or {}, it.get("inbound") or {}
            segs = (ob.get("segments") or []) + (ib.get("segments") or [])
            if not segs or not ib:
                continue
            if skyteam and any(s.get("carrier") not in SKYTEAM for s in segs):
                continue
            route = ob.get("route") or []
            out.append({"price": float(it.get("price", 0)), "origin": route[0], "dest": route[-1],
                        "out": dt.date.fromisoformat(ob["departureTime"][:10]),
                        "back": dt.date.fromisoformat(ib["departureTime"][:10]),
                        "dep": ob["departureTime"][11:16], "ret": ib["departureTime"][11:16],
                        "stops": max(int(ob.get("stops", 0)), int(ib.get("stops", 0))),
                        "via": [s.get("to") for s in (ob.get("segments") or [])[:-1]],
                        "carriers": sorted({s.get("carrier", "") for s in segs}), "cabin": cabin,
                        "url": it.get("bookingUrl", "")})
        return out

    def cash(self) -> dict[str, dict]:
        """{dest: {"any": best, "skyteam": best}} for each cabin configured (economy first)."""
        res: dict[str, dict] = {}
        interval = float(self.t.get("interval_s", 1.5))
        for dest in self.t.get("destinations", []):
            for cabin in self.t.get("cabins", ["economy"]):
                for sky in (False, True):
                    if self.breaker.open:
                        break
                    trips = self._kiwi(dest, cabin, sky)
                    time.sleep(interval)
                    if not sky:   # Maëlle prefers paying a bit more to avoid the Chinese carriers
                        trips = [x for x in trips if not set(x["carriers"]) & CHINESE]
                    if trips:
                        best = min(trips, key=lambda x: x["price"])
                        res.setdefault(dest, {})[f"{cabin}|{'skyteam' if sky else 'any'}"] = best
        log.info("trip cash: %d calls, %d destinations with prices", self.calls, len(res))
        return res

    # --- miles (seats.aero, only inside its 60-day window) -------------------
    def awards(self) -> dict[tuple, dict]:
        sa = SeatsAero(self.cfg)
        homes = self.cfg.expand(self.cfg.home)
        dests = [a for d in self.t.get("destinations", []) for a in self.cfg.expand(d)]
        best: dict[tuple, dict] = {}
        for cabin in self.t.get("award_cabins", ["economy", "premium", "business"]):
            outs = sa.search(homes, dests, cabin, 10, self.start, self.end - dt.timedelta(days=self.nmin))
            backs = sa.search(dests, homes, cabin, 10, self.start + dt.timedelta(days=self.nmin), self.end)
            for o in outs:
                for b in backs:
                    if self.cfg.city_of(b.origin) != self.cfg.city_of(o.dest):
                        continue
                    if not (self.nmin <= (b.date - o.date).days <= self.nmax):
                        continue
                    k = (self.cfg.city_of(o.dest), cabin)
                    tot = (o.miles + b.miles, o.taxes_eur + b.taxes_eur)
                    if k not in best or tot < (best[k]["miles"], best[k]["taxes"]):
                        best[k] = {"miles": tot[0], "taxes": tot[1], "out": o, "back": b, "cabin": cabin}
        log.info("trip awards: %d calls, %d destination/cabin round trips", sa.calls, len(best))
        return best


# --- deals for the e-mail ----------------------------------------------------
def _cash_deal(cfg: Config, dest: str, t: dict, label: str, kind: str) -> Deal:
    hub = t["via"][0] if t["via"] else None
    via = f", escale à {cfg.city_name(cfg.city_of(hub))}" if hub else ", vol direct"
    d = Deal("cash", f"trip|{kind}|{t['cabin']}|{dest}", t["price"], 1.0,
             f"{cfg.city_name(cfg.home)} ⇄ {cfg.city_name(dest)} · {CABIN_FR[t['cabin']]}",
             [f"{n(t['price'])} € aller-retour par personne ({label})",
              f"Du {names.day(t['out'])} au {names.day(t['back'])} {t['back'].year}",
              f"{names.airlines(t['carriers'])}{via}"],
             [("Voir ce vol sur Google Vols", L.google_flights(t["origin"], t["dest"], t["out"], t["back"],
                                                                cabin=t["cabin"], airlines=t["carriers"]))])
    d.price_eur = t["price"]
    sky = all(c in SKYTEAM for c in t["carriers"])
    d.badge_kind = "skyteam" if sky else "other"
    d.badge = (("Air France · KLM" if set(t["carriers"]) <= {"AF", "KL"} else names.airlines(t["carriers"]))
               + (" · compte pour Flying Blue" if sky else " · hors Flying Blue"))
    d.meta = {"city": dest, "checkin": t["out"].isoformat(), "checkout": t["back"].isoformat(),
              "airline": names.airlines(t["carriers"]),
              "times": f"Départ {t['dep'].replace(':', 'h')} · retour {t['ret'].replace(':', 'h')}"}
    return d


def _award_deal(cfg: Config, dest: str, a: dict, cash_ref: float | None) -> Deal:
    o, b = a["out"], a["back"]
    value = ""
    if cash_ref and a["miles"]:
        cpm = 100 * (cash_ref - a["taxes"]) / a["miles"]
        value = f" · {cpm:.1f} c€ par mile face au billet cash" if cpm > 0 else ""
    d = Deal("awards", f"trip|award|{a['cabin']}|{dest}", a["miles"], 1.0,
             f"{cfg.city_name(cfg.home)} ⇄ {cfg.city_name(dest)} · {CABIN_FR[a['cabin']]}",
             [f"{n(a['miles'])} miles + {n(a['taxes'])} € l'aller-retour (billet Prime{value})",
              f"Du {names.day(o.date)} au {names.day(b.date)} {b.date.year}",
              f"{names.airlines(sorted(set(o.carriers + b.carriers)))}"],
             [("Chercher sur airfrance.fr (Réserver avec des Miles)", "https://wwws.airfrance.fr/")])
    d.badge_kind, d.badge = "miles", "Billet Prime Flying Blue · payé en miles"
    d.meta = {"city": dest, "checkin": o.date.isoformat(), "checkout": b.date.isoformat(),
              "airline": "Flying Blue"}
    return d


# Chinese airlines: excluded from the "cheapest" picks of the trip (Maëlle's preference)
CHINESE = {"CA", "MU", "CZ", "HU", "MF", "3U", "HO", "9C", "ZH", "SC", "FM", "KN", "GS", "JD", "8L", "GJ", "TV",
           "EU", "DZ", "G5", "PN", "QW", "Y8", "NS", "BK", "UQ", "DR", "A6", "RY", "OQ", "KY", "FU", "GX", "JR",
           "AQ", "GT", "HX", "UO", "NX"}


def build_deals(cfg: Config, cash: dict, awards: dict) -> list[Deal]:
    t = cfg.raw.get("trip", {})
    deals: list[Deal] = []
    # 1. Flying Blue first (Air France / KLM / SkyTeam): what she prefers, even a little more expensive
    sky = sorted(((v["economy|skyteam"]["price"], k) for k, v in cash.items() if "economy|skyteam" in v))
    for price, dest in sky[: int(t.get("top_flying_blue", 3))]:
        any_p = cash[dest].get("economy|any", {}).get("price")
        label = "meilleure option Flying Blue" + (f", +{n(price - any_p)} € par rapport au moins cher"
                                                  if any_p and price > any_p + 5 else "")
        deals.append(_cash_deal(cfg, dest, cash[dest]["economy|skyteam"], label, "skyteam"))
    # 2. the cheapest destinations for these dates (other airlines, no Chinese carriers)
    eco_any = sorted(((v["economy|any"]["price"], k) for k, v in cash.items() if "economy|any" in v))
    for price, dest in eco_any[: int(t.get("top_cheapest", 2))]:
        sp = cash[dest].get("economy|skyteam", {}).get("price")
        if sp and sp <= price * 1.15:
            continue    # Flying Blue is within 15 %: already the better choice
        deals.append(_cash_deal(cfg, dest, cash[dest]["economy|any"], "le moins cher pour tes dates", "any"))
    # 3. award round trips (cheapest in miles per cabin)
    for cabin in ("economy", "premium", "business"):
        opts = sorted(((a["miles"], k[0]) for k, a in awards.items() if k[1] == cabin))
        for miles, dest in opts[:1]:
            ref = cash.get(dest, {}).get(f"{cabin}|any", {}).get("price")   # cash fare in the same cabin
            a = awards[(dest, cabin)]
            if ref and a["miles"] and 100 * (ref - a["taxes"]) / a["miles"] < float(t.get("min_cents_per_mile", 1.0)):
                continue    # paying cash is better: miles worth less than 1 c€ each here
            deals.append(_award_deal(cfg, dest, a, ref))
    return deals
