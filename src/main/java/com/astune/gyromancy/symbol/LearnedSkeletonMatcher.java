package com.astune.gyromancy.symbol;

import ai.onnxruntime.OnnxTensor;
import ai.onnxruntime.OrtEnvironment;
import ai.onnxruntime.OrtException;
import ai.onnxruntime.OrtSession;
import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.util.GeometryPreprocessUtils;
import com.astune.gyromancy.util.GeometryPreprocessUtils.SkelEdge;
import com.astune.gyromancy.util.GeometryPreprocessUtils.SkelNode;
import com.astune.gyromancy.util.GeometryUtils;
import com.google.gson.Gson;
import net.minecraft.resources.ResourceLocation;

import java.io.IOException;
import java.nio.FloatBuffer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.ToDoubleFunction;

import static com.astune.gyromancy.symbol.LearnedSkeletonFeatures.*;

/** Matches runes using the original skeleton and an alternate with learned short-branch decisions. */
public final class LearnedSkeletonMatcher implements AutoCloseable {
    private static final String BASE = "/assets/gyromancy/ml/learned_skeleton/";
    private static final int PATCH = 13;
    private static final ResourceLocation LEGACY_OUTER_CIRCLE = CircleOuterSymbol.INSTANCE.id();

    private final OrtEnvironment environment = OrtEnvironment.getEnvironment();
    private final OrtSession branch, encoder, edgeCost, verifier;
    private final Config config;
    private final Map<ResourceLocation, Cached> cache = new HashMap<>();

    private LearnedSkeletonMatcher() throws IOException, OrtException {
        this(null);
    }

    private LearnedSkeletonMatcher(Path overrides) throws IOException, OrtException {
        config = new Gson().fromJson(new String(resource("config.json", overrides), StandardCharsets.UTF_8), Config.class);
        if (config == null || !(config.branch_low() < config.branch_high())) throw new IOException("Invalid learned skeleton config");
        var opened = new ArrayList<OrtSession>();
        try (var options = new OrtSession.SessionOptions()) {
            options.setOptimizationLevel(OrtSession.SessionOptions.OptLevel.BASIC_OPT);
            options.setIntraOpNumThreads(1);
            options.setInterOpNumThreads(1);
            for (String name : List.of("branch.onnx", "edge_encoder.onnx", "edge_cost.onnx", "verifier.onnx"))
                opened.add(environment.createSession(resource(name, overrides), options));
        } catch (IOException | OrtException | RuntimeException e) {
            for (var session : opened) {
                try { session.close(); } catch (OrtException closeError) { e.addSuppressed(closeError); }
            }
            throw e;
        }
        branch = opened.get(0); encoder = opened.get(1); edgeCost = opened.get(2); verifier = opened.get(3);
    }

    @Override
    public void close() throws OrtException {
        OrtException failure = null;
        for (var session : List.of(verifier, edgeCost, encoder, branch)) {
            try { session.close(); }
            catch (OrtException e) {
                if (failure == null) failure = e;
                else failure.addSuppressed(e);
            }
        }
        if (failure != null) throw failure;
    }

    static List<SkeletonMatcher.Match> recognize(int[][] raw, SkeletonMatcher registry) {
        if (!registry.initialized()) return List.of();
        long start = System.nanoTime();
        Trace input = trace(raw);
        if (input == null) return List.of();
        var circle = registry.matchOne(input.primary, LEGACY_OUTER_CIRCLE);
        if (circle != null) return List.of(circle);

        LearnedSkeletonMatcher model = RuntimeModel.INSTANCE;
        if (model == null) return List.of();
        try {
            var templates = registry.templateImages(id -> !LEGACY_OUTER_CIRCLE.equals(id));
            var ratings = model.rate(model.candidates(model.encodeTrace(raw, input), templates));
            var matches = acceptedMatches(ratings, registry::verifierMargin);
            if (Gyromancy.LOGGER.isDebugEnabled()) {
                Rated best = ratings.stream().max(Comparator.comparingDouble(Rated::strict)).orElse(null);
                Gyromancy.LOGGER.debug("[LearnedSkeleton] {}x{} match={} best_candidate={} verifier_margin={} "
                                + "branch_variant={} candidates={} elapsed_ms={}", raw[0].length, raw.length,
                        matches.isEmpty() ? "none" : matches.getFirst().templateId(),
                        best == null ? "none" : best.id(), best == null ? null : best.strict(),
                        best != null && best.alternate(), ratings.size(), (System.nanoTime() - start) / 1_000_000.);
            }
            return matches;
        } catch (OrtException | RuntimeException e) {
            Gyromancy.LOGGER.warn("[LearnedSkeleton] Rune inference failed", e);
            return List.of();
        }
    }

