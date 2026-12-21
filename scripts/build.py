"""
TCG Investment Tracker - the daily "price robot".

What it does, step by step:
  1. Downloads today's TCGplayer prices for Pokemon and One Piece from tcgcsv.com
     (a free daily copy of TCGplayer's price data).
  2. Adds today's prices to a saved price history (history.json.gz).
     The very first time it runs, it fills in the past ~6 months from
     tcgcsv's archive (one snapshot per week), so graphs aren't empty.
  3. Scores every card and sealed product on how healthy its price trend looks.
  4. Writes rankings.json, which the web page reads.

Only uses Python's built-in libraries (plus the `7z` program for the one-time backfill).
"""

import gzip
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

BASE = os.environ.get("TCGCSV_BASE", "https://tcgcsv.com")
OUT_DIR = os.environ.get("OUT_DIR", "out")
HISTORY_IN = os.environ.get("HISTORY_IN", "history.json.gz")
USER_AGENT = "tcg-investment-tracker/1.0 (github.com/HollywoodDRMS/tcg-investment-tracker)"

# The games we track. We find their category ids by name, with these as a fallback.
GAMES = {
    "pokemon": {"label": "Pokémon", "names": ["Pokemon"], "fallback_id": 3},
    "onepiece": {"label": "One Piece", "names": ["One Piece Card Game"], "fallback_id": 68},
}

BACKFILL_WEEKS = int(os.environ.get("BACKFILL_WEEKS", "26"))  # ~6 months
KEEP_DAILY_DAYS = 120   # keep every day for the last 120 days, then one per week
KEEP_MAX_DAYS = 730     # forget anything older than 2 years
MIN_PRICE_TO_TRACK = 3.0  # ignore stuff that never reached $3 (saves space)

# What counts as an "investment-sized" item for the rankings
MIN_CARD_PRICE = 10.0
MIN_SEALED_PRICE = 25.0
TOP_N_CARDS = 120
TOP_N_SEALED = 80

# Product names that are accessories, not sealed product worth holding
NOT_SEALED_WORDS = [
    "code card", "sleeve", "deck box", "playmat", "binder", "portfolio", "card box",
    "dice", "damage counter", "coin", "storage", "toploader", "pin", "figure",
    "plush", "poster", "art print", "case only", "empty", "jumbo",
]


# ---------------------------------------------------------------- downloading

def fetch_json(path):
    """Ask tcgcsv for one JSON file, retrying a couple of times if it hiccups."""
    url = BASE.rstrip("/") + "/" + path.lstrip("/")
    for attempt in range(4):
        try:
            if url.startswith("file://"):
                with open(url[7:], "rb") as f:
                    return json.load(f)
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception as e:  # noqa: BLE001
            if attempt == 3:
                raise
            print(f"  retry {url}: {e}", file=sys.stderr)
            time.sleep(2 + attempt * 3)


def polite_pause():
    if BASE.startswith("http"):
        time.sleep(0.15)  # be nice to the free site


def find_category_ids():
    cats = fetch_json("tcgplayer/categories")["results"]
    ids = {}
    for key, g in GAMES.items():
        match = [c for c in cats if c.get("name") in g["names"] or c.get("displayName") in g["names"]]
        ids[key] = match[0]["categoryId"] if match else g["fallback_id"]
    return ids


def ext(product, field):
    for e in product.get("extendedData") or []:
        if e.get("name") == field:
            return e.get("value")
    return None


def is_sealed(product):
    """Single cards have a card Number or Rarity. Sealed product doesn't."""
    if ext(product, "Number") or ext(product, "Rarity"):
        return False
    name = (product.get("name") or "").lower()
    return not any(w in name for w in NOT_SEALED_WORDS)


def download_today(cat_ids):
    """Returns (meta, prices). meta = info about each item, prices = {key: market price}."""
    meta, prices = {}, {}
    for game, cat in cat_ids.items():
        groups = fetch_json(f"tcgplayer/{cat}/groups")["results"]
        print(f"{GAMES[game]['label']}: {len(groups)} sets")
        for g in groups:
            gid = g["groupId"]
            try:
                products = fetch_json(f"tcgplayer/{cat}/{gid}/products")["results"]
                polite_pause()
                rows = fetch_json(f"tcgplayer/{cat}/{gid}/prices")["results"]
                polite_pause()
            except Exception as e:  # noqa: BLE001
                print(f"  skipped set {g.get('name')}: {e}", file=sys.stderr)
                continue
            by_id = {p["productId"]: p for p in products}
            for row in rows:
                mp = row.get("marketPrice")
                p = by_id.get(row["productId"])
                if mp is None or p is None:
                    continue
                key = f"{row['productId']}:{row.get('subTypeName') or 'Normal'}"
                prices[key] = round(float(mp), 2)
                sub = row.get("subTypeName") or "Normal"
                meta[key] = {
                    "game": game,
                    "name": p.get("name"),
                    "sub": sub,
                    "set": g.get("name"),
                    "setDate": (g.get("publishedOn") or "")[:10],
                    "num": ext(p, "Number"),
                    "rarity": ext(p, "Rarity"),
                    "sealed": is_sealed(p),
                    "img": p.get("imageUrl"),
                    "url": p.get("url"),
                }
    return meta, prices


