package com.astune.gyromancy.symbol.topo;

import java.util.List;

/** Minimal planar-map view consumed by {@link TopoSignature}. */
public interface PlanarMap {
    int vertexCount();

    int edgeCount();

    int dartCount();

    int faceCount();

    int components();

    int foregroundFaceCount();

    int backgroundFaceCount();

    int eulerCharacteristic();

    int[] dartOrigin();

    int[] dartTarget();

    int[] dartFace();

    int[][] rotation();

    List<? extends PlanarFace> faces();

    default int[] vertexX() {
        return null;
    }

    default int[] vertexY() {
        return null;
    }

    default List<int[]> edgePaths() {
        return null;
    }
}
