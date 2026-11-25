package com.astune.gyromancy.symbol.topo;

import ai.onnxruntime.OnnxTensor;
import ai.onnxruntime.OrtEnvironment;
import ai.onnxruntime.OrtException;
import ai.onnxruntime.OrtSession;
import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.symbol.SymbolMatch;
import com.astune.gyromancy.api.symbol.SymbolTemplate;
import com.astune.gyromancy.symbol.FloodFillExtractor;
import net.minecraft.core.Registry;
import net.minecraft.network.chat.Component;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;

import java.io.IOException;
import java.nio.FloatBuffer;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

/** Optional asynchronous game-side observer for the dual-angle BQ32 model. */
public final class TopoDualNeuralDebugMatcher {
    private static final String BASE = "/assets/gyromancy/ml/bq_dual_";
    private static final String[] FEATURES = {"map0", "map1", "map2", "map3", "spatial", "hist", "moments"};
    private static final int[][] SHAPES = {{32,32,32}, {64,16,16}, {96,8,8}, {128,4,4}, {128}, {8,8}, {8,3,2,2}};
    private static final int GROUP = 4;
    private static final AtomicBoolean ENABLED = new AtomicBoolean(false);
    private static final Map<ResourceLocation, CachedTemplate> CACHE = new ConcurrentHashMap<>();
    private static final ThreadPoolExecutor WORKER = new ThreadPoolExecutor(
            1, 1, 0L, TimeUnit.MILLISECONDS, new ArrayBlockingQueue<>(16), task -> {
                Thread thread = new Thread(task, "gyromancy-bq-dual-debug");
                thread.setDaemon(true);
                return thread;
            }, new ThreadPoolExecutor.AbortPolicy());
    private static volatile TopoDualNeuralDebugMatcher instance;
    private static volatile boolean initFailureLogged;

    private final OrtEnvironment environment;
    private final OrtSession encoder;
    private final OrtSession scorer;

    private TopoDualNeuralDebugMatcher() throws OrtException, IOException {
        environment = OrtEnvironment.getEnvironment();
        try (OrtSession.SessionOptions options = new OrtSession.SessionOptions()) {
            options.setOptimizationLevel(OrtSession.SessionOptions.OptLevel.BASIC_OPT);
            options.setIntraOpNumThreads(4);
            options.setInterOpNumThreads(1);
            encoder = environment.createSession(readResource(BASE + "encoder.onnx"), options);
            scorer = environment.createSession(readResource(BASE + "scorer.onnx"), options);
        }
    }

    private static byte[] readResource(String path) throws IOException {
        try (var input = TopoDualNeuralDebugMatcher.class.getResourceAsStream(path)) {
            if (input == null) throw new IOException("Model resource missing: " + path);
            return input.readAllBytes();
        }
    }

    public static boolean isEnabled() { return ENABLED.get(); }

    public static void setEnabled(boolean enabled) {
        ENABLED.set(enabled);
        if (!enabled) WORKER.getQueue().clear();
    }

    public static void clearCache() { CACHE.clear(); }

    private static TopoDualNeuralDebugMatcher get() {
        if (instance == null) synchronized (TopoDualNeuralDebugMatcher.class) {
            if (instance == null) try {
                instance = new TopoDualNeuralDebugMatcher();
            } catch (OrtException | IOException error) {
                if (!initFailureLogged) {
                    initFailureLogged = true;
                    Gyromancy.LOGGER.error("[TopoDual] Failed to initialize model", error);
                }
                return null;
            }
        }
        return instance;
    }

