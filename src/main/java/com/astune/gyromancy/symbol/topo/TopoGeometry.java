package com.astune.gyromancy.symbol.topo;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/**
 * Coarse, rotation-invariant geometry sampled from a planar map.
 *
 * <p>Topology alone cannot distinguish visually different drawings with the
 * same graph. This descriptor adds only continuous quantities that are stable
 * under drawing distortion: radial/angular ink distribution, relative branch
 * length distribution, and sharp-turn density. It is a veto/tie-breaker for
 * topologically similar candidates, not a second independent classifier.
 */
public final class TopoGeometry {

    private static final int RADIAL_BINS = 8;
    private static final int ANGULAR_BINS = 12;
    private static final int LENGTH_BINS = 6;
    private static final int TURN_BINS = 3;
    private static final int BRANCH_BINS = 12;
    private static final int ENDPOINT_BINS = 12;
    private static final int ORIENTATION_BINS = 8;

    private final double[] radialHistogram;
    private final double[] angularHistogram;
    private final double[] polarHistogram;
    private final double[] lengthHistogram;
    private final double[] turnHistogram;
    private final double[] branchAngleHistogram;
    private final double[] endpointAngleHistogram;
    private final double[] orientationHistogram;
    private final double radiusVariance;
    private final double lengthCoefficientOfVariation;
    private final double turnDensity;

    private TopoGeometry(double[] radialHistogram,
                         double[] angularHistogram,
                         double[] polarHistogram,
                         double[] lengthHistogram,
                         double[] turnHistogram,
                         double[] branchAngleHistogram,
                         double[] endpointAngleHistogram,
                         double[] orientationHistogram,
                         double radiusVariance,
                         double lengthCoefficientOfVariation,
                         double turnDensity) {
        this.radialHistogram = radialHistogram;
        this.angularHistogram = angularHistogram;
        this.polarHistogram = polarHistogram;
        this.lengthHistogram = lengthHistogram;
        this.turnHistogram = turnHistogram;
        this.branchAngleHistogram = branchAngleHistogram;
        this.endpointAngleHistogram = endpointAngleHistogram;
        this.orientationHistogram = orientationHistogram;
        this.radiusVariance = radiusVariance;
        this.lengthCoefficientOfVariation = lengthCoefficientOfVariation;
        this.turnDensity = turnDensity;
    }

    public static TopoGeometry of(PlanarMap map) {
        return of(map, null);
    }

