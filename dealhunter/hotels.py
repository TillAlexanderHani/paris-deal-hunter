"""A few cheap, well-reviewed places to sleep near the city centre (free Trivago MCP server).

Only the data fields are used; the presentation instructions Trivago sends along are ignored.
"A real deal" is claimed only when the nightly price is clearly below Trivago's own monthly
average for 3-star hotels in that city.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re

from .config import ROOT
from .mcp import MCPClient, MCPError

log = logging.getLogger(__name__)
URL = "https://mcp.trivago.com/mcp"
_CENTRES: dict | None = None


def centres() -> dict:
    global _CENTRES
    if _CENTRES is None:
        _CENTRES = json.loads((ROOT / "data" / "city_centres.json").read_text())
    return _CENTRES


def _eur(text) -> float | None:
    if text is None:
        return None
    m = re.search(r"(\d[\d\s  .,]*)", str(text))
    if not m:
        return None
    raw = re.sub(r"[\s  ]", "", m.group(1)).replace(",", ".")
    try:
        return float(raw)
    except ValueError:
        return None


def _deals(a: dict) -> list[dict]:
    d = a.get("deals")
    if isinstance(d, list):
        return d
    if isinstance(d, str):       # sometimes a Python-repr string
        try:
            import ast
            v = ast.literal_eval(d)
            return v if isinstance(v, list) else []
        except (ValueError, SyntaxError):
            return []
    return []


class Hotels:
    def __init__(self, min_rating: float = 8.0, min_reviews: int = 100, max_km: float = 3.0, adults: int = 2,
                 min_stars: int = 3, exclude_words: list[str] | None = None):
        self.min_rating, self.min_reviews, self.max_km, self.adults = min_rating, min_reviews, max_km, adults
        self.min_stars = min_stars
        self.exclude_words = [w.lower() for w in (exclude_words if exclude_words is not None else
                              ["hostel", "hostal", "auberge", "dorm", "bedmates", "capsule", "pod ", "backpack",
                               "youth", "albergue", "ostello", "jugendherberge", "a&o", "generator", "meininger",
                               "st christopher", "wombat", "mad monkey", "selina"])]
        self._client: MCPClient | None = None
        self.calls = 0

    def client(self) -> MCPClient:
        if self._client is None:
            self._client = MCPClient(URL, retries=2)
        return self._client

    def average_3star(self, query: str, month: str) -> float | None:
        self.calls += 1
        try:
            r = self.client().call("trivago-destination-price-trends",
                                   {"query": query, "start_month": month, "end_month": month, "currency": "EUR"})
            for dest in r.get("destinations", []):
                for mp in dest.get("monthly_prices", []):
                    for sr in mp.get("star_rating_prices", []):
                        if int(sr.get("star_rating", 0)) == 3:
                            return _eur(sr.get("average_price"))
        except (MCPError, AttributeError, TypeError, ValueError) as e:
            log.debug("trivago trends %s failed: %s", query, e)
        return None

    def suggest(self, city: str, checkin: dt.date, checkout: dt.date, limit: int = 3) -> dict | None:
        c = centres().get(city)
        if not c or checkout <= checkin:
            return None
        avg = self.average_3star(c["q"], checkin.strftime("%Y-%m"))
        args = {"latitude": c["lat"], "longitude": c["lon"], "arrival": checkin.isoformat(),
                "departure": checkout.isoformat(), "adults": self.adults, "rooms": 1,
                "currency": "EUR", "country": "FR", "language": "FR_FR"}
        if avg:
            args["price_range"] = {"minPrice": 0, "maxPrice": int(avg)}   # look below the city's usual price
        self.calls += 1
        try:
            r = self.client().call("trivago-accommodation-radius-search", args)
        except MCPError as e:
            log.debug("trivago %s failed: %s", city, e)
            return None
        picks, all_nights = [], []
        for a in (r.get("accommodations") or []) if isinstance(r, dict) else []:
            try:
                rating = float(str(a.get("review_rating", "0")).replace(",", "."))
                reviews = int(re.sub(r"\D", "", str(a.get("review_count", "0"))) or 0)
            except ValueError:
                continue
            km = _eur(re.search(r"à ([\d,\.]+) km", str(a.get("distance", ""))).group(1)) \
                if re.search(r"à ([\d,\.]+) km", str(a.get("distance", ""))) else None
            name = str(a.get("accommodation_name", "")).lower()
            if any(w in name for w in self.exclude_words):
                continue                    # no hostels, dorms, capsules...
            try:
                stars = int(float(a.get("hotel_rating") or 0))
            except (TypeError, ValueError):
                stars = 0
            if 0 < stars < self.min_stars:
                continue                    # rated hotels must have at least min_stars (apartments have none)
            deals = _deals(a)
            if deals and _eur(deals[0].get("price_per_night")):
                all_nights.append(_eur(deals[0].get("price_per_night")))
            if not deals or rating < self.min_rating or reviews < self.min_reviews or (km is not None and km > self.max_km):
                continue
            night = _eur(deals[0].get("price_per_night"))
            if not night:
                continue
            picks.append({"name": a.get("accommodation_name", "").strip(), "rating": rating, "reviews": reviews,
                          "night": night, "stay": _eur(deals[0].get("price_per_stay")), "km": km,
                          "url": deals[0].get("deal_url", ""), "site": deals[0].get("advertiser", ""),
                          "where": str(a.get("country_city", "")).strip()})
        if not picks:
            return None
        picks.sort(key=lambda p: (p["night"], -p["rating"]))
        import statistics
        local = statistics.median(all_nights) if len(all_nights) >= 8 else None
        # claim a real deal only when BOTH the city average and the other places found agree
        deal = bool(avg and local and picks[0]["night"] <= 0.75 * avg and picks[0]["night"] <= 0.8 * local)
        return {"picks": picks[:limit], "avg3": avg, "local_median": local, "deal": deal}
