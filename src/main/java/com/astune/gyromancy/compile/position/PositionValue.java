package com.astune.gyromancy.compile.position;

import net.minecraft.world.phys.Vec3;

import java.util.Objects;

/** One world-space position and its associated world-space direction. */
public record PositionValue(Vec3 position, Vec3 direction) {
    public PositionValue {
        Objects.requireNonNull(position, "position");
        Objects.requireNonNull(direction, "direction");
    }
}
