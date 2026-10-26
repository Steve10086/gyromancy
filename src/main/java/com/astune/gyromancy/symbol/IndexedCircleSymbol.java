package com.astune.gyromancy.symbol;

/** Outer-circle variants whose marks address a parameter position. */
public final class IndexedCircleSymbol extends Circle {
    private static final SkeletonMatcher.SoftThresholds THRESHOLDS =
            new SkeletonMatcher.SoftThresholds(0.90, 0.90, 0.90, 0.90, 0.90);

    public static final IndexedCircleSymbol ONE = new IndexedCircleSymbol(1);
    public static final IndexedCircleSymbol TWO = new IndexedCircleSymbol(2);
    public static final IndexedCircleSymbol THREE = new IndexedCircleSymbol(3);

    private final int ordinal;

    private IndexedCircleSymbol(int ordinal) {
        super("outer_circle_" + ordinal, THRESHOLDS);
        this.ordinal = ordinal;
    }

    public int ordinal() {
        return ordinal;
    }
}
