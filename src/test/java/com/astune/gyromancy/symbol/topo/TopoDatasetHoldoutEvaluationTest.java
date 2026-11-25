package com.astune.gyromancy.symbol.topo;

import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.api.symbol.SymbolTemplate;
import com.astune.gyromancy.symbol.SkeletonMatcher;
import com.astune.gyromancy.util.TemplateLoader;
import net.minecraft.core.Registry;
import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;

import java.io.IOException;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

class TopoDatasetHoldoutEvaluationTest {

    private static final Path DATASET = Path.of("run/topo_dataset");
    private static final Path REPORT = Path.of("build/topo_eval/shape-report.txt");
    private static final String SYMBOL_DIR = "/assets/gyromancy/textures/symbol/";
    private static final String[] NAMES = {
            "arrow", "arrow_up", "circle_outer", "cross", "curl", "dark", "drain",
            "earth", "eliminate", "engaging", "fire", "fix", "loop", "mana",
            "motion", "outer_circle_1", "outer_circle_2", "outer_circle_3", "revert",
            "shape", "space", "split", "star", "water", "wind"
    };

    @Test
    @EnabledIfEnvironmentVariable(named = "TOPO_EVAL", matches = "true")
    void evaluateShapeAsHeldOutRune() throws IOException {
        assumeTrue(Files.isRegularFile(DATASET.resolve("captures.tsv")),
                "run/topo_dataset is not built");
        List<Capture> captures = readCaptures();
        assumeTrue(!captures.isEmpty(), "dataset has no captures");

        TopoDebugMatcher.clearCache();
        Result allTemplates = evaluate(captures, registry(true));
        TopoDebugMatcher.clearCache();
        Result withoutShape = evaluate(captures, registry(false));

        StringBuilder out = new StringBuilder();
        out.append("Topo dataset holdout evaluation\n");
        out.append("dataset=").append(DATASET.toAbsolutePath()).append('\n');
        out.append("captures=").append(captures.size()).append('\n');
        out.append("shape_is_holdout=true\n");
        out.append("secondary_training=none\n\n");

        appendProductionSummary(out, captures);
        appendSummary(out, "all 25 templates", allTemplates);
        appendSummary(out, "shape template excluded", withoutShape);

        out.append("\nShape skeleton stats:\n");
        try {
            out.append("  template ").append(skeletonStats(TemplateLoader.loadNative(SYMBOL_DIR + "shape.png"))).append('\n');
            for (Capture capture : captures) {
                if ("gyromancy:shape".equals(capture.label())) {
                    out.append("  ").append(capture.id()).append(' ')
                            .append(skeletonStats(readMatrix(capture))).append('\n');
                }
            }
        } catch (ReflectiveOperationException e) {
            out.append("  stats unavailable: ").append(e).append('\n');
        }
        out.append("\nShape samples with all templates:\n");
        appendShapeSamples(out, captures, allTemplates, true);
        out.append("\nShape samples with shape template excluded:\n");
        appendShapeSamples(out, captures, withoutShape, false);

        out.append("\nPer-rune, all templates:\n");
        appendPerLabel(out, allTemplates);
        out.append("\nFailure details:\n");
        appendFailureDetails(out, captures, allTemplates);

        Files.createDirectories(REPORT.getParent());
        Files.writeString(REPORT, out.toString(), StandardCharsets.UTF_8);
        writeScoreDump(captures, allTemplates);
        System.out.print(out);
        assertTrue(Files.isRegularFile(REPORT));
    }

