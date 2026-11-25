package com.astune.gyromancy.symbol;

import com.astune.gyromancy.util.GeometryPreprocessUtils;
import com.astune.gyromancy.util.GeometryPreprocessUtils.SkelEdge;
import com.astune.gyromancy.util.GeometryPreprocessUtils.SkelNode;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;

/** One locally supported endpoint change for the synthetic topology-gate audit. */
final class SyntheticEndpointVariants {
    private SyntheticEndpointVariants() {}

    static Alternative choose(SyntheticEdgeGraphExportTest.RasterGraph raster,
                              SkeletonMatcher.SkeletonStats primary) {
        if (!raster.reliableFrame() || primary.preEdges().isEmpty()) return null;
        var rawNodes = new ArrayList<>(GeometryPreprocessUtils.extractNodes(raster.skeleton()));
        var rawEdges = new ArrayList<>(GeometryPreprocessUtils.traceEdges(raster.skeleton(), rawNodes));
        GeometryPreprocessUtils.mergeZeroEdges(rawNodes, rawEdges);

        var proposals = new ArrayList<Proposal>();
        inspect(raster, rawNodes, rawEdges, true, proposals);
        inspect(raster, primary.preNodes(), primary.preEdges(), false, proposals);
        proposals.sort(Comparator.comparingDouble(Proposal::confidence).reversed());
        for (var p : proposals) {
            var nodes = new ArrayList<>(p.restore() ? rawNodes : primary.preNodes());
            var edges = new ArrayList<>(p.restore() ? rawEdges : primary.preEdges());
            GeometryPreprocessUtils.pruneShortBranches(nodes, edges, p.restore() ? 2 * raster.scale() : 0,
                    p.restore() ? p.leaf() : -1, p.restore() ? -1 : p.leaf());
            var graph = SkeletonMatcher.statsForTracedGraph(raster.skeleton(), nodes, edges);
            int delta = p.restore() ? 1 : -1;
            int sideChanges = Math.abs(graph.outerOpenLines() - primary.outerOpenLines())
                    + Math.abs(graph.innerOpenLines() - primary.innerOpenLines());
            if (graph.openLines() - primary.openLines() == delta && graph.closedLoops() == primary.closedLoops()
                    && sideChanges <= 1) {
                return new Alternative(p.restore() ? "restore" : "remove", p.witness(), graph);
            }
        }
        return null;
    }

    private static void inspect(SyntheticEdgeGraphExportTest.RasterGraph raster, List<SkelNode> nodes,
                                List<SkelEdge> edges, boolean restore, List<Proposal> output) {
        int[] degree = new int[nodes.size()];
        for (var e : edges) {
            degree[e.from()]++;
            degree[e.to()]++;
        }
        for (int i = 0; i < edges.size(); i++) {
            var e = edges.get(i);
            int leaf;
            if (degree[e.from()] == 1 && degree[e.to()] >= 3 && nodes.get(e.from()).isEndpoint()) leaf = e.from();
            else if (degree[e.to()] == 1 && degree[e.from()] >= 3 && nodes.get(e.to()).isEndpoint()) leaf = e.to();
            else continue;
            if (e.path().size() < 2 || (restore && e.length() >= 2 * raster.scale())) continue;
            var path = e.path();
            double chord = Math.hypot(path.getFirst()[0] - path.getLast()[0],
                    path.getFirst()[1] - path.getLast()[1]) / raster.scale();
            double arc = 0;
            for (int j = 1; j < path.size(); j++) {
                int[] a = path.get(j - 1), b = path.get(j);
                arc += Math.hypot(a[0] - b[0], a[1] - b[1]) / raster.scale();
            }
            if (restore ? chord < .8 : chord > 2.6 || arc > 3.25) continue;
            Witness w = witness(raster, edges, i, leaf, chord);
            if (restore && w.distinctInk() >= 1 && w.inkSupport() >= .78) {
                output.add(new Proposal(true, leaf, .55 + .12 * Math.min(w.distinctInk(), 3)
                        + .08 * w.inkSupport(), w));
            } else if (!restore && w.distinctInk() == 0 && w.maxDistanceFromOtherEdges() <= 1.10) {
                output.add(new Proposal(false, leaf, .85 - .22 * w.maxDistanceFromOtherEdges(), w));
            }
        }
    }

