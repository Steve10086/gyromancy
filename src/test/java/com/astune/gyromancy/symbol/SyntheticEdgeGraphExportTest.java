package com.astune.gyromancy.symbol;

import com.astune.gyromancy.util.GeometryPreprocessUtils;
import com.astune.gyromancy.util.GeometryUtils;
import com.google.gson.Gson;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;

import javax.imageio.ImageIO;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.lang.reflect.Method;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ForkJoinPool;

/** Exports the existing matcher’s input graphs and edge costs for a synthetic experiment. */
class SyntheticEdgeGraphExportTest {
    private static final int SAMPLES = 33;
    private static final Method COMPARE = compareMethod();

    @Test
    @EnabledIfEnvironmentVariable(named = "GYROMANCY_SYNTHETIC_EDGE_REQUESTS", matches = ".+")
    void exportSyntheticGraphs() throws Exception {
        Path input = Path.of(System.getenv("GYROMANCY_SYNTHETIC_EDGE_REQUESTS"));
        Path output = input.resolveSibling("GRAPH_ROWS.jsonl");
        var requests = Files.readAllLines(input);
        var templates = new ConcurrentHashMap<Path, Extracted>();
        var gson = new Gson();
        try (var workers = new ForkJoinPool(8)) {
            var rows = workers.submit(() -> requests.parallelStream().map(line -> {
                String[] fields = line.split("\t", -1);
                var template = templates.computeIfAbsent(Path.of(fields[1]), SyntheticEdgeGraphExportTest::extract);
                var query = extract(Path.of(fields[2]));
                return gson.toJson(compare(Integer.parseInt(fields[0]), template, query));
            }).toList()).get();
            Files.write(output, rows);
        }
        System.out.println("SYNTHETIC_EDGE_GRAPHS=" + requests.size());
    }

    private static Method compareMethod() {
        try {
            Method method = SkeletonMatcher.class.getDeclaredMethod("compareEdgeChains",
                    SkeletonMatcher.SkeletonStats.class, SkeletonMatcher.SkeletonStats.class, int.class, int.class);
            method.setAccessible(true);
            return method;
        } catch (ReflectiveOperationException error) {
            throw new ExceptionInInitializerError(error);
        }
    }

    static Extracted extract(Path path) {
        RasterGraph raster = rasterGraph(path);
        var stats = SkeletonMatcher.computeStats(raster.raw());
        return new Extracted(stats, exportGraph(stats, raster));
    }

    static Graph exportGraph(SkeletonMatcher.SkeletonStats stats, RasterGraph raster) {
        int[][] raw = raster.raw();
        var edges = new Edge[stats.preEdges().size()];
        for (int i = 0; i < edges.length; i++) {
            var edge = stats.preEdges().get(i);
            edges[i] = new Edge(edge.from(), edge.to(), resample(edge.path(), raster.x0(), raster.y0(), raster.scale()));
        }
        return new Graph(raw[0].length, raw.length, raster.reliableFrame(), edges);
    }

    static RasterGraph rasterGraph(Path path) {
        return rasterGraph(readMask(path), 1.0);
    }

    static int[][] readMask(Path path) {
        try {
            var image = ImageIO.read(path.toFile());
            int w = image.getWidth(), h = image.getHeight();
            int[][] mask = new int[h][w];
            for (int y = 0; y < h; y++) for (int x = 0; x < w; x++) {
                int p = image.getRGB(x, y);
                int light = ((p >> 16 & 255) * 299 + (p >> 8 & 255) * 587 + (p & 255) * 114) / 1000;
                mask[y][x] = (p >>> 24) > 0 && light < 128 ? 1 : 0;
            }
            return mask;
        } catch (IOException error) {
            throw new UncheckedIOException(path.toString(), error);
        }
    }

