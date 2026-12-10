"""Reproducible planning-window scenario. All locations and quantities are mock."""
import csv
import random
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def scenario(seed=490, history=100_000, active=500):
    if not 0 <= active <= history:
        raise ValueError("active must be within history")
    with (ROOT / "backend/incidents/data/mock_resources_tambon_songkhla_100.csv").open() as f:
        sites = list(csv.DictReader(f))
    places = sorted({(s["amphoe"], s["tambon"], s["lat"], s["lon"]) for s in sites})
    rng = random.Random(seed)
    # Illustrative available inventory per represented district, pooled once.
    stock = {"ถุงยังชีพ (ชุด)": 180, "รถยกสูง (คัน)": 6, "เรือ (ลำ)": 4}
    inventory = {a: stock.copy() for a, *_ in places}
    cases = []
    demand = Counter()
    for i in range(history):
        a, t, lat, lon = rng.choice(places)
        kind = rng.choices(list(stock), weights=[8, 1, 1])[0]
        qty = rng.randint(1, 5) if kind.startswith("ถุง") else 1
        case = dict(id=i+1, district=a, tambon=t, lat=float(lat), lon=float(lon),
                    kind=kind, quantity=qty, critical=rng.random()<0.1, active=i>=history-active)
        cases.append(case)
        if case["active"]:
            demand[a, t, kind] += qty
    return cases, inventory, demand


if __name__ == "__main__":
    cases, inventory, demand = scenario()
    for district, stock in sorted(inventory.items()):
        print(district, {kind: sum(q for (a, _, k), q in demand.items()
                                   if a == district and k == kind) for kind in stock})
