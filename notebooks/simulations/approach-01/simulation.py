"""Single-wave allocation of indivisible relief kits in Songkhla."""
import gzip
import json
from collections import Counter
from math import hypot, cos, radians
from pathlib import Path
from random import Random

HERE = Path(__file__).resolve().parent
BOUNDARY = HERE.parents[2] / 'backend/incidents/data/admin_boundaries/thailand-v2026.12.7.json.gz'
PROVINCE = [100.596995, 7.205107]


def inside(point, ring):
    x, y = point
    hit = False
    for (a, b), (c, d) in zip(ring, ring[1:]):
        if (b > y) != (d > y) and x < a + (c-a)*(y-b)/(d-b):
            hit = not hit
    return hit


def minutes(start, end, speed):
    dx = (end[0]-start[0]) * cos(radians((start[1]+end[1])/2))
    km = 111.2 * hypot(dx, end[1]-start[1]) * 1.35
    return km * 60 / speed


def simulate(seed=490, count=10000, stock=7000):
    if count < 1 or stock < 0:
        raise ValueError('count must be positive and stock nonnegative')
    rng = Random(seed)
    with gzip.open(BOUNDARY) as f:
        regions = [r for r in json.load(f) if r[2] == 'สงขลา']
    districts, tambons = {}, []
    offices = json.loads((HERE/'offices.json').read_text())
    for name, district, _, polygons in regions:
        xs, ys = zip(*(p for poly in polygons for p in poly[0]))
        bounds = min(xs), min(ys), max(xs), max(ys)
        def point():
            while True:
                p = [round(rng.uniform(bounds[0], bounds[2]), 5), round(rng.uniform(bounds[1], bounds[3]), 5)]
                if any(inside(p, poly[0]) and not any(inside(p,h) for h in poly[1:]) for poly in polygons):
                    return p
        samples = [point() for _ in range(85)]
        site = offices.get(district+'/'+name)
        tambons.append(dict(name=name, district=district, center=site['point'] if site else samples[0],
                            site=site['name'] if site else 'จุดสมมติ', polygons=polygons, samples=samples))
        districts.setdefault(district, []).append(tambons[-1]['center'])
    hubs = {}
    for d, points in districts.items():
        site = offices.get(d)
        middle = [sum(p[i] for p in points)/len(points) for i in (0,1)]
        hubs[d] = dict(center=site['point'] if site else min(points,key=lambda p: minutes(p,middle,35)),
                       site=site['name'] if site else 'จุดสมมติ')
    cases = []
    for i in range(count):
        t = i % len(tambons) if i < len(tambons) else rng.randrange(len(tambons))
        area = tambons[t]
        dest = rng.choice(area['samples'])
        priority = rng.choices(range(4), weights=[8,22,45,25])[0]
        hub = hubs[area['district']]['center']
        a = minutes(PROVINCE,hub,35)
        b = a + 5 + minutes(hub,area['center'],35)
        end = b + 3 + minutes(area['center'],dest,20)
        cases.append(dict(id=i+1,t=t,p=dest,priority=priority,a=round(a,2),b=round(b,2),
                          end=round(end,2),wait=rng.randrange(16)))
    def rank(c):
        eta = c['end'] + c['wait']
        return c['priority'], c['priority']==0 and eta>30, eta, c['id']
    # Aggregate priority/ETA-ranked demand into exact integer quotas at each level.
    selected = sorted(cases,key=rank)[:stock]
    district_quota = Counter(tambons[c['t']]['district'] for c in selected)
    tambon_quota = Counter(c['t'] for c in selected)
    remaining = tambon_quota.copy()
    for c in sorted(cases,key=rank):
        c['sent'] = remaining[c['t']]>0
        if c['sent']:
            remaining[c['t']] -= 1
    assert not any(remaining.values()) and sum(c['sent'] for c in cases)==min(stock,count)
    for t,area in enumerate(tambons):
        del area['samples']
        area['quota']=tambon_quota[t]
    for d,h in hubs.items():
        h['quota']=district_quota[d]
        assert h['quota']==sum(t['quota'] for t in tambons if t['district']==d)
    return dict(province=PROVINCE,hubs=hubs,tambons=tambons,cases=cases,stock=stock)
