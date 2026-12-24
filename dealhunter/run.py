"""Paris: one scan -> a short e-mail of real deals (Telegram copy optional).

--mode deep  : miles + cash (Skiplagged week-ends, Kiwi SkyTeam). ~15 min, once a day.
--mode quick : miles only, cash re-used from the last deep scan. ~7 min.
"""
from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
from concurrent.futures import ThreadPoolExecutor

from . import deals as D
from . import digest, emailer, notify
from . import links as L
from . import names
from . import fly4free, partner, promo
from .hotels import Hotels
from .montage import Montage
from .names import n as n_
from .config import ROOT, Config
from .kiwi import KiwiSkyTeam
from .models import Leg, RoundTrip
from .seats import SeatsAero
from .skiplagged import Skiplagged, choose_flight
from .store import Store

log = logging.getLogger("dealhunter")


def longhaul_airports(cfg: Config, network: list[str]) -> tuple[list[str], list[str]]:
    aw = cfg.awards
    min_km = float(aw.get("longhaul_min_km", 3000))
    home_airports = [a for h in cfg.home_group for a in cfg.expand(h)]
    far = [a for a in network if a not in home_airports
           and min_km <= cfg.distance_km(cfg.home, a) < float("inf")]
    return home_airports, far


def award_jobs(cfg: Config, network: list[str], longhaul: bool = True) -> list[tuple[list[str], list[str], str]]:
    aw = cfg.awards
    homes = cfg.home_group
    _, far = longhaul_airports(cfg, network)
    chunk = int(aw.get("chunk", 15))
    jobs = []
    for cabin in (aw.get("cabins", ["economy", "business"]) if longhaul else []):
        only = aw.get("home_destinations", {})      # seats.aero only searches routes it tracks
        for h in homes:
            origins = cfg.expand(h)
            dests = [a for a in far if a in only[h]] if h in only else far
            for i in range(0, len(dests), chunk):
                part = dests[i:i + chunk]
                jobs += [(origins, part, cabin), (part, origins, cabin)]
    if cfg.weekend.get("enabled", True):
        eu = [a for c in cfg.weekend.get("destinations", []) for a in cfg.expand(c)][:100]
        only = aw.get("home_destinations", {})
        if cfg.home in only:
            eu = [a for a in eu if a in only[cfg.home]]
        home = cfg.expand(cfg.home)
        if eu:
            jobs += [(home, eu, "economy"), (eu, home, "economy")]
    log.info("awards: %d long-haul destinations, %d jobs", len(far), len(jobs))
    return jobs


def weekend_pairs(cfg: Config):
    w = cfg.weekend
    return ([(cfg.home, d, list(w.get("out_days", [3, 4]))) for d in w.get("destinations", [])] +
            [(d, cfg.home, list(w.get("back_days", [6, 0]))) for d in w.get("destinations", [])])


def hhmm(t: str) -> str:
    """'09:50' -> '9h50'"""
    h, m = t.split(":")
    return f"{int(h)}h{m}"


def rt_to_dict(t: RoundTrip) -> dict:
    d = t.__dict__.copy()
    d["out_date"], d["back_date"] = t.out_date.isoformat(), t.back_date.isoformat()
    return d


def rt_from_dict(d: dict) -> RoundTrip:
    d = dict(d)
    d["out_date"], d["back_date"] = dt.date.fromisoformat(d["out_date"]), dt.date.fromisoformat(d["back_date"])
    d["segments"] = [tuple(s) for s in d["segments"]]
    return RoundTrip(**d)


