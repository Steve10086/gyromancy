package com.astune.gyromancy.symbol.topo;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Continuous stroke-graph comparison used by the unified topology matcher.
 *
 * <p>Every glyph and template is reduced to the same graph form: vertices,
 * edge paths, degree distribution, and per-edge length/turning/orientation
 * descriptors. Similarity is a weighted assignment over edges plus a graph
 * topology term. There is no exact topology gate and no input-size branch.
 */
public final class StrokeGraphMatcher {

    private StrokeGraphMatcher() {}

    public record Edge(double length,
                       double turning,
                       double startAngle,
                       double endAngle,
                       double[] orientation) {}

    public record Graph(List<Edge> edges,
                        Map<Integer, Integer> degrees,
                        int vertices,
                        int components,
                        int faces) {}

    public static Graph of(SkeletonMap map) {
        List<Edge> edges = new ArrayList<>();
        double minX = Double.POSITIVE_INFINITY;
        double minY = Double.POSITIVE_INFINITY;
        double maxX = Double.NEGATIVE_INFINITY;
        double maxY = Double.NEGATIVE_INFINITY;
        for (int i = 0; i < map.vertexX().length; i++) {
            minX = Math.min(minX, map.vertexX()[i]);
            minY = Math.min(minY, map.vertexY()[i]);
            maxX = Math.max(maxX, map.vertexX()[i]);
            maxY = Math.max(maxY, map.vertexY()[i]);
        }
        for (int[] path : map.edgePaths()) {
            if (path == null) continue;
            for (int i = 0; i + 1 < path.length; i += 2) {
                minX = Math.min(minX, path[i]);
                minY = Math.min(minY, path[i + 1]);
                maxX = Math.max(maxX, path[i]);
                maxY = Math.max(maxY, path[i + 1]);
            }
        }
        double scale = Math.max(maxX - minX, maxY - minY);
        if (!(scale > 0.0)) scale = 1.0;
        for (int[] path : map.edgePaths()) {
            if (path == null || path.length < 4) continue;
            double length = 0.0;
            double turning = 0.0;
            int turns = 0;
            double firstAngle = 0.0;
            double lastAngle = 0.0;
            double[] orientation = new double[8];
            boolean first = true;
            for (int i = 1; i < path.length / 2; i++) {
                double x0 = path[(i - 1) * 2];
                double y0 = path[(i - 1) * 2 + 1];
                double x1 = path[i * 2];
                double y1 = path[i * 2 + 1];
                double dx = x1 - x0;
                double dy = y1 - y0;
                double segment = Math.hypot(dx, dy);
                if (segment <= 1.0e-9) continue;
                double angle = Math.atan2(dy, dx);
                if (first) {
                    firstAngle = angle;
                    first = false;
                }
                if (i > 1) {
                    double previous = Math.atan2(y0 - path[(i - 2) * 2 + 1],
                            x0 - path[(i - 2) * 2]);
                    double delta = Math.abs(normalize(angle - previous));
                    turning += delta;
                    turns++;
                }
                lastAngle = angle;
                length += segment;
                int bin = Math.min(7, (int) Math.floor((angle + Math.PI)
                        / (Math.PI * 2.0) * 8.0));
                orientation[bin] += segment;
            }
            if (length <= 1.0e-9) continue;
            normalize(orientation);
            edges.add(new Edge(length / scale,
                    turns == 0 ? 0.0 : Math.min(1.0, turning / (turns * Math.PI)),
                    normalize(firstAngle), normalize(lastAngle), orientation));
        }
        Map<Integer, Integer> degrees = new LinkedHashMap<>();
        for (int[] around : map.rotation()) {
            degrees.merge(Math.min(9, around.length), 1, Integer::sum);
        }
        return new Graph(List.copyOf(edges), Map.copyOf(degrees),
                map.vertexCount(), map.components(), map.faceCount());
    }

    public static double similarity(Graph a, Graph b) {
        if (a == null || b == null) return 0.0;
        double edges = edgeSimilarity(a.edges(), b.edges());
        double topology = topologySimilarity(a, b);
        return clamp01(0.68 * edges + 0.32 * topology);
    }

