package com.astune.gyromancy.element.vision;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;

class ElementVisionMathTest {

    @Test
    void convertsValuesToCountsWithPiecewiseStepsAndByteSaturation() {
        assertEquals(0, ElementVisionMath.countForValue(999, 10_000, 1000, 2000));
        assertEquals(1, ElementVisionMath.countForValue(1000, 10_000, 1000, 2000));
        assertEquals(9, ElementVisionMath.countForValue(9999, 10_000, 1000, 2000));
        assertEquals(10, ElementVisionMath.countForValue(10_000, 10_000, 1000, 2000));
        assertEquals(10, ElementVisionMath.countForValue(11_999, 10_000, 1000, 2000));
        assertEquals(11, ElementVisionMath.countForValue(12_000, 10_000, 1000, 2000));
        assertEquals(15, ElementVisionMath.countForValue(20_000, 10_000, 1000, 2000));
        assertEquals(55, ElementVisionMath.countForValue(100_000, 10_000, 1000, 2000));
        assertEquals(255, ElementVisionMath.countForValue(1_000_000, 10_000, 1000, 2000));
        assertEquals(0, ElementVisionMath.countForValue(-1, 10_000, 1000, 2000));
    }

    @Test
    void mergesUsingPlanarArea() {
        assertEquals(6, ElementVisionMath.mergeCount(54, 3));
        assertEquals(10, ElementVisionMath.mergeCount(250, 5));
        assertEquals(54, ElementVisionMath.mergeCount(54, 1));
        assertEquals(255, ElementVisionMath.mergeCount(100_000, 3));
    }

    @Test
    void patchAlphaCapsAtSixtyPercentAndGlowStartsAtHalfTarget() {
        assertEquals(0.0F, ElementVisionMath.patchAlpha(0, 20));
        assertEquals(0.15F, ElementVisionMath.patchAlpha(5, 20));
        assertEquals(0.3F, ElementVisionMath.patchAlpha(10, 20));
        assertEquals(0.6F, ElementVisionMath.patchAlpha(20, 20));
        assertEquals(0.6F, ElementVisionMath.patchAlpha(100, 20));
    }

    @Test
    void choosesThreeDimensionalLodBands() {
        assertEquals(1, ElementVisionMath.lodForDistanceSqr(64 * 64, 64, 256));
        assertEquals(3, ElementVisionMath.lodForDistanceSqr(64 * 64 + 1, 64, 256));
        assertEquals(3, ElementVisionMath.lodForDistanceSqr(256 * 256, 64, 256));
        assertEquals(5, ElementVisionMath.lodForDistanceSqr(256 * 256 + 1, 64, 256));
    }
}