# ---------------------------------------------------------------- history file

def load_history():
    if os.path.exists(HISTORY_IN):
        with gzip.open(HISTORY_IN, "rt") as f:
            return json.load(f)
    return {"dates": [], "series": {}, "meta": {}}


def add_snapshot(hist, day, prices):
    """Put one day's prices into the history (one column per date)."""
    day = str(day)
    if day in hist["dates"]:
        i = hist["dates"].index(day)
        for k, v in prices.items():
            s = hist["series"].setdefault(k, [None] * len(hist["dates"]))
            s[i] = v
        return
    hist["dates"].append(day)
    order = sorted(range(len(hist["dates"])), key=lambda i: hist["dates"][i])
    hist["dates"] = [hist["dates"][i] for i in order]
    n = len(hist["dates"])
    for k in set(hist["series"]) | set(prices):
        s = hist["series"].get(k, [None] * (n - 1))
        s = s + [prices.get(k)]
        hist["series"][k] = [s[i] for i in order]


def trim_history(hist, today):
    """Keep daily points for 120 days, weekly before that, nothing older than 2 years."""
    keep = []
    last_weekly = None
    for i, d in enumerate(hist["dates"]):
        age = (today - date.fromisoformat(d)).days
        if age > KEEP_MAX_DAYS:
            continue
        if age <= KEEP_DAILY_DAYS:
            keep.append(i)
        elif last_weekly is None or (date.fromisoformat(d) - last_weekly).days >= 7:
            keep.append(i)
            last_weekly = date.fromisoformat(d)
    hist["dates"] = [hist["dates"][i] for i in keep]
    for k in list(hist["series"]):
        s = [hist["series"][k][i] for i in keep]
        vals = [v for v in s if v is not None]
        if not vals or max(vals) < MIN_PRICE_TO_TRACK:
            del hist["series"][k]
            hist["meta"].pop(k, None)
        else:
            hist["series"][k] = s


# ---------------------------------------------------------------- one-time backfill

def backfill(hist, cat_ids, today):
    """First run only: grab one archived snapshot per week for the past ~6 months."""
    if not shutil.which("7z"):
        print("7z not installed, skipping backfill", file=sys.stderr)
        return
    wanted = set(str(c) for c in cat_ids.values())
    for w in range(BACKFILL_WEEKS, 0, -1):
        day = today - timedelta(days=7 * w)
        if str(day) in hist["dates"]:
            continue
        url = f"{BASE}/archive/tcgplayer/prices-{day}.ppmd.7z"
        tmp = tempfile.mkdtemp()
        try:
            arc = os.path.join(tmp, "a.7z")
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=300) as r, open(arc, "wb") as f:
                shutil.copyfileobj(r, f)
            subprocess.run(["7z", "x", "-y", f"-o{tmp}", arc], check=True,
                           stdout=subprocess.DEVNULL)
            prices = {}
            root = os.path.join(tmp, str(day))
            for cat in wanted:
                cdir = os.path.join(root, cat)
                if not os.path.isdir(cdir):
                    continue
                for gid in os.listdir(cdir):
                    pf = os.path.join(cdir, gid, "prices")
                    if not os.path.exists(pf):
                        continue
                    with open(pf) as f:
                        for row in json.load(f).get("results", []):
                            mp = row.get("marketPrice")
                            if mp is not None:
                                key = f"{row['productId']}:{row.get('subTypeName') or 'Normal'}"
                                prices[key] = round(float(mp), 2)
            add_snapshot(hist, day, prices)
            print(f"  backfilled {day}: {len(prices)} prices")
        except urllib.error.HTTPError as e:
            print(f"  no archive for {day} ({e.code})", file=sys.stderr)
        except Exception as e:  # noqa: BLE001
            print(f"  backfill {day} failed: {e}", file=sys.stderr)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- scoring

