package com.astune.gyromancy.symbol.topo;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class BoundaryMapTest {

    @Test
    void singlePixelHasOneForegroundAndOneBackgroundFace() {
        int[][] image = new int[5][5];
        image[2][2] = 1;

        BoundaryMap map = BoundaryMap.extract(image);

        assertEquals(2, map.faceCount());
        assertEquals(1, map.foregroundFaceCount());
        assertEquals(1, map.backgroundFaceCount());
        assertEquals(4, map.vertexCount());
        assertEquals(4, map.edgeCount());
        assertEquals(1, map.components());
        assertTrue(TopoSignature.of(map).specificity() < 0.25);
    }

    @Test
    void pureCycleRemainsRepresentableAsASkeletonMap() {
        int[][] image = new int[9][9];
        for (int i = 2; i <= 6; i++) {
            image[2][i] = 1;
            image[6][i] = 1;
            image[i][2] = 1;
            image[i][6] = 1;
        }

        SkeletonMap map = SkeletonMap.extract(image);

        assertTrue(map.edgeCount() > 0, "a pure cycle must not disappear");
        assertTrue(map.faceCount() > 0, "a pure cycle must carry at least one face");
    }

    @Test
    void ringHasOuterAndInnerBackgroundFaces() {
        int[][] image = new int[7][7];
        for (int i = 1; i <= 5; i++) {
            image[1][i] = 1;
            image[5][i] = 1;
            image[i][1] = 1;
            image[i][5] = 1;
        }

        BoundaryMap map = BoundaryMap.extract(image);

        assertEquals(3, map.faceCount());
        assertEquals(1, map.foregroundFaceCount());
        assertEquals(2, map.backgroundFaceCount());
        assertEquals(2, map.components());
    }

    @Test
    void twoSeparatePixelsStayInSeparateComponents() {
        int[][] image = new int[7][7];
        image[1][1] = 1;
        image[5][5] = 1;

        BoundaryMap map = BoundaryMap.extract(image);

        assertEquals(2, map.components());
        assertEquals(3, map.faceCount());
        assertEquals(2, map.foregroundFaceCount());
        assertEquals(1, map.backgroundFaceCount());
    }

    @Test
    void identicalShapesProduceIdenticalEmbeddingSignature() {
        int[][] image = ringWithTails(false);
        int[][] shifted = shift(image, 1, 1);

        TopoSignature a = TopoSignature.of(BoundaryMap.extract(image));
        TopoSignature b = TopoSignature.of(BoundaryMap.extract(shifted));

        assertEquals(1.0, a.similarity(b), 1.0E-9);
        assertTrue(a.summary().contains("F="));
    }

    @Test
    void sameAbstractGraphWithDifferentEmbeddingHasDifferentSignature() {
        int[][] adjacentTails = ringWithTails(false);
        int[][] oppositeTails = ringWithTails(true);

        TopoSignature adjacent = TopoSignature.of(SkeletonMap.extract(adjacentTails));
        TopoSignature opposite = TopoSignature.of(SkeletonMap.extract(oppositeTails));

        double self = adjacent.similarity(adjacent);
        double cross = adjacent.similarity(opposite);

        assertEquals(1.0, self, 1.0E-9);
        assertTrue(cross < 0.95,
                "different planar embeddings should not collapse to an identical signature: " + cross);
    }

    private static int[][] ringWithTails(boolean spread) {
        int[][] image = new int[24][24];
        int left = 4;
        int top = 6;
        int right = 16;
        int bottom = 18;
        for (int x = left; x <= right; x++) {
            image[top][x] = 1;
            image[bottom][x] = 1;
        }
        for (int y = top; y <= bottom; y++) {
            image[y][left] = 1;
            image[y][right] = 1;
        }
        // Three leaves on the same cycle: the cyclic spacing pattern is the
        // planar-embedding difference, while the abstract graph is unchanged.
        drawLine(image, 6, top, 6, top - 3);
        drawLine(image, 9, top, 9, top - 3);
        drawLine(image, spread ? 15 : 12, top, spread ? 15 : 12, top - 3);
        return image;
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

    private static void drawLine(int[][] image, int x0, int y0, int x1, int y1) {
        int dx = Math.abs(x1 - x0);
        int dy = Math.abs(y1 - y0);
        int sx = x0 < x1 ? 1 : -1;
        int sy = y0 < y1 ? 1 : -1;
        int err = dx - dy;
        while (true) {
            if (y0 >= 0 && y0 < image.length && x0 >= 0 && x0 < image[0].length) {
                image[y0][x0] = 1;
            }
            if (x0 == x1 && y0 == y1) break;
            int e2 = 2 * err;
            if (e2 > -dy) {
                err -= dy;
                x0 += sx;
            }
            if (e2 < dx) {
                err += dx;
                y0 += sy;
            }
        }
    }
}