    public static TopoGeometry of(PlanarMap map, int[][] raster) {
        if (map == null) return null;
        int[] vertexX = map.vertexX();
        int[] vertexY = map.vertexY();
        if (vertexX == null || vertexY == null || vertexX.length == 0) return null;

        List<int[]> paths = map.edgePaths();
        List<double[]> points = new ArrayList<>();
        if (raster != null) {
            for (int y = 0; y < raster.length; y++) {
                for (int x = 0; x < raster[y].length; x++) {
                    if (raster[y][x] != 0) points.add(new double[]{x, y});
                }
            }
        } else if (paths != null && !paths.isEmpty()) {
            // A skeleton graph is mostly edge pixels; using only its few
            // vertices throws away the actual stroke shape. Sample the edge
            // paths so radial/angular/polar descriptors see the drawing.
            for (int[] path : paths) {
                if (path == null) continue;
                for (int i = 0; i + 1 < path.length; i += 2) {
                    points.add(new double[]{path[i], path[i + 1]});
                }
            }
        }
        if (points.size() < 2) {
            for (int i = 0; i < vertexX.length; i++) {
                points.add(new double[]{vertexX[i], vertexY[i]});
            }
        }
        if (points.size() < 2) return null;

        double sumX = 0.0;
        double sumY = 0.0;
        for (double[] point : points) {
            sumX += point[0];
            sumY += point[1];
        }
        double centerX = sumX / points.size();
        double centerY = sumY / points.size();

        double maxRadius = 0.0;
        double[] radii = new double[points.size()];
        int[] angles = new int[points.size()];
        for (int i = 0; i < points.size(); i++) {
            double[] point = points.get(i);
            double dx = point[0] - centerX;
            double dy = point[1] - centerY;
            radii[i] = Math.hypot(dx, dy);
            if (radii[i] > maxRadius) maxRadius = radii[i];
            double angle = Math.atan2(dy, dx) + Math.PI;
            angles[i] = ((int) Math.floor(angle / (Math.PI * 2.0) * ANGULAR_BINS))
                    % ANGULAR_BINS;
        }
        if (maxRadius <= 0.0) return null;

        double[] radial = new double[RADIAL_BINS];
        double[] angular = new double[ANGULAR_BINS];
        double radiusSum = 0.0;
        double radiusSquaredSum = 0.0;
        for (int i = 0; i < points.size(); i++) {
            int radialBin = Math.min(RADIAL_BINS - 1,
                    (int) Math.floor(radii[i] / maxRadius * RADIAL_BINS));
            radial[radialBin] += 1.0;
            angular[angles[i]] += 1.0;
            radiusSum += radii[i];
            radiusSquaredSum += radii[i] * radii[i];
        }
        normalize(radial);
        normalize(angular);
        double[] polar = new double[RADIAL_BINS * ANGULAR_BINS];
        for (int i = 0; i < points.size(); i++) {
            int radialBin = Math.min(RADIAL_BINS - 1,
                    (int) Math.floor(radii[i] / maxRadius * RADIAL_BINS));
            polar[radialBin * ANGULAR_BINS + angles[i]] += 1.0;
        }
        normalize(polar);
        double meanRadius = radiusSum / points.size();
        double radiusVariance = meanRadius <= 0.0
                ? 0.0
                : Math.max(0.0, radiusSquaredSum / points.size() - meanRadius * meanRadius)
                  / (maxRadius * maxRadius);

        double[] lengths = new double[map.edgeCount()];
        double lengthSum = 0.0;
        double lengthSquaredSum = 0.0;
        double[] turnBins = new double[TURN_BINS];
        int turnCount = 0;
        int segmentCount = 0;

        if (paths != null) {
            for (int edge = 0; edge < paths.size() && edge < lengths.length; edge++) {
                double length = pathLength(paths.get(edge), vertexX, vertexY,
                        map.dartOrigin(), map.dartTarget(), edge);
                lengths[edge] = length;
                lengthSum += length;
                lengthSquaredSum += length * length;

                int[] path = paths.get(edge);
                if (path == null || path.length < 6) continue;
                int pointsInPath = path.length / 2;
                segmentCount += Math.max(1, pointsInPath - 1);
                for (int i = 1; i + 1 < pointsInPath; i++) {
                    int x0 = path[(i - 1) * 2];
                    int y0 = path[(i - 1) * 2 + 1];
                    int x1 = path[i * 2];
                    int y1 = path[i * 2 + 1];
                    int x2 = path[(i + 1) * 2];
                    int y2 = path[(i + 1) * 2 + 1];
                    int ax = x1 - x0;
                    int ay = y1 - y0;
                    int bx = x2 - x1;
                    int by = y2 - y1;
                    if ((ax == 0 && ay == 0) || (bx == 0 && by == 0)) continue;
                    double dot = ax * bx + ay * by;
                    double cross = ax * by - ay * bx;
                    double turn = Math.toDegrees(Math.abs(Math.atan2(cross, dot)));
                    if (turn >= 30.0) {
                        turnCount++;
                        int bin = turn < 60.0 ? 0 : turn < 90.0 ? 1 : 2;
                        turnBins[bin] += 1.0;
                    }
                }
            }
        }

        double meanLength = lengths.length == 0 ? 0.0 : lengthSum / lengths.length;
        double lengthCv = meanLength <= 0.0
                ? 0.0
                : Math.sqrt(Math.max(0.0,
                        lengthSquaredSum / lengths.length - meanLength * meanLength))
                  / meanLength;

        double[] lengthHistogram = new double[LENGTH_BINS];
        if (lengths.length > 0) {
            for (double length : lengths) {
                double relative = meanLength <= 0.0 ? 1.0 : length / meanLength;
                int bin = lengthBucket(relative);
                lengthHistogram[bin] += 1.0;
            }
            normalize(lengthHistogram);
        }
        normalize(turnBins);
        double turnDensity = segmentCount == 0
                ? 0.0
                : Math.min(1.0, (double) turnCount / segmentCount);

        double[] orientationHistogram = orientationHistogram(paths);
        double[] branchHistogram = branchAngleHistogram(map, vertexX, vertexY);
        double[] endpointHistogram = endpointAngleHistogram(map, vertexX, vertexY,
                centerX, centerY);

        return new TopoGeometry(radial, angular, polar, lengthHistogram, turnBins,
                branchHistogram, endpointHistogram, orientationHistogram,
                radiusVariance, lengthCv, turnDensity);
    }

