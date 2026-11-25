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
import java.nio.LongBuffer;
import java.nio.file.Path;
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

/** Asynchronous liquid/BQ debug observer, activated by the existing topo_neural command. */
public final class TopoNeuralDebugMatcher {
    private static final String BASE = "/assets/gyromancy/ml/bq_liquid_";
    private static final String[] FEATURES = {"map0", "map1", "map2", "map3"};
    private static final int[][] SHAPES = {{32,32,32}, {64,16,16}, {96,8,8}, {128,4,4}};
    private static final int TOKEN_SIZE = 16 * 128;
    private static final int PIXELS = 32 * 32;
    private static final int TOP_K = 22;
    private static final int GROUP = 4;
    private static final AtomicBoolean ENABLED = new AtomicBoolean(false);
    private static final Map<ResourceLocation, CachedTemplate> CACHE = new ConcurrentHashMap<>();
    private static final ThreadPoolExecutor WORKER = new ThreadPoolExecutor(
            1, 1, 0L, TimeUnit.MILLISECONDS, new ArrayBlockingQueue<>(16), task -> {
                Thread thread = new Thread(task, "gyromancy-bq-liquid-debug");
                thread.setDaemon(true);
                return thread;
            }, new ThreadPoolExecutor.AbortPolicy());
    private static volatile TopoNeuralDebugMatcher instance;
    private static volatile boolean initFailureLogged;

    private final OrtEnvironment environment;
    private final OrtSession fieldEncoder;
    private final OrtSession aligner;
    private final OrtSession mainEncoder;
    private final OrtSession scorer;

    private TopoNeuralDebugMatcher() throws OrtException, IOException {
        environment = OrtEnvironment.getEnvironment();
        try (OrtSession.SessionOptions options = new OrtSession.SessionOptions()) {
            options.setOptimizationLevel(OrtSession.SessionOptions.OptLevel.BASIC_OPT);
            options.setIntraOpNumThreads(4);
            options.setInterOpNumThreads(1);
            fieldEncoder = environment.createSession(resource(BASE + "field_encoder.onnx"), options);
            aligner = environment.createSession(resource(BASE + "aligner.onnx"), options);
            mainEncoder = environment.createSession(resource(BASE + "main_encoder.onnx"), options);
            scorer = environment.createSession(resource(BASE + "scorer.onnx"), options);
        }
    }