def linear_fit(xs, ys):
    """Straight line through the points. Returns (slope, how well it fits 0..1)."""
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return 0.0, 0.0
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = sxy / sxx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (my + slope * (x - mx))) ** 2 for x, y in zip(xs, ys))
    r2 = 1 - ss_res / ss_tot if ss_tot > 0 else 0.0
    return slope, max(0.0, r2)


def price_at_age(points, today, days):
    """Price from about `days` ago (closest point at or before then)."""
    target = today - timedelta(days=days)
    best = None
    for d, p in points:
        if d <= target:
            best = p
    if best is None and points and (points[0][0] - target).days <= 10:
        best = points[0][1]
    return best


def pct(now, then):
    return None if not then else round((now / then - 1) * 100, 1)


def clip(v, lo, hi):
    return max(lo, min(hi, v))


def score_item(points, today, sealed, set_date):
    """
    Give one item a 0-100 score. Higher = steadier, healthier climb.
      Growth (40): how fast the price has been rising over ~6 months
      Steadiness (30): does it climb in a smooth line, or jump around?
      Calm (20): small week-to-week swings
      Near its high (10): not crashing down from a peak
      Minus 15 if most of the gain happened in the last month (could be hype)
    """
    window = [(d, p) for d, p in points if (today - d).days <= 180 and p and p > 0]
    if len(window) < 6 or (window[-1][0] - window[0][0]).days < 50:
        return None
    now = window[-1][1]
    xs = [(d - window[0][0]).days for d, _ in window]
    ys = [math.log(p) for _, p in window]
    slope, r2 = linear_fit(xs, ys)
    yearly = math.exp(slope * 365) - 1

    # week-to-week moves
    weekly, last_d = [], None
    for d, p in window:
        if last_d is None or (d - last_d).days >= 6:
            weekly.append(p)
            last_d = d
    rets = [math.log(b / a) for a, b in zip(weekly, weekly[1:]) if a > 0]
    if len(rets) >= 2:
        mean = sum(rets) / len(rets)
        vol = math.sqrt(sum((r - mean) ** 2 for r in rets) / (len(rets) - 1))
        up_ratio = sum(1 for r in rets if r > 0.005) / len(rets)
    else:
        vol, up_ratio = 0.0, 0.5

    peak = max(p for _, p in window)
    off_peak = now / peak - 1
    p30, p90, p180 = (price_at_age(points, today, d) for d in (30, 90, 180))
    ch30, ch90, ch180 = pct(now, p30), pct(now, p90), pct(now, p180)
    total_gain = (now / window[0][1] - 1)
    spike = bool(ch30 is not None and ch30 > 30 and total_gain > 0
                 and ch30 / 100 > 0.7 * total_gain)

    growth = 40 * clip(yearly / 1.0, 0, 1)
    steady = (15 * r2 + 15 * up_ratio) if slope > 0 else 0
    calm = 20 * (1 - clip(vol / 0.20, 0, 1))
    near_high = 10 * clip(1 + off_peak / 0.30, 0, 1)
    score = growth + steady + calm + near_high - (15 if spike else 0)

    older_set = False
    if sealed and set_date:
        try:
            older_set = (today - date.fromisoformat(set_date)).days > 540
        except ValueError:
            pass
        if older_set:
            score += 5

    score = round(clip(score, 0, 100))

    # Plain-English reasons
    reasons = []
    if ch180 is not None:
        reasons.append(f"{'Up' if ch180 >= 0 else 'Down'} {abs(ch180):.0f}% in 6 months")
    elif ch90 is not None:
        reasons.append(f"{'Up' if ch90 >= 0 else 'Down'} {abs(ch90):.0f}% in 3 months")
    if slope > 0 and r2 > 0.75 and up_ratio >= 0.5:
        reasons.append("Climbs in a steady line")
    elif slope > 0 and r2 < 0.35:
        reasons.append("Rising, but bumpy")
    if vol > 0.15:
        reasons.append("Price swings a lot week to week")
    elif vol < 0.05:
        reasons.append("Calm price, few big swings")
    if spike:
        reasons.append("Most of the gain came in the last month (could be hype)")
    if off_peak < -0.2:
        reasons.append(f"{abs(off_peak) * 100:.0f}% below its 6-month high")
    elif off_peak > -0.03 and slope > 0:
        reasons.append("Sitting at its 6-month high")
    if older_set:
        reasons.append("Older set (less likely to be reprinted soon)")

    if spike:
        label = "Hype spike"
    elif score >= 70:
        label = "Steady climber"
    elif slope > 0 and score >= 45:
        label = "Rising"
    elif yearly < -0.15:
        label = "Falling"
    else:
        label = "Flat"

    return {
        "score": score, "label": label, "reasons": reasons, "spike": spike,
        "price": now, "ch30": ch30, "ch90": ch90, "ch180": ch180,
        "yearly": round(yearly * 100, 1), "vol": round(vol * 100, 1),
    }