    static Alternative removeUnstableLeaf(SyntheticEdgeGraphExportTest.RasterGraph raster,
                                          SkeletonMatcher.SkeletonStats primary) {
        if (!raster.reliableFrame() || primary.openLines() < 2) return null;
        var potential = new ArrayList<Proposal>();
        var edges = primary.preEdges();
        var nodes = primary.preNodes();
        for (int i = 0; i < edges.size(); i++) {
            var e = edges.get(i);
            boolean from = nodes.get(e.from()).isEndpoint(), to = nodes.get(e.to()).isEndpoint();
            if (from == to || e.path().size() < 2) continue;
            int leaf = from ? e.from() : e.to(), joint = from ? e.to() : e.from();
            if (nodes.get(joint).degree() < 3 || e.length() > 4 * raster.scale()) continue;
            int[] a = e.path().getFirst(), b = e.path().getLast();
            double chord = Math.hypot(a[0] - b[0], a[1] - b[1]) / raster.scale();
            Witness w = witness(raster, edges, i, leaf, chord);
            if (w.distinctInk() <= 1) potential.add(new Proposal(false, leaf, 1 - chord / 4, w));
        }
        if (potential.isEmpty()) return null;
        potential.sort(Comparator.comparingDouble(Proposal::confidence).reversed());
        for (double strength : new double[]{1.25, .80}) {
            var different = SyntheticEdgeGraphExportTest.rasterGraph(raster.raw(), strength);
            if (!different.reliableFrame()) continue;
            var altNodes = new ArrayList<>(GeometryPreprocessUtils.extractNodes(different.skeleton()));
            var altEdges = new ArrayList<>(GeometryPreprocessUtils.traceEdges(different.skeleton(), altNodes));
            GeometryPreprocessUtils.mergeZeroEdges(altNodes, altEdges);
            GeometryPreprocessUtils.pruneShortBranches(altNodes, altEdges, 2 * different.scale());
            var noiseCheck = SkeletonMatcher.statsForTracedGraph(different.skeleton(), altNodes, altEdges);
            if (!singleDeletion(primary, noiseCheck)) continue;
            for (var p : potential) {
                if (!sameRemainingEndpoints(raster, primary, p.leaf(), different, noiseCheck)) continue;
                var keepNodes = new ArrayList<>(nodes);
                var keepEdges = new ArrayList<>(edges);
                GeometryPreprocessUtils.pruneShortBranches(keepNodes, keepEdges, 0, -1, p.leaf());
                var graph = SkeletonMatcher.statsForTracedGraph(raster.skeleton(), keepNodes, keepEdges);
                if (singleDeletion(primary, graph)) return new Alternative("unstable_remove", p.witness(), graph);
            }
        }
        return null;
    }

    private static boolean singleDeletion(SkeletonMatcher.SkeletonStats before, SkeletonMatcher.SkeletonStats after) {
        return before.openLines() - after.openLines() == 1 && before.closedLoops() == after.closedLoops()
                && Math.abs(before.outerOpenLines() - after.outerOpenLines())
                   + Math.abs(before.innerOpenLines() - after.innerOpenLines()) <= 1;
    }