    private static void writeScoreDump(List<Capture> captures, Result result)
            throws IOException {
        StringBuilder out = new StringBuilder();
        out.append("sample\tlabel\trank\tcandidate\tscore\twl\tfeat\tgeo\tshape\tverdict\n");
        for (Capture capture : captures) {
            Sample sample = result.samples().get(capture.id());
            if (sample == null) continue;
            for (int i = 0; i < sample.matches().size(); i++) {
                TopoDebugMatcher.Match match = sample.matches().get(i);
                out.append(capture.id()).append('\t')
                        .append(capture.label()).append('\t')
                        .append(i).append('\t')
                        .append(match.symbolId()).append('\t')
                        .append(match.score()).append('\t')
                        .append(match.wlScore()).append('\t')
                        .append(match.featureScore()).append('\t')
                        .append(match.geometryScore()).append('\t')
                        .append(match.shapeScore()).append('\t')
                        .append(match.verdict()).append('\n');
            }
        }
        Files.createDirectories(REPORT.getParent());
        Files.writeString(Path.of("build/topo_eval/scores.tsv"), out.toString(),
                StandardCharsets.UTF_8);
    }

    private static void appendProductionSummary(StringBuilder out,
                                                List<Capture> captures) throws IOException {
        SkeletonMatcher matcher = SkeletonMatcher.getInstance();
        for (String name : NAMES) {
            matcher.registerTemplate(
                    ResourceLocation.fromNamespaceAndPath("gyromancy", name),
                    SYMBOL_DIR + name + ".png", SkeletonMatcher.DEFAULT_THRESHOLDS);
        }
        matcher.init();
        int positives = 0;
        int top1 = 0;
        int none = 0;
        int falseAccepts = 0;
        Map<String, int[]> perLabel = new LinkedHashMap<>();
        for (Capture capture : captures) {
            List<SkeletonMatcher.Match> matches =
                    matcher.recognize(readMatrix(capture));
            boolean accepted = !matches.isEmpty();
            if ("none".equals(capture.label())) {
                none++;
                if (accepted) falseAccepts++;
                continue;
            }
            positives++;
            int[] stats = perLabel.computeIfAbsent(capture.label(), ignored -> new int[2]);
            stats[0]++;
            if (accepted && matches.getFirst().templateId().toString().equals(capture.label())) {
                top1++;
                stats[1]++;
            }
        }
        out.append("production SkeletonMatcher:\n");
        out.append("  positives=").append(positives)
                .append(" top1=").append(top1)
                .append(" none=").append(none)
                .append(" falseAccept=").append(falseAccepts)
                .append('\n');
        for (Map.Entry<String, int[]> entry : perLabel.entrySet()) {
            out.append("  ").append(entry.getKey()).append(' ')
                    .append(entry.getValue()[1]).append('/').append(entry.getValue()[0])
                    .append('\n');
        }
    }

    private static void appendSummary(StringBuilder out, String title, Result result) {
        out.append(title).append(":\n");
        out.append("  positives=").append(result.positiveTotal())
                .append(" top1=").append(result.top1())
                .append(" top3=").append(result.top3())
                .append(" falseReject=").append(result.falseRejects())
                .append(" none=").append(result.noneTotal())
                .append(" falseAccept=").append(result.falseAccepts())
                .append('\n');
        out.append("  macroTop1=").append(format(result.macroTop1())).append('\n');
    }

    private static void appendShapeSamples(StringBuilder out,
                                           List<Capture> captures,
                                           Result result,
                                           boolean includeTemplate) {
        for (Capture capture : captures) {
            if (!"gyromancy:shape".equals(capture.label())) continue;
            Sample sample = result.samples().get(capture.id());
            if (sample == null) continue;
            out.append("  ").append(capture.id())
                    .append(" size=").append(capture.width()).append('x').append(capture.height())
                    .append(" accepted=").append(sample.accepted())
                    .append(" top=");
            if (sample.matches().isEmpty()) {
                out.append("none");
            } else {
                TopoDebugMatcher.Match top = sample.matches().getFirst();
                out.append(top.symbolId()).append(' ')
                        .append(format(top.score())).append(' ')
                        .append(top.verdict())
                        .append(" wl=").append(format(top.wlScore()))
                        .append(" feat=").append(format(top.featureScore()))
                        .append(" geo=").append(format(top.geometryScore()))
                        .append(" shape=").append(format(top.shapeScore()));
            }
            out.append('\n');
        }
        if (includeTemplate) {
            out.append("  shapeTop1=").append(result.perLabel()
                    .getOrDefault("gyromancy:shape", new int[4])[1])
                    .append('\n');
        }
    }