    static List<SkeletonMatcher.Match> acceptedMatches(List<Rated> ratings, ToDoubleFunction<ResourceLocation> threshold) {
        var accepted = new LinkedHashMap<ResourceLocation, Rated>();
        for (Rated item : ratings) {
            if (!Float.isFinite(item.strict) || item.strict < threshold.applyAsDouble(item.id)) continue;
            accepted.merge(item.id, item, (a, b) -> a.strict >= b.strict ? a : b);
        }
        return accepted.values().stream()
                .sorted(Comparator.comparingDouble(Rated::strict).reversed())
                .map(r -> new SkeletonMatcher.Match(r.id, (float) (1. / (1. + Math.exp(-r.strict))), r.rotation))
                .toList();
    }

    private static final class RuntimeModel {
        private static final LearnedSkeletonMatcher INSTANCE = load();

        private static LearnedSkeletonMatcher load() {
            try {
                return new LearnedSkeletonMatcher();
            } catch (IOException | OrtException | RuntimeException | LinkageError e) {
                Gyromancy.LOGGER.error("[LearnedSkeleton] Could not load rune models", e);
                return null;
            }
        }
    }

    static LearnedSkeletonMatcher openForTest() throws IOException, OrtException { return new LearnedSkeletonMatcher(); }
    static LearnedSkeletonMatcher openForTest(Path overrides) throws IOException, OrtException {
        return new LearnedSkeletonMatcher(overrides);
    }

    record Rated(ResourceLocation id, boolean alternate, float rotation, float balanced, float strict) {}
    private record Config(double branch_low, double branch_high) {}
    private record Tensor(float[] data, long... shape) {}
    private record Hypothesis(SkeletonMatcher.SkeletonStats stats, Graph graph, float[] tokens) {}
    private record Trace(SkeletonMatcher.SkeletonStats primary, int[][] cropped, List<SkelNode> nodes,
                         List<SkelEdge> edges, int x0, int y0, int scale, boolean reliableFrame) {}
    private record Frame(Hypothesis primary, Hypothesis alternate) {
        Hypothesis updated() { return alternate == null ? primary : alternate; }
    }
    private record Cached(int hash, Frame frame) {}
    private record BranchOption(int node, Vec leaf, Vec join, double length, double degreeLeaf, double degreeJoin) {}
    record Candidate(ResourceLocation id, float rotation, float[] info, MatchInput input) {}

    private static byte[] resource(String name, Path overrides) throws IOException {
        if (overrides != null && Files.isRegularFile(overrides.resolve(name))) {
            return Files.readAllBytes(overrides.resolve(name));
        }
        try (var input = LearnedSkeletonMatcher.class.getResourceAsStream(BASE+name)) {
            if (input == null) throw new IOException("Missing learned skeleton resource " + name);
            return input.readAllBytes();
        }
    }

    private float[] run(OrtSession model, Map<String, Tensor> args) throws OrtException {
        Map<String, OnnxTensor> feed = new HashMap<>();
        try {
            for (var entry : args.entrySet()) {
                var t = entry.getValue();
                feed.put(entry.getKey(), OnnxTensor.createTensor(environment, FloatBuffer.wrap(t.data), t.shape));
            }
            try (var result = model.run(feed)) {
                var buffer = ((OnnxTensor) result.get(0)).getFloatBuffer();
                float[] values = new float[buffer.remaining()];
                buffer.get(values);
                return values;
            }
        } finally {
            feed.values().forEach(OnnxTensor::close);
        }
    }

    private Hypothesis hypothesis(SkeletonMatcher.SkeletonStats stats, int x, int y, int k) throws OrtException {
        Graph graph = graph(stats, x, y, k);
        int n = stats.edges();
        var features = edgeInput(graph);
        float[] tokens = n == 0 ? new float[0] : run(encoder, Map.of(
                "paths", new Tensor(features.paths(), n, 2, 8, SAMPLES),
                "context", new Tensor(features.context(), n, 2, 23)));
        return new Hypothesis(stats, graph, tokens);
    }

