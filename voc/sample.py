"""SYNTHETIC sample mentions so the dashboard can be shown before real data is
collected. Every row is flagged is_sample=1, authored 'sample_user_N', has no
URL, and the UI shows a 'Sample data' banner while any exist. Remove with
`python -m voc purge-sample`. Never present these as real public opinion."""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from .normalize import content_hash, now_iso

# (aspect, sentiment) -> phrases. {m} = model name.
PHRASES = {
    ("design", "positive"): ["The {m} looks absolutely stunning in person, road presence is unmatched.",
                             "{m} ka look ekdum mast hai, sab log mud ke dekhte hain."],
    ("design", "negative"): ["Not a fan of the new {m} grille, looks overdone."],
    ("features", "positive"): ["Loaded with features — ADAS, big screens, great sound system in the {m}.",
                               "{m} में फीचर्स बहुत अच्छे हैं, पैसा वसूल।"],
    ("features", "negative"): ["Half the features in my {m} are gimmicks I never use."],
    ("performance", "positive"): ["The diesel in the {m} pulls like a beast, overtakes are effortless.",
                                  "Took the {m} offroad last weekend, 4x4 performance is outstanding."],
    ("performance", "negative"): ["Petrol {m} feels sluggish below 2000 rpm."],
    ("ride_quality", "positive"): ["Ride quality of the {m} on broken roads is surprisingly good."],
    ("ride_quality", "negative"): ["Too much body roll in the {m}, rear passengers feel sick."],
    ("comfort", "positive"): ["Seats in the {m} are super comfortable for long drives."],
    ("comfort", "negative"): ["Third row in the {m} is useless for adults."],
    ("mileage", "positive"): ["Getting 15 kmpl on the highway in my {m}, very happy."],
    ("mileage", "negative"): ["Mileage of the {m} is poor in city, barely 8 kmpl.",
                              "{m} ka mileage bahut kharab hai yaar."],
    ("after_sales", "positive"): ["Service centre handled my {m} quickly, staff was polite."],
    ("after_sales", "negative"): ["Worst after-sales service for my {m}, three visits and still waiting.",
                                  "Service centre ne {m} ka issue fix nahi kiya, bakwas experience.",
                                  "{m} की सर्विस बहुत खराब है, कोई सुनता नहीं।"],
    ("unresolved", "negative"): ["Rattle in my {m} not resolved even after multiple workshop visits."],
    ("spare_parts", "negative"): ["Waiting 3 weeks for a spare part for my {m}, unacceptable."],
    ("delivery", "positive"): ["Got delivery of my {m} before the promised date, great dealer."],
    ("delivery", "negative"): ["Waiting period for the {m} is crazy, 6 months and no update."],
    ("dealer", "negative"): ["Dealer forced accessories on me while booking the {m}."],
    ("dealer", "positive"): ["Smooth buying experience at the showroom for my {m}."],
    ("value", "positive"): ["For the price, the {m} is the best value for money SUV in India."],
    ("pricing", "negative"): ["Another price hike on the {m}? Getting too expensive now."],
    ("reliability", "positive"): ["40,000 km on my {m} and zero issues, very reliable."],
    ("reliability", "negative"): ["Electrical issues in my {m} within the first month, disappointed."],
    ("road_trip", "positive"): ["Did Ladakh in the {m}, not a single problem the whole trip!",
                                "{m} में स्पीति की रोड ट्रिप शानदार रही।"],
    ("battery_range", "positive"): ["Real-world range of the {m} is close to 450 km, impressive."],
    ("battery_range", "negative"): ["Range of the {m} drops a lot on the highway at 100 kmph."],
    ("charging", "negative"): ["Charging network for the {m} is still a problem outside metros."],
    ("charging", "positive"): ["Fast charging the {m} from 20 to 80 in about 20 minutes, love it."],
    ("software", "negative"): ["Infotainment in the {m} lags and the app keeps disconnecting."],
    ("software", "positive"): ["OTA update made the {m} software much smoother."],
    ("launch", "positive"): ["The {m} launch event was brilliant, can't wait for deliveries."],
    ("brand_perception", "positive"): ["Proud that an Indian brand built something like the {m}."],
    ("competitor", "positive"): ["Test drove the {m} and a Harrier, the Mahindra wins on power."],
    ("competitor", "negative"): ["Went with a Creta over the {m}, better refinement."],
    ("advocacy", "positive"): ["Highly recommend the {m}, best decision I made this year."],
    ("rsa", "negative"): ["Roadside assistance took 5 hours to reach my {m}."],
}

