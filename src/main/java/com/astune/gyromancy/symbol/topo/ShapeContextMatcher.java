package com.astune.gyromancy.symbol.topo;

import java.util.ArrayList;
import java.util.List;

/**
 * One-shot point-set descriptor for the topology matcher.
 *
 * <p>The points are the actual skeleton paths, normalized to a shared scale.
 * Each point owns a log-polar histogram of the other points, so the descriptor
 * carries local stroke structure as well as global layout. Templates and
 * inputs use the same representation.
 */
public final class ShapeContextMatcher {

    private static final int MAX_POINTS = 48;
    private static final int RADIUS_BINS = 5;
    private static final int ANGLE_BINS = 12;
    private static final double MAX_RADIUS = 1.35;

    private ShapeContextMatcher() {}

    public record Representation(double[][] points, double[][] contexts) {}

    public static Representation of(int[][] image) {
        return of(SkeletonMap.extractMatching(image), image);
    }

    public static Representation of(SkeletonMap map) {
        return of(map, null);
    }

    private static Representation of(SkeletonMap map, int[][] image) {
        List<double[]> raw = new ArrayList<>();
        for (int[] path : map.edgePaths()) {
            if (path == null) continue;
            for (int i = 0; i + 1 < path.length; i += 2) {
                raw.add(new double[]{path[i], path[i + 1]});
            }
        }
        int[] vx = map.vertexX();
        int[] vy = map.vertexY();
        for (int i = 0; i < vx.length; i++) raw.add(new double[]{vx[i], vy[i]});
        if (raw.isEmpty() && image != null) {
            for (int y = 0; y < image.length; y++) {
                for (int x = 0; x < image[y].length; x++) {
                    if (image[y][x] != 0) raw.add(new double[]{x, y});
                }
            }
        }
        if (raw.size() < 2) return new Representation(new double[0][], new double[0][]);

        double minX = Double.POSITIVE_INFINITY;
        double minY = Double.POSITIVE_INFINITY;
        double maxX = Double.NEGATIVE_INFINITY;
        double maxY = Double.NEGATIVE_INFINITY;
        for (double[] point : raw) {
            minX = Math.min(minX, point[0]);
            minY = Math.min(minY, point[1]);
            maxX = Math.max(maxX, point[0]);
            maxY = Math.max(maxY, point[1]);
        }
        double scale = Math.max(maxX - minX, maxY - minY);
        if (!(scale > 0.0)) return new Representation(new double[0][], new double[0][]);
        int count = Math.min(MAX_POINTS, raw.size());
        double[][] points = new double[count][2];
        for (int i = 0; i < count; i++) {
            int source = Math.min(raw.size() - 1,
                    (int) Math.round((double) i * (raw.size() - 1) / Math.max(1, count - 1)));
            double[] point = raw.get(source);
            points[i][0] = (point[0] - minX) / scale;
            points[i][1] = (point[1] - minY) / scale;
        }

        double[][] contexts = new double[count][RADIUS_BINS * ANGLE_BINS];
        for (int i = 0; i < count; i++) {
            for (int j = 0; j < count; j++) {
                if (i == j) continue;
                double dx = points[j][0] - points[i][0];
                double dy = points[j][1] - points[i][1];
                double radius = Math.hypot(dx, dy);
                if (radius <= 1.0e-9) continue;
                int radiusBin = Math.min(RADIUS_BINS - 1,
                        (int) Math.floor(radius / MAX_RADIUS * RADIUS_BINS));
                double angle = Math.atan2(dy, dx) + Math.PI;
                int angleBin = Math.min(ANGLE_BINS - 1,
                        (int) Math.floor(angle / (Math.PI * 2.0) * ANGLE_BINS));
                contexts[i][radiusBin * ANGLE_BINS + angleBin] += 1.0;
            }
            normalize(contexts[i]);
        }
        return new Representation(points, contexts);
    }

    public static double similarity(Representation a, Representation b) {
        if (a == null || b == null
                || a.points().length == 0 || b.points().length == 0) return 0.0;
        double forward = directedCost(a, b);
        double backward = directedCost(b, a);
        return clamp01(1.0 - 0.5 * (forward + backward));
    }

    private static double directedCost(Representation from, Representation to) {
        double total = 0.0;
        for (double[] context : from.contexts()) {
            double best = 1.0;
            for (double[] candidate : to.contexts()) {
                double l1 = 0.0;
                for (int i = 0; i < context.length; i++) {
                    l1 += Math.abs(context[i] - candidate[i]);
                }
                best = Math.min(best, l1 * 0.5);
            }
            total += best;
        }
        return total / from.contexts().length;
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
