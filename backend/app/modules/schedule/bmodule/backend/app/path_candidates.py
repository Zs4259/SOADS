"""Bounded path catalogue for the independent evolutionary scheduler."""
from itertools import combinations
from math import ceil

import numpy as np

from .relay_intervals import switch_window


def lane_paths(lanes, band, dwell, overlap, limit):
    windows = []
    for (aid, b), rows in sorted(lanes.items()):
        if band != b:
            continue
        edges = np.flatnonzero(np.diff(np.r_[False, rows[0].astype(bool), False]))
        windows.extend((aid, b, a, z) for a,z in edges.reshape(-1, 2).tolist() if z-a >= dwell)
    # Keep alternatives with different dishes even if their RF times coincide.
    fixed = [(w,) for w in windows]
    frontier, all_paths = fixed, []
    for _ in range(limit):
        following = []
        for path in frontier:
            _, _, a, z = path[-1]
            used = {leg[0] for leg in path}
            for aid, b, c, d in windows:
                if d <= z or aid in used:
                    continue
                early, late = switch_window(a,z,c,d,dwell,overlap)
                if early > late:
                    continue
                for t in dict.fromkeys((early, late, (early+late)//2)):
                    following.append((*path[:-1], (*path[-1][:3], t), (aid,b,t,d)))
        if not following:
            break
        following.sort(key=lambda x: x[0][2]-x[-1][3])
        frontier = following[:48]
        all_paths.extend(frontier)
    return fixed + all_paths


def path_genes(owner, lanes, i, key, offset, minimum, angle, bits, gene, quality, partial):
    rules = owner.relay
    if not rules or not rules["max_per_link"]:
        return
    sat = owner.prepared.satellite_by_id[key[0]]
    stations = {aid:a.station_id for aid,a in owner.prepared.antenna_by_id.items()}
    dwell = max(1, ceil(owner.min_station_dwell_s/60))
    overlap = ceil(rules["overlap_s"]/60)
    cap = owner.max_station_switches_per_satellite_day
    # The two Ka paths must never use the same receive channel.
    paths = {}
    for band in ("Ka","S"):
        routes = lane_paths(lanes, band, dwell, overlap, rules["max_per_link"])
        groups = {}
        for route in routes:
            mask = sum(bits[x[0]] for x in route)
            changes = sum(stations[a[0]] != stations[b[0]] for a,b in zip(route,route[1:]))
            if cap is not None and changes > cap:
                continue
            left = route[0][2]
            right = route[-1][3]
            latest = route[0][3] - max(dwell,overlap) if len(route)>1 else right
            earliest = route[-1][2] + dwell if len(route)>1 else left
            if right-left < minimum:
                continue
            groups.setdefault(mask, []).append((route,mask,changes,left,right,latest,earliest))
        paths[band] = [g[j] for j in range(4) for g in groups.values() if j<len(g)][:42]
    choices = []
    for a,b in combinations(paths["Ka"],2):
        if a[1]&b[1]:
            continue
        for c in paths["S"]:
            routes = (a[0],b[0],c[0])
            switches = sum(map(len, routes))-3
            if not switches or (cap is not None and a[2]+b[2]+c[2]>cap):
                continue
            left, right = max(a[3],b[3],c[3]), min(a[4],b[4],c[4])
            if right-left<minimum or left>min(a[5],b[5],c[5]) or right<max(a[6],b[6],c[6]):
                continue
            if not owner.allow_cross_station and len({stations[x[0]] for path in routes for x in path})>1:
                continue
            choices.append((right-left, switches, routes, left,right,a[1]|b[1]|c[1]))
    choices.sort(key=lambda x: (-x[0],x[1]))
    diverse = {}
    for item in choices:
        diverse.setdefault(item[-1],item)
    selected = list(dict.fromkeys([*list(diverse.values())[:80], *choices[:100]]))
    for _, switches, routes, left, right, mask in selected:
        arrays = []
        for route in routes:
            arrays.append(np.concatenate([lanes[aid,band][:,max(left,a):min(right,b)]
                                          for aid,band,a,b in route], axis=1))
        x,y,z = arrays
        high = np.r_[0, np.cumsum(np.minimum(np.minimum(x[1],y[1]),z[1]) >= angle)]
        q = np.r_[0.,np.cumsum(quality(sat,x[2],y[2],z[2]))]
        gb = np.r_[0.,np.cumsum(x[3]+y[3]+z[3])]
        # Include both extremes and alternatives that free a contested edge.
        trims = {0, 5, 15, 30, (right-left-minimum)//2, right-left-minimum}
        for trim in sorted(trims):
            if trim < 0 or right-left-trim < minimum:
                continue
            for first,last in dict.fromkeys(((left+trim,right),(left,right-trim))):
                if any(len(path)>1 and (first+max(dwell,overlap)>path[0][3] or
                                       last-dwell<path[-1][2]) for path in routes):
                    continue
                h = int(high[last-left]-high[first-left])
                if not partial and h*60 < owner.high_demand[key]:
                    continue
                blocks, events, parts = {}, [], []
                for path in routes:
                    for j,(aid,band,a,b) in enumerate(path):
                        lo,hi = offset+max(first,a),offset+min(last,b)
                        ready = lo-overlap if j else lo
                        u,v = blocks.get(aid,(ready,hi))
                        blocks[aid] = (min(u,ready),max(v,hi))
                        parts.append((aid,band,lo,hi))
                        if j:
                            events.append((path[j-1][0],aid,band,lo))
                yield gene(i,offset+first,offset+last,tuple((x[0],x[1]) for x in parts),
                           mask,float(q[last-left]-q[first-left]),float(gb[last-left]-gb[first-left]),
                           h,tuple(parts),tuple(events),tuple((k,*v) for k,v in blocks.items()))

