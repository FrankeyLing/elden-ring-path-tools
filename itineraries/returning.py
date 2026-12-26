"""Solve a return within independently verified floor corridors.
在已核验的地面范围内单独求返程路线。
"""

from itertools import pairwise, permutations
import math

from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra

from cartography.geometry.objects import require

from .terrain import portal


def _center(edges):
    return [sum(side.a[i] for side in edges) / len(edges) for i in range(3)]


def _leg(faces, start, end, depart, arrive):
    # Reuse the directed shortest-path computation on the reviewed floor only.
    # 只在已核对的楼层内使用有向最短路，出入口之间不跨层抄近路。
    keys = sorted(faces)
    ids = {key: i for i, key in enumerate(keys)}
    if start == end:
        return {"faces": [start], "points": [depart, arrive], "joins": []}
    centers = {key: _center(sides) for key, sides in faces.items()}
    portals = {}
    for key, target in permutations(keys, 2):
        mid = portal(faces, key, target)
        if mid is not None:
            weight = math.dist(centers[key], mid) + math.dist(mid, centers[target]) + 0.001
            portals[ids[key], ids[target]] = weight, mid

    require(portals, "no traversable edge on return")
    u, v = zip(*portals)
    graph = csr_matrix(([w for w, _ in portals.values()], (u, v)), shape=(len(keys), len(keys)))
    distance, previous = dijkstra(graph, directed=True, indices=ids[start], return_predecessors=True)
    require(math.isfinite(distance[ids[end]]), "no return on the verified floor")
    path = [ids[end]]
    while path[-1] != ids[start]:
        path.append(int(previous[path[-1]]))
    path.reverse()
    points = [depart]
    for a, b in pairwise(path):
        points.extend((centers[keys[a]], portals[a, b][1]))
    points.extend((centers[end], arrive))
    joins = [i for i, (a, b) in enumerate(pairwise(path)) if keys[a][0] != keys[b][0]]
    return {"faces": [keys[i] for i in path], "points": points, "joins": joins}


def return_route(faces, route, original):
    """Keep only explicitly enabled directions at stairs and drops.
    楼梯和落差只允许使用原始地形中明确启用的方向。
    """
    outbound = route["parts"]
    links = []
    for gap in route["receipt"]["gaps"]:
        link = gap.get("transition")
        require(link and link["flags"] == [20, 20] and link["depart"][1] - link["arrival"][1] < 4.8,
                "return blocked by a one-way transfer")
        links.append(dict(depart=link["arrival"], arrive=link["depart"], edge=link["opposite"],
                          opposite=link["edge"], map=link["map"], digest=link["digest"]))
    back = []
    require(len(original["returnParts"]) == len(outbound) == len(links) + 1, "missing return evidence")
    for i in range(len(outbound) - 1, -1, -1):
        part = outbound[i]
        prior = original["returnParts"][len(back)]
        chosen = {tuple(side) for side in part["faces"] + prior["faces"]}
        start = part["points"][-1] if i == len(links) else links[i]["arrive"]
        finish = part["points"][0] if not i else links[i - 1]["depart"]
        back.append(_leg({k: faces[k] for k in chosen}, tuple(part["faces"][-1]), tuple(part["faces"][0]),
                         start, finish))
    return {"parts": back, "transitions": links[::-1]}
