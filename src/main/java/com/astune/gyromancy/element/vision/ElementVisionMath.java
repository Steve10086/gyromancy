package com.astune.gyromancy.element.vision;

public final class ElementVisionMath {

    public static final int MAX_COUNT = 255;
    public static final float MAX_PATCH_ALPHA = 0.6F;

    private ElementVisionMath() {}

    public static int countForValue(long value, int lowThreshold,
                                    int lowStep, int highStep) {
        if (value <= 0L || lowStep <= 0 || highStep <= 0) return 0;
        long threshold = Math.max(0, lowThreshold);
        long low = Math.min(value, threshold) / lowStep;
        long high = value > threshold ? (value - threshold) / highStep : 0L;
        return (int) Math.min(MAX_COUNT, low + high);
    }

    public static int mergeCount(long sum, int lodSize) {
        if (sum <= 0L || lodSize <= 0) return 0;
        long area = (long) lodSize * lodSize;
        long rounded = (sum + area / 2L) / area;
        return (int) Math.min(MAX_COUNT, rounded);
    }

    public static float patchAlpha(int mergedCount, int targetPerCell) {
        if (mergedCount <= 0 || targetPerCell <= 0) return 0.0F;
        float normalized = Math.min(1.0F, (float) mergedCount / targetPerCell);
        return normalized * MAX_PATCH_ALPHA;
    }

    public static int lodForDistanceSqr(double distanceSqr, int midDistance, int farDistance) {
        if (distanceSqr <= (double) midDistance * midDistance) return 1;
        if (distanceSqr <= (double) farDistance * farDistance) return 3;
        return 5;
    }
}
