"""Makes FAKE tcgcsv-shaped files so the robot can be tested offline. Not used in the real run."""
import json, math, os, random, sys
from datetime import date, timedelta

root = sys.argv[1]
day = date.fromisoformat(sys.argv[2])
start = date.fromisoformat(sys.argv[3])
t = (day - start).days
rnd = random.Random(42)

games = {3: ("Pokemon", ["Prismatic Evolutions", "Surging Sparks", "151", "Evolving Skies", "Crown Zenith", "Paldean Fates"]),
         68: ("One Piece Card Game", ["Romance Dawn", "Paramount War", "Kingdoms of Intrigue", "Wings of the Captain", "Emperors in the New World"])}
pk = ["Umbreon ex", "Charizard ex", "Pikachu ex", "Mew ex", "Rayquaza VMAX", "Gengar", "Sylveon ex", "Espeon ex", "Giratina V", "Lugia V", "Eevee", "Mewtwo ex", "Dragonite", "Greninja ex", "Leafeon VSTAR"]
op = ["Monkey.D.Luffy", "Roronoa Zoro", "Nami", "Shanks", "Trafalgar Law", "Boa Hancock", "Yamato", "Portgas.D.Ace", "Sanji", "Nico Robin", "Kaido", "Uta"]
sealed = ["Booster Box", "Elite Trainer Box", "Booster Bundle", "Premium Collection", "Sleeved Booster Pack"]

with open(os.path.join(root, "categories"), "w") as f:
    json.dump({"results": [{"categoryId": c, "name": n} for c, (n, _) in games.items()]}, f)

def price(seed, base, kind, t):
    r = random.Random(seed * 1000 + t)
    noise = r.gauss(0, 0.012 if kind != "noisy" else 0.09)
    if kind == "climb":   m = math.exp(0.0035 * t)
    elif kind == "fast":  m = math.exp(0.006 * t)
    elif kind == "spike": m = 1 + (max(0, t - 165) / 25) ** 1.5 * 0.9
    elif kind == "fall":  m = math.exp(-0.003 * t)
    elif kind == "noisy": m = math.exp(0.002 * t)
    elif kind == "peak":  m = math.exp(0.006 * min(t, 120)) * math.exp(-0.007 * max(0, t - 120))
    else:                 m = 1.0
    return round(base * m * math.exp(noise), 2)

kinds = ["climb", "fast", "spike", "fall", "noisy", "peak", "flat", "climb", "flat"]
pid = 1000
for cat, (gname, sets) in games.items():
    os.makedirs(os.path.join(root, str(cat)), exist_ok=True)
    groups = []
    names = pk if cat == 3 else op
    for gi, sname in enumerate(sets):
        gid = cat * 100 + gi
        groups.append({"groupId": gid, "name": sname, "publishedOn": f"{2021 + gi}-0{1 + gi % 8}-15T00:00:00"})
        prods, prices = [], []
        for ni, n in enumerate(names):
            pid += 1
            num = f"{100 + ni}/{180}" if cat == 3 else f"OP0{gi+1}-{ni:03d}"
            prods.append({"productId": pid, "name": f"{n} - {num}" if cat == 3 else f"{n} (Alternate Art)",
                          "imageUrl": "", "url": f"https://www.tcgplayer.com/product/{pid}",
                          "extendedData": [{"name": "Number", "value": num}, {"name": "Rarity", "value": "Special Illustration Rare"}]})
            k = kinds[(pid * 7) % len(kinds)]
            prices.append({"productId": pid, "marketPrice": price(pid, rnd.Random if False else 8 + (pid * 37 % 400), k, t), "subTypeName": "Holofoil"})
        for si, s in enumerate(sealed[: (5 if cat == 3 else 2)]):
            pid += 1
            prods.append({"productId": pid, "name": f"{sname} {s}", "imageUrl": "", "url": f"https://www.tcgplayer.com/product/{pid}", "extendedData": []})
            k = kinds[(pid * 5) % len(kinds)]
            prices.append({"productId": pid, "marketPrice": price(pid, 40 + (pid * 53 % 300), k, t), "subTypeName": "Normal"})
        d = os.path.join(root, str(cat), str(gid)); os.makedirs(d, exist_ok=True)
        json.dump({"results": prods}, open(os.path.join(d, "products"), "w"))
        json.dump({"results": prices}, open(os.path.join(d, "prices"), "w"))
    json.dump({"results": groups}, open(os.path.join(root, str(cat), "groups"), "w"))