    private static boolean sameRemainingEndpoints(SyntheticEdgeGraphExportTest.RasterGraph primaryFrame,
                                                  SkeletonMatcher.SkeletonStats primary, int deleted,
                                                  SyntheticEdgeGraphExportTest.RasterGraph checkFrame,
                                                  SkeletonMatcher.SkeletonStats check) {
        var before = primary.preNodes().stream().filter(n -> n.isEndpoint() && n.id() != deleted).toList();
        var after = check.preNodes().stream().filter(SkelNode::isEndpoint).toList();
        if (before.size() != after.size()) return false;
        var tip = primary.preNodes().get(deleted);
        for (SkelNode n : after) if (distance(primaryFrame, tip, checkFrame, n) <= .85) return false;
        double[][] costs = new double[before.size()][after.size()];
        for (int i = 0; i < before.size(); i++) {
            for (int j = 0; j < after.size(); j++) costs[i][j] = distance(primaryFrame, before.get(i), checkFrame, after.get(j));
        }
        int[] map = SkeletonMatcher.hungarianAssignment(costs);
        for (int i = 0; i < map.length; i++) if (costs[i][map[i]] > 1.25) return false;
        return true;
    }

    private static double distance(SyntheticEdgeGraphExportTest.RasterGraph a, SkelNode x,
                                   SyntheticEdgeGraphExportTest.RasterGraph b, SkelNode y) {
        return Math.hypot(x.x() + a.x0() - y.x() - b.x0(), x.y() + a.y0() - y.y() - b.y0()) / a.scale();
    }

    private static Witness witness(SyntheticEdgeGraphExportTest.RasterGraph raster, List<SkelEdge> edges,
                                   int branch, int leaf, double chord) {
        var edge = edges.get(branch);
        var points = edge.path();
        boolean reverse = edge.from() == leaf;
        int[][] raw = raster.raw();
        int width = raw[0].length, height = raw.length;
        var distinctive = new HashSet<Integer>();
        int ink = 0, count = 0;
        double maxOther = 0;
        for (int i = points.size() / 2; i < points.size(); i++) {
            int[] cell = points.get(reverse ? points.size() - 1 - i : i);
            double x = (cell[0] + raster.x0() + .5) / raster.scale();
            double y = (cell[1] + raster.y0() + .5) / raster.scale();
            int xx = (int) Math.floor(x), yy = (int) Math.floor(y);
            count++;
            if (xx >= 0 && xx < width && yy >= 0 && yy < height && raw[yy][xx] != 0) ink++;
            double other = nearestOther(raster, edges, branch, x, y);
            maxOther = Math.max(maxOther, other);
            for (int py = Math.max(yy - 1, 0); py < Math.min(yy + 2, height); py++) {
                for (int px = Math.max(xx - 1, 0); px < Math.min(xx + 2, width); px++) {
                    double cx = px + .5, cy = py + .5;
                    if (raw[py][px] == 0 || Math.hypot(cx - x, cy - y) > .68) continue;
                    if (nearestOther(raster, edges, branch, cx, cy) >= 1.05) distinctive.add(py * width + px);
                }
            }
        }
        return new Witness(chord, (double) ink / count, distinctive.size(), maxOther);
    }

    private static double nearestOther(SyntheticEdgeGraphExportTest.RasterGraph raster, List<SkelEdge> edges,
                                       int branch, double x, double y) {
        double min = Double.POSITIVE_INFINITY;
        double sx = x * raster.scale() - raster.x0() - .5;
        double sy = y * raster.scale() - raster.y0() - .5;
        for (int i = 0; i < edges.size(); i++) {
            if (i == branch) continue;
            for (int[] p : edges.get(i).path()) {
                double dx = sx - p[0], dy = sy - p[1];
                min = Math.min(min, dx * dx + dy * dy);
            }
        }
        return Math.sqrt(min) / raster.scale();
    }

    record Witness(double chordPixels, double inkSupport, int distinctInk, double maxDistanceFromOtherEdges) {}
    private record Proposal(boolean restore, int leaf, double confidence, Witness witness) {}
    record Alternative(String kind, Witness witness, SkeletonMatcher.SkeletonStats graph) {}
}