    private static void appendFailureDetails(StringBuilder out,
                                             List<Capture> captures,
                                             Result result) throws IOException {
        Set<String> detailLabels = Set.of(
                "gyromancy:outer_circle_1", "gyromancy:outer_circle_3",
                "gyromancy:dark", "gyromancy:earth", "gyromancy:loop",
                "gyromancy:star", "gyromancy:shape");
        for (Capture capture : captures) {
            if (!detailLabels.contains(capture.label())) continue;
            Sample sample = result.samples().get(capture.id());
            if (sample == null || sample.matches().isEmpty()) {
                out.append("  ").append(capture.label()).append(' ')
                        .append(capture.id()).append(" -> no matches\n");
                continue;
            }
            TopoDebugMatcher.Match top = sample.matches().getFirst();
            if (top.symbolId().toString().equals(capture.label())
                    && sample.accepted()) {
                continue;
            }
            out.append("  ").append(capture.label()).append(' ')
                    .append(capture.id()).append("\n");
            out.append("    expected ").append(safeSkeletonStats(
                    TemplateLoader.loadNative(SYMBOL_DIR
                            + capture.label().substring("gyromancy:".length()) + ".png")))
                    .append('\n');
            out.append("    input    ").append(safeSkeletonStats(readMatrix(capture))).append('\n');
            for (int i = 0; i < Math.min(3, sample.matches().size()); i++) {
                TopoDebugMatcher.Match match = sample.matches().get(i);
                out.append("    #").append(i + 1).append(' ')
                        .append(match.symbolId()).append(" score=").append(format(match.score()))
                        .append(" verdict=").append(match.verdict())
                        .append(" wl=").append(format(match.wlScore()))
                        .append(" feat=").append(format(match.featureScore()))
                        .append(" geo=").append(format(match.geometryScore()))
                        .append(" shape=").append(format(match.shapeScore()))
                        .append('\n');
            }
        }
    }

    private static void appendPerLabel(StringBuilder out, Result result) {
        List<Map.Entry<String, int[]>> entries = new ArrayList<>(result.perLabel().entrySet());
        entries.sort(Comparator.comparing(Map.Entry::getKey));
        out.append("label\ttotal\ttop1\ttop3\tfalseReject\n");
        for (Map.Entry<String, int[]> entry : entries) {
            int[] stats = entry.getValue();
            out.append(entry.getKey()).append('\t')
                    .append(stats[0]).append('\t')
                    .append(stats[1]).append('\t')
                    .append(stats[2]).append('\t')
                    .append(stats[3]).append('\n');
        }
    }

    private static Result evaluate(List<Capture> captures,
                                   Registry<SymbolTemplate> registry) throws IOException {
        int top1 = 0;
        int top3 = 0;
        int positiveTotal = 0;
        int noneTotal = 0;
        int falseAccepts = 0;
        int falseRejects = 0;
        Map<String, int[]> perLabel = new LinkedHashMap<>();
        Map<String, Sample> samples = new HashMap<>();

        for (Capture capture : captures) {
            List<TopoDebugMatcher.Match> matches = TopoDebugMatcher.recognize(
                    readMatrix(capture), registry);
            boolean accepted = !matches.isEmpty() && accepted(matches.getFirst());
            samples.put(capture.id(), new Sample(matches, accepted));
            if ("none".equals(capture.label())) {
                noneTotal++;
                if (accepted) falseAccepts++;
                continue;
            }
            positiveTotal++;
            int[] stats = perLabel.computeIfAbsent(capture.label(), ignored -> new int[4]);
            stats[0]++;
            boolean own = !matches.isEmpty()
                    && matches.getFirst().symbolId().toString().equals(capture.label())
                    && accepted;
            boolean ownTop3 = false;
            for (int i = 0; i < Math.min(3, matches.size()); i++) {
                if (matches.get(i).symbolId().toString().equals(capture.label())) {
                    ownTop3 = true;
                    break;
                }
            }
            if (own) {
                stats[1]++;
                top1++;
            }
            if (ownTop3) {
                stats[2]++;
                top3++;
            }
            if (!accepted) {
                stats[3]++;
                falseRejects++;
            }
        }

        double macro = perLabel.values().stream()
                .mapToDouble(stats -> stats[0] == 0 ? 0.0 : (double) stats[1] / stats[0])
                .average()
                .orElse(0.0);
        return new Result(top1, top3, positiveTotal, noneTotal, falseAccepts,
                falseRejects, macro, perLabel, samples);
    }

