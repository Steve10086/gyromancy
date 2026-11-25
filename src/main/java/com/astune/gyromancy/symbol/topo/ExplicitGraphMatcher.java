package com.astune.gyromancy.symbol.topo;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Connectivity-constrained graph comparison for the topology research path.
 *
 * <p>Nodes are matched first. An edge may only be compared when both of its
 * endpoints have a node correspondence. This avoids the independent edge
 * assignment used by the earlier stroke-graph experiment.
 */
public final class ExplicitGraphMatcher {

    private static final int RESAMPLE = 10;
    private static final int ANGLE_BINS = 8;

    private ExplicitGraphMatcher() {}

    public record Node(double x, double y, int degree, int type,
                       double[] angleGaps, double radius) {}

    public record Edge(int from, int to, double length, double[] points) {}

    public record Graph(List<Node> nodes, List<Edge> edges) {}

    public static Graph of(SkeletonMap map) {
        int[] vx = map.vertexX();
        int[] vy = map.vertexY();
        if (vx.length == 0) return new Graph(List.of(), List.of());
        double minX = Double.POSITIVE_INFINITY;
        double minY = Double.POSITIVE_INFINITY;
        double maxX = Double.NEGATIVE_INFINITY;
        double maxY = Double.NEGATIVE_INFINITY;
        for (int i = 0; i < vx.length; i++) {
            minX = Math.min(minX, vx[i]); minY = Math.min(minY, vy[i]);
            maxX = Math.max(maxX, vx[i]); maxY = Math.max(maxY, vy[i]);
        }
        for (int[] path : map.edgePaths()) {
            if (path == null) continue;
            for (int i = 0; i + 1 < path.length; i += 2) {
                minX = Math.min(minX, path[i]); minY = Math.min(minY, path[i + 1]);
                maxX = Math.max(maxX, path[i]); maxY = Math.max(maxY, path[i + 1]);
            }
        }
        double scale = Math.max(1.0, Math.max(maxX - minX, maxY - minY));
        double cx = (minX + maxX) * 0.5;
        double cy = (minY + maxY) * 0.5;
        List<Node> nodes = new ArrayList<>();
        for (int i = 0; i < vx.length; i++) {
            double[] gaps = new double[ANGLE_BINS];
            List<Double> angles = new ArrayList<>();
            int[] around = map.rotation()[i];
            for (int dart : around) {
                int target = map.dartTarget()[dart];
                if (target < 0 || target >= vx.length) continue;
                double angle = Math.atan2(vy[target] - vy[i], vx[target] - vx[i]);
                angles.add(angle);
            }
            angles.sort(Double::compare);
            for (int k = 0; k < angles.size(); k++) {
                double next = k + 1 < angles.size()
                        ? angles.get(k + 1) : angles.get(0) + Math.PI * 2.0;
                double gap = next - angles.get(k);
                if (gap < 0) gap += Math.PI * 2.0;
                gaps[Math.min(ANGLE_BINS - 1,
                        (int) Math.floor(gap / (Math.PI * 2.0) * ANGLE_BINS))] += 1.0;
            }
            normalize(gaps);
            double x = (vx[i] - cx) / scale;
            double y = (vy[i] - cy) / scale;
            nodes.add(new Node(x, y, around.length,
                    around.length == 1 ? 0 : around.length >= 3 ? 2 : 1,
                    gaps, Math.hypot(x, y)));
        }
        List<Edge> edges = new ArrayList<>();
        for (int edge = 0; edge < map.edgeCount(); edge++) {
            int[] path = map.edgePaths().get(edge);
            if (path == null || path.length < 4) continue;
            int from = map.dartOrigin()[edge * 2];
            int to = map.dartTarget()[edge * 2];
            double length = 0.0;
            List<double[]> points = new ArrayList<>();
            for (int i = 0; i + 1 < path.length; i += 2) {
                double x = (path[i] - cx) / scale;
                double y = (path[i + 1] - cy) / scale;
                if (!points.isEmpty()) {
                    double[] p = points.get(points.size() - 1);
                    length += Math.hypot(x - p[0], y - p[1]);
                } else {
                    length = 0.0;
                }
                points.add(new double[]{x, y});
            }
            if (points.size() < 2) continue;
            edges.add(new Edge(from, to, length, resample(points, RESAMPLE)));
        }
        return new Graph(List.copyOf(nodes), List.copyOf(edges));
    }

    public static double similarity(Graph template, Graph input) {
        if (template == null || input == null) return 0.0;
        if (template.nodes().isEmpty() || input.nodes().isEmpty()) return 0.0;
        int n = template.nodes().size();
        int m = input.nodes().size();
        int size = Math.max(n, m);
        double[][] cost = new double[size][size];
        for (int i = 0; i < size; i++) {
            for (int j = 0; j < size; j++) {
                cost[i][j] = i < n && j < m
                        ? nodeCost(template.nodes().get(i), input.nodes().get(j))
                        : 0.72;
            }
        }
        int[] assignment = hungarian(cost);
        int[] templateToInput = new int[n];
        Arrays.fill(templateToInput, -1);
        double nodeTotal = 0.0;
        for (int i = 0; i < n; i++) {
            int j = assignment[i];
            if (j < m) {
                templateToInput[i] = j;
                nodeTotal += cost[i][j];
            } else {
                nodeTotal += 0.72;
            }
        }
        double nodeScore = clamp01(1.0 - nodeTotal / Math.max(1, n));

        Map<Long, List<Edge>> inputEdges = edgeMap(input);
        double edgeTotal = 0.0;
        int edgeCount = 0;
        boolean[] inputUsed = new boolean[input.edges().size()];
        for (Edge edge : template.edges()) {
            int from = templateToInput[edge.from()];
            int to = templateToInput[edge.to()];
            double best = 0.72;
            if (from >= 0 && to >= 0) {
                long key = edgeKey(from, to);
                List<Edge> candidates = inputEdges.get(key);
                if (candidates != null) {
                    for (Edge other : candidates) {
                        int index = input.edges().indexOf(other);
                        if (index >= 0) inputUsed[index] = true;
                        best = Math.min(best, edgeCost(edge, other));
                    }
                }
            }
            edgeTotal += best;
            edgeCount++;
        }
        for (int i = 0; i < inputUsed.length; i++) {
            if (!inputUsed[i]) {
                edgeTotal += 0.72;
                edgeCount++;
            }
        }
        double edgeScore = clamp01(1.0 - edgeTotal / Math.max(1, edgeCount));
        return clamp01(0.55 * nodeScore + 0.45 * edgeScore);
    }

