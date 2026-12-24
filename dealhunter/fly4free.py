"""Fly4free: a team of deal hunters who publish error fares and flash sales every day (public RSS feed).

We keep only the flights leaving Paris, published in the last few days, priced in euros, and never
on Chinese airlines (Maëlle's preference). SkyTeam deals (they earn Flying Blue miles) come first.
"""
from __future__ import annotations

import datetime as dt
import email.utils
import html
import logging
import re
import xml.etree.ElementTree as ET

import requests

from .config import Config
from .models import Deal
from .names import n

log = logging.getLogger(__name__)
FEED = "https://www.fly4free.com/?s=paris&feed=rss2"      # every post that mentions Paris, newest first
SKYTEAM = ["Air France", "KLM", "Delta", "Korean Air", "Aeromexico", "Aeroméxico", "Air Europa", "SAS",
           "Kenya Airways", "Saudia", "TAROM", "Vietnam Airlines", "Virgin Atlantic", "Middle East Airlines",
           "Garuda", "Aerolineas Argentinas", "Aerolíneas Argentinas", "China Airlines"]
CHINESE = ["Air China", "China Eastern", "China Southern", "Hainan", "Xiamen", "Sichuan", "Juneyao",
           "Shenzhen Airlines", "Shandong", "Spring Airlines", "Tibet Airlines", "Loong Air", "Capital Airlines"]
OTHERS = ["Emirates", "Qatar", "Etihad", "Turkish", "Lufthansa", "Swiss", "Austrian", "British Airways", "Iberia",
          "Air Canada", "Air Transat", "United", "American Airlines", "Singapore Airlines", "Cathay", "Qantas",
          "Ethiopian", "Royal Air Maroc", "Air Mauritius", "Air Seychelles", "TAP", "LATAM", "Avianca", "Copa",
          "Thai Airways", "Malaysia Airlines", "Japan Airlines", "ANA", "Oman Air", "Gulf Air", "Air India",
          "Air Tahiti Nui", "French Bee", "Corsair", "Air Caraïbes", "Air Caraibes", "EgyptAir", "Finnair",
          "Icelandair", "Norse", "LOT", "ITA Airways", "Brussels Airlines", "Aer Lingus", "Condor", "WestJet",
          "Scoot", "AirAsia", "Level", "Vueling", "Transavia", "easyJet", "Ryanair", "Wizz Air", "Volotea"]
TITLES = [re.compile(r"\bfrom (?P<orig>.+?) to (?P<dest>.+?)\s+(?:for|from)\s+(?:only\s+)?€\s?(?P<price>[\d.,]+)",
                     re.IGNORECASE),
          # "Business Class to Zanzibar for €1649 return! Flat-bed flights from Paris"
          re.compile(r"\bto (?P<dest>[^!€]+?)\s+for\s+€\s?(?P<price>[\d.,]+).*?\bfrom (?P<orig>[^!.,]+)", re.IGNORECASE)]


def _clean_place(x: str) -> str:
    x = re.sub(r"[^\w\s,.'’&()-]", " ", x)               # emojis
    x = re.sub(r"\b(exotic|sunny|beautiful|stunning|paradise|the)\b", " ", x, flags=re.IGNORECASE)
    x = re.sub(r"\s+", " ", x).strip(" ,")
    return x


def parse(xml_text: str, now: dt.datetime, max_age_days: int = 4) -> list[dict]:
    root = ET.fromstring(xml_text)
    out = []
    for it in root.findall("./channel/item"):
        title = html.unescape(it.findtext("title") or "")
        m = next((rx.search(title) for rx in TITLES if rx.search(title)), None)
        if not m or not re.search(r"flight|business class|premium", title, re.IGNORECASE):
            continue
        if "paris" not in m.group("orig").lower():
            continue
        try:
            pub = email.utils.parsedate_to_datetime(it.findtext("pubDate") or "").replace(tzinfo=None)
        except (TypeError, ValueError):
            continue
        if (now - pub).days > max_age_days:
            continue
        body = html.unescape(re.sub(r"<[^>]+>", " ", it.findtext("description") or ""))
        body = re.sub(r"\s+", " ", body).strip()
        text = f"{title} {body}"
        if any(c.lower() in text.lower() for c in CHINESE):
            continue
        airlines = [a for a in SKYTEAM + OTHERS if re.search(rf"\b{re.escape(a)}\b", text, re.IGNORECASE)]
        dest = _clean_place(m.group("dest"))
        city = re.sub(r"^(?:the )?island of ", "", dest.split(",")[0].strip(), flags=re.IGNORECASE)
        city = re.split(r"\s+(?:gateway|home|land|capital|with|on|by|via|in)\b", city, maxsplit=1,
                        flags=re.IGNORECASE)[0].strip()
        if not city:
            continue
        price = float(m.group("price").replace(",", "").replace(".", ""))
        one_way = bool(re.search(r"one[- ]way", text, re.IGNORECASE)) and not re.search(r"round[- ]?trip", text,
                                                                                         re.IGNORECASE)
        out.append({"title": title, "city": city, "dest": dest, "price": price, "one_way": one_way,
                    "airlines": airlines, "skyteam": bool(airlines) and all(a in SKYTEAM for a in airlines),
                    "link": it.findtext("link") or "", "pub": pub, "non_stop": "non-stop" in title.lower(),
                    "cabin": ("business" if re.search(r"business class", title, re.IGNORECASE) else
                              "premium" if re.search(r"premium economy", title, re.IGNORECASE) else "economy")})
    return out


def fetch(now: dt.datetime, max_age_days: int = 4) -> list[dict]:
    try:
        r = requests.get(FEED, timeout=30, headers={"User-Agent": "Mozilla/5.0 (deal-hunter; personal use)"})
        r.raise_for_status()
        return parse(r.text, now, max_age_days)
    except (requests.RequestException, ET.ParseError) as e:
        log.warning("fly4free feed failed: %s", e)
        return []


def to_deals(cfg: Config, items: list[dict], max_items: int = 3) -> list[Deal]:
    """Deals for the e-mail, SkyTeam first, then the cheapest."""
    home = cfg.city_name(cfg.home)
    items = sorted(items, key=lambda x: (not x["skyteam"], x["price"]))[:max_items]
    deals = []
    for x in items:
        kind = "aller simple" if x["one_way"] else "aller-retour"
        lines = [f"{n(x['price'])} € {kind} par personne (super promo repérée par Fly4free)"]
        who = ", ".join(x["airlines"]) if x["airlines"] else "compagnie précisée dans l'article"
        if x["non_stop"]:
            lines.append("Vol direct")
        lines.append("Les dates disponibles à ce prix et la marche à suivre sont dans l'article Fly4free")
        title = f"{home} {'→' if x['one_way'] else '⇄'} {x['city']}" + \
            {"business": " · Business", "premium": " · Premium"}.get(x["cabin"], "")
        d = Deal("cash", f"fly4free|{x['link']}", x["price"], 0.55 if x["skyteam"] else 0.7, title, lines,
                 [("Voir le deal sur Fly4free", x["link"])])
        d.price_eur = x["price"]
        d.meta = {"airline": who if x["airlines"] else ""}
        if x["skyteam"]:
            d.badge_kind = "skyteam"
            d.badge = "Alliance SkyTeam · compte pour Flying Blue"
        else:
            d.badge_kind = "other"
            d.badge = "Autre compagnie · sans miles Flying Blue"
        deals.append(d)
    return deals
