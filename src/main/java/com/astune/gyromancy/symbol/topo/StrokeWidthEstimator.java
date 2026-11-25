package com.astune.gyromancy.symbol.topo;

import java.util.Arrays;

/**
 * Cheap thickness classifier for choosing a topology view.
 *
 * <p>A one-pixel stroke has mostly degree-1/2 foreground pixels. A thick
 * stroke contains interior pixels with degree 7/8. This is only a routing
 * heuristic: it selects the pixel graph for thin drawings and the medial-axis
 * graph for thick drawings. It is not used as a matching feature.
 */
public final class StrokeWidthEstimator {

    private StrokeWidthEstimator() {}

    public static boolean isThin(int[][] image) {
        int[] degrees = new int[countForeground(image)];
        if (degrees.length == 0) return true;
        int index = 0;
        for (int y = 0; y < image.length; y++) {
            for (int x = 0; x < image[0].length; x++) {
                if (image[y][x] == 0) continue;
                degrees[index++] = degree(image, x, y);
            }
        }
        Arrays.sort(degrees);
        int median = degrees[degrees.length / 2];
        int p90 = degrees[Math.min(degrees.length - 1, (int) Math.floor(degrees.length * 0.9))];
        return median <= 2 && p90 <= 6;
    }

    private static int countForeground(int[][] image) {
        int count = 0;
        for (int[] row : image) {
            for (int value : row) {
                if (value != 0) count++;
            }
        }
        return count;
    }

    private static int degree(int[][] image, int x, int y) {
        int h = image.length;
        int w = image[0].length;
        int degree = 0;
        for (int dy = -1; dy <= 1; dy++) {
            for (int dx = -1; dx <= 1; dx++) {
                if (dx == 0 && dy == 0) continue;
                int nx = x + dx;
                int ny = y + dy;
                if (nx < 0 || nx >= w || ny < 0 || ny >= h) continue;
                if (image[ny][nx] != 0) degree++;
            }
        }
        return degree;
    }
}