def downsample(points, max_points=90):
    if len(points) <= max_points:
        return points
    step = len(points) / max_points
    picked = [points[int(i * step)] for i in range(max_points)]
    if picked[-1] != points[-1]:
        picked[-1] = points[-1]
    return picked


def build_rankings(hist, today):
    dates = [date.fromisoformat(d) for d in hist["dates"]]
    out = {"updated": str(today), "games": {}, "notes": {
        "source": "TCGplayer market prices via tcgcsv.com",
        "history_days": (dates[-1] - dates[0]).days if dates else 0,
        "points": len(dates),
    }}
    buckets = {g: {"cards": [], "sealed": [], "spikes": []} for g in GAMES}
    for key, series in hist["series"].items():
        m = hist["meta"].get(key)
        if not m or m.get("game") not in GAMES:
            continue
        points = [(d, p) for d, p in zip(dates, series) if p is not None]
        if not points or (today - points[-1][0]).days > 3:
            continue  # no fresh price
        sealed = m.get("sealed", False)
        if points[-1][1] < (MIN_SEALED_PRICE if sealed else MIN_CARD_PRICE):
            continue
        s = score_item(points, today, sealed, m.get("setDate"))
        if not s:
            continue
        item = {
            "id": key, "name": m["name"], "set": m["set"], "sub": m["sub"],
            "num": m.get("num"), "rarity": m.get("rarity"),
            "img": m.get("img"), "url": m.get("url"),
            "sealed": sealed, **s,
            "series": [[str(d), p] for d, p in downsample(
                [(d, p) for d, p in points if (today - d).days <= 365])],
        }
        b = buckets[m["game"]]
        if s["spike"]:
            p30 = price_at_age(points, today, 30)
            if p30 and p30 >= 5:  # skip tiny cards that jumped from pennies (thin, noisy sales)
                item["gain30"] = round(s["price"] - p30, 2)
                b["spikes"].append(item)
        else:
            (b["sealed"] if sealed else b["cards"]).append(item)

    for g, b in buckets.items():
        b["cards"].sort(key=lambda x: (-x["score"], -x["price"]))
        b["sealed"].sort(key=lambda x: (-x["score"], -x["price"]))
        b["spikes"].sort(key=lambda x: -x["gain30"])  # biggest dollar jump first
        out["games"][g] = {
            "label": GAMES[g]["label"],
            "cards": b["cards"][:TOP_N_CARDS],
            "sealed": b["sealed"][:TOP_N_SEALED],
            "spikes": b["spikes"][:40],
            "counted": len(b["cards"]) + len(b["sealed"]) + len(b["spikes"]),
        }
    return out


# ---------------------------------------------------------------- main

def main():
    today = date.fromisoformat(os.environ["TODAY"]) if os.environ.get("TODAY") \
        else datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=-5))).date()
    os.makedirs(OUT_DIR, exist_ok=True)
    hist = load_history()
    print(f"History: {len(hist['dates'])} days, {len(hist['series'])} items")

    cat_ids = find_category_ids()
    print("Categories:", cat_ids)
    meta, prices = download_today(cat_ids)
    print(f"Today: {len(prices)} prices")
    if len(prices) < 1000 and BASE.startswith("http"):
        sys.exit("Too few prices today - something is wrong, not saving.")

    if len(hist["dates"]) < 4:
        print("Short history - running one-time backfill")
        backfill(hist, cat_ids, today)

    add_snapshot(hist, today, prices)
    hist["meta"].update(meta)
    trim_history(hist, today)

    with gzip.open(os.path.join(OUT_DIR, "history.json.gz"), "wt") as f:
        json.dump(hist, f, separators=(",", ":"))
    rankings = build_rankings(hist, today)
    with open(os.path.join(OUT_DIR, "rankings.json"), "w") as f:
        json.dump(rankings, f, separators=(",", ":"))
    for g, v in rankings["games"].items():
        print(f"{v['label']}: {len(v['cards'])} cards, {len(v['sealed'])} sealed, "
              f"{len(v['spikes'])} spikes (scored {v['counted']})")


if __name__ == "__main__":
    main()
