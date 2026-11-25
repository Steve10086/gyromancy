package com.astune.gyromancy.symbol;

import com.astune.gyromancy.util.GeometryPreprocessUtils;
import com.google.gson.Gson;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ForkJoinPool;
import java.util.stream.IntStream;

import static org.junit.jupiter.api.Assertions.assertEquals;

/** Export the raw Java thinning result and replay pixel edits before extracting the graph. */
class SyntheticThinPixelTest {
    private static final Gson GSON = new Gson();

    @Test
    @EnabledIfEnvironmentVariable(named = "GYROMANCY_THIN_PIXEL_DIR", matches = ".+")
    void replay() throws Exception {
        Path dir = Path.of(System.getenv("GYROMANCY_THIN_PIXEL_DIR"));
        Path decisions = dir.resolve("EDITED_PIXELS.jsonl");
        boolean replay = Files.exists(decisions);
        var requests = Files.readAllLines(dir.resolve("INPUTS.tsv"));
        var plans = replay ? Files.readAllLines(decisions) : List.<String>of();
        if (replay) assertEquals(requests.size(), plans.size());
        try (var pool = new ForkJoinPool(8)) {
            var lines = pool.submit(() -> IntStream.range(0, requests.size()).parallel().mapToObj(i -> {
                var columns = requests.get(i).split("\t", 2);
                int id = Integer.parseInt(columns[0]);
                var raster = SyntheticEdgeGraphExportTest.rasterGraph(Path.of(columns[1]));
                int[][] raw = raster.skeleton();
                int width = raw[0].length, height = raw.length;
                if (!replay) {
                    var active = new ArrayList<Integer>();
                    for (int y = 0; y < height; y++) {
                        for (int x = 0; x < width; x++) {
                            if (raw[y][x] != 0) active.add(y * width + x);
                        }
                    }
                    return GSON.toJson(new Thin(id, width, height, raster.scale(), raster.x0(), raster.y0(),
                            raster.reliableFrame(), active));
                }
                var plan = GSON.fromJson(plans.get(i), Edit.class);
                assertEquals(id, plan.id());
                int[][] repaired = new int[height][width];
                for (int p : plan.pixels()) repaired[p / width][p % width] = 1;
                return GSON.toJson(new Outcome(id, signature(SkeletonMatcher.computeStats(raster.raw())),
                        signature(raw, 0), signature(repaired, 0), signature(repaired, 2 * raster.scale())));
            }).toList()).get();
            Files.write(dir.resolve(replay ? "OUTCOMES.jsonl" : "THIN.jsonl"), lines);
        }
    }

    private static List<Integer> signature(int[][] pixels, int minimumLength) {
        var nodes = new ArrayList<>(GeometryPreprocessUtils.extractNodes(pixels));
        var edges = new ArrayList<>(GeometryPreprocessUtils.traceEdges(pixels, nodes));
        GeometryPreprocessUtils.mergeZeroEdges(nodes, edges);
        GeometryPreprocessUtils.pruneShortBranches(nodes, edges, minimumLength);
        return signature(SkeletonMatcher.statsForTracedGraph(pixels, nodes, edges));
    }

    private static List<Integer> signature(SkeletonMatcher.SkeletonStats graph) {
        return List.of(graph.openLines(), graph.closedLoops(), graph.outerOpenLines(), graph.innerOpenLines());
    }

    private record Thin(int id, int width, int height, int scale, int x0, int y0, boolean reliableFrame,
                        List<Integer> pixels) {}
    private record Edit(int id, List<Integer> pixels) {}
    private record Outcome(int id, List<Integer> baseline, List<Integer> raw, List<Integer> edited,
                           List<Integer> editedWithPrune) {}
}