# per-model bias: probability a picked phrase is positive, and aspects to favour
PROFILE = {
    "thar": (0.68, ["design", "performance", "road_trip", "ride_quality", "after_sales"]),
    "thar_roxx": (0.62, ["features", "delivery", "design", "comfort", "pricing"]),
    "scorpio_n": (0.60, ["performance", "after_sales", "ride_quality", "reliability", "delivery"]),
    "scorpio_n_4x4": (0.7, ["performance", "road_trip"]),
    "scorpio_classic": (0.55, ["reliability", "value", "comfort", "after_sales"]),
    "xuv700": (0.57, ["features", "software", "after_sales", "unresolved", "delivery", "performance"]),
    "xuv3xo": (0.63, ["value", "features", "mileage", "design"]),
    "bolero": (0.66, ["reliability", "value", "comfort", "spare_parts"]),
    "xev9e": (0.64, ["battery_range", "features", "charging", "software", "launch", "design"]),
    "be6e": (0.70, ["design", "battery_range", "launch", "charging", "software", "performance"]),
    "xuv400": (0.48, ["battery_range", "charging", "value", "after_sales"]),
    "arjun": (0.65, ["performance", "reliability", "mileage", "spare_parts"]),
    "yuvo": (0.6, ["performance", "value"]),
    "treo": (0.6, ["mileage", "value", "reliability"]),
    "zeo": (0.58, ["battery_range", "value"]),
}
NAMES = {"thar": "Thar", "thar_roxx": "Thar ROXX", "scorpio_n": "Scorpio-N", "scorpio_n_4x4": "Scorpio-N 4XPLOR",
         "scorpio_classic": "Scorpio Classic", "xuv700": "XUV700", "xuv3xo": "XUV 3XO", "bolero": "Bolero",
         "xev9e": "XEV 9e", "be6e": "BE 6e", "xuv400": "XUV400", "arjun": "Mahindra Arjun",
         "yuvo": "Mahindra Yuvo", "treo": "Mahindra Treo", "zeo": "Mahindra Zeo"}
WEIGHT = {"thar": 14, "thar_roxx": 12, "scorpio_n": 13, "xuv700": 14, "xuv3xo": 9, "bolero": 6,
          "xev9e": 8, "be6e": 9, "xuv400": 3, "scorpio_classic": 4, "scorpio_n_4x4": 2,
          "arjun": 2, "yuvo": 1, "treo": 2, "zeo": 1}
CHANNEL_W = {"youtube": 55, "reddit": 25, "news": 20}
BRAND_ONLY = ["Mahindra has really changed its game in the last five years.",
              "Mahindra service network still needs a lot of work.",
              "Is Mahindra planning more EVs next year? Any news?"]


