package com.astune.gyromancy.symbol.topo;

import com.astune.gyromancy.util.TemplateLoader;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

class PixelGraphMapTest {

    private static final String DIR = "/assets/gyromancy/textures/symbol/";

    @Test
    void outerCircleVariantsExposeTheirBottomLeafCountWithoutThinning() {
        assertEquals(2, leafCount("outer_circle_1"));
        assertEquals(4, leafCount("outer_circle_2"));
        assertEquals(6, leafCount("outer_circle_3"));
    }

    @Test
    void thickDrawingRoutesToSkeletonFallback() {
        int[][] image = new int[16][16];
        for (int y = 2; y < 14; y++) {
            for (int x = 2; x < 14; x++) image[y][x] = 1;
        }
        assertFalse(StrokeWidthEstimator.isThin(image));
        assertNotNull(SkeletonMap.extract(image));
    }
    @Test
    void outerCircleVariantSignaturesSeparate() {
        TopoSignature one = TopoSignature.of(PixelGraphMap.extract(
                TemplateLoader.loadNative(DIR + "outer_circle_1.png")));
        TopoSignature two = TopoSignature.of(PixelGraphMap.extract(
                TemplateLoader.loadNative(DIR + "outer_circle_2.png")));
        TopoSignature three = TopoSignature.of(PixelGraphMap.extract(
                TemplateLoader.loadNative(DIR + "outer_circle_3.png")));
        assertTrue(one.similarity(two) < one.similarity(one));
        assertTrue(one.similarity(three) < one.similarity(one));
    }

    @Test
    void indexedOuterCircleTemplatesUsePixelGraphPath() {
        for (String name : new String[]{"outer_circle_1", "outer_circle_2", "outer_circle_3"}) {
            int[][] image = TemplateLoader.loadNative(DIR + name + ".png");
            assertTrue(StrokeWidthEstimator.isThin(image), name + " should be thin");
            assertTrue(PixelGraphMap.extract(image).edgeCount() > 0, name + " should have edges");
        }
    }
    @Test
    void pureRingHasNoLeaves() {
        PixelGraphMap map = PixelGraphMap.extract(
                TemplateLoader.loadNative(DIR + "circle_outer.png"));
        assertTrue(map.edgeCount() > 0);
        assertEquals(0, TopoSignature.of(map).leafCount());
    }

    @Test
    void indexedOuterCirclesStayConnected() {
        for (String name : new String[]{"outer_circle_1", "outer_circle_2", "outer_circle_3"}) {
            PixelGraphMap map = PixelGraphMap.extract(TemplateLoader.loadNative(DIR + name + ".png"));
            assertTrue(map.edgeCount() > 0, name + " should have an edge");
            assertEquals(1, map.components(), name + " should stay connected");
        }
    }

    @Test
    void leafFeatureIsGenericNotLimitedToKnownVariantCounts() {
        int[][] image = ringWithTicks(4);
        PixelGraphMap map = PixelGraphMap.extract(image);
        TopoSignature signature = TopoSignature.of(map);
        assertEquals(4, signature.leafCount());
    }

    private static int leafCount(String name) {
        return TopoSignature.of(PixelGraphMap.extract(TemplateLoader.loadNative(DIR + name + ".png")))
                .leafCount();
    }

    private static int[][] ringWithTicks(int ticks) {
        int size = 32;
        int[][] image = new int[size][size];
        int left = 4;
        int right = 27;
        int top = 4;
        int bottom = 27;
        for (int x = left; x <= right; x++) {
            image[top][x] = 1;
            image[bottom][x] = 1;
        }
        for (int y = top; y <= bottom; y++) {
            image[y][left] = 1;
            image[y][right] = 1;
        }
        int spacing = 4;
        int start = 16 - (ticks - 1) * spacing / 2;
        for (int i = 0; i < ticks; i++) {
            int x = start + i * spacing;
            for (int y = bottom + 1; y <= bottom + 4; y++) image[y][x] = 1;
        }
        return image;
    }
}
