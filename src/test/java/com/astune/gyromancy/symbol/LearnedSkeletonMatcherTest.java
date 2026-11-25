package com.astune.gyromancy.symbol;

import com.astune.gyromancy.registry.ModSymbols;
import com.astune.gyromancy.util.GeometryUtils;
import com.astune.gyromancy.util.TemplateLoader;
import com.google.gson.Gson;
import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Comparator;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ForkJoinPool;
import java.util.stream.IntStream;

import static org.junit.jupiter.api.Assertions.*;

class LearnedSkeletonMatcherTest {
    @Test
    void recognizesGameTemplatesWithTheDefaultMatchers() throws Exception {
        var symbols = ModSymbols.symbols().stream().filter(rune -> !(rune instanceof SecretTextSymbol)).toList();
        var legacyCircle = CircleOuterSymbol.INSTANCE.id();
        var registry = SkeletonMatcher.getInstance();
        registry.init();
        var bank = registry.templateImages(id -> !legacyCircle.equals(id));
        try (var matcher = LearnedSkeletonMatcher.openForTest()) {
            for (var symbol : symbols) {
                boolean circle = legacyCircle.equals(symbol.id());
                var pattern = TemplateLoader.load(symbol.resourcePath());
                var input = circle ? pattern : GeometryUtils.cropToForeground(pattern);
                var actual = LearnedSkeletonMatcher.recognize(input, registry);
                assertFalse(actual.isEmpty(), symbol.name());
                assertEquals(symbol.id(), actual.getFirst().templateId(), symbol.name());
                var expected = circle
                        ? registry.recognize(input).stream().filter(m -> legacyCircle.equals(m.templateId())).toList()
                        : LearnedSkeletonMatcher.acceptedMatches(matcher.evaluate(input, bank), id -> 0.);
                assertEquals(expected, actual, symbol.name());
            }
        }
    }

    @Test
    @EnabledIfEnvironmentVariable(named = "GYROMANCY_RUNE_PLAYTEST_REPLAY", matches = ".+")
    void matchesExpectedPlaytestDecisions() throws Exception {
        Path fixture = Path.of(System.getenv("GYROMANCY_RUNE_PLAYTEST_REPLAY"));
        ModSymbols.symbols();
        var registry = SkeletonMatcher.getInstance();
        registry.init();
        for (String row : Files.readAllLines(fixture)) {
            String[] entry = row.split("\t", 2);
            int[][] input = Files.readAllLines(Path.of(entry[1])).stream()
                    .map(line -> line.chars().map(cell -> cell - '0').toArray()).toArray(int[][]::new);
            var matches = LearnedSkeletonMatcher.recognize(input, registry);
            String actual = matches.isEmpty() ? "none" : matches.getFirst().templateId().toString();
            assertEquals(entry[0], actual, entry[1]);
        }
    }

    @Test
    void supportsPerTemplateVerifierMarginsAndTheOriginalThresholdConstructor() {
        var defaults = new SkeletonMatcher.SoftThresholds(.7, .55, .7, .7, .4);
        var adjusted = new SkeletonMatcher.SoftThresholds(.7, .55, .7, .7, .4, 1.);
        assertEquals(0., defaults.verifierMargin());
        assertEquals(defaults.edit(), adjusted.edit());
        var ratings = List.of(
                new LearnedSkeletonMatcher.Rated(id("wind"), false, 0f, 1f, .5f),
                new LearnedSkeletonMatcher.Rated(id("wind"), true, 90f, 1f, 1.5f),
                new LearnedSkeletonMatcher.Rated(id("star"), false, 0f, 1f, .5f),
                new LearnedSkeletonMatcher.Rated(id("dark"), false, 0f, 1f, -.5f));
        var matches = LearnedSkeletonMatcher.acceptedMatches(ratings,
                id -> id.equals(id("star")) ? adjusted.verifierMargin() : defaults.verifierMargin());
        assertEquals(List.of(id("wind")), matches.stream().map(SkeletonMatcher.Match::templateId).toList());
        assertEquals(90f, matches.getFirst().rotationDegrees());
    }

