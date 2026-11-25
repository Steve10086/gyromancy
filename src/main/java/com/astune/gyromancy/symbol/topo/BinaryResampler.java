package com.astune.gyromancy.symbol.topo;

/** Small deterministic resampler used by the topological debug matcher. */
public final class BinaryResampler {

    private BinaryResampler() {}

    public static int[][] cropToForeground(int[][] src) {
        if (src == null || src.length == 0 || src[0].length == 0) {
            return new int[1][1];
        }
        int h = src.length;
        int w = src[0].length;
        int minX = w;
        int minY = h;
        int maxX = -1;
        int maxY = -1;
        for (int y = 0; y < h; y++) {
            for (int x = 0; x < w; x++) {
                if (src[y][x] == 0) continue;
                if (x < minX) minX = x;
                if (x > maxX) maxX = x;
                if (y < minY) minY = y;
                if (y > maxY) maxY = y;
            }
        }
        if (maxX < minX || maxY < minY) {
            return new int[1][1];
        }
        int[][] result = new int[maxY - minY + 1][maxX - minX + 1];
        for (int y = minY; y <= maxY; y++) {
            System.arraycopy(src[y], minX, result[y - minY], 0, result[0].length);
        }
        return result;
    }

    /**
     * Area-average resize. The destination pixel is the fraction of foreground
     * coverage in its source rectangle; thresholding at 0.5 keeps the operation
     * deterministic and avoids inventing detail when the template is reduced to
     * a tiny observed resolution.
     */
    public static int[][] resizeBinary(int[][] src, int dstW, int dstH) {
        dstW = Math.max(1, dstW);
        dstH = Math.max(1, dstH);
        int[][] result = new int[dstH][dstW];
        if (src == null || src.length == 0 || src[0].length == 0) {
            return result;
        }
        int srcH = src.length;
        int srcW = src[0].length;
        double sx = (double) srcW / dstW;
        double sy = (double) srcH / dstH;

        for (int dy = 0; dy < dstH; dy++) {
            double y0 = dy * sy;
            double y1 = Math.min(srcH, y0 + sy);
            for (int dx = 0; dx < dstW; dx++) {
                double x0 = dx * sx;
                double x1 = Math.min(srcW, x0 + sx);
                double area = Math.max(1.0E-9, (x1 - x0) * (y1 - y0));
                double covered = 0.0;
                int iy0 = (int) Math.floor(y0);
                int iy1 = (int) Math.ceil(y1);
                int ix0 = (int) Math.floor(x0);
                int ix1 = (int) Math.ceil(x1);
                for (int syi = iy0; syi < iy1; syi++) {
                    if (syi < 0 || syi >= srcH) continue;
                    double cy0 = Math.max(y0, syi);
                    double cy1 = Math.min(y1, syi + 1.0);
                    if (cy1 <= cy0) continue;
                    for (int sxi = ix0; sxi < ix1; sxi++) {
                        if (sxi < 0 || sxi >= srcW) continue;
                        if (src[syi][sxi] == 0) continue;
                        double cx0 = Math.max(x0, sxi);
                        double cx1 = Math.min(x1, sxi + 1.0);
                        if (cx1 <= cx0) continue;
                        covered += (cx1 - cx0) * (cy1 - cy0);
                    }
                }
                result[dy][dx] = covered / area >= 0.5 ? 1 : 0;
            }
        }
        return result;
    }

    public static int[][] cropAndResize(int[][] src, int size) {
        return resizeBinary(cropToForeground(src), size, size);
    }

    /**
     * Normalizes a drawing to a square canvas without changing its aspect
     * ratio. The foreground bounding box is centered and uniformly scaled to
     * fit the canvas with a small margin. This intentionally differs from
     * {@link #cropAndResize(int[][], int)}, which stretches non-square shapes.
     */
    public static int[][] cropAndNormalizePreserveAspect(int[][] src, int size) {
        int[][] cropped = cropToForeground(src);
        int sh = cropped.length;
        int sw = cropped[0].length;
        int side = Math.max(sw, sh);
        int margin = Math.max(1, Math.round(size * 0.08f));
        int content = Math.max(1, size - margin * 2);
        int dstH = Math.max(1, Math.round(sh * (float) content / side));
        int dstW = Math.max(1, Math.round(sw * (float) content / side));
        int offsetX = (size - dstW) / 2;
        int offsetY = (size - dstH) / 2;
        int[][] result = new int[size][size];

        for (int dy = 0; dy < dstH; dy++) {
            int sy0 = (int) Math.floor(dy * (double) sh / dstH);
            int sy1 = Math.max(sy0 + 1,
                    (int) Math.ceil((dy + 1) * (double) sh / dstH));
            sy1 = Math.min(sh, sy1);
            for (int dx = 0; dx < dstW; dx++) {
                int sx0 = (int) Math.floor(dx * (double) sw / dstW);
                int sx1 = Math.max(sx0 + 1,
                        (int) Math.ceil((dx + 1) * (double) sw / dstW));
                sx1 = Math.min(sw, sx1);
                boolean foreground = false;
                for (int sy = sy0; sy < sy1 && !foreground; sy++) {
                    for (int sx = sx0; sx < sx1; sx++) {
                        if (cropped[sy][sx] != 0) {
                            foreground = true;
                            break;
                        }
                    }
                }
                if (foreground) result[offsetY + dy][offsetX + dx] = 1;
            }
        }
        return result;
    }

    /**
     * Topology-preserving normalization for the debug matcher. Any destination
     * cell that overlaps a foreground source cell becomes foreground. This is
     * intentionally not an area average: a one-pixel stroke must not disappear
     * when a 32x32 template is compared at 10x10..16x16.
     */
    public static int[][] cropAndResizePreserveForeground(int[][] src, int size) {
        int[][] cropped = cropToForeground(src);
        int sh = cropped.length;
        int sw = cropped[0].length;
        int[][] dst = new int[size][size];
        for (int dy = 0; dy < size; dy++) {
            int sy0 = dy * sh / size;
            int sy1 = Math.max(sy0 + 1, Math.min(sh, (dy + 1) * sh / size));
            for (int dx = 0; dx < size; dx++) {
                int sx0 = dx * sw / size;
                int sx1 = Math.max(sx0 + 1, Math.min(sw, (dx + 1) * sw / size));
                boolean foreground = false;
                for (int sy = sy0; sy < sy1 && !foreground; sy++) {
                    for (int sx = sx0; sx < sx1; sx++) {
                        if (cropped[sy][sx] != 0) {
                            foreground = true;
                            break;
                        }
                    }
                }
                dst[dy][dx] = foreground ? 1 : 0;
            }
        }
        return dst;
    }
}
