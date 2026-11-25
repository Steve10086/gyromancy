package com.astune.gyromancy.symbol;

import com.google.gson.Gson;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.concurrent.ForkJoinPool;
import java.util.function.Function;

import static com.astune.gyromancy.symbol.SyntheticEdgeGraphExportTest.extract;
import static org.junit.jupiter.api.Assertions.assertEquals;

/** Evaluates synthetic candidates through the production graph editor, assignment, and thresholds. */
class SyntheticTemplateRankingTest {
    private static final Gson GSON = new Gson();

    @Test
    @EnabledIfEnvironmentVariable(named = "GYROMANCY_EDGE_RANK_STAGE", matches = "export")
    void exportCandidateGraphs() throws Exception {
        Path directory = directory();
        var extraction = graphReader(directory);
        var banks = banks(directory, extraction);
        var byTemplate = new ArrayList<String>();
        banks.forEach((bank, rows) -> rows.forEach((name, data) ->
                byTemplate.add(GSON.toJson(new TemplateGraph(bank, name, data.graph())))));
        Files.write(directory.resolve("TEMPLATE_GRAPHS.jsonl"), byTemplate);
        parallel(directory.resolve("CANDIDATE_GRAPHS.jsonl"), queries(directory), query -> {
            var observed = extraction.apply(query.image());
            var live = new ArrayList<Candidate>();
            banks.get(query.bank()).forEach((name, data) -> {
                if (!SkeletonMatcher.passesHardLayers(data.stats(), observed.stats())) return;
                var edges = SkeletonMatcher.survivingEdges(data.stats(), observed.stats());
                live.add(new Candidate(name, edges.template(), edges.input()));
            });
            return GSON.toJson(new QueryGraph(query.id(), observed.graph(), live));
        });
    }

    @Test
    @EnabledIfEnvironmentVariable(named = "GYROMANCY_EDGE_RANK_STAGE", matches = "score")
    void rankWithCandidateCosts() throws Exception {
        Path directory = directory();
        var extraction = graphReader(directory);
        var banks = banks(directory, extraction);
        var queries = queries(directory);
        var cache = new LinkedHashMap<Integer, Query>();
        for (var query : queries) cache.put(query.id(), query);
        var costs = Files.readAllLines(directory.resolve("COSTS.jsonl"));
        assertEquals(queries.size(), costs.size());
        parallel(directory.resolve("RANKINGS.jsonl"), costs, line -> {
            var prepared = GSON.fromJson(line, QueryCosts.class);
            var query = cache.get(prepared.id());
            var input = extraction.apply(query.image()).stats();
            var candidates = new ArrayList<Ranking>();
            int next = 0;
            for (var template : banks.get(query.bank()).entrySet()) {
                var t = template.getValue().stats();
                if (!SkeletonMatcher.passesHardLayers(t, input)) continue;
                var cost = prepared.pairs().get(next++);
                assertEquals(template.getKey(), cost.name(), "candidate order for " + query.id());
                var live = SkeletonMatcher.survivingEdges(t, input);
                var original = evaluate(t, input, live, null);
                var fixed = evaluate(t, input, live, cost.fixed());
                var learned = evaluate(t, input, live, cost.learned());
                candidates.add(new Ranking(cost.name(), original, fixed, learned));
            }
            assertEquals(prepared.pairs().size(), next);
            return GSON.toJson(new Result(query.id(), candidates));
        });
    }

    @Test
    @EnabledIfEnvironmentVariable(named = "GYROMANCY_EDGE_RANK_STAGE", matches = "audit")
    void auditTopologyGate() throws Exception {
        var directory = directory();
        var banks = banks(directory);
        var data = GSON.fromJson(Files.readString(directory.resolve("DATA.json")), Source.class);
        var truth = new LinkedHashMap<Integer, CaseLabel>();
        for (var row : data.cases()) truth.put(row.id(), row);
        parallel(directory.resolve("TOPOLOGY_GATE_ROWS.jsonl"), queries(directory), query -> {
            var observed = extract(query.image()).stats();
            var templates = banks.get(query.bank());
            var expected = truth.get(query.id()).truth();
            Delta gold = delta(templates.get(expected).stats(), observed);
            int[] counts = new int[5];
            for (var template : templates.values()) {
                Delta difference = delta(template.stats(), observed);
                if (difference.exact()) counts[0]++;
                if (difference.sideSwap()) counts[1]++;
                if (difference.tail()) counts[2]++;
                if (difference.gap()) counts[3]++;
                if (difference.singleLoop()) counts[4]++;
            }
            return GSON.toJson(new GateRow(query.id(), gold, counts));
        });
    }

