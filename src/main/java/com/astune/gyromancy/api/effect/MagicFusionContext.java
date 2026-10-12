package com.astune.gyromancy.api.effect;

import com.astune.gyromancy.entity.MagicEntity;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.Vec3;

import java.util.Objects;

/**
 * Shared context passed from a spell detection point to a fusion event.
 * Subclasses can add event-specific data while retaining the source effect,
 * world, and position where the event was detected.
 */
public class MagicFusionContext {
    private final MagicEffect source;
    private final Vec3 position;

    public MagicFusionContext(MagicEffect source, Vec3 position) {
        this.source = Objects.requireNonNull(source, "source");
        this.position = Objects.requireNonNull(position, "position");
    }

    public MagicEffect source() {
        return source;
    }

    public Level level() {
        return source.level();
    }

    public Vec3 position() {
        return position;
    }

    /**
     * Transfers the source's effect state to {@code generated}, places it at
     * this event's position, and adds it to the server world. The source is
     * left alive regardless of the result; the event decides its lifecycle.
     *
     * @return whether the new entity was accepted by the server world
     */
    public boolean spawnTransferred(MagicEntity generated) {
        Objects.requireNonNull(generated, "generated");
        Level level = level();
        if (!(level instanceof ServerLevel serverLevel)
                || generated.level() != level
                || generated == source.entity()
                || !source.isAlive()) {
            return false;
        }
        if (!source.transferFusionStateTo(generated)) return false;
        generated.setFusionPosition(position);
        return serverLevel.addFreshEntity(generated);
    }
}