    @Test
    @EnabledIfEnvironmentVariable(named = "GYROMANCY_SKELETON_POSTTRAIN", matches = ".+")
    void exportPosttrainingEvidence() throws Exception {
        Path root = Path.of(System.getenv("GYROMANCY_SKELETON_POSTTRAIN"));
        String stage = System.getenv().getOrDefault("GYROMANCY_SKELETON_POSTTRAIN_ARM", "frozen");
        Map<ResourceLocation, int[][]> bank = new LinkedHashMap<>();
        for (String line : Files.readAllLines(root.resolve("BANK.tsv"))) {
            String[] entry = line.split("\t", 2);
            bank.put(id(entry[0]), SyntheticEdgeGraphExportTest.readMask(Path.of(entry[1])));
        }
        var cases = Files.readAllLines(root.resolve("CASES.tsv"));
        var gson = new Gson();
        var output = root.resolve(stage + "_EVIDENCE.jsonl");
        try (var matcher = LearnedSkeletonMatcher.openForTest(root.resolve(stage));
             var workers = new ForkJoinPool(6);
             var writer = Files.newBufferedWriter(output)) {
            for (int start = 0; start < cases.size(); start += 384) {
                int from = start;
                int end = Math.min(cases.size(), start + 384);
                var rows = workers.submit(() -> cases.subList(from, end)
                        .parallelStream().map(line -> {
                            String[] entry = line.split("\t", 2);
                            try {
                                var raw = SyntheticEdgeGraphExportTest.readMask(Path.of(entry[1]));
                                var evidence = matcher.candidates(raw, bank);
                                var scores = matcher.rate(evidence);
                                var candidates = IntStream.range(0, scores.size()).mapToObj(i -> {
                                    var c = evidence.get(i);
                                    return new Evidence(c.id().getPath(), c.info(), c.input().features(),
                                            c.input().links(), scores.get(i).strict());
                                }).toList();
                                return gson.toJson(new EvidenceRow(Integer.parseInt(entry[0]), candidates));
                            } catch (ai.onnxruntime.OrtException error) {
                                throw new IllegalStateException("Could not score " + line, error);
                            }
                        }).toList()).get();
                for (String row : rows) {
                    writer.write(row);
                    writer.newLine();
                }
                writer.flush();
            }
        }
    }

    @Test
    @EnabledIfEnvironmentVariable(named = "GYROMANCY_SKELETON_GAME_FIXTURE", matches = ".+")
    void matchesPythonCandidateScores() throws Exception {
        Path fixture = Path.of(System.getenv("GYROMANCY_SKELETON_GAME_FIXTURE"));
        FixtureCase[] cases;
        try (var reader = Files.newBufferedReader(fixture.resolve("JAVA_GAME_PARITY.json"))) {
            cases = new Gson().fromJson(reader, FixtureCase[].class);
        }
        var banks = new HashMap<String, Map<ResourceLocation, int[][]>>();
        for (String line : Files.readAllLines(fixture.resolve("template_ranking/BANKS.tsv"))) {
            String[] entry = line.split("\t", 3);
            int[][] raw = SyntheticEdgeGraphExportTest.rasterGraph(Path.of(entry[2])).raw();
            banks.computeIfAbsent(entry[0], ignored -> new LinkedHashMap<>()).put(id(entry[1]), raw);
        }
        try (var matcher = LearnedSkeletonMatcher.openForTest()) {
            for (var test : cases) {
                var actual = matcher.evaluate(SyntheticEdgeGraphExportTest.rasterGraph(Path.of(test.path)).raw(),
                        banks.get(test.bank));
                var scores = new HashMap<CandidateKey, LearnedSkeletonMatcher.Rated>();
                for (var item : actual) scores.put(new CandidateKey(item.id(), item.alternate()), item);
                var expected = new HashMap<CandidateKey, FixtureScore>();
                for (var item : test.scores) expected.put(new CandidateKey(id(item.name), item.alternate), item);
                assertEquals(expected.keySet(), scores.keySet(), "Candidate set for " + test.id);
                for (var item : expected.entrySet()) {
                    var candidate = scores.get(item.getKey());
                    String label = test.id + " " + item.getKey();
                    assertEquals(item.getValue().margins[0], candidate.balanced(), .03, label + " balanced");
                    assertEquals(item.getValue().margins[1], candidate.strict(), .03, label + " strict");
                }
                var actualWinner = actual.stream().filter(item -> item.strict() >= 0)
                        .max(Comparator.comparingDouble(LearnedSkeletonMatcher.Rated::strict))
                        .map(LearnedSkeletonMatcher.Rated::id);
                var expectedWinner = expected.entrySet().stream().filter(item -> item.getValue().margins[1] >= 0)
                        .max(Comparator.comparingDouble(item -> item.getValue().margins[1]))
                        .map(item -> item.getKey().id());
                assertEquals(expectedWinner, actualWinner, "Strict decision for " + test.id);
            }
        }
    }

    private static ResourceLocation id(String name) {
        return ResourceLocation.fromNamespaceAndPath("gyromancy", name.toLowerCase(Locale.ROOT));
    }

    private record CandidateKey(ResourceLocation id, boolean alternate) {}
    private record Evidence(String name, float[] info, float[] features, float[] links, float strict) {}
    private record EvidenceRow(int id, List<Evidence> candidates) {}
    private record FixtureCase(int id, String path, String bank, FixtureScore[] scores) {}
    private record FixtureScore(String name, boolean alternate, double[] margins) {}
}
