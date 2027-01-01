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

    /**
     * Maximum concentration of {@code element} at {@code pos} exempt from natural
     * above-equilibrium decay ({@code 0L} = no exemption). Values at or below this
     * ceiling do not decay naturally, while values above it decay normally toward the
     * ceiling. Below-equilibrium recovery and inter-cell diffusion remain unaffected.
     * When multiple sources overlap, the largest exemption wins.
     */
    default long decayExemptionAt(BlockPos pos, ElementType element) {
        return 0L;
    }
}
