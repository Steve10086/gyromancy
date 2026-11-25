package com.astune.gyromancy.symbol.topo;

import com.astune.gyromancy.util.TemplateLoader;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertTrue;

class TopoGeometryTest {

    private static final String DIR = "/assets/gyromancy/textures/symbol/";

    @Test
    void geometryMatchesItselfAndStaysScaleStable() {
        int[][] arrow = load("arrow", 32);
        TopoGeometry geometry = TopoGeometry.of(SkeletonMap.extract(arrow), arrow);
        assertTrue(geometry != null);
        assertTrue(geometry.similarity(geometry) > 0.999);

        int[][] smaller = load("arrow", 16);
        TopoGeometry smallerGeometry = TopoGeometry.of(
                SkeletonMap.extract(smaller), smaller);
        assertTrue(smallerGeometry != null);
        assertTrue(geometry.similarity(smallerGeometry) > 0.55);
    }

    @Test
    void topologicallyIdenticalTemplatesAreSeparatedByGeometry() {
        int[][] arrow = load("arrow", 32);
        int[][] drain = load("drain", 32);
        TopoGeometry arrowGeometry = TopoGeometry.of(SkeletonMap.extract(arrow), arrow);
        TopoGeometry drainGeometry = TopoGeometry.of(SkeletonMap.extract(drain), drain);
        double arrowDrain = arrowGeometry.similarity(drainGeometry);
        assertTrue(arrowDrain < 0.82,
                "arrow/drain share a tree topology but should differ geometrically: "
                        + arrowDrain);

        int[][] earth = load("earth", 32);
        int[][] split = load("split", 32);
        TopoGeometry earthGeometry = TopoGeometry.of(SkeletonMap.extract(earth), earth);
        TopoGeometry splitGeometry = TopoGeometry.of(SkeletonMap.extract(split), split);
        double earthSplit = earthGeometry.similarity(splitGeometry);
        assertTrue(earthSplit < 0.75,
                "earth/split share a tree topology but should differ geometrically: "
                        + earthSplit);
    }

    private static int[][] load(String name, int size) {
        return BinaryResampler.cropAndNormalizePreserveAspect(
                TemplateLoader.loadNative(DIR + name + ".png"), size);
    }
}