    private static boolean accepted(TopoDebugMatcher.Match match) {
        return match.verdict() == TopoDebugMatcher.Verdict.INDEXABLE
                || match.verdict() == TopoDebugMatcher.Verdict.DISTORTED;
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
            if (label == null || "skip".equals(label)) continue;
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

    private static Registry<SymbolTemplate> registry(boolean includeShape) {
        List<SymbolTemplate> templates = new ArrayList<>();
        for (String name : NAMES) {
            if (!includeShape && "shape".equals(name)) continue;
            templates.add(new SymbolTemplate(
                    ResourceLocation.fromNamespaceAndPath("gyromancy", name),
                    TemplateLoader.loadNative(SYMBOL_DIR + name + ".png"),
                    0, true, false, SymbolRole.CENTER_SYMBOL, 0xFFFFFFFF));
        }
        return registryOf(templates);
    }

    @SuppressWarnings("unchecked")
    private static Registry<SymbolTemplate> registryOf(List<SymbolTemplate> templates) {
        return (Registry<SymbolTemplate>) Proxy.newProxyInstance(
                TopoDatasetHoldoutEvaluationTest.class.getClassLoader(),
                new Class<?>[]{Registry.class},
                (proxy, method, args) -> switch (method.getName()) {
                    case "iterator" -> templates.iterator();
                    case "spliterator" -> templates.spliterator();
                    case "toString" -> "TopoDatasetHoldoutEvaluationTestRegistry";
                    case "hashCode" -> System.identityHashCode(proxy);
                    case "equals" -> proxy == args[0];
                    default -> throw new UnsupportedOperationException(method.toString());
                });
    }

    private static String safeSkeletonStats(int[][] raw) {
        try {
            return skeletonStats(raw);
        } catch (ReflectiveOperationException e) {
            return "unavailable";
        }
    }

    private static String skeletonStats(int[][] raw) throws ReflectiveOperationException {
        Method compute = SkeletonMatcher.class.getDeclaredMethod("computeStats", int[][].class);
        compute.setAccessible(true);
        Object stats = compute.invoke(null, (Object) raw);
        if (stats == null) return "null";
        Class<?> type = stats.getClass();
        return "nodes=" + accessor(type, stats, "nodes")
                + " edges=" + accessor(type, stats, "edges")
                + " open=" + accessor(type, stats, "openLines")
                + " loops=" + accessor(type, stats, "closedLoops")
                + " outerOpen=" + accessor(type, stats, "outerOpenLines")
                + " innerOpen=" + accessor(type, stats, "innerOpenLines");
    }

    private static Object accessor(Class<?> type, Object stats, String name)
            throws ReflectiveOperationException {
        Method method = type.getDeclaredMethod(name);
        method.setAccessible(true);
        return method.invoke(stats);
    }

    private static String format(double value) {
        return String.format(Locale.ROOT, "%.3f", value);
    }

    private record Capture(String id, Path file, int width, int height, String label) {}

    private record Sample(List<TopoDebugMatcher.Match> matches, boolean accepted) {}

    private record Result(int top1,
                          int top3,
                          int positiveTotal,
                          int noneTotal,
                          int falseAccepts,
                          int falseRejects,
                          double macroTop1,
                          Map<String, int[]> perLabel,
                          Map<String, Sample> samples) {}
}
