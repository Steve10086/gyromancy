package com.astune.gyromancy.symbol.topo;

import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.api.symbol.SymbolTemplate;
import com.astune.gyromancy.util.TemplateLoader;
import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import javax.imageio.ImageIO;
import java.awt.image.BufferedImage;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class TopoNeuralDebugMatcherTest {

    private static final String SYMBOL_DIR = "/assets/gyromancy/textures/symbol/";
    private static final String[] RUNES = {
            "arrow", "arrow_up", "circle_outer", "cross", "curl", "dark",
            "drain", "earth", "eliminate", "engaging", "fire", "fix",
            "loop", "mana", "motion", "outer_circle_1", "outer_circle_2",
            "outer_circle_3", "revert", "space", "split", "star", "water",
            "wind"
    };

    @AfterEach
    void clear() {
        TopoNeuralDebugMatcher.clearCache();
    }

    @Test
    void loadsModelAndScoresAllTemplates() throws Exception {
        List<SymbolTemplate> templates = templates();
        int[][] query = TemplateLoader.loadNative(SYMBOL_DIR + "water.png");
        float[] scores = TopoNeuralDebugMatcher.scoreForTest(query, templates);
        assertEquals(templates.size(), scores.length);
        for (float score : scores) {
            assertTrue(Float.isFinite(score), "non-finite score");
        }
        int best = 0;
        for (int i = 1; i < scores.length; i++) {
            if (scores[i] > scores[best]) best = i;
        }
        assertEquals("water", templates.get(best).id().getPath());
        long start = System.nanoTime();
        float[] cached = TopoNeuralDebugMatcher.scoreForTest(query, templates);
        long elapsedMillis = (System.nanoTime() - start) / 1_000_000;
        for (int i = 0; i < scores.length; i++) assertEquals(scores[i], cached[i], 0.005f);
        System.out.println("TOPO_LIQUID_CACHED_24_TEMPLATES_MS=" + elapsedMillis);
        boolean[] used = new boolean[scores.length];
        for (int rank = 0; rank < 3; rank++) {
            int index = -1;
            for (int i = 0; i < scores.length; i++) {
                if (used[i]) continue;
                if (index < 0 || scores[i] > scores[index]) index = i;
            }
            used[index] = true;
            System.out.println("TOPO_NN_TOP" + (rank + 1) + "="
                    + templates.get(index).id().getPath()
                    + " SCORE=" + scores[index]);
        }
    }

    @Test
    void agreesWithPytorchAndHandlesNativeSizes() throws Exception {
        List<SymbolTemplate> templates = templates();
        try (var input = getClass().getResourceAsStream("/bq_liquid_reference_masks.bin")) {
            assertTrue(input != null);
            byte[] expectedMasks = input.readAllBytes();
            assertEquals(RUNES.length * 1024, expectedMasks.length);
            for (int i = 0; i < RUNES.length; i++) {
                float[] actual = TopoDualPreprocess.image32(templates.get(i).pattern());
                int differences = 0;
                for (int p = 0; p < 1024; p++) if (actual[p] != expectedMasks[i * 1024 + p]) differences++;
                assertEquals(0, differences, "template adapter " + RUNES[i]);
            }
        }
        Map<String, List<String[]>> expected = new HashMap<>();
        try (var input = getClass().getResourceAsStream("/bq_liquid_reference.csv")) {
            assertTrue(input != null, "missing PyTorch reference fixture");
            try (var reader = new BufferedReader(new InputStreamReader(input, StandardCharsets.UTF_8))) {
                reader.readLine();
                for (String line; (line = reader.readLine()) != null;) {
                    String[] row = line.split(",");
                    expected.computeIfAbsent(row[0], ignored -> new ArrayList<>()).add(row);
                }
            }
        }
        for (String name : List.of("water", "s32", "s45", "s64", "s125")) {
            int[][] input = name.equals("water") ? TemplateLoader.loadNative(SYMBOL_DIR + "water.png")
                    : synthetic(Integer.parseInt(name.substring(1)));
            float[] scores = TopoNeuralDebugMatcher.scoreForTest(input, templates);
            assertEquals(RUNES.length, scores.length);
            List<String[]> fixture = expected.get(name);
            assertEquals(RUNES.length, fixture.size());
            for (int i = 0; i < scores.length; i++) {
                String[] row = fixture.get(i);
                assertEquals(RUNES[i], row[1]);
                if (row[2].equals("0")) assertEquals(-Float.MAX_VALUE, scores[i], name + " filtered " + RUNES[i]);
                else assertEquals(Float.parseFloat(row[3]), scores[i], 0.005f, name + " " + RUNES[i]);
            }
            assertEquals(22, (int) java.util.stream.IntStream.range(0, scores.length)
                    .filter(i -> scores[i] != -Float.MAX_VALUE).count());
        }
    }

    @Test
    void handlesVariableCandidateCountsAndRefreshesTemplateCache() throws Exception {
        List<SymbolTemplate> all = templates();
        int[][] query = TemplateLoader.loadNative(SYMBOL_DIR + "water.png");
        float[] full = TopoNeuralDebugMatcher.scoreForTest(query, all);
        for (int count : new int[]{1, 3, 22}) {
            float[] scores = TopoNeuralDebugMatcher.scoreForTest(query, all.subList(0, count));
            assertEquals(count, scores.length);
            for (int i = 0; i < count; i++) {
                assertTrue(Float.isFinite(scores[i]) && scores[i] != -Float.MAX_VALUE);
                if (full[i] != -Float.MAX_VALUE) assertEquals(full[i], scores[i], 0.005f);
            }
        }
        List<SymbolTemplate> extra = new ArrayList<>(all);
        for (int i = 0; i < 3; i++) extra.add(template("extra_" + i, all.get(i).pattern()));
        float[] extraScores = TopoNeuralDebugMatcher.scoreForTest(query, extra);
        assertEquals(27, extraScores.length);
        assertEquals(22, (int) java.util.stream.IntStream.range(0, extraScores.length)
                .filter(i -> extraScores[i] != -Float.MAX_VALUE).count());
        int[][] changed = Arrays.stream(query).map(int[]::clone).toArray(int[][]::new);
        for (int y = 0; y < changed.length; y++) for (int x = 0; x < changed[y].length / 2; x++) changed[y][x] = 0;
        SymbolTemplate reusedId = template("water", changed);
        SymbolTemplate freshId = template("fixture_changed", changed);
        float changedScore = TopoNeuralDebugMatcher.scoreForTest(query, List.of(reusedId))[0];
        float freshScore = TopoNeuralDebugMatcher.scoreForTest(query, List.of(freshId))[0];
        assertEquals(freshScore, changedScore, 0.005f, "template cache did not refresh after pattern change");
    }

    @Test
    void scorerBatchSizesPreserveScores() throws Exception {
        List<SymbolTemplate> all = templates();
        int[][] query = TemplateLoader.loadNative(SYMBOL_DIR + "water.png");
        float[] reference = TopoNeuralDebugMatcher.scoreForTest(query, all, 4);
        for (int group : new int[]{4, 8, 16}) {
            TopoNeuralDebugMatcher.scoreForTest(query, all, group);
            long[] times = new long[3];
            for (int run = 0; run < times.length; run++) {
                long started = System.nanoTime();
                float[] actual = TopoNeuralDebugMatcher.scoreForTest(query, all, group);
                times[run] = (System.nanoTime() - started) / 1_000_000;
                for (int i = 0; i < reference.length; i++) assertEquals(reference[i], actual[i], 0.005f);
            }
            Arrays.sort(times);
            System.out.println("TOPO_LIQUID_GROUP=" + group + " MEDIAN_MS=" + times[1]);
        }
    }

    @Test
    void preservesNativePixelsAndCentersSmallInputs() {
        int[][] small = new int[10][12]; small[2][3] = 1; small[7][9] = 1;
        TopoLiquidPreprocess.Frame padded = TopoLiquidPreprocess.nativeSquare(small);
        assertEquals(32, padded.side());
        assertEquals(1f, padded.pixels()[13 * 32 + 12]);
        assertEquals(1f, padded.pixels()[18 * 32 + 18]);
        assertEquals(2, (int) java.util.stream.IntStream.range(0, padded.pixels().length)
                .filter(i -> padded.pixels()[i] != 0f).count());
        int[][] large = new int[43][45]; large[0][0] = 1; large[42][44] = 1;
        TopoLiquidPreprocess.Frame original = TopoLiquidPreprocess.nativeSquare(large);
        assertEquals(45, original.side());
        assertEquals(1f, original.pixels()[45]);
        assertEquals(1f, original.pixels()[43 * 45 + 44]);
    }

    @Test
    void savesExactWinningInferenceImages(@TempDir Path directory) throws Exception {
        List<SymbolTemplate> all = templates();
        int[][] query = TemplateLoader.loadNative(SYMBOL_DIR + "water.png");
        TopoNeuralDebugMatcher.Inference result = TopoNeuralDebugMatcher.inferForTest(query, all);
        int winner = result.winner();
        for (float score : result.scores()) assertTrue(result.scores()[winner] >= score);
        assertArrayEquals(TopoLiquidPreprocess.nativeSquare(query).pixels(), result.input().pixels(), 0f);
        assertArrayEquals(TopoDualPreprocess.image32(all.get(winner).pattern()), result.template(), 0f);
        TopoNeuralDebugMatcher.Inference single = TopoNeuralDebugMatcher.inferForTest(query, List.of(all.get(winner)));
        assertArrayEquals(single.warped(), result.warped(), 0.001f, "image is not the winning template's warp");
        assertEquals(single.view(), result.view());
        Path preview = TopoLiquidDebugImages.write(directory, result, all.get(winner).id().toString(),
                "baseline", query[0].length, query.length, 123);
        Path saved = preview.getParent();
        assertTrue(Files.isRegularFile(preview));
        assertPixels(saved.resolve("input.png"), result.input().pixels(), result.input().side());
        assertPixels(saved.resolve("warped.png"), result.warped(), 32);
        assertPixels(saved.resolve("template.png"), result.template(), 32);
        String info = Files.readString(saved.resolve("info.txt"));
        assertTrue(info.contains("matched_template=" + all.get(winner).id()));
        assertTrue(info.contains("template_view_quarter_turns=" + result.view()));
        assertTrue(info.contains("inference_ms=123"));
    }

    private static void assertPixels(Path path, float[] pixels, int side) throws Exception {
        BufferedImage image = ImageIO.read(path.toFile());
        assertEquals(side, image.getWidth()); assertEquals(side, image.getHeight());
        for (int i = 0; i < pixels.length; i++) {
            int gray = 255 - Math.round(Math.max(0f, Math.min(1f, pixels[i])) * 255f);
            int rgb = image.getRGB(i % side, i / side) & 0xFFFFFF;
            assertEquals((gray << 16) | (gray << 8) | gray, rgb, path.getFileName() + " pixel " + i);
        }
    }

    private static List<SymbolTemplate> templates() {
        List<SymbolTemplate> result = new ArrayList<>();
        for (String name : RUNES) result.add(template(name, TemplateLoader.loadNative(SYMBOL_DIR + name + ".png")));
        return result;
    }

    private static SymbolTemplate template(String name, int[][] pattern) {
        return new SymbolTemplate(ResourceLocation.fromNamespaceAndPath("gyromancy", name), pattern,
                0, true, false, SymbolRole.CENTER_SYMBOL, 0xFFFFFFFF);
    }

    private static int[][] synthetic(int side) {
        int[][] image = new int[side][side];
        for (int y = 0; y < side; y++) {
            image[y][y] = 1; image[y][(y * 7 + 3) % side] = 1;
            if (y % 4 == 0) Arrays.fill(image[y], 1);
        }
        return image;
    }
}
