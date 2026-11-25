package com.astune.gyromancy.symbol;

import com.astune.gyromancy.util.GeometryPreprocessUtils;
import com.astune.gyromancy.util.GeometryPreprocessUtils.SkelEdge;
import com.astune.gyromancy.util.GeometryPreprocessUtils.SkelNode;
import com.google.gson.Gson;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ForkJoinPool;

/** Offline replay of local skeleton decisions, before the production topology gate. */
class SyntheticSkeletonEditTest {
    private static final Gson GSON = new Gson();

    @Test
    @EnabledIfEnvironmentVariable(named = "GYROMANCY_SKELETON_EDIT_DIR", matches = ".+")
    void replay() throws Exception {
        Path directory = Path.of(System.getenv("GYROMANCY_SKELETON_EDIT_DIR"));
        Path plans = directory.resolve("PLANS.jsonl");
        boolean replay = Files.exists(plans);
        List<String> requests = Files.readAllLines(directory.resolve("INPUTS.tsv"));
        List<String> decisions = replay ? Files.readAllLines(plans) : List.of();
        if (replay && requests.size() != decisions.size()) throw new IllegalStateException("Incomplete edit plans");
        try (var workers = new ForkJoinPool(8)) {
            var lines = workers.submit(() -> java.util.stream.IntStream.range(0, requests.size()).parallel().mapToObj(i -> {
                String[] fields = requests.get(i).split("\t", 2);
                int id = Integer.parseInt(fields[0]);
                var raster = SyntheticEdgeGraphExportTest.rasterGraph(Path.of(fields[1]));
                var main = SkeletonMatcher.computeStats(raster.raw());
                var nodes = new ArrayList<>(GeometryPreprocessUtils.extractNodes(raster.skeleton()));
                var edges = new ArrayList<>(GeometryPreprocessUtils.traceEdges(raster.skeleton(), nodes));
                GeometryPreprocessUtils.mergeZeroEdges(nodes, edges);
                if (!replay) return GSON.toJson(export(id, raster, main, nodes, edges));
                var plan = GSON.fromJson(decisions.get(i), Plan.class);
                if (plan.id != id) throw new IllegalStateException("Mismatched edit plan id");
                var edited = edit(raster, nodes, edges, plan.branches, plan.links);
                var split = splitAtEdits(main, edited, plan.splits);
                return GSON.toJson(new Outcome(id, signature(main),
                        signature(edit(raster, nodes, edges, plan.branches, List.of())),
                        signature(edit(raster, nodes, edges, List.of(), plan.links)),
                        signature(split), signature(edit(raster, nodes, edges, plan.oracleBranches, plan.oracleLinks)),
                        main.splitNodes().size() - main.nodes(), split.splitNodes().size() - split.nodes()));
            }).toList()).get();
            Files.write(directory.resolve(replay ? "OUTCOMES.jsonl" : "GRAPHS.jsonl"), lines);
        }
    }

    private static Export export(int id, SyntheticEdgeGraphExportTest.RasterGraph raster,
                                 SkeletonMatcher.SkeletonStats main, List<SkelNode> nodes, List<SkelEdge> edges) {
        var coordinates = nodes.stream().map(n -> new Node(n.id(), n.x(), n.y(), n.degree(), n.isEndpoint())).toList();
        var baselineCuts = main.splitNodes().stream()
                .skip(main.nodes()).map(n -> new Node(n.id(), n.x(), n.y(), n.degree(), n.isEndpoint())).toList();
        return new Export(id, raster.x0(), raster.y0(), raster.scale(), raster.reliableFrame(), signature(main),
                coordinates, edges, main.preEdges(), baselineCuts);
    }

    static SyntheticEdgeGraphExportTest.Extracted branchGraph(Path path, List<Branch> choices) {
        if (choices.isEmpty()) return SyntheticEdgeGraphExportTest.extract(path);
        var raster = SyntheticEdgeGraphExportTest.rasterGraph(path);
        var nodes = new ArrayList<>(GeometryPreprocessUtils.extractNodes(raster.skeleton()));
        var edges = new ArrayList<>(GeometryPreprocessUtils.traceEdges(raster.skeleton(), nodes));
        GeometryPreprocessUtils.mergeZeroEdges(nodes, edges);
        var stats = edit(raster, nodes, edges, choices, List.of());
        return new SyntheticEdgeGraphExportTest.Extracted(stats, SyntheticEdgeGraphExportTest.exportGraph(stats, raster));
    }

