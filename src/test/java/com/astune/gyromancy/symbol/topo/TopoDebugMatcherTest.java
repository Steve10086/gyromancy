package com.astune.gyromancy.symbol.topo;

import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.api.symbol.SymbolTemplate;
import com.astune.gyromancy.symbol.topo.TopoDebugMatcher.Match;
import com.astune.gyromancy.symbol.topo.TopoDebugMatcher.Verdict;
import com.astune.gyromancy.util.TemplateLoader;
import net.minecraft.core.Registry;
import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import java.lang.reflect.Proxy;
import java.util.ArrayList;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assertions.assertNotEquals;

class TopoDebugMatcherTest {

    private static final String SYMBOL_DIR = "/assets/gyromancy/textures/symbol/";
    private static final String TEST_DIR = "/test_images/symbol/";

    @AfterEach
    void clearMatcherCache() {
        TopoDebugMatcher.clearCache();
    }

    @Test
    void outerCircleVariantsStayDistinctWithPixelGraph() {
        Registry<SymbolTemplate> registry = registry(
                "outer_circle_1", "outer_circle_2", "outer_circle_3");

        for (String name : new String[]{"outer_circle_1", "outer_circle_2", "outer_circle_3"}) {
            List<Match> matches = TopoDebugMatcher.recognize(
                    TemplateLoader.loadNative(SYMBOL_DIR + name + ".png"), registry);
            assertFalse(matches.isEmpty(), name);
            assertEquals(name, matches.getFirst().symbolId().getPath(), name);
            assertEquals(Verdict.INDEXABLE, matches.getFirst().verdict(),
                    () -> name + " => " + matches.getFirst());
        }
    }

    @Test
    void lowResolutionWaterIsNotIndexedAsAnUnrelatedRune() {
        Registry<SymbolTemplate> registry = registry("water", "star", "mana", "fire", "curl");
        int[][] source = TemplateLoader.loadNative(TEST_DIR + "water_1.png");
        for (int size : new int[]{8, 12, 16, 24, 32}) {
            int[][] input = BinaryResampler.cropAndResizePreserveForeground(source, size);
            List<Match> matches = TopoDebugMatcher.recognize(input, registry);
            assertFalse(matches.isEmpty(), "size=" + size);
            Match top = matches.getFirst();
            if (!top.symbolId().getPath().equals("water")) {
                assertNotEquals(Verdict.INDEXABLE, top.verdict(),
                        () -> "size=" + size + " matches=" + matches);
            }
        }
    }
    @Test
    void lowResolutionStarIsNotIndexedAsAnUnrelatedRune() {
        Registry<SymbolTemplate> registry = registry("star", "mana", "fire", "curl");
        int[][] source = TemplateLoader.loadNative(TEST_DIR + "star_1.png");
        for (int size : new int[]{8, 12, 16, 24, 32}) {
            int[][] input = BinaryResampler.cropAndResizePreserveForeground(source, size);
            List<Match> matches = TopoDebugMatcher.recognize(input, registry);
            assertFalse(matches.isEmpty(), "size=" + size);
            Match top = matches.getFirst();
            if (!top.symbolId().getPath().equals("star")) {
                assertNotEquals(Verdict.INDEXABLE, top.verdict(),
                        () -> "size=" + size + " matches=" + matches);
            }
        }
    }
    @Test
    void lowResolutionArrowIsNotIndexedAsItsTopologicalTwin() {
        Registry<SymbolTemplate> registry = registry("arrow", "drain");
        int[][] source = TemplateLoader.loadNative(TEST_DIR + "arrow_2.png");
        for (int size : new int[]{8, 12, 16, 24, 32}) {
            int[][] input = BinaryResampler.cropAndResizePreserveForeground(source, size);
            List<Match> matches = TopoDebugMatcher.recognize(input, registry);
            assertFalse(matches.isEmpty(), "size=" + size);
            Match top = matches.getFirst();
            if (!top.symbolId().getPath().equals("arrow")) {
                assertNotEquals(Verdict.INDEXABLE, top.verdict(),
                        () -> "size=" + size + " matches=" + matches);
            }
        }
    }
    @Test
    void templateLoaderKeepsLargeTestImagesIntact() {
        int[][] image = TemplateLoader.loadNative(TEST_DIR + "circle_outer_1.png");
        assertEquals(64, image.length);
        assertEquals(64, image[0].length);
    }
    @Test
    void similarTopologyDoesNotIndexTheWrongTwin() {
        Registry<SymbolTemplate> registry = registry("arrow", "drain");
        List<Match> matches = TopoDebugMatcher.recognize(
                TemplateLoader.loadNative(TEST_DIR + "arrow_1.png"), registry);
        assertFalse(matches.isEmpty());
        Match top = matches.getFirst();
        String id = top.symbolId().getPath();
        assertTrue("arrow".equals(id) || top.verdict() == Verdict.AMBIGUOUS,
                () -> "top=" + id + " => " + top);
    }
    @Test
    void loopTemplateOutranksOuterCircleVariants() {
        Registry<SymbolTemplate> registry = registry(
                "loop", "outer_circle_1", "outer_circle_2", "outer_circle_3");
        List<Match> matches = TopoDebugMatcher.recognize(
                TemplateLoader.loadNative(SYMBOL_DIR + "loop.png"), registry);
        assertFalse(matches.isEmpty());
        assertEquals("loop", matches.getFirst().symbolId().getPath(),
                () -> "top=" + matches.getFirst());
    }

