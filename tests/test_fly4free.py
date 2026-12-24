import datetime as dt
import unittest

from dealhunter import emailer, fly4free
from dealhunter.config import Config

NOW = dt.datetime(2026, 12, 24, 18)


def item(title, desc, day="Thu, 24 Dec 2026 16:00:58 +0000", link="https://www.fly4free.com/x/"):
    return (f"<item><title>{title}</title><link>{link}</link><pubDate>{day}</pubDate>"
            f"<description><![CDATA[<p>{desc}</p>]]></description></item>")


FEED = ("<?xml version='1.0'?><rss><channel>"
        + item("Non-stop flights from Paris &#038; Munich to Toronto, Canada 🍁 from €404",
               "Book discounted Air Transat and Air Canada flights for a round trip.", link="https://f/toronto/")
        + item("Full-service flights from Paris &#038; Amsterdam to Bali, Indonesia 🌴 for €547",
               "Xiamen Airlines are offering discounted flights.")
        + item("Cheap flights from Paris to Mexico City with Air France for €389", "Air France roundtrip.",
               link="https://f/mexico/")
        + item("💺🌴 Business Class to Zanzibar for €1649 return! Flat-bed flights from Paris", "Qatar Airways.",
               link="https://f/znz/")
        + item("Cheap flights from Munich to Tokyo for €500", "Lufthansa.")
        + item("Cheap flights from Paris to Lima for €390", "KLM.", day="Mon, 30 Nov 2026 10:00:00 +0000")
        + "</channel></rss>")


class Fly4freeTest(unittest.TestCase):
    def test_parse(self):
        got = {x["city"]: x for x in fly4free.parse(FEED, NOW)}
        self.assertEqual(set(got), {"Toronto", "Mexico City", "Zanzibar"})   # no Chinese airline, no Munich, no old
        self.assertTrue(got["Mexico City"]["skyteam"])
        self.assertFalse(got["Toronto"]["skyteam"])
        self.assertEqual(got["Zanzibar"]["cabin"], "business")
        self.assertEqual(got["Zanzibar"]["price"], 1649)

    def test_deals_skyteam_first_and_section(self):
        cfg = Config()
        deals = fly4free.to_deals(cfg, fly4free.parse(FEED, NOW), 3)
        self.assertEqual(deals[0].title, "Paris ⇄ Mexico City")
        self.assertEqual(deals[0].badge_kind, "skyteam")
        self.assertEqual(deals[1].badge_kind, "other")
        html, text = emailer.render({"cash": deals}, NOW, "Bonjour", 1, home="Paris")
        self.assertIn("Super promos repérées ailleurs", html)
        self.assertIn("Voir le deal sur Fly4free", html)
        self.assertIn("⇄", html)


if __name__ == "__main__":
    unittest.main()
