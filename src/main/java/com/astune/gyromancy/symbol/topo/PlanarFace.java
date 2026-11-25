package com.astune.gyromancy.symbol.topo;

/** Common face view for the debug planar-map signatures. */
public interface PlanarFace {
    int id();

    int type();

    int boundaryLength();

    int[] darts();
}