def run_trip(cfg: Config, store: Store, args) -> int:
    """Targeted trip e-mail: best prices for fixed dates and a region; re-sent only when better."""
    from . import trip as T
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    ts = T.TripScan(cfg)
    if not ts.active(now.date()):
        print("Voyage ciblé inactif ou déjà commencé : rien à faire.")
        return 0
    t = cfg.raw["trip"]
    deals = T.build_deals(cfg, ts.cash(), ts.awards())
    fresh = [d for d in deals if args.all or store.should_alert(d.key, d.value, float(t.get("min_improvement_pct", 8)), 30, now)]
    if not fresh:
        print("(rien de mieux depuis le dernier e-mail)")
        return 0
    dg = cfg.digest
    hc = cfg.raw.get("hotels", {})
    if hc.get("enabled", True):
        ho = Hotels(float(hc.get("min_rating", 8.0)), int(hc.get("min_reviews", 100)), float(hc.get("max_km", 3.0)),
                    int(dg.get("travellers", 1)), int(hc.get("min_stars", 3)), hc.get("exclude_words"))
        done: dict = {}
        for d in fresh:
            m = d.meta
            if m["city"] not in done:
                done[m["city"]] = ho.suggest(m["city"], dt.date.fromisoformat(m["checkin"]),
                                             dt.date.fromisoformat(m["checkout"]), int(hc.get("count", 2)))
            d.hotels = done[m["city"]]
    name = t.get("name", "ton voyage")
    window = f"{T.names.day(ts.start)} et le {T.names.day(ts.end)}"
    greeting = os.getenv("EMAIL_GREETING") or dg.get("greeting", "")
    cheapest = min((d for d in fresh if d.price_eur), key=lambda d: d.price_eur, default=None)
    subject = f"{t.get('subject', 'Ton voyage')} : " + (
        f"{cheapest.title.split(' · ')[0].split(' ⇄ ')[-1]} dès {n_(cheapest.price_eur)} €" if cheapest else name)
    sections = [("skyteam", "Avec Air France · KLM · SkyTeam", "Billets payés : ils rapportent des miles et des XP Flying Blue."),
                ("miles", "Avec les miles Flying Blue", "Billet Prime aller-retour, payé en miles."),
                ("other", "Les moins chers, toutes compagnies", "Hors Flying Blue : pas de miles ni d'XP.")]
    intro = (f"J'ai regardé {name} pour tes dates, entre le {window}, séjour de {ts.nmin} à {ts.nmax} nuits. "
             "Voici ce qui ressort.")
    html_body, text_body = emailer.render({"cash": [d for d in fresh if d.section == "cash"],
                                           "awards": [d for d in fresh if d.section == "awards"]},
                                          now, greeting, int(dg.get("travellers", 1)),
                                          title=t.get("title", name), home=cfg.city_name(cfg.home),
                                          sections=sections, intro=intro)
    os.makedirs("reports", exist_ok=True)
    with open(os.path.join("reports", "trip.html"), "w") as f:
        f.write(html_body)
    if args.dry_run:
        print(subject)
        print(text_body)
        return 0
    if emailer.send(subject, html_body, text_body):
        for d in fresh:
            store.mark_alerted(d.key, d.value, now)
    return 0