    static RasterGraph rasterGraph(int[][] mask, double smoothing) {
        int w = mask[0].length, h = mask.length;
        int k = (128 + Math.min(w, h) - 1) / Math.min(w, h);
        var filled = GeometryPreprocessUtils.fillSmallHoles(mask);
        var upscaled = GeometryPreprocessUtils.upscaleConnectivityPreserving(filled, 128);
        var skeleton = GeometryPreprocessUtils.skeletonize(
                GeometryPreprocessUtils.gaussianSmoothBinary(upscaled, smoothing * k / 3.0));
        int x0 = skeleton[0].length, y0 = skeleton.length, x1 = -1, y1 = -1;
        for (int y = 0; y < skeleton.length; y++) for (int x = 0; x < skeleton[y].length; x++) {
            if (skeleton[y][x] == 0) continue;
            x0 = Math.min(x0, x);
            x1 = Math.max(x1, x);
            y0 = Math.min(y0, y);
            y1 = Math.max(y1, y);
        }
        int[][] cropped = GeometryUtils.cropToForeground(skeleton);
        boolean frame = cropped.length == y1 - y0 + 1 && cropped[0].length == x1 - x0 + 1;
        return new RasterGraph(mask, cropped, x0, y0, k, frame);
    }

    private static double[][] resample(List<int[]> path, int x0, int y0, int scale) {
        var sampled = new double[SAMPLES][2];
        if (path.isEmpty()) return sampled;
        double[] travelled = new double[path.size()];
        for (int i = 1; i < path.size(); i++) {
            int[] p = path.get(i - 1), q = path.get(i);
            travelled[i] = travelled[i - 1] + Math.hypot(q[0] - p[0], q[1] - p[1]);
        }
        int end = 0;
        for (int i = 0; i < SAMPLES; i++) {
            double length = travelled[travelled.length - 1] * i / (SAMPLES - 1);
            while (end + 1 < travelled.length && travelled[end] < length) end++;
            int start = Math.max(0, end - 1);
            double delta = travelled[end] - travelled[start];
            double alpha = delta > 0 ? (length - travelled[start]) / delta : 0;
            int[] p = path.get(start), q = path.get(end);
            sampled[i][0] = (p[0] + (q[0] - p[0]) * alpha + x0 + .5) / scale;
            sampled[i][1] = (p[1] + (q[1] - p[1]) * alpha + y0 + .5) / scale;
        }
        return sampled;
    }

    private static Row compare(int index, Extracted t, Extracted q) {
        int n = t.graph().edges().length, m = q.graph().edges().length;
        double[][] cost = new double[n][m];
        try {
            for (int i = 0; i < n; i++) for (int j = 0; j < m; j++) {
                var score = (SkeletonMatcher.EdgeScore) COMPARE.invoke(null, t.stats(), q.stats(), i, j);
                cost[i][j] = 1 - score.combined();
            }
        } catch (ReflectiveOperationException error) {
            throw new IllegalStateException(error);
        }
        boolean pass = SkeletonMatcher.passesHardLayers(t.stats(), q.stats());
        var live = pass ? SkeletonMatcher.survivingEdges(t.stats(), q.stats())
                : new SkeletonMatcher.LiveEdges(List.of(), List.of(), 1);
        boolean edited = live.editConfidence() < 1 - 1e-9;
        return new Row(index, t.graph(), q.graph(), pass, edited, cost, live.template(), live.input(),
                baseline(cost, live.template(), live.input()));
    }

    private static int[] baseline(double[][] cost, List<Integer> t, List<Integer> q) {
        int n = Math.max(t.size(), q.size());
        double[][] matrix = new double[n][n];
        for (int i = 0; i < n; i++) for (int j = 0; j < n; j++) {
            matrix[i][j] = i < t.size() && j < q.size() ? cost[t.get(i)][q.get(j)] : 10;
        }
        return n == 0 ? new int[0] : SkeletonMatcher.hungarianAssignment(matrix);
    }

    record Edge(int from, int to, double[][] path) {}
    record Graph(int width, int height, boolean reliableFrame, Edge[] edges) {}
    record RasterGraph(int[][] raw, int[][] skeleton, int x0, int y0, int scale, boolean reliableFrame) {}
    record Extracted(SkeletonMatcher.SkeletonStats stats, Graph graph) {}
    private record Row(int index, Graph template, Graph input, boolean hardPass, boolean edited, double[][] oldCost,
                       List<Integer> liveTemplate, List<Integer> liveInput, int[] liveBaseline) {}
}
