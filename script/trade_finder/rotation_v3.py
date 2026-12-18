"""Exact five-position rotation allocation; isolated from production scoring."""

from collections import deque
import math

EPS = 1e-9


def optimize_rotation(players, h=0, *, minute_caps=None, impact=None,
                      floor=-1.65, min_share=0.0):
    """Return above-replacement net rating, used player minutes and open slots.

    Path entries supply (impact, availability-weighted minutes, uncertainty).
    Override minutes and/or impact by stable player ID for full-health and
    sampled scenarios. Use the same ID-keyed draw for both roster comparisons.
    Observed positive shares define eligibility, not a required partition;
    min_share can tighten eligibility, always retaining the primary position.
    Open slots are assigned to replacement production at the stated floor.
    """
    if not math.isfinite(floor) or not 0 <= min_share <= 1:
        raise ValueError("Invalid rotation floor or position threshold")
    caps, ratings = minute_caps or {}, impact or {}
    rows = []
    seen = set()
    for p in players:
        pid = p["id"]
        if pid in seen:
            raise ValueError(f"Duplicate player: {pid}")
        seen.add(pid)
        net, cap, _ = p["path"][h]
        net, cap = ratings.get(pid, net), caps.get(pid, cap)
        shares = tuple(p["shares"])
        if (len(shares) != 5 or not math.isfinite(net)
                or not math.isfinite(cap) or not 0 <= cap <= 48
                or any(not math.isfinite(s) or s < 0 for s in shares)
                or sum(shares) <= 0):
            raise ValueError(f"Invalid rotation inputs: {pid}")
        primary = max(range(5), key=shares.__getitem__)
        slots = tuple(j for j, s in enumerate(shares)
                      if j == primary or s > 0 and s >= min_share)
        rows.append((pid, net, cap, slots))
    rows.sort(key=lambda r: (-r[1], str(r[0])))
    n = len(rows)
    room = [48.0] * 5
    assigned = [[0.0] * 5 for _ in rows]
    used = dict.fromkeys(seen, 0.0)

    # Feasible player totals form a network-flow polymatroid. Maximize each
    # player's total in descending marginal value, preserving earlier totals.
    # An augmenting path can move incumbent minutes to another eligible slot.
    for i, (pid, net, cap, _) in enumerate(rows):
        if net <= floor:
            break
        while cap - used[pid] > EPS:
            parent = {i: None}
            queue = deque([i])
            sink = None
            while queue and sink is None:
                node = queue.popleft()
                if node < n:
                    for j in rows[node][3]:
                        pos = n + j
                        if pos not in parent:
                            parent[pos] = node
                            queue.append(pos)
                else:
                    j = node - n
                    if room[j] > EPS:
                        sink = node
                        break
                    for k in range(i):
                        if assigned[k][j] > EPS and k not in parent:
                            parent[k] = node
                            queue.append(k)
            if sink is None:
                break
            delta = min(cap - used[pid], room[sink - n])
            node = sink
            while parent[node] is not None:
                prior = parent[node]
                if node < n:
                    delta = min(delta, assigned[node][prior - n])
                node = prior
            node = sink
            while parent[node] is not None:
                prior = parent[node]
                if node < n:
                    assigned[node][prior - n] -= delta
                else:
                    assigned[prior][node - n] += delta
                node = prior
            room[sink - n] -= delta
            used[pid] += delta
    production = sum(used[pid] * (net - floor) / 48 for pid, net, *_ in rows)
    return production, used, room
