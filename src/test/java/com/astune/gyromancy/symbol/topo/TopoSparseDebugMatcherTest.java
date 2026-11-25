package com.astune.gyromancy.symbol.topo;

import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.api.symbol.SymbolTemplate;
import com.astune.gyromancy.util.TemplateLoader;
import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.Test;

import java.util.Arrays;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class TopoSparseDebugMatcherTest {
    private static final String ROOT = "/assets/gyromancy/textures/symbol/";

    @Test
    void loadsModelsAndSupportsFullTemplateBankAndNativeSizes() throws Exception {
        List<SymbolTemplate> templates = Arrays.stream(("arrow arrow_up circle_outer cross curl dark drain earth "
                + "eliminate engaging fire fix loop mana motion outer_circle_1 outer_circle_2 outer_circle_3 "
                + "revert space split star water wind").split(" ")).map(name -> new SymbolTemplate(
                ResourceLocation.fromNamespaceAndPath("gyromancy", name),
                TemplateLoader.load(ROOT + name + ".png"), 0, true, false, SymbolRole.UNKNOWN, 0)).toList();
        int[][] raw = TemplateLoader.loadNative(ROOT + "water.png");
        var first = TopoSparseDebugMatcher.inferForTest(raw, templates);
        assertEquals(24, first.scores().length);
        for (int i = 0; i < templates.size(); i++) {
            assertTrue(Float.isFinite(first.scores()[i]));
            assertTrue(first.turns()[i] >= 0 && first.turns()[i] < 4);
        }
        assertArrayEquals(first.scores(), TopoSparseDebugMatcher.inferForTest(raw, templates).scores(), 1e-5f);
        var single = TopoSparseDebugMatcher.inferForTest(raw, templates.subList(0, 1));
        assertEquals(first.scores()[0], single.scores()[0], 1e-4f);

        int[][] large = new int[45][45];
        for (int y = 0; y < 45; y++) large[y][20] = 1;
        Arrays.fill(large[17], 4, 38, 1);
        var nativeResult = TopoSparseDebugMatcher.inferForTest(large, templates.subList(0, 3));
        assertEquals(45, nativeResult.frame().side());
        assertEquals(3, nativeResult.scores().length);
        assertEquals(3 * 128, nativeResult.points().length);
    }
}
