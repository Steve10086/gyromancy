"""Conservative stroke topology for auditing observable hard negatives."""

from dataclasses import dataclass
import math

import networkx as nx
import numpy as np
from PIL import Image, ImageDraw

from topo_bq_template_structure_analysis import zhang_suen
from topo_synthetic_generator import fit_paths


FEATURES = ('components', 'cycles', 'endpoints', 'junctions')
ROOT_TWO = math.sqrt(2.)


def pixel_graph(mask):
    skeleton = zhang_suen(mask)
    pixels = set(map(tuple, np.argwhere(skeleton).tolist()))
    graph = nx.Graph()
    graph.add_nodes_from(pixels)
    for y, x in pixels:
        for dy, dx in ((0, 1), (1, -1), (1, 0), (1, 1)):
            other = (y + dy, x + dx)
            if other not in pixels:
                continue
            diagonal = dy and dx
            if diagonal and ((y + dy, x) in pixels or (y, x + dx) in pixels):
                continue
            graph.add_edge((y, x), other, length=ROOT_TWO if diagonal else 1.)
    # Adjacent junction pixels from a single thick crossing form one node.
    junctions = [p for p, degree in graph.degree() if degree >= 3]
    aliases = {p: p for p in pixels}
    for component in nx.connected_components(graph.subgraph(junctions)):
        root = min(component)
        aliases.update((point, root) for point in component)
    contracted = nx.Graph()
    contracted.add_nodes_from(aliases.values())
    for a, b, edge in graph.edges(data=True):
        u, v = aliases[a], aliases[b]
        if u != v:
            old = contracted.get_edge_data(u, v, default={'length': math.inf})
            contracted.add_edge(u, v, length=min(edge['length'], old['length']))
    return contracted


def collapse(graph):
    """Trace stroke chains to keep topology and discard intermediate positions."""
    compact = nx.MultiGraph()
    visited = set()
    for component in nx.connected_components(graph):
        nodes = sorted(point for point in component if graph.degree(point) != 2)
        if not nodes:
            root = min(component)
            length = sum(edge['length'] for _, _, edge in graph.subgraph(component).edges(data=True))
            compact.add_edge(root, root, length=length)
            continue
        compact.add_nodes_from(nodes)
        for start in nodes:
            for next_point in graph[start]:
                key = frozenset((start, next_point))
                if key in visited:
                    continue
                visited.add(key)
                path_length = graph[start][next_point]['length']
                previous, current = start, next_point
                while graph.degree(current) == 2:
                    other = next(node for node in graph[current] if node != previous)
                    visited.add(frozenset((current, other)))
                    path_length += graph[current][other]['length']
                    previous, current = current, other
                compact.add_edge(start, current, length=path_length)
    return compact


def simplify_chains(graph):
    for point in list(graph):
        if point not in graph or graph.degree(point) != 2:
            continue
        edges = list(graph.edges(point, keys=True, data=True))
        if len(edges) == 2:
            (_, a, _, first), (_, b, _, second) = edges
            graph.remove_node(point)
            graph.add_edge(a, b, length=first['length'] + second['length'])


def prune(shape, minimum):
    graph = shape.copy()
    if minimum > 0:
        graph.remove_nodes_from(list(nx.isolates(graph)))
        while True:
            delete = [(a, b, key) for a, b, key, edge in graph.edges(keys=True, data=True)
                      if edge['length'] < minimum and (graph.degree(a) == 1 or graph.degree(b) == 1 or a == b)]
            if not delete:
                break
            graph.remove_edges_from(delete)
            graph.remove_nodes_from(list(nx.isolates(graph)))
            simplify_chains(graph)
    return graph


def features(graph):
    components = nx.number_connected_components(graph)
    degrees = list(dict(graph.degree()).values())
    return (components, graph.number_of_edges() - len(graph) + components,
            sum(d == 1 for d in degrees), sum(d >= 3 for d in degrees))


@dataclass(frozen=True)
class Signature:
    class_id: int
    measures: tuple


class StructuralClasses:
    """Group isomorphic contracted multigraphs by count, then by exact comparison."""

    def __init__(self):
        self.groups = {}
        self.size = 0

    def identify(self, graph):
        measure = features(graph)
        key = (len(graph), graph.number_of_edges(), measure, tuple(sorted(dict(graph.degree()).values())))
        same_counts = self.groups.setdefault(key, [])
        for other, identity in same_counts:
            if nx.is_isomorphic(graph, other):
                return Signature(identity, measure)
        identity = self.size
        self.size += 1
        same_counts.append((graph, identity))
        return Signature(identity, measure)


def high_resolution(paths, classes, size=160):
    fitted = fit_paths(paths, 0., size, 4)
    values = []
    for width in (2, 4):
        image = Image.new('1', (size, size))
        draw = ImageDraw.Draw(image)
        for path in fitted:
            draw.line([tuple(p) for p in path], fill=1, width=width, joint='curve')
        graph = collapse(pixel_graph(np.asarray(image)))
        for minimum in (.035 * size, .055 * size):
            values.append(classes.identify(prune(graph, minimum)))
    return values


def raster_measures(mask, resolution):
    graph = collapse(pixel_graph(mask))
    tolerance = max(1., resolution / 20)
    # The low threshold keeps isolated pixels visible as components. The
    # second rejects those components and very short dangling strokes.
    strict = features(graph)
    coarse = prune(graph, tolerance + 1.)
    coarse.remove_nodes_from(list(nx.isolates(coarse)))
    return strict, features(coarse)


def differences(a, b):
    """Return signs only where all allowed signatures disagree in one direction."""
    result = {}
    for i, name in enumerate(FEATURES):
        x, y = [z[i] for z in a], [z[i] for z in b]
        if min(x) > max(y):
            result[name] = 1
        elif max(x) < min(y):
            result[name] = -1
    return result
