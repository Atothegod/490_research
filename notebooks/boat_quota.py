"""Fixed-window boat allocation with district and tambon quotas."""
import csv
from collections import Counter, defaultdict
from random import Random
from time import perf_counter

from benchmark import route_cost
from province_scenario import ROOT, scenario


def plan_boats(road_kmh=35, boat_kmh=15, handoff_min=5, seed=490):
    if min(road_kmh, boat_kmh) <= 0 or handoff_min < 0:
        raise ValueError("Speeds must be positive and handoff nonnegative")
    history, inventory, _ = scenario(seed=seed)
    boat = 'เรือ (ลำ)'
    stock = Counter({area: items[boat] for area, items in inventory.items()})
    district_sites, tambon_sites = {}, {}
    with (ROOT / "backend/incidents/data/mock_resources_tambon_songkhla_100.csv").open() as f:
        for row in csv.DictReader(f):
            point = {key: float(row[key]) for key in ('lat', 'lon')}
            district_sites.setdefault(row['amphoe'], point)
            tambon_sites.setdefault((row['amphoe'], row['tambon']), point)

    cases = [c for c in history if c['active'] and c['kind'] == boat]
    rng = Random(seed)
    for case in cases:
        case['wait'] = rng.randrange(20)
    start = perf_counter()
    by_area = defaultdict(list)
    by_tambon = defaultdict(list)
    for case in sorted(cases, key=lambda c: (not c['critical'], -c['wait'], c['id'])):
        area = case['district']
        by_area[area].append(case)
        by_tambon[area, case['tambon']].append(case)

    district_quota = {area: Counter({area: min(stock[area], len(queue))})
                      for area, queue in by_area.items()}
    spare = stock - Counter({area: quota[area] for area, quota in district_quota.items()})

    def km(a, b):
        return route_cost(b['lat'], b['lon'], a)[1] / 1000

    while spare:
        needy = [a for a in by_area if sum(district_quota[a].values()) < len(by_area[a])]
        if not needy:
            break

        def priority(area):
            allocated = sum(district_quota[area].values())
            critical_gap = sum(c['critical'] for c in by_area[area]) - allocated
            return (critical_gap <= 0, -(len(by_area[area]) - allocated), area)

        destination = min(needy, key=priority)
        source = min(spare, key=lambda a: (km(district_sites[a], district_sites[destination]), a))
        district_quota[destination][source] += 1
        spare.subtract({source: 1})
        spare += Counter()

    tambon_quota = {key: Counter() for key in by_tambon}
    for area, sources in district_quota.items():
        keys = [key for key in by_tambon if key[0] == area]
        for source, count in sources.items():
            for _ in range(count):
                def priority(key):
                    allocated = sum(tambon_quota[key].values())
                    case = by_tambon[key][allocated]
                    return (not case['critical'], -case['wait'], case['id'])

                eligible = [key for key in keys if sum(tambon_quota[key].values()) < len(by_tambon[key])]
                tambon_quota[min(eligible, key=priority)][source] += 1

    trips, pending = [], []
    for key, queue in by_tambon.items():
        area, tambon = key
        quota = tambon_quota[key]
        sources = list(quota.elements())
        for case, source in zip(queue, sources):
            points = [district_sites[source], district_sites[area], tambon_sites[key], case]
            durations = [km(a, b) * 60 / speed
                         for a, b, speed in zip(points, points[1:], (road_kmh, road_kmh, boat_kmh))]
            if source != area:
                points.insert(2, points[1])
                durations.insert(1, handoff_min)
            trips.append(dict(id=case['id'], source=source, district=area, tambon=tambon,
                              critical=case['critical'], wait=case['wait'],
                              points=[[p['lon'], p['lat']] for p in points], durations=durations,
                              eta=case['wait'] + sum(durations)))
        pending.extend(queue[len(sources):])

    assert Counter(t['source'] for t in trips) + spare == stock
    assert len({t['id'] for t in trips} | {c['id'] for c in pending}) == len(cases)
    for area, quota in district_quota.items():
        assert sum((q for key, q in tambon_quota.items() if key[0] == area), Counter()) == quota

    districts = [dict(district=a, demand=len(q), local=stock[a],
                      quota=sum(district_quota[a].values()), sources=dict(district_quota[a]))
                 for a, q in by_area.items()]
    tambons = [dict(district=a, tambon=t, demand=len(q), quota=sum(tambon_quota[a, t].values()),
                    sources=dict(tambon_quota[a, t])) for (a, t), q in by_tambon.items()]
    return dict(history=len(history), active=sum(c['active'] for c in history), trips=trips,
                pending=pending, districts=districts, tambons=tambons,
                planner_ms=(perf_counter() - start) * 1000)