    public double similarity(TopoGeometry other) {
        if (other == null) return 0.0;
        double radial = histogramSimilarity(radialHistogram, other.radialHistogram);
        double angular = cyclicHistogramSimilarity(angularHistogram, other.angularHistogram);
        double polar = cyclicPolarSimilarity(polarHistogram, other.polarHistogram);
        double length = histogramSimilarity(lengthHistogram, other.lengthHistogram);
        double turns = histogramSimilarity(turnHistogram, other.turnHistogram);
        double branches = histogramSimilarity(branchAngleHistogram,
                other.branchAngleHistogram);
        double orientations = orientationSimilarity(orientationHistogram,
                other.orientationHistogram);
        double endpoints = cyclicHistogramSimilarity(endpointAngleHistogram,
                other.endpointAngleHistogram);
        double radius = 1.0 - Math.min(1.0,
                Math.abs(radiusVariance - other.radiusVariance));
        double lengthCv = 1.0 - Math.min(1.0,
                Math.abs(lengthCoefficientOfVariation - other.lengthCoefficientOfVariation));
        double density = 1.0 - Math.min(1.0, Math.abs(turnDensity - other.turnDensity));
        return clamp01(0.12 * radial
                + 0.13 * angular
                + 0.13 * polar
                + 0.09 * length
                + 0.09 * turns
                + 0.09 * branches
                + 0.06 * endpoints
                + 0.04 * radius
                + 0.03 * lengthCv
                + 0.03 * density
                + 0.19 * orientations);
    }

    public String summary() {
        return String.format(java.util.Locale.ROOT,
                "rv=%.2f cv=%.2f td=%.2f", radiusVariance,
                lengthCoefficientOfVariation, turnDensity);
    }

    private static double[] orientationHistogram(List<int[]> paths) {
        double[] histogram = new double[ORIENTATION_BINS];
        if (paths == null) return histogram;
        for (int[] path : paths) {
            if (path == null) continue;
            for (int i = 1; i < path.length / 2; i++) {
                int dx = path[i * 2] - path[(i - 1) * 2];
                int dy = path[i * 2 + 1] - path[(i - 1) * 2 + 1];
                if (dx == 0 && dy == 0) continue;
                double angle = Math.atan2(dy, dx) + Math.PI;
                int bin = Math.min(ORIENTATION_BINS - 1,
                        (int) Math.floor(angle / (Math.PI * 2.0) * ORIENTATION_BINS));
                histogram[bin] += Math.hypot(dx, dy);
            }
        }
        normalize(histogram);
        return histogram;
    }

    private static double orientationSimilarity(double[] a, double[] b) {
        if (a.length == 0 || a.length != b.length) return 0.0;
        double best = 0.0;
        for (int shift = 0; shift < a.length; shift += 2) {
            double intersection = 0.0;
            for (int i = 0; i < a.length; i++) {
                intersection += Math.min(a[i], b[(i + shift) % a.length]);
            }
            if (intersection > best) best = intersection;
        }
        return clamp01(best);
    }

    private static double[] branchAngleHistogram(PlanarMap map,
                                                  int[] vertexX,
                                                  int[] vertexY) {
        double[] histogram = new double[BRANCH_BINS];
        int[][] rotation = map.rotation();
        int[] origins = map.dartOrigin();
        int[] targets = map.dartTarget();
        List<int[]> paths = map.edgePaths();
        for (int vertex = 0; vertex < rotation.length; vertex++) {
            int[] darts = rotation[vertex];
            if (darts.length < 2) continue;
            double[] directions = new double[darts.length];
            int directionCount = 0;
            for (int dart : darts) {
                double direction = branchDirection(map, dart, vertex,
                        origins, targets, paths, vertexX, vertexY);
                if (!Double.isNaN(direction)) {
                    directions[directionCount++] = direction;
                }
            }
            if (directionCount < 2) continue;
            Arrays.sort(directions, 0, directionCount);
            for (int i = 0; i < directionCount; i++) {
                double next = i + 1 < directionCount
                        ? directions[i + 1] : directions[0] + Math.PI * 2.0;
                double gap = next - directions[i];
                if (gap < 0.0) gap += Math.PI * 2.0;
                int bin = Math.min(BRANCH_BINS - 1,
                        (int) Math.floor(gap / Math.PI * BRANCH_BINS));
                histogram[bin] += 1.0;
            }
        }
        normalize(histogram);
        return histogram;
    }

