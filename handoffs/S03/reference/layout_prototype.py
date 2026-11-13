"""Prototype: aggregate the stored graph to packages and compute a layered layout."""
import json, sys, time
from collections import defaultdict
from pathlib import Path
from encomm_synapse.store import Store
from encomm_synapse.paths import db_path

def group_of(path: str, depth: int) -> str:
    if depth == 0:
        return path
    parts = path.split("/")[:-1]
    return "/".join(parts[:depth]) or "(root)"

def tarjan(nodes, adj):
    index, low, on, st, out, i = {}, {}, set(), [], [], [0]
    sys.setrecursionlimit(100000)
    def sc(v):
        index[v] = low[v] = i[0]; i[0] += 1; st.append(v); on.add(v)
        for w in adj.get(v, ()):
            if w not in index: sc(w); low[v] = min(low[v], low[w])
            elif w in on: low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = []
            while True:
                w = st.pop(); on.discard(w); comp.append(w)
                if w == v: break
            out.append(comp)
    for v in sorted(nodes):
        if v not in index: sc(v)
    return out

def eades_order(nodes, edges):
    """Weighted greedy feedback-arc-set ordering (Eades, Lin, Smyth 1993)."""
    out_w = defaultdict(dict); in_w = defaultdict(dict)
    for (a, b), w in edges.items():
        if a != b:
            out_w[a][b] = out_w[a].get(b, 0) + w; in_w[b][a] = in_w[b].get(a, 0) + w
    alive = set(nodes); left, right = [], []
    def remove(v):
        alive.discard(v)
        for b in out_w[v]: in_w[b].pop(v, None)
        for a in in_w[v]: out_w[a].pop(v, None)
    while alive:
        changed = True
        while changed:
            changed = False
            for v in sorted(alive):
                if not out_w[v]: right.append(v); remove(v); changed = True
            for v in sorted(alive):
                if not in_w[v]: left.append(v); remove(v); changed = True
        if alive:
            v = max(sorted(alive), key=lambda v: sum(out_w[v].values()) - sum(in_w[v].values()))
            left.append(v); remove(v)
    return left + right[::-1]

def layered(nodes, edges):
    order = eades_order(nodes, edges)
    rank = {v: i for i, v in enumerate(order)}
    layer = {v: 0 for v in nodes}
    for v in order:
        for (a, b), w in edges.items():
            pass
    fwd = defaultdict(list)
    for (a, b), w in edges.items():
        if a != b and rank[a] < rank[b]: fwd[a].append(b)
    for v in order:
        for b in fwd[v]: layer[b] = max(layer[b], layer[v] + 1)
    L = layer
    rows = defaultdict(list)
    for v in order: rows[L[v]].append(v)
    nbr = defaultdict(set)
    for (a, b) in edges:
        nbr[a].add(b); nbr[b].add(a)
    pos = {v: i for r in rows.values() for i, v in enumerate(r)}
    for sweep in range(8):
        rng = sorted(rows) if sweep % 2 == 0 else sorted(rows, reverse=True)
        for r in rng:
            def bc(v):
                ns = [pos[n] / max(1, len(rows[L[n]]) - 1) for n in nbr[v] if L[n] != r]
                return sum(ns) / len(ns) if ns else pos[v] / max(1, len(rows[r]) - 1)
            rows[r].sort(key=lambda v: (bc(v), v))
            for i, v in enumerate(rows[r]): pos[v] = i
    return L, rows

def build(state, depth):
    t = time.perf_counter()
    with Store(db_path(Path(state))) as s:
        nodes, edges = s.nodes(), s.edges()
    path_of = {n.id: n.path for n in nodes}
    size = defaultdict(int); files = defaultdict(set)
    for n in nodes:
        g = group_of(n.path, depth); files[g].add(n.path)
        if n.kind != "file": size[g] += 1
    agg = defaultdict(int)
    for e in edges:
        if e.kind == "contains": continue
        a, b = group_of(path_of[e.src], depth), group_of(path_of[e.dst], depth)
        if a != b: agg[(a, b)] += 1
    groups = set(files)
    L, rows = layered(groups, agg)
    out_nodes = []
    for r, vs in rows.items():
        for i, v in enumerate(vs):
            out_nodes.append({"id": v, "layer": r, "x": (i + 0.5) / len(vs), "size": size[v], "files": len(files[v])})
    out_edges = [{"source": a, "target": b, "weight": w} for (a, b), w in sorted(agg.items(), key=lambda kv: -kv[1])]
    return {"nodes": out_nodes, "links": out_edges, "layers": max(L.values()) + 1, "ms": int((time.perf_counter() - t) * 1000)}

if __name__ == "__main__":
    print(json.dumps(build(sys.argv[1], int(sys.argv[2]))))
