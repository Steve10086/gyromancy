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

import javax.imageio.ImageIO;
import java.awt.Color;
import java.awt.RenderingHints;
import java.awt.image.BufferedImage;
import java.io.IOException;
import java.nio.FloatBuffer;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;

/** Observes the post-trained sparse BQ model on the same glyphs as the normal matcher. */
public final class TopoSparseDebugMatcher {
    private static final String RESOURCE_PREFIX = "/assets/gyromancy/ml/bq_sparse_";
    private static final String[] BANK = {"raster", "coords", "mass", "mask", "pose_tokens", "pose_detail",
            "coarse0", "coarse1", "metric", "detail0", "detail1"};
    private static final ThreadPoolExecutor WORKER = new ThreadPoolExecutor(
            1, 1, 0L, TimeUnit.MILLISECONDS, new ArrayBlockingQueue<>(16), task -> {
        Thread thread = new Thread(task, "gyromancy-bq-sparse-debug");
        thread.setDaemon(true);
        return thread;
    });
    private static volatile boolean enabled;
    private static TopoSparseDebugMatcher instance;

    private final OrtEnvironment environment = OrtEnvironment.getEnvironment();
    private final OrtSession encoder;
    private final OrtSession scorer;
    private final Map<ResourceLocation, CachedTemplate> cache = new HashMap<>();

    private TopoSparseDebugMatcher() throws IOException, OrtException {
        byte[] encoderData = readResource("template.onnx");
        byte[] scorerData = readResource("scorer.onnx");
        try (var options = new OrtSession.SessionOptions()) {
            options.setIntraOpNumThreads(4);
            options.setInterOpNumThreads(1);
            encoder = environment.createSession(encoderData, options);
            try {
                scorer = environment.createSession(scorerData, options);
            } catch (OrtException error) {
                encoder.close();
                throw error;
            }
        }
    }

    private static byte[] readResource(String file) throws IOException {
        try (var input = TopoSparseDebugMatcher.class.getResourceAsStream(RESOURCE_PREFIX + file)) {
            if (input == null) throw new IOException("Missing sparse BQ model resource " + file);
            return input.readAllBytes();
        }
    }

    private static synchronized TopoSparseDebugMatcher get() throws IOException, OrtException {
        if (instance == null) instance = new TopoSparseDebugMatcher();
        return instance;
    }

    public static void setEnabled(boolean state) {
        enabled = state;
        if (!state) WORKER.getQueue().clear();
    }

    public static void observe(ServerLevel level, FloodFillExtractor.ExtractedGlyph glyph,
                               List<SymbolMatch> production, Registry<SymbolTemplate> registry) {
        if (!enabled || glyph.pixels().isEmpty()) return;
        int[][] raw = FloodFillExtractor.rawGlyphMatrix(glyph);
        List<SymbolTemplate> templates = new ArrayList<>();
        for (SymbolTemplate template : registry) {
            if (!template.id().getPath().startsWith("secret_text_")
                    && template.pattern() != null && template.pattern().length > 0) {
                templates.add(template);
            }
        }
        if (templates.isEmpty()) return;
        String main = production.isEmpty() ? "none" : production.getFirst().symbolId().getPath();
        try {
            WORKER.execute(() -> report(level, raw, templates, main));
        } catch (RejectedExecutionException busy) {
            Gyromancy.LOGGER.warn("[TopoSparse] Debug queue full; skipped glyph");
        }
    }

    private static void report(ServerLevel level, int[][] raw, List<SymbolTemplate> templates, String main) {
        if (!enabled) return;
        try {
            var matcher = get();
            long start = System.nanoTime();
            Inference result = matcher.infer(raw, templates);
            long millis = (System.nanoTime() - start) / 1_000_000;
            Integer[] order = new Integer[templates.size()];
            for (int i = 0; i < order.length; i++) order[i] = i;
            Arrays.sort(order, Comparator.comparingDouble((Integer i) -> result.scores()[i]).reversed());
            StringBuilder line = new StringBuilder("[TopoSparse] input=")
                    .append(raw[0].length).append('x').append(raw.length).append(" main=").append(main);
            for (int i = 0; i < Math.min(3, order.length); i++) {
                int k = order[i];
                line.append(String.format(Locale.ROOT, " top%d=%s %.3f [%d°]", i + 1,
                        templates.get(k).id().getPath(), result.scores()[k], 90 * result.turns()[k]));
            }
            line.append(" ").append(millis).append("ms");
            try {
                line.append(" image=").append(preview(result, order[0], templates.get(order[0]).id().getPath()));
            } catch (IOException error) {
                Gyromancy.LOGGER.warn("[TopoSparse] Could not save preview", error);
            }
            String message = line.toString();
            Gyromancy.LOGGER.info(message);
            level.getServer().execute(() -> {
                if (enabled) level.players().forEach(player -> player.sendSystemMessage(Component.literal(message)));
            });
        } catch (IOException | OrtException | RuntimeException error) {
            Gyromancy.LOGGER.warn("[TopoSparse] Inference failed", error);
        }
    }

    static Inference inferForTest(int[][] raw, List<SymbolTemplate> templates) throws IOException, OrtException {
        return get().infer(raw, templates);
    }

