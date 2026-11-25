package com.astune.gyromancy.symbol.topo;

import com.astune.gyromancy.util.TemplateLoader;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

class TopoExplicitGraphTest {

    private static final Path DATASET = Path.of("run/topo_dataset");
    private static final Path REPORT = Path.of("build/topo_eval/explicit-graph.txt");
    private static final String SYMBOL_DIR = "/assets/gyromancy/textures/symbol/";
    private static final String[] NAMES = {
            "arrow", "arrow_up", "circle_outer", "cross", "curl", "dark", "drain",
            "earth", "eliminate", "engaging", "fire", "fix", "loop", "mana",
            "motion", "outer_circle_1", "outer_circle_2", "outer_circle_3", "revert",
            "shape", "space", "split", "star", "water", "wind"
    };

    @Test
    @EnabledIfEnvironmentVariable(named = "TOPO_EVAL", matches = "true")
    void evaluateExplicitConnectivityMatcher() throws IOException {
        assumeTrue(Files.isRegularFile(DATASET.resolve("captures.tsv")));
        List<Capture> captures = readCaptures();
        assumeTrue(!captures.isEmpty());
        Map<String, ExplicitGraphMatcher.Graph> templates = new HashMap<>();
        for (String name : NAMES) {
            SkeletonMap map = SkeletonMap.extractMatching(
                    TemplateLoader.loadNative(SYMBOL_DIR + name + ".png"));
            templates.put("gyromancy:" + name, ExplicitGraphMatcher.of(map));
        }
        int top1 = 0;
        int top3 = 0;
        Map<String, int[]> per = new HashMap<>();
        List<Result> results = new ArrayList<>();
        for (Capture capture : captures) {
            SkeletonMap map = SkeletonMap.extractMatching(readMatrix(capture));
            ExplicitGraphMatcher.Graph input = ExplicitGraphMatcher.of(map);
            List<Rank> ranks = new ArrayList<>();
            for (var entry : templates.entrySet()) {
                ranks.add(new Rank(entry.getKey(),
                        ExplicitGraphMatcher.similarity(entry.getValue(), input)));
            }
            ranks.sort(Comparator.comparingDouble(Rank::score).reversed());
            String predicted = ranks.getFirst().id();
            boolean own = predicted.equals(capture.label());
            top1 += own ? 1 : 0;
            boolean inTop3 = ranks.stream().limit(3)
                    .anyMatch(rank -> rank.id().equals(capture.label()));
            top3 += inTop3 ? 1 : 0;
            int[] stats = per.computeIfAbsent(capture.label(), ignored -> new int[3]);
            stats[0]++;
            stats[1] += own ? 1 : 0;
            stats[2] += inTop3 ? 1 : 0;
            results.add(new Result(capture.id(), capture.label(), predicted,
                    ranks.getFirst().score(), ranks));
        }
        StringBuilder out = new StringBuilder();
        out.append("Explicit connectivity matcher\n");
        out.append("positives=").append(results.size())
                .append(" top1=").append(top1)
                .append(" top3=").append(top3).append('\n');
        List<Map.Entry<String, int[]>> entries = new ArrayList<>(per.entrySet());
        entries.sort(Comparator.comparing(Map.Entry::getKey));
        for (var entry : entries) {
            int[] s = entry.getValue();
            out.append(entry.getKey()).append('\t')
                    .append(s[0]).append('\t').append(s[1]).append('\t')
                    .append(s[2]).append('\n');
        }
        out.append("\nShape results:\n");
        for (Result result : results) {
            if (!result.label().equals("gyromancy:shape")) continue;
            out.append(result.id()).append(" predicted=").append(result.predicted())
                    .append(" score=").append(result.score()).append('\n');
        }
        Files.createDirectories(REPORT.getParent());
        Files.writeString(REPORT, out.toString(), StandardCharsets.UTF_8);
        assertTrue(Files.isRegularFile(REPORT));
    }

    private static List<Capture> readCaptures() throws IOException {
        Map<String, String> labels = new HashMap<>();
        List<String> labelLines = Files.readAllLines(
                DATASET.resolve("labels.tsv"), StandardCharsets.UTF_8);
        for (int i = 1; i < labelLines.size(); i++) {
            String[] parts = labelLines.get(i).split("\t", -1);
            if (parts.length >= 2) labels.put(parts[0], parts[1]);
        }
        List<Capture> captures = new ArrayList<>();
        List<String> lines = Files.readAllLines(
                DATASET.resolve("captures.tsv"), StandardCharsets.UTF_8);
        for (int i = 1; i < lines.size(); i++) {
            String[] parts = lines.get(i).split("\t", -1);
            if (parts.length < 8) continue;
            String label = labels.get(parts[0]);
            if (label == null || !label.startsWith("gyromancy:")) continue;
            captures.add(new Capture(parts[0],
                    DATASET.resolve("captures").resolve(parts[1]),
                    Integer.parseInt(parts[4]), Integer.parseInt(parts[5]), label));
        }
        return captures;
    }

    private static int[][] readMatrix(Capture capture) throws IOException {
        List<String> rows = Files.readAllLines(capture.file(), StandardCharsets.UTF_8);
        int[][] raw = new int[capture.height()][capture.width()];
        for (int y = 0; y < Math.min(capture.height(), rows.size()); y++) {
            String row = rows.get(y).trim();
            for (int x = 0; x < Math.min(capture.width(), row.length()); x++) {
                raw[y][x] = row.charAt(x) == '0' ? 0 : 1;
            }
        }
        return raw;
    }

    private record Capture(String id, Path file, int width, int height, String label) {}
    private record Rank(String id, double score) {}
    private record Result(String id, String label, String predicted,
                          double score, List<Rank> ranks) {}
}
