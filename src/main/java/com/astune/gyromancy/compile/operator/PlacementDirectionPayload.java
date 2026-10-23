package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.canvas.CanvasCompileService;
import com.astune.gyromancy.compile.position.PositionContext;
import com.astune.gyromancy.compile.position.PositionOp;
import com.astune.gyromancy.compile.position.PositionOpSerialization;
import com.astune.gyromancy.compile.position.PositionValue;
import com.astune.gyromancy.entity.projection.ProjectionCanvasEntity;
import com.mojang.serialization.Codec;
import com.mojang.serialization.codecs.RecordCodecBuilder;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.util.RandomSource;
import net.minecraft.world.phys.Vec3;

import java.util.Optional;

/**
 * Drives one placed effect from its own position chain.
 *
 * <p>The payload owns exactly one serialized {@link PositionOp} slot. Every
 * tick it builds that effect's {@link PositionContext}, evaluates the chain
 * once, and applies the returned world position and direction. An empty result
 * leaves the effect untouched. The payload never samples positions, tracks a
 * frame, or consults another effect.</p>
 */
public final class PlacementDirectionPayload extends EntityPayload {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "placement_direction");
    public static final Codec<PlacementDirectionPayload> CODEC =
            RecordCodecBuilder.create(instance -> instance.group(
                    PositionOpSerialization.CODEC.optionalFieldOf("position")
                            .forGetter(payload -> payload.positionOp == null
                                    ? Optional.empty()
                                    : PositionOpSerialization.encode(payload.positionOp))
            ).apply(instance, PlacementDirectionPayload::fromCodec));

    private static final double POSITION_EPSILON = 1.0E-8;
    private static final double NORMAL_EPSILON = 1.0E-8;

    private PositionOp positionOp;

    public PlacementDirectionPayload() {
    }

    public PlacementDirectionPayload(PositionOp positionOp) {
        this.positionOp = positionOp;
    }

    private static PlacementDirectionPayload fromCodec(
            Optional<PositionOpSerialization.SerializedPosition> serialized) {
        return new PlacementDirectionPayload(
                serialized.map(PositionOpSerialization::decode).orElse(null));
    }

    @Override
    public ResourceLocation typeId() {
        return ID;
    }

    @Override
    protected Codec<PlacementDirectionPayload> codec() {
        return CODEC;
    }

    @Override
    public void onEntityTick(EntityTickContext ctx) {
        if (ctx.isClientSide() || ctx.owner() == null || positionOp == null) return;
        SurfaceFrame frame = ctx.arrayFrame();
        if (frame == null) return;

        PositionValue pose = positionOp.provide(positionContext(ctx, frame)).orElse(null);
        if (pose == null) return;

        Vec3 target = pose.position();
        Vec3 normal = unit(pose.direction());
        if (normal.lengthSqr() < NORMAL_EPSILON) normal = frame.normal();
        Vec3 previousNormal = ctx.owner().effectFacing();
        boolean moved = ctx.owner().position().distanceToSqr(target) > POSITION_EPSILON;
        boolean rotated = previousNormal == null
                || previousNormal.distanceToSqr(normal) > NORMAL_EPSILON;

        if (moved) ctx.owner().setPos(target);
        ctx.owner().setEffectDirection(normal);
        if (ctx.owner() instanceof ProjectionCanvasEntity projection && (moved || rotated)) {
            CanvasCompileService.markProjectionGeometryDirty(projection);
        }

        if (moved || rotated) {
            Gyromancy.LOGGER.debug(
                    "[PlacementDir] owner={} target={} normal={} moved={} rotated={}",
                    ctx.owner().entity() == null ? "none" : ctx.owner().entity().getId(),
                    ArrayPositionDebug.vec(target), ArrayPositionDebug.vec(normal),
                    moved, rotated);
        }
    }

    private PositionContext positionContext(EntityTickContext ctx, SurfaceFrame frame) {
        Vec3 ownerPosition = ctx.position() == null
                ? ctx.owner().position() : ctx.position();
        PositionContext.Reference reference =
                new PositionContext.Reference(frame, frame.origin());
        long tick = ctx.level() == null
                ? ctx.tickCount() : ctx.level().getGameTime();
        RandomSource random = ctx.level() == null
                ? RandomSource.create() : ctx.level().getRandom();
        return new PositionContext(reference, reference, reference, tick, 0.0,
                frame.origin(), ctx.velocity(), ctx.facing(),
                ctx.owner().gravity(), random, ownerPosition);
    }

    private static Vec3 unit(Vec3 vector) {
        return vector == null || !Double.isFinite(vector.x)
                || !Double.isFinite(vector.y) || !Double.isFinite(vector.z)
                || vector.lengthSqr() < 1.0E-8 ? Vec3.ZERO : vector.normalize();
    }

    PositionOp positionOp() {
        return positionOp;
    }
}