    @Test
    @EnabledIfEnvironmentVariable(named = "GYROMANCY_EDGE_RANK_STAGE", matches = "endpoint(-stability)?-export")
    void exportEndpointVariants() throws Exception {
        Path directory = directory();
        Path output = Files.createDirectories(endpointDirectory());
        var banks = banks(directory);
        parallel(output.resolve("CANDIDATE_GRAPHS.jsonl"), queries(directory), query -> {
            var raster = SyntheticEdgeGraphExportTest.rasterGraph(query.image());
            var primary = SkeletonMatcher.computeStats(raster.raw());
            var alternate = chooseEndpointVariant(raster, primary);
            if (alternate == null) return GSON.toJson(new VariantQuery(query.id(), null, List.of(), null, null));
            var candidates = new ArrayList<Candidate>();
            banks.get(query.bank()).forEach((name, data) -> {
                if (!SkeletonMatcher.passesHardLayers(data.stats(), alternate.graph())) return;
                var live = SkeletonMatcher.survivingEdges(data.stats(), alternate.graph());
                candidates.add(new Candidate(name, live.template(), live.input()));
            });
            return GSON.toJson(new VariantQuery(query.id(),
                    candidates.isEmpty() ? null : SyntheticEdgeGraphExportTest.exportGraph(alternate.graph(), raster),
                    candidates, alternate.kind(), alternate.witness()));
        });
    }

    @Test
    @EnabledIfEnvironmentVariable(named = "GYROMANCY_EDGE_RANK_STAGE", matches = "endpoint(-stability)?-score")
    void scoreEndpointVariants() throws Exception {
        Path directory = directory();
        var banks = banks(directory);
        var queries = new LinkedHashMap<Integer, Query>();
        for (var q : queries(directory)) queries.put(q.id(), q);
        Path output = endpointDirectory();
        var costs = Files.readAllLines(output.resolve("COSTS.jsonl"));
        assertEquals(queries.size(), costs.size());
        parallel(output.resolve("RANKINGS.jsonl"), costs, line -> {
            var prepared = GSON.fromJson(line, QueryCosts.class);
            var ranked = new ArrayList<VariantRanking>();
            if (!prepared.pairs().isEmpty()) {
                var query = queries.get(prepared.id());
                var raster = SyntheticEdgeGraphExportTest.rasterGraph(query.image());
                var primary = SkeletonMatcher.computeStats(raster.raw());
                var alternate = chooseEndpointVariant(raster, primary);
                for (var cost : prepared.pairs()) {
                    var template = banks.get(query.bank()).get(cost.name()).stats();
                    assertEquals(true, SkeletonMatcher.passesHardLayers(template, alternate.graph()));
                    assertEquals(false, SkeletonMatcher.passesHardLayers(template, primary));
                    var live = SkeletonMatcher.survivingEdges(template, alternate.graph());
                    ranked.add(new VariantRanking(cost.name(), evaluate(template, alternate.graph(), live, cost.learned())));
                }
            }
            return GSON.toJson(new VariantResult(prepared.id(), ranked));
        });
    }

    private static Path endpointDirectory() {
        return directory().resolve(stabilityAudit() ? "endpoint_stability" : "endpoint_variant");
    }

    private static boolean stabilityAudit() {
        return System.getenv("GYROMANCY_EDGE_RANK_STAGE").startsWith("endpoint-stability");
    }

    private static SyntheticEndpointVariants.Alternative chooseEndpointVariant(
            SyntheticEdgeGraphExportTest.RasterGraph raster, SkeletonMatcher.SkeletonStats primary) {
        return stabilityAudit() ? SyntheticEndpointVariants.removeUnstableLeaf(raster, primary)
                : SyntheticEndpointVariants.choose(raster, primary);
    }

    private static Delta delta(SkeletonMatcher.SkeletonStats template, SkeletonMatcher.SkeletonStats input) {
        return new Delta(input.openLines() - template.openLines(), input.closedLoops() - template.closedLoops(),
                input.outerOpenLines() - template.outerOpenLines(), input.innerOpenLines() - template.innerOpenLines());
    }

    private static Evaluation evaluate(SkeletonMatcher.SkeletonStats t, SkeletonMatcher.SkeletonStats q,
                                       SkeletonMatcher.LiveEdges live, double[][] cost) {
        if (cost != null && !live.template().isEmpty() && !live.input().isEmpty()) {
            assertEquals(live.template().size(), cost.length);
            for (double[] row : cost) assertEquals(live.input().size(), row.length);
        }
        int[] assignment = SkeletonMatcher.assignEdges(t, q, live, cost);
        var score = SkeletonMatcher.scoreAssignment(t, q, live, assignment);
        double templateLength = totalLength(t, live.template());
        double inputLength = totalLength(q, live.input());
        double matchedTemplate = 0;
        double matchedInput = 0;
        for (int i = 0; i < assignment.length; i++) {
            int j = assignment[i];
            if (i >= live.template().size() || j >= live.input().size()) continue;
            matchedTemplate += length(t, live.template().get(i));
            matchedInput += length(q, live.input().get(j));
        }
        return new Evaluation(score, SkeletonMatcher.passesSoftThresholds(SkeletonMatcher.DEFAULT_THRESHOLDS, score),
                matchedTemplate / Math.max(1, templateLength), matchedInput / Math.max(1, inputLength), assignment);
    }