    public static void observe(ServerLevel level, FloodFillExtractor.ExtractedGlyph glyph,
                               List<SymbolMatch> productionMatches, Registry<SymbolTemplate> registry) {
        if (!isEnabled() || glyph.pixels().isEmpty()) return;
        int[][] raw = FloodFillExtractor.rawGlyphMatrix(glyph);
        List<SymbolTemplate> candidates = new ArrayList<>();
        for (SymbolTemplate template : registry) {
            if (template.id().getPath().startsWith("secret_text_") || template.pattern() == null
                    || template.pattern().length == 0) continue;
            candidates.add(template);
        }
        if (candidates.isEmpty()) return;
        String main = productionMatches.isEmpty() ? "none" : productionMatches.getFirst().symbolId().getPath();
        try {
            WORKER.execute(() -> {
                if (!isEnabled()) return;
                try {
                    TopoDualNeuralDebugMatcher matcher = get();
                    if (matcher == null) return;
                    long start = System.nanoTime();
                    float[] scores = matcher.score(raw, candidates);
                    Integer[] order = new Integer[scores.length];
                    for (int i = 0; i < order.length; i++) order[i] = i;
                    Arrays.sort(order, Comparator.comparingDouble((Integer i) -> scores[i]).reversed());
                    StringBuilder text = new StringBuilder("[TopoDual] in=")
                            .append(raw[0].length).append('x').append(raw.length)
                            .append(" main=").append(main);
                    for (int i = 0; i < Math.min(3, order.length); i++) {
                        text.append(" top").append(i + 1).append('=')
                                .append(candidates.get(order[i]).id().getPath()).append(' ')
                                .append(String.format(Locale.ROOT, "%.3f", scores[order[i]]));
                    }
                    text.append(" logits, ").append((System.nanoTime() - start) / 1_000_000).append("ms");
                    String message = text.toString();
                    Gyromancy.LOGGER.info(message);
                    level.getServer().execute(() -> {
                        if (!isEnabled()) return;
                        Component component = Component.literal(message);
                        for (ServerPlayer player : level.players()) player.sendSystemMessage(component);
                    });
                } catch (OrtException | RuntimeException error) {
                    Gyromancy.LOGGER.warn("[TopoDual] Inference failed", error);
                }
            });
        } catch (RejectedExecutionException busy) {
            Gyromancy.LOGGER.warn("[TopoDual] Debug queue full; skipped glyph");
        }
    }

    static float[] scoreForTest(int[][] raw, List<SymbolTemplate> templates) throws OrtException {
        TopoDualNeuralDebugMatcher matcher = get();
        if (matcher == null) throw new OrtException("dual-angle model failed to initialize");
        return matcher.score(raw, templates);
    }

    private synchronized float[] score(int[][] raw, List<SymbolTemplate> templates) throws OrtException {
        if (templates.isEmpty()) return new float[0];
        float[][] query = encode(TopoDualPreprocess.image32(raw));
        List<float[][]> features = new ArrayList<>(templates.size());
        for (SymbolTemplate template : templates) {
            int hash = Arrays.deepHashCode(template.pattern());
            CachedTemplate cached = CACHE.get(template.id());
            if (cached == null || cached.patternHash() != hash) {
                cached = new CachedTemplate(hash, encode(TopoDualPreprocess.image32(template.pattern())));
                CACHE.put(template.id(), cached);
            }
            features.add(cached.features());
        }
        float[] scores = new float[templates.size()];
        for (int start = 0; start < templates.size(); start += GROUP) {
            Map<String, OnnxTensor> inputs = new HashMap<>();
            try {
                for (int k = 0; k < FEATURES.length; k++) {
                    inputs.put("q_" + FEATURES[k], tensor(query[k], SHAPES[k], 1));
                    float[] packed = new float[query[k].length * GROUP];
                    for (int i = 0; i < GROUP; i++) {
                        int index = Math.min(start + i, templates.size() - 1);
                        System.arraycopy(features.get(index)[k], 0, packed, i * query[k].length, query[k].length);
                    }
                    inputs.put("t_" + FEATURES[k], tensor(packed, SHAPES[k], GROUP));
                }
                try (OrtSession.Result result = scorer.run(inputs)) {
                    float[] chunk = copy((OnnxTensor) result.get(0));
                    System.arraycopy(chunk, 0, scores, start, Math.min(GROUP, scores.length - start));
                }
            } finally {
                for (OnnxTensor input : inputs.values()) input.close();
            }
        }
        return scores;
    }

    private float[][] encode(float[] image) throws OrtException {
        try (OnnxTensor tensor = OnnxTensor.createTensor(environment, FloatBuffer.wrap(image), new long[]{1,1,32,32});
             OrtSession.Result result = encoder.run(Map.of("image", tensor))) {
            float[][] features = new float[FEATURES.length][];
            for (int i = 0; i < features.length; i++) features[i] = copy((OnnxTensor) result.get(i));
            return features;
        }
    }

    private OnnxTensor tensor(float[] values, int[] shape, int count) throws OrtException {
        long[] dimensions = new long[shape.length + 1]; dimensions[0] = count;
        for (int i = 0; i < shape.length; i++) dimensions[i + 1] = shape[i];
        return OnnxTensor.createTensor(environment, FloatBuffer.wrap(values), dimensions);
    }

    private static float[] copy(OnnxTensor tensor) {
        FloatBuffer buffer = tensor.getFloatBuffer();
        float[] values = new float[buffer.remaining()]; buffer.get(values); return values;
    }

    private record CachedTemplate(int patternHash, float[][] features) {}
}