    private static byte[] resource(String path) throws IOException {
        try (var input = TopoNeuralDebugMatcher.class.getResourceAsStream(path)) {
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

    private static TopoNeuralDebugMatcher get() {
        if (instance == null) synchronized (TopoNeuralDebugMatcher.class) {
            if (instance == null) try {
                instance = new TopoNeuralDebugMatcher();
            } catch (OrtException | IOException error) {
                if (!initFailureLogged) {
                    initFailureLogged = true;
                    Gyromancy.LOGGER.error("[TopoNN] Failed to initialize liquid model", error);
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
                    TopoNeuralDebugMatcher matcher = get();
                    if (matcher == null) return;
                    long start = System.nanoTime();
                    Inference inference = matcher.infer(raw, candidates, GROUP);
                    long inferenceMillis = (System.nanoTime() - start) / 1_000_000;
                    if (!isEnabled()) return;
                    float[] scores = inference.scores();
                    Integer[] order = new Integer[scores.length];
                    for (int i = 0; i < order.length; i++) order[i] = i;
                    Arrays.sort(order, Comparator.comparingDouble((Integer i) -> scores[i]).reversed());
                    StringBuilder line = new StringBuilder("[TopoNN] BQ-liquid in=")
                            .append(raw[0].length).append('x').append(raw.length)
                            .append(" main=").append(main);
                    for (int i = 0; i < Math.min(3, Math.min(TOP_K, order.length)); i++) {
                        line.append(" top").append(i + 1).append('=')
                                .append(candidates.get(order[i]).id().getPath()).append(' ')
                                .append(String.format(Locale.ROOT, "%.3f", scores[order[i]]));
                    }
                    line.append(" logits, ").append(inferenceMillis).append("ms");
                    try {
                        Path preview = TopoLiquidDebugImages.write(Path.of("debug", "gyromancy", "bq-liquid"),
                                inference, candidates.get(inference.winner()).id().toString(), main,
                                raw[0].length, raw.length, inferenceMillis);
                        line.append(" image=").append(preview);
                    } catch (IOException | IllegalArgumentException error) {
                        line.append(" image_save_failed");
                        Gyromancy.LOGGER.warn("[TopoNN] Failed to save liquid debug images", error);
                    }
                    String message = line.toString();
                    Gyromancy.LOGGER.info(message);
                    level.getServer().execute(() -> {
                        if (!isEnabled()) return;
                        Component component = Component.literal(message);
                        for (ServerPlayer player : level.players()) player.sendSystemMessage(component);
                    });
                } catch (OrtException | RuntimeException error) {
                    Gyromancy.LOGGER.warn("[TopoNN] Liquid inference failed", error);
                }
            });
        } catch (RejectedExecutionException busy) {
            Gyromancy.LOGGER.warn("[TopoNN] Debug queue full; skipped glyph");
        }
    }

    static float[] scoreForTest(int[][] raw, List<SymbolTemplate> templates) throws OrtException {
        TopoNeuralDebugMatcher matcher = get();
        if (matcher == null) throw new OrtException("liquid model failed to initialize");
        return matcher.score(raw, templates);
    }

    static Inference inferForTest(int[][] raw, List<SymbolTemplate> templates) throws OrtException {
        TopoNeuralDebugMatcher matcher = get();
        if (matcher == null) throw new OrtException("liquid model failed to initialize");
        return matcher.infer(raw, templates, GROUP);
    }

    static float[] scoreForTest(int[][] raw, List<SymbolTemplate> templates, int group) throws OrtException {
        TopoNeuralDebugMatcher matcher = get();
        if (matcher == null) throw new OrtException("liquid model failed to initialize");
        if (group < 1) throw new IllegalArgumentException("group must be positive");
        return matcher.score(raw, templates, group);
    }

    private synchronized float[] score(int[][] raw, List<SymbolTemplate> templates) throws OrtException {
        return score(raw, templates, GROUP);
    }

    private synchronized float[] score(int[][] raw, List<SymbolTemplate> templates, int group) throws OrtException {
        if (templates.isEmpty()) return new float[0];
        return infer(raw, templates, group).scores();
    }

    private synchronized Inference infer(int[][] raw, List<SymbolTemplate> templates, int group) throws OrtException {
        int count = templates.size();
        if (count == 0) throw new IllegalArgumentException("no candidate templates");
        TopoLiquidPreprocess.Frame frame = TopoLiquidPreprocess.nativeSquare(raw);
        float[] queryTokens = fieldTokens(frame.pixels(), 1, frame.side());
        List<CachedTemplate> cached = new ArrayList<>(count);
        for (SymbolTemplate template : templates) {
            int hash = Arrays.deepHashCode(template.pattern());
            CachedTemplate entry = CACHE.get(template.id());
            if (entry == null || entry.patternHash() != hash) {
                entry = encodeTemplate(template.pattern(), hash);
                CACHE.put(template.id(), entry);
            }
            cached.add(entry);
        }
        float[] templateTokens = new float[count * 4 * TOKEN_SIZE];
        float[] masks = new float[count * PIXELS];
        for (int i = 0; i < count; i++) {
            System.arraycopy(cached.get(i).tokens(), 0, templateTokens, i * 4 * TOKEN_SIZE, 4 * TOKEN_SIZE);
            System.arraycopy(cached.get(i).mask(), 0, masks, i * PIXELS, PIXELS);
        }
        float[] aligned, overlap;
        long[] views;
        try (OnnxTensor query = tensor(frame.pixels(), 1, 1, frame.side(), frame.side());
             OnnxTensor queryToken = tensor(queryTokens, 1, 16, 128);
             OnnxTensor templateToken = tensor(templateTokens, count, 4, 16, 128);
             OnnxTensor target = tensor(masks, count, 1, 32, 32);
             OrtSession.Result result = aligner.run(Map.of("query", query, "query_tokens", queryToken,
                     "template_tokens", templateToken, "templates", target))) {
            aligned = copy((OnnxTensor) result.get(0));
            overlap = copy((OnnxTensor) result.get(1));
            LongBuffer buffer = ((OnnxTensor) result.get(2)).getLongBuffer();
            views = new long[buffer.remaining()]; buffer.get(views);
        }
        if (aligned.length != count * PIXELS || overlap.length != count || views.length != count)
            throw new OrtException("invalid aligner output");
        Integer[] selected = new Integer[count];
        for (int i = 0; i < count; i++) {
            if (!Float.isFinite(overlap[i])) throw new OrtException("non-finite overlap");
            selected[i] = i;
        }
        Arrays.sort(selected, Comparator.comparingDouble((Integer i) -> overlap[i]).reversed());
        int keep = Math.min(TOP_K, count);
        float[] scores = new float[count];
        Arrays.fill(scores, -Float.MAX_VALUE);
        for (int start = 0; start < keep; start += group) {
            int size = Math.min(group, keep - start);
            float[] images = new float[size * PIXELS];
            for (int i = 0; i < size; i++)
                System.arraycopy(aligned, selected[start + i] * PIXELS, images, i * PIXELS, PIXELS);
            float[][] queryMaps = mainMaps(images, size);
            Map<String, OnnxTensor> inputs = new HashMap<>();
            try {
                for (int f = 0; f < FEATURES.length; f++) {
                    int elements = queryMaps[f].length / size;
                    float[] templateMaps = new float[size * elements];
                    for (int i = 0; i < size; i++)
                        System.arraycopy(cached.get(selected[start + i]).maps()[f], 0, templateMaps, i * elements, elements);
                    inputs.put("q_" + FEATURES[f], tensor(queryMaps[f], dimensions(size, SHAPES[f])));
                    inputs.put("t_" + FEATURES[f], tensor(templateMaps, dimensions(size, SHAPES[f])));
                }
                try (OrtSession.Result result = scorer.run(inputs)) {
                    float[] chunk = copy((OnnxTensor) result.get(0));
                    if (chunk.length != size) throw new OrtException("invalid BQ score output");
                    for (int i = 0; i < size; i++) {
                        if (!Float.isFinite(chunk[i])) throw new OrtException("non-finite BQ score");
                        scores[selected[start + i]] = chunk[i];
                    }
                }
            } finally {
                for (OnnxTensor input : inputs.values()) input.close();
            }
        }
        int winner = 0;
        for (int i = 1; i < count; i++) if (scores[i] > scores[winner]) winner = i;
        float[] winningWarp = Arrays.copyOfRange(aligned, winner * PIXELS, (winner + 1) * PIXELS);
        return new Inference(scores, winner, frame, winningWarp, cached.get(winner).mask().clone(),
                overlap[winner], views[winner]);
    }

    private CachedTemplate encodeTemplate(int[][] raw, int hash) throws OrtException {
        float[] mask = TopoDualPreprocess.image32(raw);
        float[] rotations = new float[4 * PIXELS];
        System.arraycopy(mask, 0, rotations, 0, PIXELS);
        for (int k = 1; k < 4; k++) for (int y = 0; y < 32; y++) for (int x = 0; x < 32; x++)
            rotations[k * PIXELS + y * 32 + x] = rotations[(k - 1) * PIXELS + x * 32 + 31 - y];
        return new CachedTemplate(hash, mask, fieldTokens(rotations, 4, 32), mainMaps(mask, 1));
    }

    private float[] fieldTokens(float[] images, int count, int side) throws OrtException {
        try (OnnxTensor input = tensor(images, count, 1, side, side);
             OrtSession.Result result = fieldEncoder.run(Map.of("image", input))) {
            float[] tokens = copy((OnnxTensor) result.get(0));
            if (tokens.length != count * TOKEN_SIZE) throw new OrtException("invalid field token output");
            return tokens;
        }
    }

    private float[][] mainMaps(float[] images, int count) throws OrtException {
        try (OnnxTensor input = tensor(images, count, 1, 32, 32);
             OrtSession.Result result = mainEncoder.run(Map.of("image", input))) {
            float[][] maps = new float[FEATURES.length][];
            for (int i = 0; i < maps.length; i++) maps[i] = copy((OnnxTensor) result.get(i));
            return maps;
        }
    }

    private OnnxTensor tensor(float[] values, long... shape) throws OrtException {
        return OnnxTensor.createTensor(environment, FloatBuffer.wrap(values), shape);
    }

    private static long[] dimensions(int count, int[] shape) {
        long[] dimensions = new long[shape.length + 1]; dimensions[0] = count;
        for (int i = 0; i < shape.length; i++) dimensions[i + 1] = shape[i];
        return dimensions;
    }

    private static float[] copy(OnnxTensor tensor) {
        FloatBuffer buffer = tensor.getFloatBuffer();
        float[] values = new float[buffer.remaining()]; buffer.get(values); return values;
    }

    private record CachedTemplate(int patternHash, float[] mask, float[] tokens, float[][] maps) {}

    record Inference(float[] scores, int winner, TopoLiquidPreprocess.Frame input,
                     float[] warped, float[] template, float overlap, long view) {}
}
