package com.astune.gyromancy.symbol.topo;

/** Native-resolution foreground crop, centered in a square of at least 32. */
final class TopoLiquidPreprocess {
    private TopoLiquidPreprocess() {}

    record Frame(float[] pixels, int side) {}

    static Frame nativeSquare(int[][] raw) {
        if (raw == null || raw.length == 0 || raw[0] == null || raw[0].length == 0) {
            return new Frame(new float[32 * 32], 32);
        }
        int width = raw[0].length, height = raw.length;
        int minX = width, minY = height, maxX = -1, maxY = -1;
        for (int y = 0; y < height; y++) {
            if (raw[y] == null || raw[y].length != width) throw new IllegalArgumentException("ragged raster");
            for (int x = 0; x < width; x++) if (raw[y][x] != 0) {
                minX = Math.min(minX, x); minY = Math.min(minY, y);
                maxX = Math.max(maxX, x); maxY = Math.max(maxY, y);
            }
        }
        if (maxX < 0) return new Frame(new float[32 * 32], 32);
        int cropWidth = maxX - minX + 1, cropHeight = maxY - minY + 1;
        int side = Math.max(32, Math.max(cropWidth, cropHeight));
        float[] image = new float[Math.multiplyExact(side, side)];
        int left = (side - cropWidth) / 2, top = (side - cropHeight) / 2;
        for (int y = 0; y < cropHeight; y++) for (int x = 0; x < cropWidth; x++) {
            if (raw[minY + y][minX + x] != 0) image[(top + y) * side + left + x] = 1f;
        }
        return new Frame(image, side);
    }
}
