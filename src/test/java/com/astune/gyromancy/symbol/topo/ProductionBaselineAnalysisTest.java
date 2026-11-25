package com.astune.gyromancy.symbol.topo;

import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.api.symbol.SymbolTemplate;
import com.astune.gyromancy.registry.ModSymbols;
import com.astune.gyromancy.symbol.SecretTextMatcher;
import com.astune.gyromancy.symbol.SkeletonMatcher;
import com.astune.gyromancy.symbol.Symbol;
import com.astune.gyromancy.symbol.topo.TopoDebugMatcher.Match;
import com.astune.gyromancy.symbol.topo.TopoDebugMatcher.Verdict;
import com.astune.gyromancy.util.TemplateLoader;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import net.minecraft.core.Registry;
import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;

import java.io.IOException;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.stream.Collectors;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ProductionBaselineAnalysisTest {

    private static final Path ROOT = Path.of("").toAbsolutePath();
    private static final Path MANIFEST = ROOT.resolve("build/topo_real_clean/manifest.tsv");
    private static final Path SPLIT = ROOT.resolve("build/topo_real_calibration_split/split.json");
    private static final Path OUT = ROOT.resolve("build/matcher_baseline_analysis");
    private static final String SYMBOL_DIR = "/assets/gyromancy/textures/symbol/";
    private static final String NONE = "none";
    private static final String SHAPE = "gyromancy:shape";

    private static final String[] PRODUCTION_RUNES = {
            "arrow", "arrow_up", "circle_outer", "cross", "curl", "dark", "drain",
            "earth", "eliminate", "engaging", "fire", "fix", "loop", "mana",
            "motion", "outer_circle_1", "outer_circle_2", "outer_circle_3",
            "revert", "space", "split", "star", "water", "wind"
    };
    private static final Set<String> PRODUCTION_RUNE_SET = Set.of(PRODUCTION_RUNES);
    private static final SkeletonMatcher MATCHER = SkeletonMatcher.getInstance();

    @Test
    @EnabledIfEnvironmentVariable(named = "MATCHER_BASELINE", matches = "true")
    void analyzeProductionBaseline() throws Exception {
        Files.createDirectories(OUT);
        Map<String, Capture> manifest = readManifest();
        Split split = readSplit();

        List<Capture> calPos = idsToCaptures(manifest, split.calibrationPositiveIds());
        List<Capture> calNone = idsToCaptures(manifest, split.calibrationNoneIds());
        List<Capture> holdPos = idsToCaptures(manifest, split.holdoutPositiveIds());
        List<Capture> testNone = idsToCaptures(manifest, split.testNoneIds());

        assertEquals(110, calPos.size());
        assertEquals(116, calNone.size());
        assertEquals(45, holdPos.size());
        assertEquals(116, testNone.size());
        assertEquals(43, holdPos.stream().filter(c -> !SHAPE.equals(c.label())).count());
        assertEquals(2, holdPos.stream().filter(c -> SHAPE.equals(c.label())).count());

        int secretTextCalibrationNone = countSecretTextMatches(calNone);
        int secretTextTestNone = countSecretTextMatches(testNone);

        List<TemplateSpec> production = productionTemplates();
        assertEquals(24, production.size());
        for (String rune : split.allRunes()) {
            if (!SHAPE.equals(rune)) {
                assertTrue(PRODUCTION_RUNE_SET.contains(rune.substring("gyromancy:".length())), rune);
            }
        }

        clearMatcher();
        List<TemplateSpec> calTemplates = production.stream()
                .filter(t -> split.calibrationRunes().contains(t.id().toString()))
                .toList();
        assertEquals(17, calTemplates.size());
        for (TemplateSpec template : calTemplates) {
            MATCHER.registerTemplate(template.id(), template.path(), template.thresholds());
        }
        MATCHER.init();
        clearTopoStatsCache();

        EvalSet calibration = evaluate(calPos, calNone, "calibration", calTemplates, true);
        Summary cal = summarize(calibration.rows());
        double calibrationThreshold = percentile(cal.noneTopScores(), 0.85);

        List<TemplateSpec> holdTemplates = production.stream()
                .filter(t -> split.holdoutRunes().contains(t.id().toString()))
                .filter(t -> !SHAPE.equals(t.id().toString()))
                .toList();
        assertEquals(7, holdTemplates.size());
        for (TemplateSpec template : holdTemplates) {
            MATCHER.registerTemplate(template.id(), template.path(), template.thresholds());
        }
        List<TemplateSpec> all24 = production.stream()
                .filter(t -> split.allRunes().contains(t.id().toString()))
                .toList();
        assertEquals(24, all24.size());

        clearTopoStatsCache();
        EvalSet holdout = evaluate(holdPos, testNone, "holdout", all24, true);
        Summary hold = summarize(holdout.rows());
        Summary holdNoShape = summarize(filter(holdout.rows(), r -> !SHAPE.equals(r.label())));
        Summary shapeWithoutTemplate = summarize(filter(holdout.rows(), r -> SHAPE.equals(r.label())));

        clearTopoStatsCache();
        EvalSet calibration24 = evaluate(calPos, calNone, "calibration-24-post-test", all24, true);
        Summary cal24 = summarize(calibration24.rows());
        double calibrationThreshold24 = percentile(cal24.noneTopScores(), 0.85);

        TemplateSpec shapeTemplate = shapeTemplate();
        MATCHER.registerTemplate(shapeTemplate.id(), shapeTemplate.path(), shapeTemplate.thresholds());
        List<TemplateSpec> all25 = new ArrayList<>(all24);
        all25.add(shapeTemplate);
        clearTopoStatsCache();
        EvalSet shapeRuntime = evaluate(
                holdPos.stream().filter(c -> SHAPE.equals(c.label())).toList(),
                List.of(), "holdout-shape-runtime", all25, true);
        Summary shapeWithTemplate = summarize(shapeRuntime.rows());
        EvalSet noneWithShape = evaluate(List.of(), testNone, "test-none-with-shape", all25, true);
        int noneWithShapeFalseAccepts = summarize(noneWithShape.rows()).productionNoneFalseAccepts();
        JsonObject shapeDiagnostics = shapeDiagnostics(
                holdPos.stream().filter(c -> SHAPE.equals(c.label())).toList(),
                TemplateLoader.load(SYMBOL_DIR + "shape.png"));

        TopoSummary topoCalibration = evaluateTopoDebug(calPos, calNone, all25);
        TopoSummary topoHoldout = evaluateTopoDebug(holdPos, testNone, all25);
        double topoCalibrationThreshold = percentile(topoCalibration.noneTopScores(), 0.85);

        Summary zeroSoftCalibration = evaluateZeroSoftRanking(calTemplates, calPos, calNone);
        Summary zeroSoftHoldout = evaluateZeroSoftRanking(all24, holdPos, testNone);

        Latency latency = measureLatency(production, all24, calPos, calNone, holdPos, testNone);

        double auc45 = auc(holdout.rows());
        double auc43 = auc(filter(holdout.rows(), r -> !SHAPE.equals(r.label())));

        JsonObject metrics = new JsonObject();
        metrics.addProperty("generated_utc", OffsetDateTime.now().toString());
        metrics.addProperty("split_sha256", sha256(SPLIT));
        metrics.addProperty("manifest_sha256", sha256(MANIFEST));
        metrics.addProperty("production_template_count", production.size());
        metrics.addProperty("calibration_template_count", calTemplates.size());
        metrics.addProperty("holdout_registered_template_count", all24.size());
        metrics.addProperty("shape_runtime_template_count", all25.size());

        JsonObject counts = new JsonObject();
        counts.addProperty("calibration_positives", calPos.size());
        counts.addProperty("holdout_positives", holdPos.size());
        counts.addProperty("holdout_non_shape_positives", holdNoShape.positives());
        counts.addProperty("shape_positives", shapeWithoutTemplate.positives());
        counts.addProperty("calibration_none", calNone.size());
        counts.addProperty("test_none", testNone.size());
        metrics.add("counts", counts);

        JsonObject productionJson = new JsonObject();
        productionJson.add("calibration", summaryJson(cal, calibrationThreshold));
        productionJson.add("calibrationFull24PostTest", summaryJson(cal24, calibrationThreshold24));
        productionJson.add("holdout", summaryJson(hold, calibrationThreshold));
        productionJson.add("holdoutExcludingShape", summaryJson(holdNoShape, calibrationThreshold));
        productionJson.add("holdoutShapeWithoutRegisteredShapeTemplate",
                summaryJson(shapeWithoutTemplate, calibrationThreshold));
        productionJson.add("holdoutDefaultThresholds",
                summaryJson(evaluateDefaultHoldoutThresholds(calTemplates, holdTemplates, holdPos, testNone),
                        calibrationThreshold));
        metrics.add("production", productionJson);

        JsonObject continuous = new JsonObject();
        continuous.addProperty("calibration_threshold_17_templates", calibrationThreshold);
        continuous.add("calibration17", summaryJson(cal, calibrationThreshold));
        continuous.addProperty("calibration_threshold_24_templates_post_test", calibrationThreshold24);
        continuous.add("calibration24PostTest", summaryJson(cal24, calibrationThreshold24));
        continuous.add("holdout24", summaryJson(hold, calibrationThreshold));
        continuous.add("holdout24AtPostTestThreshold", summaryJson(hold, calibrationThreshold24));
        JsonObject auc = new JsonObject();
        auc.addProperty("holdout45_vs_test_none", auc45);
        auc.addProperty("holdout43_no_shape_vs_test_none", auc43);
        auc.addProperty("method", "rank-based Mann-Whitney with average ranks for ties");
        continuous.add("auc", auc);
        metrics.add("continuous", continuous);

        metrics.add("shapeRuntimeTemplate", summaryJson(shapeWithTemplate, calibrationThreshold));
        metrics.add("shapeRuntimeDiagnostics", shapeDiagnostics);
        metrics.addProperty("testNoneFalseAcceptsWithShapeRegistered", noneWithShapeFalseAccepts);
        JsonObject secretText = new JsonObject();
        secretText.addProperty("calibrationNoneFalseAccepts", secretTextCalibrationNone);
        secretText.addProperty("testNoneFalseAccepts", secretTextTestNone);
        secretText.addProperty("note", "Strict 3x3 SecretTextMatcher path; SkeletonMatcher-only none FA numbers in this report do not include it.");
        metrics.add("secretTextMatcher", secretText);

        JsonObject topo = new JsonObject();
        topo.addProperty("calibrationThreshold85", topoCalibrationThreshold);
        topo.add("calibrationNative25", topoJson(topoCalibration, topoCalibrationThreshold));
        topo.add("holdoutNative25", topoJson(topoHoldout, topoCalibrationThreshold));
        JsonObject topoAuc = new JsonObject();
        topoAuc.addProperty("holdout45_vs_test_none", aucTopo(topoHoldout));
        topoAuc.addProperty("holdout43_no_shape_vs_test_none", aucTopo(topoHoldout, true));
        topo.add("auc", topoAuc);
        topo.addProperty("note", "Debug TopoDebugMatcher with native-resolution templates and its own verdict gates; not the production path.");
        metrics.add("topoDebugMatcher", topo);

        JsonObject zeroSoft = new JsonObject();
        zeroSoft.addProperty("note", "Analysis-only ranking with all soft thresholds set to zero; hard layers still apply. Not production acceptance.");
        zeroSoft.add("calibration17", summaryJson(zeroSoftCalibration, calibrationThreshold));
        zeroSoft.add("holdout24", summaryJson(zeroSoftHoldout, calibrationThreshold));
        zeroSoft.add("holdout24ExcludingShape", summaryJson(
                summarize(filter(zeroSoftHoldout.rows(), r -> !SHAPE.equals(r.label()))),
                calibrationThreshold));
        metrics.add("productionRankingNoSoftThresholds", zeroSoft);

        metrics.add("latency", latencyJson(latency));
        metrics.addProperty("all_captures", calPos.size() + calNone.size() + holdPos.size() + testNone.size());

        Files.writeString(OUT.resolve("metrics.json"), metrics.toString(), StandardCharsets.UTF_8);
        writeSamples(calibration.rows(), holdout.rows(), shapeRuntime.rows());
        writePerRune(cal, holdNoShape, shapeWithTemplate);
        System.out.println("MATCHER_BASELINE_SUMMARY " + metrics);
    }

    private static Summary evaluateDefaultHoldoutThresholds(
            List<TemplateSpec> calTemplates,
            List<TemplateSpec> holdTemplates,
            List<Capture> holdPos,
            List<Capture> testNone) throws Exception {
        clearMatcher();
        clearTopoStatsCache();
        for (TemplateSpec template : calTemplates) {
            MATCHER.registerTemplate(template.id(), template.path(), template.thresholds());
        }
        for (TemplateSpec template : holdTemplates) {
            MATCHER.registerTemplate(template.id(), template.path(), SkeletonMatcher.DEFAULT_THRESHOLDS);
        }
        MATCHER.init();
        List<TemplateSpec> templates = new ArrayList<>(calTemplates);
        templates.addAll(holdTemplates);
        return summarize(evaluate(holdPos, testNone, "holdout-default-thresholds", templates, true).rows());
    }

    private static int countSecretTextMatches(List<Capture> captures) throws IOException {
        int count = 0;
        for (Capture capture : captures) {
            if (!SecretTextMatcher.INSTANCE.recognize(readMatrix(capture)).isEmpty()) count++;
        }
        return count;
    }

    private static Summary evaluateZeroSoftRanking(List<TemplateSpec> templates,
                                                   List<Capture> positives,
                                                   List<Capture> nones) throws Exception {
        clearMatcher();
        clearTopoStatsCache();
        SkeletonMatcher.SoftThresholds zero = new SkeletonMatcher.SoftThresholds(0, 0, 0, 0, 0);
        for (TemplateSpec template : templates) {
            MATCHER.registerTemplate(template.id(), template.path(), zero);
        }
        MATCHER.init();
        return summarize(evaluate(positives, nones, "zero-soft", templates, true).rows());
    }

    private static JsonObject shapeDiagnostics(List<Capture> samples, int[][] templatePattern)
            throws Exception {
        Class<?> statsType = Class.forName(
                "com.astune.gyromancy.symbol.SkeletonMatcher$SkeletonStats");
        Method computeStats = SkeletonMatcher.class.getDeclaredMethod("computeStats", int[][].class);
        computeStats.setAccessible(true);
        Method hard = SkeletonMatcher.class.getDeclaredMethod("passesHardLayers", statsType, statsType);
        hard.setAccessible(true);
        Method match = SkeletonMatcher.class.getDeclaredMethod("minGraphEditMatch", statsType, statsType);
        match.setAccessible(true);

        Object templateStats = computeStats.invoke(null, (Object) templatePattern);
        JsonObject out = new JsonObject();
        out.add("templateStats", statsJson(templateStats));
        out.add("thresholds", thresholdJson(SkeletonMatcher.DEFAULT_THRESHOLDS));
        JsonArray array = new JsonArray();
        for (Capture capture : samples) {
            Object sampleStats = computeStats.invoke(null, (Object) readMatrix(capture));
            boolean hardPass = (boolean) hard.invoke(null, templateStats, sampleStats);
            Object score = match.invoke(null, templateStats, sampleStats);
            JsonObject sample = new JsonObject();
            sample.addProperty("id", capture.id());
            sample.add("stats", statsJson(sampleStats));
            sample.addProperty("hardPass", hardPass);
            sample.add("score", scoreJson(score));
            sample.addProperty("passesSoft",
                    hardPass && passesSoft(score, SkeletonMatcher.DEFAULT_THRESHOLDS));
            array.add(sample);
        }
        out.add("samples", array);
        return out;
    }

    private static JsonObject statsJson(Object stats) throws Exception {
        JsonObject object = new JsonObject();
        for (String name : new String[]{"nodes", "edges", "openLines", "closedLoops",
                "outerOpenLines", "innerOpenLines"}) {
            Method accessor = stats.getClass().getDeclaredMethod(name);
            accessor.setAccessible(true);
            object.addProperty(name, (int) accessor.invoke(stats));
        }
        return object;
    }

    private static JsonObject scoreJson(Object score) throws Exception {
        JsonObject object = new JsonObject();
        for (String name : new String[]{"combined", "segment", "length", "turning",
                "endpointAngle", "edit", "rotationDegrees"}) {
            Method accessor = score.getClass().getDeclaredMethod(name);
            accessor.setAccessible(true);
            object.addProperty(name, (double) accessor.invoke(score));
        }
        return object;
    }

    private static JsonObject thresholdJson(SkeletonMatcher.SoftThresholds thresholds) {
        JsonObject object = new JsonObject();
        object.addProperty("segment", thresholds.segment());
        object.addProperty("length", thresholds.length());
        object.addProperty("turning", thresholds.turning());
        object.addProperty("endpointAngle", thresholds.endpointAngle());
        object.addProperty("edit", thresholds.edit());
        return object;
    }

    private static boolean passesSoft(Object score, SkeletonMatcher.SoftThresholds thresholds)
            throws Exception {
        return (double) accessor(score, "segment") >= thresholds.segment()
                && (double) accessor(score, "length") >= thresholds.length()
                && (double) accessor(score, "turning") >= thresholds.turning()
                && (double) accessor(score, "endpointAngle") >= thresholds.endpointAngle()
                && (double) accessor(score, "edit") >= thresholds.edit();
    }

    private static Object accessor(Object value, String name) throws Exception {
        Method accessor = value.getClass().getDeclaredMethod(name);
        accessor.setAccessible(true);
        return accessor.invoke(value);
    }

    private static EvalSet evaluate(List<Capture> positives, List<Capture> nones,
                                    String splitName, List<TemplateSpec> candidates,
                                    boolean withProduction) throws IOException {
        List<SymbolTemplate> patterns = candidates.stream().map(TemplateSpec::template).toList();
        List<EvalRow> rows = new ArrayList<>();
        for (Capture capture : concat(positives, nones)) {
            int[][] raw = readMatrix(capture);
            List<SkeletonMatcher.Match> production = withProduction
                    ? MATCHER.recognize(raw) : List.of();
            Map<ResourceLocation, Double> scoreMap = SkeletonMatcher.topoShapeScores(raw, patterns);
            List<Entry> continuous = new ArrayList<>();
            for (Map.Entry<ResourceLocation, Double> entry : scoreMap.entrySet()) {
                continuous.add(new Entry(entry.getKey().toString(), entry.getValue()));
            }
            continuous.sort(Comparator.comparingDouble(Entry::score).reversed()
                    .thenComparing(Entry::id));
            boolean productionTop1 = !production.isEmpty()
                    && production.get(0).templateId().toString().equals(capture.label());
            boolean productionTop3 = production.stream().limit(3)
                    .anyMatch(m -> m.templateId().toString().equals(capture.label()));
            boolean continuousTop1 = !continuous.isEmpty()
                    && continuous.get(0).id().equals(capture.label());
            boolean continuousTop3 = continuous.stream().limit(3)
                    .anyMatch(e -> e.id().equals(capture.label()));
            int expectedRank = -1;
            for (int i = 0; i < continuous.size(); i++) {
                if (continuous.get(i).id().equals(capture.label())) {
                    expectedRank = i + 1;
                    break;
                }
            }
            rows.add(new EvalRow(capture.id(), capture.label(), splitName,
                    capture.width(), capture.height(), !production.isEmpty(),
                    production.isEmpty() ? "" : production.get(0).templateId().toString(),
                    production.isEmpty() ? 0.0 : production.get(0).confidence(),
                    productionTop1, productionTop3, continuous, continuousTop1, continuousTop3,
                    continuous.isEmpty() ? 0.0 : continuous.get(0).score(), expectedRank));
        }
        return new EvalSet(rows);
    }

    private static Summary summarize(List<EvalRow> rows) {
        int positives = 0;
        int productionTop1 = 0;
        int productionTop3 = 0;
        int productionAccepted = 0;
        int none = 0;
        int productionNoneFalseAccepts = 0;
        int continuousTop1 = 0;
        int continuousTop3 = 0;
        Map<String, int[]> perRune = new LinkedHashMap<>();
        List<Double> positiveScores = new ArrayList<>();
        List<Double> noneScores = new ArrayList<>();

        for (EvalRow row : rows) {
            if (NONE.equals(row.label())) {
                none++;
                if (row.productionAccepted()) productionNoneFalseAccepts++;
                noneScores.add(row.continuousTopScore());
                continue;
            }
            positives++;
            int[] stats = perRune.computeIfAbsent(row.label(), ignored -> new int[6]);
            stats[0]++;
            if (row.productionTop1()) {
                productionTop1++;
                stats[1]++;
            }
            if (row.productionTop3()) {
                productionTop3++;
                stats[2]++;
            }
            if (row.productionAccepted()) {
                productionAccepted++;
                stats[3]++;
            }
            if (row.continuousTop1()) {
                continuousTop1++;
                stats[4]++;
            }
            if (row.continuousTop3()) {
                continuousTop3++;
                stats[5]++;
            }
            positiveScores.add(row.continuousTopScore());
        }
        return new Summary(rows, positives, productionTop1, productionTop3,
                productionAccepted, none, productionNoneFalseAccepts,
                continuousTop1, continuousTop3, perRune, positiveScores, noneScores);
    }

    private static TopoSummary evaluateTopoDebug(List<Capture> positives, List<Capture> nones,
                                                 List<TemplateSpec> templates) throws Exception {
        List<SymbolTemplate> nativeTemplates = new ArrayList<>();
        for (TemplateSpec template : templates) {
            String name = template.id().getPath();
            int[][] pattern = TemplateLoader.loadNative(SYMBOL_DIR + name + ".png");
            nativeTemplates.add(new SymbolTemplate(
                    ResourceLocation.fromNamespaceAndPath("gyromancy", name), pattern,
                    0, true, false, SymbolRole.CENTER_SYMBOL, 0xFFFFFFFF));
        }
        Registry<SymbolTemplate> registry = registryOf(nativeTemplates);
        TopoDebugMatcher.clearCache();
        clearTopoStatsCache();

        int top1 = 0;
        int top3 = 0;
        int accepted = 0;
        int none = 0;
        int noneFalseAccepts = 0;
        int rankingTop1 = 0;
        int rankingTop3 = 0;
        Map<String, int[]> perRune = new LinkedHashMap<>();
        List<Double> positiveScores = new ArrayList<>();
        List<Double> noneScores = new ArrayList<>();
        List<TopoRow> rows = new ArrayList<>();
        for (Capture capture : concat(positives, nones)) {
            List<Match> matches = TopoDebugMatcher.recognize(readMatrix(capture), registry);
            boolean acceptedMatch = !matches.isEmpty()
                    && (matches.get(0).verdict() == Verdict.INDEXABLE
                    || matches.get(0).verdict() == Verdict.DISTORTED);
            boolean rankingTop1Match = !matches.isEmpty()
                    && matches.get(0).symbolId().toString().equals(capture.label());
            boolean top1Match = acceptedMatch && rankingTop1Match;
            boolean top3Match = false;
            for (int i = 0; i < Math.min(3, matches.size()); i++) {
                if (matches.get(i).symbolId().toString().equals(capture.label())) {
                    top3Match = true;
                    break;
                }
            }
            double topScore = matches.isEmpty() ? 0.0 : matches.get(0).score();
            rows.add(new TopoRow(capture.id(), capture.label(), topScore, acceptedMatch,
                    top1Match, top3Match, rankingTop1Match, top3Match));
            if (NONE.equals(capture.label())) {
                none++;
                noneScores.add(topScore);
                if (acceptedMatch) noneFalseAccepts++;
                continue;
            }
            positiveScores.add(topScore);
            int[] stats = perRune.computeIfAbsent(capture.label(), ignored -> new int[6]);
            stats[0]++;
            if (top1Match) {
                top1++;
                stats[1]++;
            }
            if (top3Match) {
                top3++;
                stats[2]++;
            }
            if (acceptedMatch) {
                accepted++;
                stats[3]++;
            }
            if (rankingTop1Match) {
                rankingTop1++;
                stats[4]++;
            }
            if (top3Match) {
                rankingTop3++;
                stats[5]++;
            }
        }
        return new TopoSummary(positives.size(), top1, top3, accepted, none,
                noneFalseAccepts, rankingTop1, rankingTop3, perRune,
                positiveScores, noneScores, rows);
    }

    private static Latency measureLatency(List<TemplateSpec> production,
                                          List<TemplateSpec> candidates,
                                          List<Capture> calPos,
                                          List<Capture> calNone,
                                          List<Capture> holdPos,
                                          List<Capture> testNone) throws Exception {
        List<Capture> all = concat(concat(calPos, calNone), concat(holdPos, testNone));
        all = all.stream().sorted(Comparator.comparing(Capture::id)).toList();
        List<Capture> sample = spread(all, 100);
        List<int[][]> matrices = new ArrayList<>();
        for (Capture capture : sample) matrices.add(readMatrix(capture));

        clearMatcher();
        clearTopoStatsCache();
        clearTemplateLoaderCaches();
        long coldStart = System.nanoTime();
        for (TemplateSpec template : production) {
            MATCHER.registerTemplate(template.id(), template.path(), template.thresholds());
        }
        double coldRegistrationMs = nanosToMillis(System.nanoTime() - coldStart);
        MATCHER.init();

        clearMatcher();
        long warmStart = System.nanoTime();
        for (TemplateSpec template : production) {
            MATCHER.registerTemplate(template.id(), template.path(), template.thresholds());
        }
        double warmRegistrationMs = nanosToMillis(System.nanoTime() - warmStart);

        for (int i = 0; i < 20; i++) MATCHER.recognize(matrices.get(i % matrices.size()));
        List<Double> recognitionMs = new ArrayList<>();
        for (int[][] matrix : matrices) {
            long start = System.nanoTime();
            MATCHER.recognize(matrix);
            recognitionMs.add(nanosToMillis(System.nanoTime() - start));
        }

        List<SymbolTemplate> patterns = candidates.stream().map(TemplateSpec::template).toList();
        clearTopoStatsCache();
        for (int i = 0; i < 20; i++) {
            SkeletonMatcher.topoShapeScores(matrices.get(i % matrices.size()), patterns);
        }
        List<Double> continuousMs = new ArrayList<>();
        for (int[][] matrix : matrices) {
            long start = System.nanoTime();
            SkeletonMatcher.topoShapeScores(matrix, patterns);
            continuousMs.add(nanosToMillis(System.nanoTime() - start));
        }

        return new Latency(recognitionMs, continuousMs, coldRegistrationMs,
                warmRegistrationMs, production.size(), sample.size());
    }

    private static List<TemplateSpec> productionTemplates() {
        List<TemplateSpec> templates = new ArrayList<>();
        for (Symbol symbol : ModSymbols.symbols()) {
            if (!PRODUCTION_RUNE_SET.contains(symbol.name())) continue;
            int[][] pattern = TemplateLoader.load(symbol.resourcePath());
            SymbolTemplate template = new SymbolTemplate(
                    symbol.id(), pattern, symbol.featurePoints(), symbol.allowRotation(),
                    false, symbol.role(), symbol.glyphColor());
            templates.add(new TemplateSpec(symbol.name(), symbol.id(), symbol.resourcePath(),
                    symbol.thresholds(), template));
        }
        return templates;
    }

    private static TemplateSpec shapeTemplate() {
        int[][] pattern = TemplateLoader.load(SYMBOL_DIR + "shape.png");
        SymbolTemplate template = new SymbolTemplate(
                ResourceLocation.fromNamespaceAndPath("gyromancy", "shape"), pattern,
                0, false, false, SymbolRole.CENTER_SYMBOL, 0xFFFFFFFF);
        return new TemplateSpec("shape", template.id(), SYMBOL_DIR + "shape.png",
                SkeletonMatcher.DEFAULT_THRESHOLDS, template);
    }

    private static void clearMatcher() throws Exception {
        Field templates = SkeletonMatcher.class.getDeclaredField("templates");
        templates.setAccessible(true);
        @SuppressWarnings("unchecked")
        Map<ResourceLocation, ?> map = (Map<ResourceLocation, ?>) templates.get(MATCHER);
        map.clear();
        clearTopoStatsCache();
        TopoDebugMatcher.clearCache();
    }

    private static void clearTopoStatsCache() throws Exception {
        Field cache = SkeletonMatcher.class.getDeclaredField("TOPO_STATS_CACHE");
        cache.setAccessible(true);
        @SuppressWarnings("unchecked")
        Map<ResourceLocation, ?> map = (Map<ResourceLocation, ?>) cache.get(null);
        map.clear();
    }

    private static void clearTemplateLoaderCaches() throws Exception {
        for (String name : new String[]{"cache", "nativeCache"}) {
            Field field = TemplateLoader.class.getDeclaredField(name);
            field.setAccessible(true);
            @SuppressWarnings("unchecked")
            Map<String, ?> map = (Map<String, ?>) field.get(null);
            map.clear();
        }
    }

    private static Map<String, Capture> readManifest() throws IOException {
        List<String> lines = Files.readAllLines(MANIFEST, StandardCharsets.UTF_8);
        String[] header = lines.get(0).split("\t", -1);
        Map<String, Integer> index = new HashMap<>();
        for (int i = 0; i < header.length; i++) index.put(header[i], i);
        Map<String, Capture> captures = new LinkedHashMap<>();
        for (int i = 1; i < lines.size(); i++) {
            String[] parts = lines.get(i).split("\t", -1);
            String id = parts[index.get("id")];
            String file = parts[index.get("file")];
            int width = Integer.parseInt(parts[index.get("width")]);
            int height = Integer.parseInt(parts[index.get("height")]);
            String label = parts[index.get("label")];
            captures.put(id, new Capture(id, label,
                    MANIFEST.getParent().resolve("captures").resolve(file), width, height));
        }
        return captures;
    }

    private static Split readSplit() throws IOException {
        JsonObject root = JsonParser.parseString(Files.readString(SPLIT)).getAsJsonObject();
        List<String> calibrationRunes = jsonStrings(root.getAsJsonArray("calibration_runes"));
        List<String> holdoutRunes = jsonStrings(root.getAsJsonArray("holdout_runes"));
        List<String> allRunes = new ArrayList<>(calibrationRunes);
        allRunes.addAll(holdoutRunes);
        return new Split(calibrationRunes, holdoutRunes,
                jsonStrings(root.getAsJsonArray("calibration_positive_ids")),
                jsonStrings(root.getAsJsonArray("holdout_positive_ids")),
                jsonStrings(root.getAsJsonArray("calibration_none_ids")),
                jsonStrings(root.getAsJsonArray("test_none_ids")),
                allRunes);
    }

    private static List<String> jsonStrings(JsonArray array) {
        List<String> values = new ArrayList<>();
        for (int i = 0; i < array.size(); i++) values.add(array.get(i).getAsString());
        Collections.sort(values);
        return values;
    }

    private static List<Capture> idsToCaptures(Map<String, Capture> manifest, List<String> ids) {
        List<Capture> captures = new ArrayList<>();
        for (String id : ids) {
            Capture capture = manifest.get(id);
            if (capture == null) throw new IllegalStateException("Missing manifest row " + id);
            captures.add(capture);
        }
        return captures;
    }

    private static int[][] readMatrix(Capture capture) throws IOException {
        List<String> lines = Files.readAllLines(capture.file(), StandardCharsets.UTF_8);
        int height = capture.height() > 0 ? capture.height() : lines.size();
        int width = capture.width() > 0 ? capture.width()
                : lines.stream().mapToInt(line -> line.trim().length()).max().orElse(0);
        int[][] matrix = new int[height][width];
        for (int y = 0; y < Math.min(height, lines.size()); y++) {
            String line = lines.get(y).trim();
            for (int x = 0; x < Math.min(width, line.length()); x++) {
                matrix[y][x] = line.charAt(x) == '0' ? 0 : 1;
            }
        }
        return matrix;
    }

    private static List<Capture> concat(List<Capture> first, List<Capture> second) {
        List<Capture> all = new ArrayList<>(first.size() + second.size());
        all.addAll(first);
        all.addAll(second);
        return all;
    }

    private static List<EvalRow> filter(List<EvalRow> rows, java.util.function.Predicate<EvalRow> keep) {
        return rows.stream().filter(keep).collect(Collectors.toList());
    }

    private static List<Capture> spread(List<Capture> captures, int count) {
        if (captures.size() <= count) return captures;
        List<Capture> selected = new ArrayList<>(count);
        for (int i = 0; i < count; i++) {
            selected.add(captures.get((int) ((long) i * captures.size() / count)));
        }
        return selected;
    }

    private static double percentile(List<Double> values, double percentile) {
        if (values.isEmpty()) return Double.NaN;
        List<Double> sorted = new ArrayList<>(values);
        Collections.sort(sorted);
        double position = (sorted.size() - 1) * percentile;
        int lower = (int) Math.floor(position);
        int upper = (int) Math.ceil(position);
        if (lower == upper) return sorted.get(lower);
        double fraction = position - lower;
        return sorted.get(lower) + (sorted.get(upper) - sorted.get(lower)) * fraction;
    }

    private static int countAccept(List<EvalRow> rows, double threshold, boolean none) {
        int count = 0;
        for (EvalRow row : rows) {
            if (none != NONE.equals(row.label())) continue;
            if (row.continuousTopScore() >= threshold) count++;
        }
        return count;
    }

    private static double auc(List<EvalRow> rows) {
        List<ScoreLabel> combined = new ArrayList<>();
        int positives = 0;
        int nones = 0;
        for (EvalRow row : rows) {
            boolean positive = !NONE.equals(row.label());
            if (positive) positives++;
            else nones++;
            combined.add(new ScoreLabel(row.continuousTopScore(), positive));
        }
        if (positives == 0 || nones == 0) return Double.NaN;
        combined.sort(Comparator.comparingDouble(ScoreLabel::score));
        double[] ranks = new double[combined.size()];
        int index = 0;
        while (index < combined.size()) {
            int end = index;
            while (end + 1 < combined.size()
                    && Double.compare(combined.get(end + 1).score(), combined.get(index).score()) == 0) {
                end++;
            }
            double rank = (index + 1 + end + 1) / 2.0;
            for (int i = index; i <= end; i++) ranks[i] = rank;
            index = end + 1;
        }
        double positiveRankSum = 0;
        for (int i = 0; i < combined.size(); i++) {
            if (combined.get(i).positive()) positiveRankSum += ranks[i];
        }
        return (positiveRankSum - positives * (positives + 1) / 2.0) / (positives * nones);
    }

    private static JsonObject summaryJson(Summary summary, double threshold) {
        JsonObject object = new JsonObject();
        int acceptedPositives = 0;
        int top1AmongAccepted = 0;
        int top3AmongAccepted = 0;
        for (EvalRow row : summary.rows()) {
            if (NONE.equals(row.label()) || !row.productionAccepted()) continue;
            acceptedPositives++;
            if (row.productionTop1()) top1AmongAccepted++;
            if (row.productionTop3()) top3AmongAccepted++;
        }
        object.addProperty("positives", summary.positives());
        object.addProperty("productionTop1", summary.productionTop1());
        object.addProperty("productionTop3", summary.productionTop3());
        object.addProperty("productionAccepted", summary.productionAccepted());
        object.addProperty("productionAcceptedPositives", acceptedPositives);
        object.addProperty("productionTop1AmongAccepted", top1AmongAccepted);
        object.addProperty("productionTop3AmongAccepted", top3AmongAccepted);
        object.addProperty("none", summary.none());
        object.addProperty("productionNoneFalseAccepts", summary.productionNoneFalseAccepts());
        object.addProperty("continuousTop1", summary.continuousTop1());
        object.addProperty("continuousTop3", summary.continuousTop3());
        object.addProperty("threshold", threshold);
        object.addProperty("continuousPositiveAcceptAtThreshold",
                countAccept(summary.rows(), threshold, false));
        object.addProperty("continuousNoneFalseAcceptAtThreshold",
                countAccept(summary.rows(), threshold, true));
        JsonArray perRune = new JsonArray();
        summary.perRune().entrySet().stream()
                .sorted(Map.Entry.comparingByKey())
                .forEach(entry -> {
                    int[] stats = entry.getValue();
                    JsonObject rune = new JsonObject();
                    rune.addProperty("rune", entry.getKey());
                    rune.addProperty("n", stats[0]);
                    rune.addProperty("productionTop1", stats[1]);
                    rune.addProperty("productionTop3", stats[2]);
                    rune.addProperty("productionAccepted", stats[3]);
                    rune.addProperty("continuousTop1", stats[4]);
                    rune.addProperty("continuousTop3", stats[5]);
                    perRune.add(rune);
                });
        object.add("perRune", perRune);
        return object;
    }

    private static JsonObject topoJson(TopoSummary summary, double threshold) {
        JsonObject object = new JsonObject();
        object.addProperty("positives", summary.positives());
        object.addProperty("top1", summary.top1());
        object.addProperty("top3", summary.top3());
        object.addProperty("accepted", summary.accepted());
        object.addProperty("rankingTop1", summary.rankingTop1());
        object.addProperty("rankingTop3", summary.rankingTop3());
        object.addProperty("none", summary.none());
        object.addProperty("noneFalseAccepts", summary.noneFalseAccepts());
        object.addProperty("continuousThreshold", threshold);
        object.addProperty("positiveAcceptAtThreshold",
                countTopoAccept(summary, threshold, false));
        object.addProperty("noneFalseAcceptAtThreshold",
                countTopoAccept(summary, threshold, true));
        JsonArray perRune = new JsonArray();
        summary.perRune().entrySet().stream()
                .sorted(Map.Entry.comparingByKey())
                .forEach(entry -> {
                    int[] stats = entry.getValue();
                    JsonObject rune = new JsonObject();
                    rune.addProperty("rune", entry.getKey());
                    rune.addProperty("n", stats[0]);
                    rune.addProperty("top1", stats[1]);
                    rune.addProperty("top3", stats[2]);
                    rune.addProperty("accepted", stats[3]);
                    rune.addProperty("rankingTop1", stats[4]);
                    rune.addProperty("rankingTop3", stats[5]);
                    perRune.add(rune);
                });
        object.add("perRune", perRune);
        return object;
    }

    private static int countTopoAccept(TopoSummary summary, double threshold, boolean none) {
        int count = 0;
        for (TopoRow row : summary.rows()) {
            if (none != NONE.equals(row.label())) continue;
            if (row.topScore() >= threshold) count++;
        }
        return count;
    }

    private static double aucTopo(TopoSummary summary) {
        return aucTopo(summary, false);
    }

    private static double aucTopo(TopoSummary summary, boolean excludeShape) {
        List<ScoreLabel> combined = new ArrayList<>();
        int positives = 0;
        int nones = 0;
        for (TopoRow row : summary.rows()) {
            if (excludeShape && SHAPE.equals(row.label())) continue;
            boolean positive = !NONE.equals(row.label());
            if (positive) positives++;
            else nones++;
            combined.add(new ScoreLabel(row.topScore(), positive));
        }
        if (positives == 0 || nones == 0) return Double.NaN;
        combined.sort(Comparator.comparingDouble(ScoreLabel::score));
        double[] ranks = new double[combined.size()];
        int index = 0;
        while (index < combined.size()) {
            int end = index;
            while (end + 1 < combined.size()
                    && Double.compare(combined.get(end + 1).score(), combined.get(index).score()) == 0) {
                end++;
            }
            double rank = (index + 1 + end + 1) / 2.0;
            for (int i = index; i <= end; i++) ranks[i] = rank;
            index = end + 1;
        }
        double positiveRankSum = 0;
        for (int i = 0; i < combined.size(); i++) {
            if (combined.get(i).positive()) positiveRankSum += ranks[i];
        }
        return (positiveRankSum - positives * (positives + 1) / 2.0) / (positives * nones);
    }

    private static JsonObject latencyJson(Latency latency) {
        JsonObject object = new JsonObject();
        object.addProperty("sample_count", latency.sampleCount());
        object.addProperty("template_count", latency.templateCount());
        JsonObject recognition = statsJson(latency.recognitionMs());
        object.add("productionRecognitionMs", recognition);
        object.add("topoShapeScoringMs", statsJson(latency.continuousMs()));
        object.addProperty("coldRegistrationTotalMs", latency.coldRegistrationMs());
        object.addProperty("coldRegistrationPerTemplateMs",
                latency.coldRegistrationMs() / latency.templateCount());
        object.addProperty("warmRegistrationTotalMs", latency.warmRegistrationMs());
        object.addProperty("warmRegistrationPerTemplateMs",
                latency.warmRegistrationMs() / latency.templateCount());
        return object;
    }

    private static JsonObject statsJson(List<Double> values) {
        JsonObject object = new JsonObject();
        object.addProperty("average", average(values));
        object.addProperty("median", percentile(values, 0.50));
        object.addProperty("p95", percentile(values, 0.95));
        object.addProperty("min", values.stream().mapToDouble(Double::doubleValue).min().orElse(0));
        object.addProperty("max", values.stream().mapToDouble(Double::doubleValue).max().orElse(0));
        return object;
    }

    private static double average(List<Double> values) {
        return values.stream().mapToDouble(Double::doubleValue).average().orElse(0);
    }

    private static double nanosToMillis(long nanos) {
        return nanos / 1_000_000.0;
    }

    private static void writeSamples(List<EvalRow> calibration, List<EvalRow> holdout,
                                     List<EvalRow> shapeRuntime) throws IOException {
        StringBuilder out = new StringBuilder();
        out.append("id\tsplit\tlabel\twidth\theight\tprod_accepted\tprod_best\tprod_confidence")
                .append("\tprod_top1\tprod_top3\tcont_top1\tcont_top3\tcont_top_score")
                .append("\tcont_expected_rank\tcont_top3_ids\n");
        appendSamples(out, calibration);
        appendSamples(out, holdout);
        appendSamples(out, shapeRuntime);
        Files.writeString(OUT.resolve("samples.tsv"), out.toString(), StandardCharsets.UTF_8);
    }

    private static void appendSamples(StringBuilder out, List<EvalRow> rows) {
        for (EvalRow row : rows) {
            List<String> top3 = row.continuous().stream().limit(3).map(Entry::id).toList();
            out.append(row.id()).append('\t')
                    .append(row.split()).append('\t')
                    .append(row.label()).append('\t')
                    .append(row.width()).append('\t')
                    .append(row.height()).append('\t')
                    .append(row.productionAccepted() ? 1 : 0).append('\t')
                    .append(row.productionBest()).append('\t')
                    .append(String.format(Locale.ROOT, "%.6f", row.productionConfidence())).append('\t')
                    .append(row.productionTop1() ? 1 : 0).append('\t')
                    .append(row.productionTop3() ? 1 : 0).append('\t')
                    .append(row.continuousTop1() ? 1 : 0).append('\t')
                    .append(row.continuousTop3() ? 1 : 0).append('\t')
                    .append(String.format(Locale.ROOT, "%.6f", row.continuousTopScore())).append('\t')
                    .append(row.expectedRank()).append('\t')
                    .append(String.join(",", top3)).append('\n');
        }
    }

    private static void writePerRune(Summary calibration, Summary holdout, Summary shape) throws IOException {
        StringBuilder out = new StringBuilder();
        out.append("rune\tsplit\tn\tprod_top1\tprod_top3\tprod_accepted\tcont_top1\tcont_top3\n");
        appendPerRune(out, calibration, "calibration");
        appendPerRune(out, holdout, "holdout");
        appendPerRune(out, shape, "holdout-shape-runtime");
        Files.writeString(OUT.resolve("per_rune.tsv"), out.toString(), StandardCharsets.UTF_8);
    }

    private static void appendPerRune(StringBuilder out, Summary summary, String split) {
        summary.perRune().entrySet().stream()
                .sorted(Map.Entry.comparingByKey())
                .forEach(entry -> {
                    int[] stats = entry.getValue();
                    out.append(entry.getKey()).append('\t')
                            .append(split).append('\t')
                            .append(stats[0]).append('\t')
                            .append(stats[1]).append('\t')
                            .append(stats[2]).append('\t')
                            .append(stats[3]).append('\t')
                            .append(stats[4]).append('\t')
                            .append(stats[5]).append('\n');
                });
    }

    private static String sha256(Path path) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        byte[] bytes = Files.readAllBytes(path);
        return HexFormat.of().formatHex(digest.digest(bytes)).toUpperCase(Locale.ROOT);
    }

    @SuppressWarnings("unchecked")
    private static Registry<SymbolTemplate> registryOf(List<SymbolTemplate> templates) {
        return (Registry<SymbolTemplate>) Proxy.newProxyInstance(
                ProductionBaselineAnalysisTest.class.getClassLoader(),
                new Class<?>[]{Registry.class},
                (proxy, method, args) -> switch (method.getName()) {
                    case "iterator" -> templates.iterator();
                    case "spliterator" -> templates.spliterator();
                    case "toString" -> "ProductionBaselineAnalysisRegistry";
                    case "hashCode" -> System.identityHashCode(proxy);
                    case "equals" -> proxy == args[0];
                    default -> throw new UnsupportedOperationException(method.toString());
                });
    }

    private record Capture(String id, String label, Path file, int width, int height) {}

    private record Split(List<String> calibrationRunes,
                         List<String> holdoutRunes,
                         List<String> calibrationPositiveIds,
                         List<String> holdoutPositiveIds,
                         List<String> calibrationNoneIds,
                         List<String> testNoneIds,
                         List<String> allRunes) {}

    private record TemplateSpec(String name, ResourceLocation id, String path,
                                SkeletonMatcher.SoftThresholds thresholds,
                                SymbolTemplate template) {}

    private record Entry(String id, double score) {}

    private record EvalRow(String id, String label, String split, int width, int height,
                           boolean productionAccepted, String productionBest,
                           double productionConfidence, boolean productionTop1,
                           boolean productionTop3, List<Entry> continuous,
                           boolean continuousTop1, boolean continuousTop3,
                           double continuousTopScore, int expectedRank) {}

    private record EvalSet(List<EvalRow> rows) {}

    private record Summary(List<EvalRow> rows, int positives, int productionTop1,
                           int productionTop3, int productionAccepted, int none,
                           int productionNoneFalseAccepts, int continuousTop1,
                           int continuousTop3, Map<String, int[]> perRune,
                           List<Double> positiveTopScores, List<Double> noneTopScores) {}

    private record TopoRow(String id, String label, double topScore, boolean accepted,
                           boolean top1, boolean top3, boolean rankingTop1,
                           boolean rankingTop3) {}

    private record TopoSummary(int positives, int top1, int top3, int accepted,
                               int none, int noneFalseAccepts, int rankingTop1,
                               int rankingTop3, Map<String, int[]> perRune,
                               List<Double> positiveTopScores,
                               List<Double> noneTopScores,
                               List<TopoRow> rows) {}

    private record ScoreLabel(double score, boolean positive) {}

    private record Latency(List<Double> recognitionMs, List<Double> continuousMs,
                           double coldRegistrationMs, double warmRegistrationMs,
                           int templateCount, int sampleCount) {}
}