    private static double edgeSimilarity(List<Edge> a, List<Edge> b) {
        if (a.isEmpty() && b.isEmpty()) return 1.0;
        if (a.isEmpty() || b.isEmpty()) return 0.0;
        int n = Math.max(a.size(), b.size());
        double[][] cost = new double[n][n];
        double dummy = 0.80;
        for (int i = 0; i < n; i++) {
            for (int j = 0; j < n; j++) {
                cost[i][j] = i < a.size() && j < b.size()
                        ? edgeCost(a.get(i), b.get(j)) : dummy;
            }
        }
        int[] assignment = hungarian(cost);
        double total = 0.0;
        for (int i = 0; i < n; i++) total += cost[i][assignment[i]];
        return clamp01(1.0 - total / n);
    }

    private static double edgeCost(Edge a, Edge b) {
        double length = Math.abs(a.length() - b.length())
                / Math.max(0.15, Math.max(a.length(), b.length()));
        double turning = Math.abs(a.turning() - b.turning());
        double start = Math.abs(normalize(a.startAngle() - b.startAngle())) / Math.PI;
        double end = Math.abs(normalize(a.endAngle() - b.endAngle())) / Math.PI;
        double angles = 0.5 * (start + end);
        double orientation = 0.0;
        for (int i = 0; i < a.orientation().length; i++) {
            orientation += Math.abs(a.orientation()[i] - b.orientation()[i]);
        }
        orientation *= 0.5;
        return clamp01(0.35 * length + 0.25 * turning
                + 0.20 * angles + 0.20 * orientation);
    }

    private static double topologySimilarity(Graph a, Graph b) {
        double degrees = histogramSimilarity(a.degrees(), b.degrees());
        double vertices = numeric(a.vertices(), b.vertices());
        double components = numeric(a.components(), b.components());
        double faces = numeric(a.faces(), b.faces());
        return clamp01(0.45 * degrees + 0.20 * vertices
                + 0.15 * components + 0.20 * faces);
    }

    private static double histogramSimilarity(Map<Integer, Integer> a,
                                              Map<Integer, Integer> b) {
        int intersection = 0;
        int union = 0;
        for (Map.Entry<Integer, Integer> entry : a.entrySet()) {
            int other = b.getOrDefault(entry.getKey(), 0);
            intersection += Math.min(entry.getValue(), other);
            union += Math.max(entry.getValue(), other);
        }
        for (Map.Entry<Integer, Integer> entry : b.entrySet()) {
            if (!a.containsKey(entry.getKey())) union += entry.getValue();
        }
        return union == 0 ? 1.0 : (double) intersection / union;
    }

    private static double numeric(int a, int b) {
        if (a == b) return 1.0;
        return 1.0 - (double) Math.abs(a - b) / Math.max(1, Math.max(a, b));
    }

    private static int[] hungarian(double[][] cost) {
        int n = cost.length;
        double[] u = new double[n + 1];
        double[] v = new double[n + 1];
        int[] p = new int[n + 1];
        int[] way = new int[n + 1];
        for (int i = 1; i <= n; i++) {
            p[0] = i;
            int j0 = 0;
            double[] minv = new double[n + 1];
            java.util.Arrays.fill(minv, Double.POSITIVE_INFINITY);
            boolean[] used = new boolean[n + 1];
            do {
                used[j0] = true;
                int i0 = p[j0];
                double delta = Double.POSITIVE_INFINITY;
                int j1 = 0;
                for (int j = 1; j <= n; j++) {
                    if (used[j]) continue;
                    double current = cost[i0 - 1][j - 1] - u[i0] - v[j];
                    if (current < minv[j]) {
                        minv[j] = current;
                        way[j] = j0;
                    }
                    if (minv[j] < delta) {
                        delta = minv[j];
                        j1 = j;
                    }
                }
                for (int j = 0; j <= n; j++) {
                    if (used[j]) {
                        u[p[j]] += delta;
                        v[j] -= delta;
                    } else {
                        minv[j] -= delta;
                    }
                }
                j0 = j1;
            } while (p[j0] != 0);
            do {
                int j1 = way[j0];
                p[j0] = p[j1];
                j0 = j1;
            } while (j0 != 0);
        }
        int[] assignment = new int[n];
        for (int j = 1; j <= n; j++) assignment[p[j] - 1] = j - 1;
        return assignment;
    }

    private static double normalize(double angle) {
        double result = angle;
        while (result < 0.0) result += Math.PI * 2.0;
        while (result >= Math.PI * 2.0) result -= Math.PI * 2.0;
        return result;
    }

    private static void normalize(double[] values) {
        double sum = 0.0;
        for (double value : values) sum += value;
        if (sum <= 0.0) return;
        for (int i = 0; i < values.length; i++) values[i] /= sum;
    }

    private static double clamp01(double value) {
        return Math.max(0.0, Math.min(1.0, value));
    }
}
