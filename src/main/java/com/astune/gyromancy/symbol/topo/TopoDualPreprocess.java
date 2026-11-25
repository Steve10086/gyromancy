package com.astune.gyromancy.symbol.topo;

/** Binary, aspect-preserving adapter matching the dual-angle training input. */
final class TopoDualPreprocess {
    private static final int SIZE = 32;

    private TopoDualPreprocess() {}

    static float[] image32(int[][] raw) {
        float[] out = new float[SIZE * SIZE];
        if (raw == null || raw.length == 0 || raw[0].length == 0) return out;
        int h = raw.length, w = raw[0].length;
        int minX = w, minY = h, maxX = -1, maxY = -1;
        for (int y = 0; y < h; y++) {
            if (raw[y].length != w) throw new IllegalArgumentException("ragged raster");
            for (int x = 0; x < w; x++) if (raw[y][x] != 0) {
                minX = Math.min(minX, x); maxX = Math.max(maxX, x);
                minY = Math.min(minY, y); maxY = Math.max(maxY, y);
            }
        }
        if (maxX < 0) return out;
        int width = maxX - minX + 1, height = maxY - minY + 1;
        double scale = (double) SIZE / Math.max(width, height);
        int targetW = Math.max(1, Math.min(SIZE, (int) (width * scale + 0.5)));
        int targetH = Math.max(1, Math.min(SIZE, (int) (height * scale + 0.5)));
        int[][] image = new int[height][width];
        for (int y = 0; y < height; y++) for (int x = 0; x < width; x++)
            image[y][x] = raw[minY + y][minX + x] != 0 ? 255 : 0;
        boolean box = scale < 1.0;
        if (width != targetW) image = resizeHorizontal(image, targetW, box);
        if (height != targetH) image = transpose(resizeHorizontal(transpose(image), targetH, box));
        // Pillow quantizes each resize pass before thresholding, then
        // canonical_frame crops again and centers the remaining foreground.
        minX = targetW; minY = targetH; maxX = -1; maxY = -1;
        for (int y = 0; y < targetH; y++) for (int x = 0; x < targetW; x++) if (image[y][x] > 127) {
            minX = Math.min(minX, x); maxX = Math.max(maxX, x);
            minY = Math.min(minY, y); maxY = Math.max(maxY, y);
        }
        if (maxX < 0) return out;
        int left = (SIZE - (maxX - minX + 1)) / 2;
        int top = (SIZE - (maxY - minY + 1)) / 2;
        for (int y = minY; y <= maxY; y++) for (int x = minX; x <= maxX; x++)
            out[(top + y - minY) * SIZE + left + x - minX] = image[y][x] > 127 ? 1f : 0f;
        return out;
    }

    private static int[][] resizeHorizontal(int[][] in, int target, boolean box) {
        int h = in.length, width = in[0].length;
        int[][] out = new int[h][target];
        double ratio = (double) width / target;
        double filterScale = Math.max(1.0, ratio);
        double support = (box ? 0.5 : 2.0) * filterScale;
        for (int x = 0; x < target; x++) {
            double center = (x + 0.5) * ratio;
            int first = Math.max(0, (int) (center - support + 0.5));
            int end = Math.min(width, (int) (center + support + 0.5));
            double[] weights = new double[end - first]; double sum = 0.0;
            for (int i = first; i < end; i++) {
                double d = (i - center + 0.5) / filterScale;
                double weight = box ? (d > -0.5 && d <= 0.5 ? 1.0 : 0.0) : bicubic(d);
                weights[i - first] = weight; sum += weight;
            }
            for (int y = 0; y < h; y++) {
                double value = 0.0;
                for (int i = first; i < end; i++) value += in[y][i] * weights[i - first];
                out[y][x] = Math.max(0, Math.min(255, (int) (value / sum + 0.5)));
            }
        }
        return out;
    }

    private static double bicubic(double d) {
        double x = Math.abs(d), a = -0.5;
        if (x < 1.0) return ((a + 2) * x - (a + 3)) * x * x + 1;
        if (x < 2.0) return ((a * x - 5 * a) * x + 8 * a) * x - 4 * a;
        return 0;
    }

    private static int[][] transpose(int[][] in) {
        int[][] out = new int[in[0].length][in.length];
        for (int y = 0; y < in.length; y++) for (int x = 0; x < in[0].length; x++) out[x][y] = in[y][x];
        return out;
    }
}