    private static double nodeCost(Node a, Node b) {
        double degree = Math.abs(a.degree() - b.degree()) / Math.max(1, Math.max(a.degree(), b.degree()));
        double type = a.type() == b.type() ? 0.0 : 0.35;
        double angles = 0.5 * histogramL1(a.angleGaps(), b.angleGaps());
        double radius = Math.abs(a.radius() - b.radius());
        return clamp01(0.35 * degree + 0.25 * type + 0.25 * angles + 0.15 * radius);
    }

    private static double edgeCost(Edge a, Edge b) {
        double length = Math.abs(a.length() - b.length())
                / Math.max(0.15, Math.max(a.length(), b.length()));
        double direct = pathDistance(a.points(), b.points());
        double reverse = pathDistance(a.points(), reverse(b.points()));
        return clamp01(0.45 * length + 0.55 * Math.min(direct, reverse));
    }

    private static double pathDistance(double[] a, double[] b) {
        int n = Math.min(a.length, b.length) / 2;
        double sum = 0.0;
        for (int i = 0; i < n; i++) {
            double dx = a[i * 2] - b[i * 2];
            double dy = a[i * 2 + 1] - b[i * 2 + 1];
            sum += Math.hypot(dx, dy);
        }
        return n == 0 ? 1.0 : Math.min(1.0, sum / n);
    }

    private static double[] reverse(double[] points) {
        double[] result = new double[points.length];
        int n = points.length / 2;
        for (int i = 0; i < n; i++) {
            result[i * 2] = points[(n - 1 - i) * 2];
            result[i * 2 + 1] = points[(n - 1 - i) * 2 + 1];
        }
        return result;
    }

    private static double[] resample(List<double[]> points, int count) {
        double[] cumulative = new double[points.size()];
        for (int i = 1; i < points.size(); i++) {
            double[] a = points.get(i - 1);
            double[] b = points.get(i);
            cumulative[i] = cumulative[i - 1] + Math.hypot(b[0] - a[0], b[1] - a[1]);
        }
        double total = cumulative[cumulative.length - 1];
        double[] result = new double[count * 2];
        if (!(total > 1.0e-9)) {
            for (int i = 0; i < count; i++) {
                double[] p = points.get(0);
                result[i * 2] = p[0]; result[i * 2 + 1] = p[1];
            }
            return result;
        }
        int cursor = 1;
        for (int i = 0; i < count; i++) {
            double target = total * i / Math.max(1, count - 1);
            while (cursor < cumulative.length - 1 && cumulative[cursor] < target) cursor++;
            double[] a = points.get(cursor - 1);
            double[] b = points.get(cursor);
            double span = cumulative[cursor] - cumulative[cursor - 1];
            double t = span <= 1.0e-9 ? 0.0 : (target - cumulative[cursor - 1]) / span;
            result[i * 2] = a[0] + (b[0] - a[0]) * t;
            result[i * 2 + 1] = a[1] + (b[1] - a[1]) * t;
        }
        return result;
    }

    private static Map<Long, List<Edge>> edgeMap(Graph graph) {
        Map<Long, List<Edge>> result = new LinkedHashMap<>();
        for (Edge edge : graph.edges()) {
            result.computeIfAbsent(edgeKey(edge.from(), edge.to()),
                    ignored -> new ArrayList<>()).add(edge);
        }
        return result;
    }

    private static long edgeKey(int a, int b) {
        int low = Math.min(a, b);
        int high = Math.max(a, b);
        return (((long) low) << 32) ^ (high & 0xFFFF_FFFFL);
    }

    private static double histogramL1(double[] a, double[] b) {
        double sum = 0.0;
        for (int i = 0; i < Math.min(a.length, b.length); i++) {
            sum += Math.abs(a[i] - b[i]);
        }
        return Math.min(1.0, sum);
    }

    private static void normalize(double[] values) {
        double sum = 0.0;
        for (double value : values) sum += value;
        if (sum <= 0.0) return;
        for (int i = 0; i < values.length; i++) values[i] /= sum;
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
            Arrays.fill(minv, Double.POSITIVE_INFINITY);
            boolean[] used = new boolean[n + 1];
            do {
                used[j0] = true;
                int i0 = p[j0];
                double delta = Double.POSITIVE_INFINITY;
                int j1 = 0;
                for (int j = 1; j <= n; j++) {
                    if (used[j]) continue;
                    double current = cost[i0 - 1][j - 1] - u[i0] - v[j];
                    if (current < minv[j]) { minv[j] = current; way[j] = j0; }
                    if (minv[j] < delta) { delta = minv[j]; j1 = j; }
                }
                for (int j = 0; j <= n; j++) {
                    if (used[j]) { u[p[j]] += delta; v[j] -= delta; }
                    else minv[j] -= delta;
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

    private static double clamp01(double value) {
        return Math.max(0.0, Math.min(1.0, value));
    }
}