    private synchronized Inference infer(int[][] raw, List<SymbolTemplate> templates) throws OrtException {
        var frame = TopoLiquidPreprocess.nativeSquare(raw);
        var candidates = new ArrayList<CachedTemplate>(templates.size());
        for (SymbolTemplate template : templates) candidates.add(encode(template));
        Map<String, OnnxTensor> inputs = new HashMap<>();
        try {
            inputs.put("image", tensor(frame.pixels(), 1, 1, frame.side(), frame.side()));
            for (int i = 0; i < BANK.length; i++) {
                Packed first = candidates.getFirst().values()[i];
                long[] shape = new long[first.shape().length + 1];
                shape[0] = candidates.size();
                System.arraycopy(first.shape(), 0, shape, 1, first.shape().length);
                int size = first.data().length;
                float[] flat = new float[Math.multiplyExact(candidates.size(), size)];
                for (int j = 0; j < candidates.size(); j++) {
                    System.arraycopy(candidates.get(j).values()[i].data(), 0, flat, j * size, size);
                }
                inputs.put(BANK[i], tensor(flat, shape));
            }
            try (var result = scorer.run(inputs)) {
                float[] scores = floats((OnnxTensor) result.get(0));
                float[] points = floats((OnnxTensor) result.get(2));
                float[] mask = floats((OnnxTensor) result.get(3));
                var rotations = ((OnnxTensor) result.get(1)).getLongBuffer();
                long[] turns = new long[rotations.remaining()];
                rotations.get(turns);
                int count = templates.size();
                if (scores.length != count || turns.length != count || points.length != 128 * count
                        || mask.length != 64 * count) {
                    throw new OrtException("Unexpected sparse BQ output shapes");
                }
                for (float score : scores) if (!Float.isFinite(score)) {
                    throw new OrtException("Non-finite sparse BQ score");
                }
                return new Inference(frame, scores, turns, points, mask,
                        candidates.stream().map(CachedTemplate::image).toArray(float[][]::new));
            }
        } finally {
            inputs.values().forEach(OnnxTensor::close);
        }
    }

    private CachedTemplate encode(SymbolTemplate template) throws OrtException {
        float[] image = TopoDualPreprocess.image32(template.pattern());
        CachedTemplate known = cache.get(template.id());
        if (known != null && Arrays.equals(image, known.image())) return known;
        try (var input = tensor(image, 1, 1, 32, 32); var result = encoder.run(Map.of("image", input))) {
            Packed[] values = new Packed[BANK.length];
            for (int i = 0; i < values.length; i++) {
                OnnxTensor output = (OnnxTensor) result.get(i);
                values[i] = new Packed(floats(output), output.getInfo().getShape());
            }
            var saved = new CachedTemplate(image, values);
            cache.put(template.id(), saved);
            return saved;
        }
    }

    private OnnxTensor tensor(float[] values, long... dimensions) throws OrtException {
        return OnnxTensor.createTensor(environment, FloatBuffer.wrap(values), dimensions);
    }

    private static float[] floats(OnnxTensor tensor) {
        FloatBuffer buffer = tensor.getFloatBuffer();
        float[] values = new float[buffer.remaining()];
        buffer.get(values);
        return values;
    }

    private static Path preview(Inference result, int winner, String templateId) throws IOException {
        var frame = result.frame();
        BufferedImage input = TopoLiquidDebugImages.image(frame.pixels(), frame.side());
        float[] rotated = result.templates()[winner];
        for (int k = 0; k < result.turns()[winner]; k++) {
            float[] next = new float[32 * 32];
            for (int y = 0; y < 32; y++) for (int x = 0; x < 32; x++) {
                next[y * 32 + x] = rotated[(31 - x) * 32 + y];
            }
            rotated = next;
        }
        BufferedImage template = TopoLiquidDebugImages.image(rotated, 32);
        BufferedImage sheet = new BufferedImage(832, 312, BufferedImage.TYPE_INT_RGB);
        var g = sheet.createGraphics();
        try {
            g.setColor(Color.WHITE);
            g.fillRect(0, 0, sheet.getWidth(), sheet.getHeight());
            g.setColor(Color.BLACK);
            g.drawString("Matched: " + templateId, 12, 18);
            g.drawString("Input", 12, 40);
            g.drawString("Foreground read points", 284, 40);
            g.drawString("Selected template view", 556, 40);
            g.setRenderingHint(RenderingHints.KEY_INTERPOLATION, RenderingHints.VALUE_INTERPOLATION_NEAREST_NEIGHBOR);
            g.drawImage(input, 12, 48, 256, 256, null);
            g.drawImage(input, 284, 48, 256, 256, null);
            g.drawImage(template, 556, 48, 256, 256, null);
            g.setColor(new Color(32, 113, 190, 215));
            for (int i = 0; i < 64; i++) {
                if (result.mask()[winner * 64 + i] < .5f) continue;
                float x = result.points()[winner * 128 + 2 * i];
                float y = result.points()[winner * 128 + 2 * i + 1];
                if (Math.abs(x) <= 1 && Math.abs(y) <= 1) {
                    g.fillOval(281 + Math.round((x + 1) * 128), 45 + Math.round((y + 1) * 128), 6, 6);
                }
            }
        } finally {
            g.dispose();
        }
        Path folder = Files.createDirectories(Path.of("debug", "gyromancy", "bq-sparse"));
        Path file = Files.createTempFile(folder, "match_" + templateId.replaceAll("[^A-Za-z0-9_-]", "_") + "_", ".png");
        if (!ImageIO.write(sheet, "png", file.toFile())) throw new IOException("PNG writer unavailable");
        return file.toAbsolutePath().normalize();
    }

    private record Packed(float[] data, long[] shape) {}
    private record CachedTemplate(float[] image, Packed[] values) {}

    record Inference(TopoLiquidPreprocess.Frame frame, float[] scores, long[] turns,
                     float[] points, float[] mask, float[][] templates) {}
}