def run_fb_alert(cfg: Config, store: Store, args) -> int:
    """Daily: Flying Blue round trips from Paris that clearly beat the market -> e-mail now."""
    from . import fbalert
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    today = now.date().isoformat()
    if args.once_a_day:
        row = store.db.execute("SELECT run_day FROM cache WHERE name='fb_alert_day'").fetchone()
        if row and row[0] == today:
            print("Alerte Flying Blue du jour déjà faite : rien à faire.")
            return 0
    alerts = fbalert.Mayday(cfg).scan(store, now)
    store.put_cache("fb_alert_day", [], now.date())
    if not alerts:
        print("(pas de deal Flying Blue exceptionnel aujourd'hui)")
        return 0
    alerts.sort(key=lambda a: a["price"] / (a["usual"] or a["price"]))
    deals = [fbalert.to_deal(cfg, a) for a in alerts[:3]]
    dg = cfg.digest
    hc = cfg.raw.get("hotels", {})
    if hc.get("enabled", True):
        ho = Hotels(float(hc.get("min_rating", 8.0)), int(hc.get("min_reviews", 100)), float(hc.get("max_km", 3.0)),
                    int(dg.get("travellers", 2)), int(hc.get("min_stars", 3)), hc.get("exclude_words"))
        for d in deals:
            m = d.meta
            d.hotels = ho.suggest(m["city"], dt.date.fromisoformat(m["checkin"]),
                                  dt.date.fromisoformat(m["checkout"]), int(hc.get("count", 2)))
    greeting = os.getenv("EMAIL_GREETING") or dg.get("greeting", "")
    base = os.getenv("EMAIL_SUBJECT") or dg.get("subject", "Coup de bambou au départ de Paris")
    top = deals[0]
    dest = top.title.split(" · ")[0].split(" ⇄ ")[-1]
    subject = f"{base} · Air France : {dest} à {n_(top.price_eur)} €" + \
        (f" (et {len(deals) - 1} autre{'s' if len(deals) > 2 else ''})" if len(deals) > 1 else "")
    html_body, text_body = emailer.render({"cash": deals}, now, greeting, int(dg.get("travellers", 2)),
                                          title="Coup de bambou Air France", home=cfg.city_name(cfg.home))
    if args.dry_run:
        print(subject)
        print(text_body)
        return 0
    if emailer.send(subject, html_body, text_body):
        for a in alerts[:3]:
            store.mark_alerted(a["key"], a["price"], now)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dealhunter", description="SkyTeam / Flying Blue deal hunter")
    ap.add_argument("--config", default=str(ROOT / "config.toml"))
    ap.add_argument("--db", default=str(ROOT / "state" / "history.sqlite"))
    ap.add_argument("--report", default=str(ROOT / "reports" / "latest.md"))
    ap.add_argument("--mode", choices=["deep", "quick"], default="deep")
    ap.add_argument("--dry-run", action="store_true", help="n'envoie rien, affiche le message")
    ap.add_argument("--all", action="store_true", help="ignore l'anti-doublon")
    ap.add_argument("--test-telegram", action="store_true", help="envoie un message de test et s'arrête")
    ap.add_argument("--test-email", action="store_true", help="renvoie le dernier e-mail généré et s'arrête")
    ap.add_argument("--once-a-day", action="store_true", help="ne fait rien si le scan du jour a déjà tourné")
    ap.add_argument("--fb-alert", action="store_true", help="alerte Flying Blue quotidienne (e-mail immédiat)")
    ap.add_argument("--trip", action="store_true", help="voyage ciblé (dates + région) : e-mail si mieux")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("urllib3", "requests"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    if args.test_telegram:
        ok = notify.telegram(["<b>SkyTeam Deal Hunter</b> est bien connecté. Les deals arriveront ici."])
        print("Telegram OK" if ok else "Telegram KO (voir l'erreur ci-dessus)")
        return 0 if ok else 1

    if args.test_email:
        path = os.path.join(os.path.dirname(args.report), "email.html")
        body = open(path).read() if os.path.exists(path) else "<p>Test Paris Deal Hunter</p>"
        subj = os.getenv("EMAIL_SUBJECT") or "Coup de bambou au départ de Paris"
        ok = emailer.send(subj, body, "Coups de bambou au départ de Paris")
        print("E-mail OK" if ok else "E-mail KO (voir l'erreur ci-dessus)")
        return 0 if ok else 1

    cfg = Config(args.config)
    store = Store(args.db)
    if args.trip:
        rc = run_trip(cfg, store, args)
        store.close()
        return rc
    if args.fb_alert:
        rc = run_fb_alert(cfg, store, args)
        store.close()
        return rc
    if args.once_a_day:
        row = store.db.execute("SELECT run_day FROM cache WHERE name='weekend_cash'").fetchone()
        if row and row[0] == dt.datetime.now(dt.timezone.utc).date().isoformat():
            print("Scan du jour déjà fait : rien à faire.")
            store.close()
            return 0
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    today = now.date()
    deep = args.mode == "deep"

    sa = SeatsAero(cfg)
    network = sa.network(ROOT / "state" / "network.json")
    stats: dict[str, int] = {}

    def scan_weekend_cash() -> list[Leg]:
        sk = Skiplagged(cfg)
        legs = sk.scan(weekend_pairs(cfg))
        stats["skiplagged"] = sk.calls
        return legs

    def scan_skyteam() -> list[RoundTrip]:
        kw = KiwiSkyTeam(cfg)
        trips = kw.scan(today)
        stats["kiwi"] = kw.calls
        return trips

    with ThreadPoolExecutor(max_workers=3) as ex:
        f_week = ex.submit(scan_weekend_cash) if deep and cfg.weekend.get("enabled", True) else None
        f_sky = ex.submit(scan_skyteam) if deep and cfg.skyteam_cash.get("enabled", True) else None
        if partner.available() and not deep:
            award_legs = sa.scan(award_jobs(cfg, network, longhaul=False))
        elif partner.available():
            # seats.aero Pro: long-haul awards ~1 year ahead, from the home airports only
            homes_ap, far = longhaul_airports(cfg, network)
            ps = partner.PartnerSeats(cfg, int(cfg.awards.get("pro_max_calls", 250)))
            award_legs = ps.scan(homes_ap, far, cfg.awards.get("cabins", ["economy", "premium", "business"]),
                                 int(cfg.awards.get("pro_days", 330)))
            stats["seats.aero-pro"] = ps.calls
            award_legs += sa.scan(award_jobs(cfg, network, longhaul=False))
        else:
            award_legs = sa.scan(award_jobs(cfg, network))
        min_ahead = int(cfg.awards.get("min_days_ahead", 0))
        caps = cfg.awards.get("max_miles", {})
        award_legs = [l for l in award_legs
                      if (not min_ahead or l.date >= today + dt.timedelta(days=min_ahead) or l.cabin == "economy"
                          and l.dest_city in set(cfg.weekend.get("destinations", [])))
                      and (l.cabin not in caps or l.miles <= int(caps[l.cabin]))]
        stats["seats.aero"] = sa.calls
        week_cash = f_week.result() if f_week else None
        sky = f_sky.result() if f_sky else None

    # cash results are cached so the quick runs can reuse them
    if week_cash:
        store.put_cache("weekend_cash", [l.to_dict() for l in week_cash], today)
    else:
        week_cash = [Leg.from_dict(x) for x in (store.get_cache("weekend_cash") or [])]
    cached_sky = [rt_from_dict(x) for x in (store.get_cache("skyteam_rt", max_age_days=3) or [])]
    if sky is not None:
        scanned = {t.dest_city for t in sky}
        sky = sky + [t for t in cached_sky if t.dest_city not in scanned]
        store.put_cache("skyteam_rt", [rt_to_dict(t) for t in sky], today)
    else:
        sky = cached_sky

    found = {
        "awards": D.award_deals(cfg, award_legs, store, today),
        "cash": D.cash_deals(cfg, sky, store, today, record=deep),
        "weekend": D.weekend_deals(cfg, award_legs + week_cash, store, today, record=deep),
    }
    # Flying Blue Promo Rewards spotted in the year of seats.aero Pro data: first in the e-mail
    fc = cfg.raw.get("fly4free", {})
    if deep and fc.get("enabled", True):     # error fares / flash sales spotted by the Fly4free team
        f4 = fly4free.fetch(now, int(fc.get("max_age_days", 4)))
        found["cash"] = fly4free.to_deals(cfg, f4, int(fc.get("max_items", 2))) + found["cash"]
        stats["fly4free"] = len(f4)
    if deep and partner.available() and cfg.raw.get("promo", {}).get("enabled", True):
        found["awards"] = promo.to_deals(cfg, promo.find(cfg, award_legs, store, today)) + found["awards"]
    store.prune(cfg.history_days)

    dg = cfg.digest
    caps = {"awards": int(dg.get("max_awards", 3)), "cash": int(dg.get("max_cash", 3)),
            "weekend": int(dg.get("max_weekends", 3))}
    imp, resend = float(dg.get("min_improvement_pct", 10)), int(dg.get("resend_after_days", 10))
    new = {s: [d for d in found[s] if args.all or store.should_alert(d.key, d.value, imp, resend, now)][:caps[s]]
           for s in found}
    # keep only the very best few overall (exceptional first, then biggest gap to the usual price)
    max_total = int(dg.get("max_total", 99))
    # Flying Blue first (Air France / KLM cash and miles), then the rest; within each, real anomalies first
    ranked = sorted(((s not in ("cash", "awards"), d.strong is False, d.ratio, s, i)
                     for s in new for i, d in enumerate(new[s])))[:max_total]
    keep = {(s, i) for _, _, _, s, i in ranked}
    new = {s: [d for i, d in enumerate(new[s]) if (s, i) in keep] for s in new}

    notes = ["Miles : données seats.aero en cache, 60 jours maximum. Vérifie sur airfrance.fr avant de transférer "
             "des points (Amex France → Flying Blue 5:4) ; Flying Blue peut mettre un billet en attente.",
             "Cash SkyTeam : Kiwi, aller-retour, jusqu'à 10 mois. Week-ends : prix les plus bas du jour, "
             "bagage cabine non garanti sur les low-cost."]
    report = digest.markdown({s: found[s][:10] for s in found}, now, stats, notes)
    os.makedirs(os.path.dirname(args.report), exist_ok=True)
    with open(args.report, "w") as f:
        f.write(report)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(report)

    # miles: outbound award + best way back (award or cash one-way), valued against the cost of a mile
    if new.get("awards") and cfg.awards.get("montage", True):
        mc = Montage(cfg)
        new["awards"] = mc.apply(new["awards"], 100 * cfg.mile_value,
                                 float(cfg.awards.get("min_cents_per_mile", 1.1)))
        stats["kiwi-montage"] = mc.calls

    # short trips: the cheapest flights of the day (times shown for information) and the airline;
    # only for the few deals actually sent (2 calls each)
    if new.get("weekend"):
        sk = Skiplagged(cfg)
        for d in new["weekend"]:
            m = d.meta
            d1_, d2_ = dt.date.fromisoformat(m["d1"]), dt.date.fromisoformat(m["d2"])
            # always the cheapest flight of the day (any time); the times are only shown
            out, _ = choose_flight(sk.flight_options(m["src"], m["dst"], d1_), "00:00", "23:59", 0, 0)
            back, _ = choose_flight(sk.flight_options(m["dst"], cfg.home, d2_), "00:00", "23:59", 0, 0)
            found_names = [x["airline"] for x in (out, back) if x and x.get("airline")]
            if not found_names:
                d.badge_kind, d.badge = "lowcost", "Compagnie à vérifier sur Google Vols"
                continue
            d.badge_kind, d.badge = names.carrier_badge(found_names)
            d.meta["airline"] = names.airline_label(found_names)
            codes = names.airline_codes(found_names)
            if codes:   # Google Vols: only these airlines, dates and 1 passenger already set
                d.links = [("Voir ce vol sur Google Vols", L.google_flights(m["src"], m["dst"], d1_, d2_,
                                                                         airlines=codes))]
            if codes == ["U2"]:
                d.alt = ("easyjet.com", L.easyjet(m["src"], m["dst"], d1_, d2_))
            elif codes == ["FR"]:
                d.alt = ("ryanair.com", L.ryanair(m["src"], m["dst"], d1_, d2_))
            elif codes and set(codes) <= {"AF", "KL"}:
                d.alt = ("airfrance.fr", L.afkl(m["src"], m["dst"], d1_, d2_))
            # replace the price line with the price of the flights actually suggested, if they differ
            if out and back:
                d.meta["times"] = (f"Départ {hhmm(out['dep'])} (arrivée {hhmm(out['arr'])}) · "
                                   f"retour {hhmm(back['dep'])} (arrivée {hhmm(back['arr'])})")
                total = round(out["price"] + back["price"])
                if total > d.price_eur + 5:
                    d.meta["times"] += f" · {n_(total)} € avec ces horaires"

    # where to sleep: 2-3 cheap, well-reviewed places near the centre (2 Trivago calls per deal)
    hc = cfg.raw.get("hotels", {})
    if hc.get("enabled", True):
        ho = Hotels(float(hc.get("min_rating", 8.0)), int(hc.get("min_reviews", 100)), float(hc.get("max_km", 3.0)),
                    int(dg.get("travellers", 2)), int(hc.get("min_stars", 3)), hc.get("exclude_words"))
        for sec in ("cash", "weekend"):
            for d in new.get(sec, []):
                m = d.meta
                if m.get("city") and m.get("checkin"):
                    d.hotels = ho.suggest(m["city"], dt.date.fromisoformat(m["checkin"]),
                                          dt.date.fromisoformat(m["checkout"]), int(hc.get("count", 3)))
        stats["trivago"] = ho.calls

    total = sum(map(len, new.values()))
    log.info("mode %s | found %s | new %s | calls %s", args.mode,
             {s: len(v) for s, v in found.items()}, {s: len(v) for s, v in new.items()}, stats)
    greeting = os.getenv("EMAIL_GREETING") or dg.get("greeting", "")
    base = os.getenv("EMAIL_SUBJECT") or dg.get("subject", "Coup de bambou au départ de Paris")
    teaser = next((d for sec in ("cash", "awards", "weekend") for d in new.get(sec, [])), None)
    subject = base
    if teaser:
        dest = teaser.title.split(" · ")[0]          # the whole route, in the order of travel
        if teaser.price_eur:
            price = f"{n_(teaser.price_eur)} €"
        else:   # award: "en Premium à 30 000 miles"
            cab = teaser.title.split(" · ")[1] if teaser.title.count(" · ") >= 1 else ""
            price = (f"{n_(teaser.value)} miles" if teaser.value else "")
            dest = f"{dest} en {cab}" if cab else dest
        subject += f" : {dest}" + (f" à {price}" if price else "") + \
            (f" (et {total - 1} autre{'s' if total > 2 else ''})" if total > 1 else "")
    html_body, text_body = emailer.render(new, now, greeting, int(dg.get("travellers", 2)), home=cfg.city_name(cfg.home))
    with open(os.path.join(os.path.dirname(args.report), "email.html"), "w") as f:
        f.write(html_body)
    if total == 0:
        print("(rien de nouveau à envoyer)")
    elif args.dry_run:
        print(subject)
        print(text_body)
    else:
        sent = emailer.send(subject, html_body, text_body)
        notify.telegram(digest.telegram(new, now))   # optional copy, if Telegram secrets exist
        if sent:
            for items in new.values():
                for d in items:
                    store.mark_alerted(d.key, d.value, now)
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