    private static SkeletonMatcher.SkeletonStats edit(SyntheticEdgeGraphExportTest.RasterGraph raster,
            List<SkelNode> originalNodes, List<SkelEdge> originalEdges, List<Branch> choices, List<Integer> links) {
        int[] groups = java.util.stream.IntStream.range(0, originalNodes.size()).toArray();
        for (int index : links) {
            var edge = originalEdges.get(index);
            int first = root(groups, edge.from()), second = root(groups, edge.to());
            groups[second] = first;
        }
        Set<Integer> remove = new HashSet<>(), preserve = new HashSet<>();
        for (Branch choice : choices) (choice.remove ? remove : preserve).add(choice.leaf);

        // Perform model decisions using the original indices, then reindex the graph once.
        int n = originalNodes.size();
        int[] remap = new int[n];
        Arrays.fill(remap, -1);
        Set<Integer> keptLeaves = new HashSet<>();
        Set<Integer> removedLeaves = new HashSet<>();
        List<SkelNode> nodes = new ArrayList<>();
        for (SkelNode node : originalNodes) {
            int representative = root(groups, node.id());
            if (remap[representative] < 0) {
                SkelNode point = originalNodes.get(representative);
                remap[representative] = nodes.size();
                nodes.add(new SkelNode(nodes.size(), point.x(), point.y(), point.degree(), point.isEndpoint()));
            }
            remap[node.id()] = remap[representative];
            if (preserve.contains(node.id())) keptLeaves.add(remap[node.id()]);
            if (remove.contains(node.id())) removedLeaves.add(remap[node.id()]);
        }
        List<SkelEdge> edges = new ArrayList<>();
        Set<Integer> connectors = new HashSet<>(links);
        int shortInternal = 2 * raster.scale();
        for (int i = 0; i < originalEdges.size(); i++) {
            SkelEdge edge = originalEdges.get(i);
            int from = remap[edge.from()], to = remap[edge.to()];
            if (from < 0 || to < 0 || connectors.contains(i)) continue;
            if (from == to && edge.from() != edge.to() && edge.length() <= shortInternal) continue;
            edges.add(new SkelEdge(from, to, edge.path()));
        }
        GeometryPreprocessUtils.pruneShortBranches(nodes, edges, 2 * raster.scale(), keptLeaves::contains, removedLeaves::contains);
        return SkeletonMatcher.statsForTracedGraph(raster.skeleton(), nodes, edges);
    }

    private static SkeletonMatcher.SkeletonStats splitAtEdits(SkeletonMatcher.SkeletonStats before,
            SkeletonMatcher.SkeletonStats after, List<Split> decisions) {
        // A cut is a point on a trace. Carry it over only if it survives the earlier graph edits.
        Set<Long> selected = new HashSet<>();
        for (Split split : decisions) {
            var path = before.preEdges().get(split.edge).path();
            for (int i : split.points) {
                int[] p = path.get(i);
                selected.add(pixelKey(p[0], p[1]));
            }
        }
        var nodes = new ArrayList<>(after.preNodes());
        for (var node : nodes) selected.remove(pixelKey(node.x(), node.y()));
        var edges = new ArrayList<SkelEdge>();
        var parents = new ArrayList<Integer>();
        for (int e = 0; e < after.edges(); e++) {
            var edge = after.preEdges().get(e);
            var points = edge.path();
            int from = edge.from(), start = 0;
            for (int i = 1; i < points.size() - 1; i++) {
                int[] p = points.get(i);
                if (!selected.remove(pixelKey(p[0], p[1]))) continue;
                int split = nodes.size();
                nodes.add(new SkelNode(split, p[0], p[1], 2, false));
                edges.add(new SkelEdge(from, split, new ArrayList<>(points.subList(start, i + 1))));
                parents.add(e);
                from = split;
                start = i;
            }
            edges.add(new SkelEdge(from, edge.to(), new ArrayList<>(points.subList(start, points.size()))));
            parents.add(e);
        }
        int[] parentEdge = parents.stream().mapToInt(Integer::intValue).toArray();
        return new SkeletonMatcher.SkeletonStats(after.nodes(), after.edges(), after.openLines(), after.closedLoops(),
                after.outerOpenLines(), after.innerOpenLines(), after.preNodes(), after.preEdges(), nodes, edges, parentEdge);
    }

    private static long pixelKey(int x, int y) {
        return ((long) x << 32) | (y & 0xFFFF_FFFFL);
    }

    private static int root(int[] groups, int id) {
        while (groups[id] != id) id = groups[id];
        return id;
    }

    private static List<Integer> signature(SkeletonMatcher.SkeletonStats stats) {
        return List.of(stats.openLines(), stats.closedLoops(), stats.outerOpenLines(), stats.innerOpenLines());
    }

    private record Node(int id, int x, int y, int degree, boolean isEndpoint) {}
    private record Export(int id, int x0, int y0, int scale, boolean reliableFrame, List<Integer> baseline,
                          List<Node> nodes, List<SkelEdge> edges, List<SkelEdge> mainEdges, List<Node> mainCuts) {}
    record Branch(int leaf, boolean remove) {}
    private record Split(int edge, List<Integer> points) {}
    private record Plan(int id, List<Branch> branches, List<Integer> links, List<Split> splits, List<Branch> oracleBranches,
                        List<Integer> oracleLinks) {}
    private record Outcome(int id, List<Integer> baseline, List<Integer> branches, List<Integer> links,
                           List<Integer> learned, List<Integer> oracle, int baselineCuts, int learnedCuts) {}
}
