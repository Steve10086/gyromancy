package com.astune.gyromancy.symbol.topo;

import com.astune.gyromancy.util.TemplateLoader;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

class TopoSignatureTest {

    private static final String SYMBOL_DIR = "/assets/gyromancy/textures/symbol/";

    @Test
    void templateMatchesItselfPerfectly() {
        int[][] star = TemplateLoader.loadNative(SYMBOL_DIR + "star.png");
        TopoSignature signature = TopoSignature.of(BoundaryMap.extract(star));

        assertEquals(1.0, signature.similarity(signature), 1.0E-9);
    }

    @Test
    void translationDoesNotChangeTopology() {
        int[][] star = TemplateLoader.loadNative(SYMBOL_DIR + "star.png");
        int[][] shifted = shift(star, 1, 1);

        TopoSignature a = TopoSignature.of(BoundaryMap.extract(star));
        TopoSignature b = TopoSignature.of(BoundaryMap.extract(shifted));

        assertEquals(1.0, a.similarity(b), 1.0E-9);
    }

    @Test
    void differentTemplatesAreSeparated() {
        int[][] star = TemplateLoader.loadNative(SYMBOL_DIR + "star.png");
        int[][] water = TemplateLoader.loadNative(SYMBOL_DIR + "water.png");

        TopoSignature starSignature = TopoSignature.of(BoundaryMap.extract(star));
        TopoSignature waterSignature = TopoSignature.of(BoundaryMap.extract(water));

        double cross = starSignature.similarity(waterSignature);
        assertTrue(cross < 0.90,
                "star/water should not be near-identical: " + cross);
        assertTrue(starSignature.similarity(starSignature) > cross);
    }

    @Test
    void lowResolutionStillProducesAStableMap() {
        int[][] star = TemplateLoader.loadNative(SYMBOL_DIR + "star.png");
        int[][] small = BinaryResampler.cropAndResize(star, 10);
        int[][] ten = BinaryResampler.cropAndResize(star, 10);

        TopoSignature a = TopoSignature.of(BoundaryMap.extract(small));
        TopoSignature b = TopoSignature.of(BoundaryMap.extract(ten));

        assertEquals(1.0, a.similarity(b), 1.0E-9);
        assertTrue(a.faceCount() >= 2,
                "a 10x10 resample must still contain some planar structure: " + a.summary());
    }

    @Test
    void lowResolutionSkeletonDoesNotFragmentAConnectedDrawing() {
        for (String name : new String[]{"water", "wind", "motion"}) {
            int[][] pattern = TemplateLoader.loadNative(SYMBOL_DIR + name + ".png");
            for (int size : new int[]{12, 16}) {
                int[][] small = BinaryResampler.cropAndResizePreserveForeground(pattern, size);
                SkeletonMap map = SkeletonMap.extract(small);
                assertTrue(map.edgeCount() > 0,
                        name + " at " + size + " should keep skeleton edges");
                assertTrue(map.components() == 1,
                        name + " at " + size + " should stay one connected component, got "
                                + map.components());
            }
        }
    }

    @Test
    void aspectPreservingNormalizationKeepsHorizontalShapesHorizontal() {
        int[][] horizontal = new int[5][21];
        for (int x = 2; x < 19; x++) horizontal[2][x] = 1;
        int[][] normalized = BinaryResampler.cropAndNormalizePreserveAspect(horizontal, 32);

        int minX = 32, maxX = -1, minY = 32, maxY = -1;
        for (int y = 0; y < 32; y++) {
            for (int x = 0; x < 32; x++) {
                if (normalized[y][x] == 0) continue;
                minX = Math.min(minX, x);
                maxX = Math.max(maxX, x);
                minY = Math.min(minY, y);
                maxY = Math.max(maxY, y);
            }
        }
        assertTrue(maxX - minX > (maxY - minY) * 2,
                "normalization must not stretch a horizontal shape into a square");
    }
    @Test
    void minimumResolutionDoesNotThrow() {
        int[][] star = TemplateLoader.loadNative(SYMBOL_DIR + "star.png");
        int[][] tiny = BinaryResampler.cropAndResize(star, 4);

        TopoSignature region = TopoSignature.of(BoundaryMap.extract(tiny));
        assertNotNull(region);
        SkeletonMap skeleton = SkeletonMap.extract(tiny);
        if (skeleton.edgeCount() > 0) {
            assertTrue(TopoSignature.of(skeleton).faceCount() >= 1);
        }
    }

    private static int[][] shift(int[][] src, int dx, int dy) {
        int[][] dst = new int[src.length][src[0].length];
        for (int y = 0; y < src.length; y++) {
            for (int x = 0; x < src[0].length; x++) {
                int ny = y + dy;
                int nx = x + dx;
                if (ny >= 0 && ny < dst.length && nx >= 0 && nx < dst[0].length) {
                    dst[ny][nx] = src[y][x];
                }
            }
        }
        return dst;
    }
}