    private static double branchDirection(PlanarMap map,
                                          int dart,
                                          int vertex,
                                          int[] origins,
                                          int[] targets,
                                          List<int[]> paths,
                                          int[] vertexX,
                                          int[] vertexY) {
        int target = targets[dart];
        double vx = vertexX[vertex];
        double vy = vertexY[vertex];
        if (target >= 0 && target < vertexX.length
                && (vertexX[target] != vx || vertexY[target] != vy)) {
            return Math.atan2(vertexY[target] - vy, vertexX[target] - vx);
        }
        int edge = dart / 2;
        if (paths != null && edge >= 0 && edge < paths.size()) {
            int[] path = paths.get(edge);
            if (path != null) {
                for (int i = 0; i + 1 < path.length; i += 2) {
                    if (path[i] != vx || path[i + 1] != vy) {
                        return Math.atan2(path[i + 1] - vy, path[i] - vx);
                    }
                }
            }
        }
        return Double.NaN;
    }

    private static double[] endpointAngleHistogram(PlanarMap map,
                                                    int[] vertexX,
                                                    int[] vertexY,
                                                    double centerX,
                                                    double centerY) {
        double[] histogram = new double[ENDPOINT_BINS];
        int[][] rotation = map.rotation();
        for (int vertex = 0; vertex < rotation.length; vertex++) {
            if (rotation[vertex].length != 1) continue;
            double angle = Math.atan2(vertexY[vertex] - centerY,
                    vertexX[vertex] - centerX) + Math.PI;
            int bin = Math.min(ENDPOINT_BINS - 1,
                    (int) Math.floor(angle / (Math.PI * 2.0) * ENDPOINT_BINS));
            histogram[bin] += 1.0;
        }
        normalize(histogram);
        return histogram;
    }
    private static double pathLength(int[] path,
                                     int[] vertexX,
                                     int[] vertexY,
                                     int[] dartOrigin,
                                     int[] dartTarget,
                                     int edge) {
        if (path != null && path.length >= 4) {
            double length = 0.0;
            for (int i = 1; i < path.length / 2; i++) {
                length += Math.hypot(path[i * 2] - path[(i - 1) * 2],
                        path[i * 2 + 1] - path[(i - 1) * 2 + 1]);
            }
            return length;
        }
        int a = edge * 2;
        int b = a + 1;
        if (a >= dartOrigin.length || b >= dartTarget.length) return 0.0;
        int from = dartOrigin[a];
        int to = dartTarget[a];
        if (from < 0 || to < 0 || from >= vertexX.length || to >= vertexX.length) return 0.0;
        return Math.hypot(vertexX[to] - vertexX[from], vertexY[to] - vertexY[from]);
    }

    private static int lengthBucket(double relative) {
        if (relative < 0.50) return 0;
        if (relative < 0.75) return 1;
        if (relative < 1.00) return 2;
        if (relative < 1.50) return 3;
        if (relative < 2.00) return 4;
        return LENGTH_BINS - 1;
    }

    private static void normalize(double[] values) {
        double sum = 0.0;
        for (double value : values) sum += value;
        if (sum <= 0.0) return;
        for (int i = 0; i < values.length; i++) values[i] /= sum;
    }

    private static double histogramSimilarity(double[] a, double[] b) {
        double sumA = 0.0;
        double sumB = 0.0;
        double intersection = 0.0;
        for (int i = 0; i < Math.min(a.length, b.length); i++) {
            sumA += a[i];
            sumB += b[i];
            intersection += Math.min(a[i], b[i]);
        }
        if (sumA == 0.0 && sumB == 0.0) return 1.0;
        if (sumA == 0.0 || sumB == 0.0) return 0.0;
        return clamp01(intersection);
    }

    private static double cyclicPolarSimilarity(double[] a, double[] b) {
        if (a.length != b.length || a.length == 0) return 0.0;
        double best = 0.0;
        for (int shift = 0; shift < ANGULAR_BINS; shift++) {
            double intersection = 0.0;
            for (int radial = 0; radial < RADIAL_BINS; radial++) {
                for (int angle = 0; angle < ANGULAR_BINS; angle++) {
                    int aIndex = radial * ANGULAR_BINS + angle;
                    int bIndex = radial * ANGULAR_BINS
                            + (angle + shift) % ANGULAR_BINS;
                    intersection += Math.min(a[aIndex], b[bIndex]);
                }
            }
            if (intersection > best) best = intersection;
        }
        return clamp01(best);
    }
    private static double cyclicHistogramSimilarity(double[] a, double[] b) {
        if (a.length == 0 || a.length != b.length) return 0.0;
        double best = 0.0;
        for (int shift = 0; shift < a.length; shift++) {
            double intersection = 0.0;
            for (int i = 0; i < a.length; i++) {
                intersection += Math.min(a[i], b[(i + shift) % a.length]);
            }
            if (intersection > best) best = intersection;
        }
        return clamp01(best);
    }

    private static double clamp01(double value) {
        return Math.max(0.0, Math.min(1.0, value));
    }
}