    private static boolean hasInk(int[][] pixels) {
        if (pixels == null) return false;
        for (int[] row : pixels) for (int value : row) if (value != 0) return true;
        return false;
    }

    private static Trace trace(int[][] raw) {
        if (!hasInk(raw)) return null;
        int k = SkeletonMatcher.thinScale(raw);
        int[][] full = SkeletonMatcher.thinRaster(raw, k);
        int x0 = full[0].length, y0 = full.length, x1 = -1, y1 = -1;
        for (int y = 0; y < full.length; y++) for (int x = 0; x < full[0].length; x++) {
            if (full[y][x] == 0) continue;
            x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y);
        }
        if (x1 < 0) return null;
        int[][] cropped = GeometryUtils.cropToForeground(full);
        var nodes = new ArrayList<>(GeometryPreprocessUtils.extractNodes(cropped));
        var edges = new ArrayList<>(GeometryPreprocessUtils.traceEdges(cropped, nodes));
        GeometryPreprocessUtils.mergeZeroEdges(nodes, edges);
        var primary = pruned(cropped, nodes, edges, k, Set.of(), Set.of());
        boolean reliableFrame = cropped.length == y1-y0+1 && cropped[0].length == x1-x0+1;
        return new Trace(primary, cropped, nodes, edges, x0, y0, k, reliableFrame);
    }

    private Frame encodeTrace(int[][] raw, Trace input) throws OrtException {
        if (input == null) return null;
        Hypothesis primary = hypothesis(input.primary, input.x0, input.y0, input.scale);
        Hypothesis alternate = input.reliableFrame
                ? branchVariant(raw, input.cropped, input.nodes, input.edges, input.x0, input.y0, input.scale)
                : null;
        return new Frame(primary, alternate);
    }

    private static SkeletonMatcher.SkeletonStats pruned(int[][] cropped, List<SkelNode> nodes, List<SkelEdge> edges,
                                                        int k, Set<Integer> keep, Set<Integer> remove) {
        var graphNodes = new ArrayList<>(nodes);
        var graphEdges = new ArrayList<>(edges);
        GeometryPreprocessUtils.pruneShortBranches(graphNodes, graphEdges, 2*k, keep::contains, remove::contains);
        return SkeletonMatcher.statsForTracedGraph(cropped, graphNodes, graphEdges);
    }

    private Hypothesis branchVariant(int[][] raw, int[][] cropped, List<SkelNode> nodes, List<SkelEdge> edges,
                                     int x0, int y0, int k) throws OrtException {
        int[] degree = new int[nodes.size()];
        List<BranchOption> options = new ArrayList<>();
        for (var edge : edges) { degree[edge.from()]++; degree[edge.to()]++; }
        for (var edge : edges) {
            var a = nodes.get(edge.from());
            var b = nodes.get(edge.to());
            double length = edge.length()/(double) k;
            if (length > 4.5 || a.isEndpoint() == b.isEndpoint()) continue;
            var leaf = a.isEndpoint() ? a : b;
            var join = a.isEndpoint() ? b : a;
            options.add(new BranchOption(leaf.id(), new Vec((leaf.x()+x0+.5)/k, (leaf.y()+y0+.5)/k),
                    new Vec((join.x()+x0+.5)/k, (join.y()+y0+.5)/k), length,
                    degree[leaf.id()]/6., degree[join.id()]/6.));
        }
        int count = options.size();
        if (count == 0) return null;
        // The branch checkpoint reads the original ink and traced-pixel support in the same native frame.
        int[][] trace = new int[raw.length*k][raw[0].length*k];
        for (var edge : edges) for (int[] p : edge.path()) {
            int x = p[0]+x0, y = p[1]+y0;
            if (y >= 0 && y < trace.length && x >= 0 && x < trace[0].length) trace[y][x] = 1;
        }
        float[] x = new float[count*2*PATCH*PATCH], g = new float[count*11];
        for (int i = 0; i < count; i++) {
            BranchOption b = options.get(i);
            Vec center = b.leaf.add(b.join.scale(2.)).scale(1./3.);
            Vec axis = b.join.minus(b.leaf).unit();
            if (axis.norm() == 0.) axis = new Vec(1., 0.);
            Vec across = axis.perpendicular();
            int j = i*11;
            g[j] = (float) (b.length/12);
            g[j+1] = (float) (b.join.minus(b.leaf).norm()/12);
            g[j+2] = (float) b.degreeLeaf;
            g[j+3] = (float) b.degreeJoin;
            g[j+4] = Math.max(raw.length,raw[0].length)/48f;
            g[j+5] = (float) (Math.min(center.x(),raw[0].length-center.x())/15);
            g[j+6] = (float) (Math.min(center.y(),raw.length-center.y())/15);
            for (int py = 0; py < PATCH; py++) for (int px = 0; px < PATCH; px++) {
                Vec p = center.add(axis.scale((px-6)*.55)).add(across.scale((py-6)*.55));
                int base = 2*i*PATCH*PATCH+py*PATCH+px;
                x[base] = (float) Math.rint(255 * bilinear(raw, p.x()-.5, p.y()-.5));
                x[base+PATCH*PATCH] = (float) Math.rint(255 * bilinear(trace, p.x()*k-.5, p.y()*k-.5));
            }
        }
        float[] logits = run(branch, Map.of("patch", new Tensor(x,count,2,PATCH,PATCH), "geometry", new Tensor(g,count,11)));
        Set<Integer> keep = new HashSet<>(), remove = new HashSet<>();
        for (int i = 0; i < count; i++) {
            BranchOption b = options.get(i);
            double probability = 1. / (1. + Math.exp(-logits[i]));
            if (b.length < 2 && probability >= config.branch_high) keep.add(b.node);
            if (b.length >= 2 && probability <= config.branch_low) remove.add(b.node);
        }
        if (keep.isEmpty() && remove.isEmpty()) return null;
        return hypothesis(pruned(cropped, nodes, edges, k, keep, remove), x0, y0, k);
    }

    private static double bilinear(int[][] image, double x, double y) {
        if (x < 0 || y < 0 || y > image.length-1 || x > image[0].length-1) return 0.;
        int lowX = (int) x, lowY = (int) y, highX = Math.min(lowX+1,image[0].length-1), highY = Math.min(lowY+1,image.length-1);
        double a = x-lowX, b = y-lowY;
        return ((image[lowY][lowX] != 0 ? 1-a : 0.) + (image[lowY][highX] != 0 ? a : 0.))*(1-b)
                + ((image[highY][lowX] != 0 ? 1-a : 0.) + (image[highY][highX] != 0 ? a : 0.))*b;
    }

    private static float[] chooseTokens(float[] input, List<Integer> edges) {
        float[] selected = new float[edges.size()*160];
        for (int i = 0; i < edges.size(); i++) System.arraycopy(input, edges.get(i)*160, selected, i*160,160);
        return selected;
    }

    private Candidate candidate(ResourceLocation id, Hypothesis t, Hypothesis q, boolean alt) throws OrtException {
        if (!SkeletonMatcher.passesHardLayers(t.stats,q.stats)) return null;
        var live = SkeletonMatcher.survivingEdges(t.stats,q.stats);
        int n = live.template().size(), m = live.input().size();
        double[][] cost = new double[n][m];
        if (n > 0 && m > 0) {
            float[] cells = run(edgeCost, Map.of("template", new Tensor(chooseTokens(t.tokens,live.template()),n,2,80),
                    "query", new Tensor(chooseTokens(q.tokens,live.input()),m,2,80)));
            for (int i = 0; i < n; i++) for (int j = 0; j < m; j++) cost[i][j] = cells[i*m+j];
        }
        int[] match = SkeletonMatcher.assignEdges(t.stats, q.stats, live, cost);
        var score = SkeletonMatcher.scoreAssignment(t.stats,q.stats,live,match);
        double lt = 0., lq = 0., mt = 0., mq = 0.;
        var tt = t.stats.preEdges();
        var qq = q.stats.preEdges();
        for (int i : live.template()) lt += length(tt.get(i));
        for (int i : live.input()) lq += length(qq.get(i));
        for (int i = 0; i < Math.min(n,match.length); i++) {
            if (match[i] >= m) continue;
            mt += length(tt.get(live.template().get(i)));
            mq += length(qq.get(live.input().get(match[i])));
        }
        float[] info = {(float) score.segment(), (float) score.length(), (float) score.turning(), (float) score.endpointAngle(),
                (float) score.edit(), (float) score.combined(), (float) (mt/Math.max(1,lt)), (float) (mq/Math.max(1,lq)),
                Math.min(n,20)/20f, Math.min(m,20)/20f, alt ? 1f : 0f};
        return new Candidate(id, (float) score.rotationDegrees(), info, aligned(t.graph,q.graph,live,cost,match));
    }

    private static double length(SkelEdge edge) {
        double sum = 0;
        var points = edge.path();
        for (int i = 1; i < points.size(); i++) {
            var a = points.get(i-1);
            var b = points.get(i);
            sum += Math.hypot(b[0]-a[0],b[1]-a[1]);
        }
        return sum;
    }

    private synchronized Frame template(ResourceLocation id, int[][] raw) throws OrtException {
        int hash = Arrays.deepHashCode(raw);
        Cached entry = cache.get(id);
        if (entry != null && entry.hash == hash) return entry.frame;
        Frame frame = encodeTrace(raw, trace(raw));
        cache.put(id, new Cached(hash,frame));
        return frame;
    }

    private static boolean same(float[] a, float[] b, int length) {
        if (a.length != b.length) return false;
        for (int i = 0; i < length; i++) if (Math.abs(a[i]-b[i]) > 2e-5 + 1e-5*Math.abs(b[i])) return false;
        return true;
    }

    List<Candidate> candidates(int[][] raw, Map<ResourceLocation, int[][]> templates) throws OrtException {
        return candidates(encodeTrace(raw, trace(raw)), templates);
    }

    private List<Candidate> candidates(Frame q, Map<ResourceLocation, int[][]> templates) throws OrtException {
        if (q == null) return List.of();
        var primary = new ArrayList<Candidate>();
        var alternates = new ArrayList<Candidate>();
        for (var e : templates.entrySet()) {
            Frame t = template(e.getKey(),e.getValue());
            if (t == null) continue;
            Candidate first = candidate(e.getKey(),t.primary,q.primary,false);
            if (first != null) primary.add(first);
            if (t.alternate == null && q.alternate == null) continue;
            Candidate alt = candidate(e.getKey(),t.updated(),q.updated(),true);
            if (alt != null && (first == null || !same(first.info,alt.info,10)
                    || !same(first.input.features(),alt.input.features(),first.input.features().length)
                    || !Arrays.equals(first.input.links(),alt.input.links()))) alternates.add(alt);
        }
        primary.addAll(alternates);
        return primary;
    }

    List<Rated> evaluate(int[][] raw, Map<ResourceLocation, int[][]> templates) throws OrtException {
        return rate(candidates(raw, templates));
    }

    List<Rated> rate(List<Candidate> candidates) throws OrtException {
        int count = candidates.size();
        if (count == 0) return List.of();
        int n = candidates.stream().mapToInt(r -> r.input.size()).max().orElseThrow();
        float[] info = new float[count*11], nodes = new float[count*n*FEATURES];
        float[] links = new float[count*2*n*n], mask = new float[count*n];
        for (int i = 0; i < count; i++) {
            var c = candidates.get(i);
            int size = c.input.size();
            System.arraycopy(c.info,0,info,i*11,11);
            System.arraycopy(c.input.features(),0,nodes,i*n*FEATURES,size*FEATURES);
            Arrays.fill(mask,i*n,i*n+size,1f);
            for (int side = 0; side < 2; side++) for (int j = 0; j < size; j++)
                System.arraycopy(c.input.links(), (side*size+j)*size, links, (i*2*n+side*n+j)*n, size);
        }
        float[] values = run(verifier, Map.of("info",new Tensor(info,count,11), "edges",new Tensor(nodes,count,n,FEATURES),
                "links",new Tensor(links,count,2,n,n),"mask",new Tensor(mask,count,n)));
        List<Rated> out = new ArrayList<>();
        for (int i = 0; i < count; i++) {
            var c = candidates.get(i);
            out.add(new Rated(c.id,c.info[10] == 1.f,c.rotation,values[2*i],values[2*i+1]));
        }
        return out;
    }
}
