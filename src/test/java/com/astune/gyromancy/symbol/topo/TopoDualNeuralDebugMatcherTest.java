package com.astune.gyromancy.symbol.topo;

import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.api.symbol.SymbolTemplate;
import com.astune.gyromancy.util.TemplateLoader;
import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import java.util.ArrayList;
import java.util.List;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class TopoDualNeuralDebugMatcherTest {
    private static final String DIR = "/assets/gyromancy/textures/symbol/";
    private static final String[] RUNES = {"arrow", "arrow_up", "circle_outer", "cross", "curl", "dark", "drain", "earth", "eliminate", "engaging", "fire", "fix", "loop", "mana", "motion", "outer_circle_1", "outer_circle_2", "outer_circle_3", "revert", "space", "split", "star", "water", "wind"};
    // Python/Pillow preprocessing followed by the frozen ONNX models.
    private static final float[] EXPECTED = {-12.84214973f, -6.22244787f, -15.19567680f, -8.91153526f, -14.44064140f, -5.39312506f, -12.76268005f, -15.59171104f, -11.36525536f, -4.97608042f, -5.30347061f, -12.32036781f, -15.52120018f, -12.70718002f, -14.17530441f, -13.70242500f, -11.86625671f, -11.48761368f, -8.68165874f, -8.13375759f, -10.09539032f, -9.81083488f, 18.14465714f, -11.65690613f};

    @AfterEach void clear() { TopoDualNeuralDebugMatcher.clearCache(); }

    @Test
    void javaRuntimeMatchesPythonAndSupportsPartialCandidateChunks() throws Exception {
        List<SymbolTemplate> templates = new ArrayList<>();
        for (String name : RUNES) templates.add(new SymbolTemplate(
                ResourceLocation.fromNamespaceAndPath("gyromancy", name),
                TemplateLoader.loadNative(DIR + name + ".png"),
                0, true, false, SymbolRole.CENTER_SYMBOL, 0xFFFFFFFF));
        int[][] query = TemplateLoader.loadNative(DIR + "water.png");
        float[] scores = TopoDualNeuralDebugMatcher.scoreForTest(query, templates);
        assertEquals(templates.size(), scores.length);
        for (int i = 0; i < scores.length; i++) {
            assertTrue(Float.isFinite(scores[i]));
            assertEquals(EXPECTED[i], scores[i], 0.003f, RUNES[i]);
        }
        for (int size : new int[]{1, 3, 5}) {
            float[] partial = TopoDualNeuralDebugMatcher.scoreForTest(query, templates.subList(0, size));
            assertEquals(size, partial.length);
            for (int i = 0; i < size; i++) assertEquals(scores[i], partial[i], 0.003f);
        }
        int best = 0;
        for (int i = 1; i < scores.length; i++) if (scores[i] > scores[best]) best = i;
        assertEquals("water", RUNES[best]);
    }
}