    @Test
    void arrowTemplateOutranksDrain() {
        Registry<SymbolTemplate> registry = registry("arrow", "drain");
        List<Match> matches = TopoDebugMatcher.recognize(
                TemplateLoader.loadNative(SYMBOL_DIR + "arrow.png"), registry);
        assertFalse(matches.isEmpty());
        assertEquals("arrow", matches.getFirst().symbolId().getPath(),
                () -> "top=" + matches.getFirst());
    }
    @Test
    void spaceTemplateOutranksEngaging() {
        Registry<SymbolTemplate> registry = registry("space", "engaging", "dark");
        List<Match> matches = TopoDebugMatcher.recognize(
                TemplateLoader.loadNative(SYMBOL_DIR + "space.png"), registry);
        assertFalse(matches.isEmpty());
        assertEquals("space", matches.getFirst().symbolId().getPath(),
                () -> "top=" + matches.getFirst());
    }

    @Test
    void waterTemplateOutranksRevert() {
        Registry<SymbolTemplate> registry = registry("water", "revert", "fire");
        List<Match> matches = TopoDebugMatcher.recognize(
                TemplateLoader.loadNative(SYMBOL_DIR + "water.png"), registry);
        assertFalse(matches.isEmpty());
        assertEquals("water", matches.getFirst().symbolId().getPath(),
                () -> "top=" + matches.getFirst());
    }
    @Test
    void underSpecifiedRingIsNotIndexedAsAnOuterCircle() {
        Registry<SymbolTemplate> registry = registry(
                "outer_circle_1", "outer_circle_2", "outer_circle_3");
        List<Match> matches = TopoDebugMatcher.recognize(
                TemplateLoader.loadNative(SYMBOL_DIR + "loop.png"), registry);
        assertFalse(matches.isEmpty());
        assertNotEquals(Verdict.INDEXABLE, matches.getFirst().verdict(),
                () -> "top=" + matches.getFirst().symbolId());
    }

    private static Registry<SymbolTemplate> registry(String... names) {
        List<SymbolTemplate> templates = new ArrayList<>();
        for (String name : names) {
            templates.add(new SymbolTemplate(
                    ResourceLocation.fromNamespaceAndPath("gyromancy", name),
                    TemplateLoader.loadNative(SYMBOL_DIR + name + ".png"),
                    0, true, false, SymbolRole.CENTER_SYMBOL, 0xFFFFFFFF));
        }
        return registryOf(templates);
    }

    @SuppressWarnings("unchecked")
    private static Registry<SymbolTemplate> registryOf(List<SymbolTemplate> templates) {
        return (Registry<SymbolTemplate>) Proxy.newProxyInstance(
                TopoDebugMatcherTest.class.getClassLoader(),
                new Class<?>[]{Registry.class},
                (proxy, method, args) -> switch (method.getName()) {
                    case "iterator" -> templates.iterator();
                    case "spliterator" -> templates.spliterator();
                    case "toString" -> "TopoDebugMatcherTestRegistry";
                    case "hashCode" -> System.identityHashCode(proxy);
                    case "equals" -> proxy == args[0];
                    default -> throw new UnsupportedOperationException(method.toString());
                });
    }
}
