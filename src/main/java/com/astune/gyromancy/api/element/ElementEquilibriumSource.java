package com.astune.gyromancy.api.element;

import net.minecraft.core.BlockPos;

import java.util.List;
import java.util.OptionalLong;

/**
 * Supplies temporary, position-specific equilibrium values to the world element solver.
 * Empty values leave the biome default in effect.
 */
public interface ElementEquilibriumSource {
    /** Cells that must be tracked while this source is active. */
    List<BlockPos> equilibriumPositions();

    /** Returns this source's equilibrium for a cell and element, if it applies there. */
    OptionalLong equilibriumAt(BlockPos pos, ElementType element);
}
