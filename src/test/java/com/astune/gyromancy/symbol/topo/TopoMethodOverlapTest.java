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
import java.util.stream.Collectors;

import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

class TopoMethodOverlapTest {

    private static final Path DATASET = Path.of("run/topo_dataset");
    private static final Path REPORT = Path.of("build/topo_eval/method-overlap.txt");
    private static final String SYMBOL_DIR = "/assets/gyromancy/textures/symbol/";
    private static final String[] NAMES = {
            "arrow", "arrow_up", "circle_outer", "cross", "curl", "dark", "drain",
            "earth", "eliminate", "engaging", "fire", "fix", "loop", "mana",
            "motion", "outer_circle_1", "outer_circle_2", "outer_circle_3", "revert",
            "shape", "space", "split", "star", "water", "wind"
    };

    @Test
    @EnabledIfEnvironmentVariable(named = "TOPO_EVAL", matches = "true")
    void compareStandaloneErrorSets() throws IOException {
        assumeTrue(Files.isRegularFile(DATASET.resolve("captures.tsv")));
        List<Capture> captures = readCaptures();
        assumeTrue(!captures.isEmpty());

        List<Template> templates = new ArrayList<>();
        for (String name : NAMES) {
            int[][] pattern = TemplateLoader.loadNative(SYMBOL_DIR + name + ".png");
            SkeletonMap map = SkeletonMap.extractMatching(pattern);
            templates.add(new Template("gyromancy:" + name,
                    ShapeContextMatcher.of(map), StrokeGraphMatcher.of(map)));
        }

        List<Result> results = captures.parallelStream()
                .filter(capture -> capture.label().startsWith("gyromancy:"))
                .map(capture -> evaluate(capture, templates))
                .collect(Collectors.toList());

        writeReport(results);
        assertTrue(Files.isRegularFile(REPORT));
    }

    private static Result evaluate(Capture capture, List<Template> templates) {
        try {
            SkeletonMap map = SkeletonMap.extractMatching(readMatrix(capture));
            ShapeContextMatcher.Representation inputContext = ShapeContextMatcher.of(map);
            StrokeGraphMatcher.Graph inputGraph = StrokeGraphMatcher.of(map);
            String contextTop = null;
            String graphTop = null;
            double contextScore = -1.0;
            double graphScore = -1.0;
            for (Template template : templates) {
                double cs = ShapeContextMatcher.similarity(inputContext, template.context());
                double gs = StrokeGraphMatcher.similarity(inputGraph, template.graph());
                if (cs > contextScore) {
                    contextScore = cs;
                    contextTop = template.id();
                }
                if (gs > graphScore) {
                    graphScore = gs;
                    graphTop = template.id();
                }
            }
            return new Result(capture.id(), capture.label(), contextTop, graphTop,
                    contextScore, graphScore);
        } catch (IOException e) {
            throw new RuntimeException(e);
        }
    }

    private static void writeReport(List<Result> results) throws IOException {
        int positives = results.size();
        int contextCorrect = 0;
        int graphCorrect = 0;
        int bothCorrect = 0;
        int bothWrong = 0;
        int contextOnly = 0;
        int graphOnly = 0;
        Map<String, int[]> perLabel = new HashMap<>();
        List<Result> bothWrongResults = new ArrayList<>();
        for (Result result : results) {
            boolean contextOk = result.label().equals(result.contextTop());
            boolean graphOk = result.label().equals(result.graphTop());
            contextCorrect += contextOk ? 1 : 0;
            graphCorrect += graphOk ? 1 : 0;
            if (contextOk && graphOk) bothCorrect++;
            else if (contextOk) contextOnly++;
            else if (graphOk) graphOnly++;
            else {
                bothWrong++;
                bothWrongResults.add(result);
            }
            int[] stats = perLabel.computeIfAbsent(result.label(), ignored -> new int[4]);
            stats[0]++;
            stats[1] += contextOk ? 1 : 0;
            stats[2] += graphOk ? 1 : 0;
            stats[3] += (!contextOk && !graphOk) ? 1 : 0;
        }
        StringBuilder out = new StringBuilder();
        out.append("Standalone method error overlap\n");
        out.append("positives=").append(positives).append('\n');
        out.append("shape_context_top1=").append(contextCorrect)
                .append(" stroke_graph_top1=").append(graphCorrect).append('\n');
        out.append("both_correct=").append(bothCorrect)
                .append(" context_only=").append(contextOnly)
                .append(" graph_only=").append(graphOnly)
                .append(" both_wrong=").append(bothWrong).append('\n');
        out.append("union_correct=").append(bothCorrect + contextOnly + graphOnly).append('\n');
        out.append("\nPer rune (total, context, graph, bothWrong):\n");
        List<Map.Entry<String, int[]>> entries = new ArrayList<>(perLabel.entrySet());
        entries.sort(Comparator.comparing(Map.Entry::getKey));
        for (Map.Entry<String, int[]> entry : entries) {
            int[] s = entry.getValue();
            out.append(entry.getKey()).append('\t')
                    .append(s[0]).append('\t')
                    .append(s[1]).append('\t')
                    .append(s[2]).append('\t')
                    .append(s[3]).append('\n');
        }
        out.append("\nBoth wrong examples:\n");
        for (Result result : bothWrongResults) {
            out.append(result.id()).append('\t').append(result.label())
                    .append("\tctx=").append(result.contextTop())
                    .append("\tgraph=").append(result.graphTop()).append('\n');
        }
        Files.createDirectories(REPORT.getParent());
        Files.writeString(REPORT, out.toString(), StandardCharsets.UTF_8);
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
            try {
                captures.add(new Capture(parts[0],
                        DATASET.resolve("captures").resolve(parts[1]),
                        Integer.parseInt(parts[4]), Integer.parseInt(parts[5]), label));
            } catch (NumberFormatException ignored) {
            }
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

    private record Template(String id,
                            ShapeContextMatcher.Representation context,
                            StrokeGraphMatcher.Graph graph) {}

    private record Capture(String id, Path file, int width, int height, String label) {}

    private record Result(String id, String label, String contextTop,
                          String graphTop, double contextScore, double graphScore) {}
}