def seed(conn, n: int = 2500, days: int = 400, rnd_seed: int = 7) -> int:
    rnd = random.Random(rnd_seed)
    end = datetime.now(timezone.utc)
    models, weights = zip(*WEIGHT.items())
    chans, cw = zip(*CHANNEL_W.items())
    by_sent = {"positive": [k for k in PHRASES if k[1] == "positive"],
               "negative": [k for k in PHRASES if k[1] == "negative"]}
    count = 0
    for i in range(n):
        # gentle growth over time + a launch spike ~45 days ago for BE 6e / XEV 9e
        age = int(days * (rnd.random() ** 1.3))
        when = end - timedelta(days=age, minutes=rnd.randint(0, 1439))
        if rnd.random() < 0.06:
            m = rnd.choice(["be6e", "xev9e"])
            when = end - timedelta(days=rnd.randint(40, 50), minutes=rnd.randint(0, 1439))
        elif rnd.random() < 0.05:
            m = None
        else:
            m = rnd.choices(models, weights)[0]
        ch = rnd.choices(chans, cw)[0]
        mid = f"sample:{i}"
        if m is None:
            text = rnd.choice(BRAND_ONLY)
            asp = [("brand_perception", "positive" if "changed" in text else "negative" if "work" in text else "neutral")]
            overall = asp[0][1]
        else:
            p_pos, fav = PROFILE[m]
            # recent quarter: after-sales complaints rise for XUV700 / Scorpio-N
            if age < 90 and m in ("xuv700", "scorpio_n"):
                p_pos -= 0.08
            k = rnd.choice([1, 1, 1, 2, 2, 3])
            asp = []
            for _ in range(k):
                sent = "positive" if rnd.random() < p_pos else "negative"
                pool = [x for x in by_sent[sent] if x[0] in fav] or by_sent[sent]
                if rnd.random() < 0.3:
                    pool = by_sent[sent]
                key = rnd.choice(pool)
                if key[0] not in [a for a, _ in asp]:
                    asp.append(key)
            text = " ".join(rnd.choice(PHRASES[a]).format(m=NAMES[m]) for a in asp)
            pos = sum(1 for _, s in asp if s == "positive")
            neg = len(asp) - pos
            overall = "positive" if pos and not neg else "negative" if neg and not pos else "mixed"
            if rnd.random() < 0.08:
                overall, asp = "neutral", []
                text = f"Anyone know the on-road price of the {NAMES[m]} in Pune?"
        score = {"positive": 0.7, "negative": -0.7, "mixed": 0.0, "neutral": 0.0}[overall] + rnd.uniform(-0.25, 0.25)
        conf = round(rnd.uniform(0.35, 0.98), 2)
        undated = 1 if ch == "news" and rnd.random() < 0.02 else 0
        conn.execute(
            """INSERT OR IGNORE INTO mentions (id, channel, kind, url, author, title, context, text, lang,
               likes, published_at, undated, collected_at, content_hash, is_sample, brand_only, tagged,
               relevant, overall_sentiment, overall_score, confidence, scored_by, scored_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,1,1,?,?,?, 'sample', ?)""",
            (mid, ch, {"youtube": "comment", "reddit": "comment", "news": "article"}[ch], None,
             f"sample_user_{rnd.randint(100, 9999)}",
             f"[Sample] {NAMES[m]} owner talk" if (ch == "news" and m) else None,
             f"[Sample] {NAMES[m]} review video" if (ch == "youtube" and m) else None,
             text, "hi" if any("ऀ" <= c <= "ॿ" for c in text) else "en",
             int(rnd.expovariate(1 / 20)), when.replace(microsecond=0).isoformat(), undated, now_iso(),
             content_hash(text + mid), 1 if m is None else 0,
             overall, max(-1, min(1, score)), conf, now_iso()))
        if m:
            conn.execute("INSERT OR IGNORE INTO mention_products VALUES (?,?)", (mid, m))
        for a, s in asp:
            conn.execute("INSERT OR IGNORE INTO mention_aspects VALUES (?,?,?,?)",
                         (mid, a, s, round((0.6 if s == "positive" else -0.6) + rnd.uniform(-0.3, 0.3), 2)))
        count += 1
    for ch in chans:
        conn.execute("INSERT INTO ingest_runs (channel, started_at, finished_at, fetched, inserted, status, message) "
                     "VALUES (?,?,?,?,?, 'ok', 'sample data')", (ch, now_iso(), now_iso(), 0, 0))
    conn.commit()
    return count


def purge(conn) -> int:
    n = conn.execute("DELETE FROM mentions WHERE is_sample = 1").rowcount
    conn.execute("DELETE FROM ingest_runs WHERE message = 'sample data'")
    conn.commit()
    return n