    private static double totalLength(SkeletonMatcher.SkeletonStats graph, List<Integer> edges) {
        return edges.stream().mapToDouble(e -> length(graph, e)).sum();
    }

    private static double length(SkeletonMatcher.SkeletonStats graph, int edge) {
        var points = graph.preEdges().get(edge).path();
        double length = 0;
        for (int i = 1; i < points.size(); i++) {
            int[] a = points.get(i - 1), b = points.get(i);
            length += Math.hypot(a[0] - b[0], a[1] - b[1]);
        }
        return length;
    }

    private static Path directory() {
        return Path.of(System.getenv("GYROMANCY_EDGE_RANK_DIR"));
    }

    private static LinkedHashMap<String, LinkedHashMap<String, SyntheticEdgeGraphExportTest.Extracted>> banks(
            Path directory) throws Exception {
        return banks(directory, SyntheticEdgeGraphExportTest::extract);
    }

    private static Function<Path, SyntheticEdgeGraphExportTest.Extracted> graphReader(Path directory) throws Exception {
        Path edits = directory.resolve("BRANCH_EDITS.tsv");
        if (!Files.exists(edits)) return SyntheticEdgeGraphExportTest::extract;
        var choices = new LinkedHashMap<Path, List<SyntheticSkeletonEditTest.Branch>>();
        for (String line : Files.readAllLines(edits)) {
            var fields = line.split("\t", 2);
            var branches = GSON.fromJson(fields[1], SyntheticSkeletonEditTest.Branch[].class);
            choices.put(Path.of(fields[0]), Arrays.asList(branches));
        }
        return image -> SyntheticSkeletonEditTest.branchGraph(image, choices.get(image));
    }

    private static LinkedHashMap<String, LinkedHashMap<String, SyntheticEdgeGraphExportTest.Extracted>> banks(
            Path directory, Function<Path, SyntheticEdgeGraphExportTest.Extracted> extraction) throws Exception {
        var banks = new LinkedHashMap<String, LinkedHashMap<String, SyntheticEdgeGraphExportTest.Extracted>>();
        for (String line : Files.readAllLines(directory.resolve("BANKS.tsv"))) {
            var f = line.split("\t");
            banks.computeIfAbsent(f[0], ignored -> new LinkedHashMap<>()).put(f[1], extraction.apply(Path.of(f[2])));
        }
        return banks;
    }

    private static List<Query> queries(Path directory) throws Exception {
        var queries = new ArrayList<Query>();
        for (String line : Files.readAllLines(directory.resolve("CASES.tsv"))) {
            var f = line.split("\t");
            queries.add(new Query(Integer.parseInt(f[0]), f[1], Path.of(f[2])));
        }
        return queries;
    }

    private static <T> void parallel(Path output, List<T> rows, Function<T, String> work) throws Exception {
        try (var pool = new ForkJoinPool(8)) {
            var lines = pool.submit(() -> rows.parallelStream().map(work).toList()).get();
            Files.write(output, lines);
        }
    }

    private record Query(int id, String bank, Path image) {}
    private record TemplateGraph(String bank, String name, SyntheticEdgeGraphExportTest.Graph graph) {}
    private record QueryGraph(int id, SyntheticEdgeGraphExportTest.Graph graph, List<Candidate> candidates) {}
    private record Candidate(String name, List<Integer> template, List<Integer> input) {}
    private record Cost(String name, double[][] fixed, double[][] learned) {}
    private record QueryCosts(int id, List<Cost> pairs) {}
    private record Evaluation(SkeletonMatcher.MatchScore score, boolean accepted,
                              double templateCoverage, double inputCoverage, int[] assignment) {}
    private record Ranking(String name, Evaluation original, Evaluation fixed, Evaluation learned) {}
    private record Result(int id, List<Ranking> candidates) {}
    private record CaseLabel(int id, String truth) {}
    private record Source(List<CaseLabel> cases) {}
    private record GateRow(int id, Delta truth, int[] counts) {}
    private record VariantQuery(int id, SyntheticEdgeGraphExportTest.Graph graph, List<Candidate> candidates,
                                String kind, SyntheticEndpointVariants.Witness witness) {}
    private record VariantRanking(String name, Evaluation learned) {}
    private record VariantResult(int id, List<VariantRanking> candidates) {}
    private record Delta(int endpoints, int cycles, int outer, int inner) {
        boolean exact() {
            return endpoints == 0 && cycles == 0 && outer == 0 && inner == 0;
        }

        boolean sideSwap() {
            return endpoints == 0 && cycles == 0 && Math.abs(outer) == 1 && inner == -outer;
        }

        boolean tail() {
            return Math.abs(endpoints) == 1 && cycles == 0 && Math.abs(outer) + Math.abs(inner) <= 1;
        }

        boolean gap() {
            return Math.abs(cycles) == 1 && endpoints == -2 * cycles;
        }

        boolean singleLoop() {
            return endpoints == 0 && Math.abs(cycles) == 1 && outer == 0 && inner == 0;
        }
    }
}
