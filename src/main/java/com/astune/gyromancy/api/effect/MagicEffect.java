package com.astune.gyromancy.api.effect;

import com.astune.gyromancy.api.geometry.SurfaceFrame;
import net.minecraft.core.BlockPos;
import net.minecraft.util.RandomSource;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;
import org.jetbrains.annotations.Nullable;

import java.util.List;
import java.util.UUID;

/**
 * The host contract shared by entity-backed magic effects and non-entity
 * effect hosts.
 *
 * <p>An entity-backed host inherits {@code level}, {@code position},
 * {@code isAlive}, {@code discard}, the movement and rotation members, and
 * {@code getRandom} directly from {@link Entity}. It supplies {@link #bounds()},
 * {@link #gravity()}, {@link #listInside()} and {@link #parentPending()} from
 * its payload state, while {@link #entity()} resolves to the host itself. A
 * non-entity host supplies fixed values and no-op defaults. Payloads read host
 * state only through this interface, so the same payload protocol can run on
 * either kind of host.</p>
 */
public interface MagicEffect {
    Level level();

    Vec3 position();

    AABB bounds();

    boolean isAlive();

    void discard();

    /** The host as an entity when one exists; {@code null} for non-entity hosts. */
    default @Nullable Entity entity() {
        return this instanceof Entity e ? e : null;
    }

    default Vec3 getDeltaMovement() {
        return Vec3.ZERO;
    }

    default void addDeltaMovement(Vec3 movement) {
    }

    default void setPos(double x, double y, double z) {
    }

    default void setPos(Vec3 position) {
        setPos(position.x, position.y, position.z);
    }

    default void setYRot(float yRot) {
    }

    default void setXRot(float xRot) {
    }

    /**
     * Unified orientation entry point used by payloads.
     *
     * <p>Entity-backed hosts keep the existing yaw/pitch primitive; free
     * surfaces override this to update their own orientation frame without an
     * intermediate yaw-then-pitch state.</p>
     */
    default void setEffectDirection(Vec3 direction) {
        if (direction == null || direction.lengthSqr() < 1.0E-8) return;
        Vec3 normalized = direction.normalize();
        float yaw = (float) Math.toDegrees(Math.atan2(-normalized.x, normalized.z));
        float pitch = (float) -Math.toDegrees(Math.asin(normalized.y));
        setYRot(yaw);
        setXRot(pitch);
    }

    /** The array this effect is bound to, when it was emitted by one. */
    default @Nullable UUID boundArrayId() {
        return null;
    }

    /** Current world frame of {@link #boundArrayId()}; hosts resolve it once. */
    default @Nullable SurfaceFrame currentArrayFrame() {
        return null;
    }

    /** Direction this effect currently faces. */
    default Vec3 effectFacing() {
        Entity entity = entity();
        return entity == null ? Vec3.ZERO : entity.getLookAngle();
    }

    /** Velocity observed by payloads for this tick. */
    default Vec3 effectVelocity() {
        return getDeltaMovement();
    }

    /** Acceleration contributed by the host for this tick. */
    default Vec3 effectAcceleration() {
        return Vec3.ZERO;
    }

    /** Activation owner (array or entity) used by payloads such as FollowingOp. */
    default Object effectParent() {
        return null;
    }

    default boolean isFullyGrown() {
        return true;
    }

    default boolean hasImpact() {
        return false;
    }

    default boolean hasBlockImpact() {
        return false;
    }

    default float effectSize() {
        return 1.0F;
    }

    default float targetEffectSize() {
        return effectSize();
    }

    default double averageElementLevel() {
        return 0.0;
    }

    default void setTargetVolume(double volume) {
    }

    default void setAverageElementLevel(double level) {
    }

    default RandomSource getRandom() {
        return level().getRandom();
    }

    default double gravity() {
        return 0.0;
    }

    List<BlockPos> listInside();

    default boolean parentPending() {
        return false;
    }

    /**
     * Copies this effect's active spell state into another effect of a
     * compatible type. Implementations that cannot transfer their state
     * should return {@code false} without changing the destination.
     */
    default boolean transferFusionStateTo(MagicEffect destination) {
        return false;
    }
}
