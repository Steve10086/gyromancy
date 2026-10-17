package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.array.ArrayObject;
import com.astune.gyromancy.api.array.MagicArrayManager;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.RuntimeModel;
import com.astune.gyromancy.array.runtime.RuntimeModelRegistry;
import com.astune.gyromancy.canvas.CanvasCompileService;
import com.astune.gyromancy.compile.position.PositionContext;
import com.astune.gyromancy.compile.position.PositionOp;
import com.astune.gyromancy.compile.position.PositionValue;
import com.astune.gyromancy.entity.projection.ProjectionCanvasEntity;
import com.astune.gyromancy.registry.ModAttachments;
import com.mojang.serialization.Codec;
import com.mojang.serialization.codecs.RecordCodecBuilder;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.phys.Vec3;

import java.util.Locale;
import java.util.Optional;
import java.util.UUID;

/**
 * Drives one projection plane from a stable slot of a PositionOp owned by a
 * bound magic array. The payload persists only identifiers (array, position
 * index, slot, update mode) and resolves the live operator lazily, so a
 * reloaded world reconnects to the rebuilt runtime model without serializing
 * the position tree itself.
 */
public final class ProjectionPosePayload extends EntityPayload {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "projection_pose");
    private static final Codec<UUID> UUID_CODEC =
            Codec.STRING.xmap(UUID::fromString, UUID::toString);
    private static final Codec<MomentumOp.UpdateMode> MODE_CODEC = Codec.STRING.xmap(
            name -> "dynamic".equalsIgnoreCase(name)
                    ? MomentumOp.UpdateMode.DYNAMIC : MomentumOp.UpdateMode.SNAPSHOT,
            mode -> mode.name().toLowerCase(Locale.ROOT));
    private static final double POSITION_EPSILON = 1.0E-8;
    private static final double NORMAL_EPSILON = 1.0E-6;
    /** Grace period before a projection whose array vanished discards itself. */
    private static final int MISSING_ARRAY_GRACE_TICKS = 100;

    public static final Codec<ProjectionPosePayload> CODEC = RecordCodecBuilder.create(instance ->
            instance.group(
                    UUID_CODEC.fieldOf("array_id").forGetter(payload -> payload.arrayId),
                    Codec.INT.fieldOf("position_index").forGetter(payload -> payload.positionIndex),
                    Codec.INT.fieldOf("slot").forGetter(payload -> payload.slot),
                    MODE_CODEC.optionalFieldOf("update_mode", MomentumOp.UpdateMode.DYNAMIC)
                            .forGetter(payload -> payload.updateMode)
            ).apply(instance, ProjectionPosePayload::new));

    private UUID arrayId;
    private final int positionIndex;
    private final int slot;
    private final MomentumOp.UpdateMode updateMode;
    private ProjectionOp projectionOp;
    private PositionOp.PoseSampler sampler;
    private ArrayObject array;
    private Vec3 lastPosition;
    private Vec3 lastNormal;
    private int missingArrayTicks;

    public ProjectionPosePayload(UUID arrayId, int positionIndex, int slot,
                                 MomentumOp.UpdateMode updateMode) {
        this.arrayId = arrayId;
        this.positionIndex = Math.max(0, positionIndex);
        this.slot = Math.max(0, slot);
        this.updateMode = updateMode == null ? MomentumOp.UpdateMode.DYNAMIC : updateMode;
    }

    UUID arrayId() {
        return arrayId;
    }

    int positionIndex() {
        return positionIndex;
    }

    int slot() {
        return slot;
    }

    MomentumOp.UpdateMode updateMode() {
        return updateMode;
    }

    @Override
    public ResourceLocation typeId() {
        return ID;
    }

    @Override
    protected Codec<ProjectionPosePayload> codec() {
        return CODEC;
    }

    @Override
    public void bindToArray(UUID arrayId) {
        if (arrayId == null || arrayId.equals(this.arrayId)) return;
        this.arrayId = arrayId;
        resetResolution();
    }

    private void resetResolution() {
        projectionOp = null;
        sampler = null;
        array = null;
        missingArrayTicks = 0;
    }

    @Override
    public void onEntityTick(EntityTickContext ctx) {
        if (ctx.isClientSide()) return;
        if (updateMode == MomentumOp.UpdateMode.SNAPSHOT && sampler != null) return;
        if (!(ctx.level() instanceof ServerLevel level)) return;
        if (!(ctx.owner() instanceof ProjectionCanvasEntity projection)) return;

        if (sampler == null && !resolve(level, ctx)) return;

        PositionContext context = poseContext(level, array);
        Optional<PositionValue> pose = sampler.pose(slot, context);
        if (pose.isEmpty()) return;

        PositionValue value = pose.get();
        Vec3 normal = value.direction();
        if (normal.lengthSqr() < 1.0E-8) normal = context.facing();
        normal = normal.normalize();
        Vec3 position = value.position().add(
                projectionOp.arrowOffset(glyph -> liveGlyph(array, glyph), normal));
        if (lastPosition != null && lastNormal != null
                && lastPosition.distanceToSqr(position) <= POSITION_EPSILON
                && lastNormal.distanceToSqr(normal) <= NORMAL_EPSILON) {
            return;
        }

        lastPosition = position;
        lastNormal = normal;
        projection.setPos(position);
        projection.setProjectedNormal(normal);
        CanvasCompileService.refreshWorldGeometry(level, projection);
    }

    private boolean resolve(ServerLevel level, EntityTickContext ctx) {
        MagicArrayManager manager = level.getData(ModAttachments.ARRAY_MANAGER);
        ArrayObject resolvedArray = manager.getArrayObj(arrayId);
        if (resolvedArray == null) {
            if (++missingArrayTicks > MISSING_ARRAY_GRACE_TICKS) ctx.discard();
            return false;
        }
        missingArrayTicks = 0;
        RuntimeModel model = RuntimeModelRegistry.get(level, arrayId);
        if (model == null) return false;
        ProjectionOp resolvedOp = findProjectionOp(model.root());
        if (resolvedOp == null || positionIndex >= resolvedOp.positionOps().size()) {
            ctx.discard();
            return false;
        }
        projectionOp = resolvedOp;
        array = resolvedArray;
        sampler = resolvedOp.positionOps().get(positionIndex)
                .openSampler(poseContext(level, resolvedArray));
        return true;
    }

    private static ProjectionOp findProjectionOp(CompiledOp op) {
        if (op == null) return null;
        if (op instanceof ProjectionOp projection) return projection;
        for (CompiledOp child : op.childOps()) {
            ProjectionOp found = findProjectionOp(child);
            if (found != null) return found;
        }
        return null;
    }

    private static PositionContext poseContext(ServerLevel level, ArrayObject array) {
        SurfaceFrame liveFrame = array.rootCircleGlyph().surface();
        PositionedGlyph root = array.rootCircleGlyph();
        Vec3 origin = root.center();
        double arraySize = Math.max(root.length(), root.width());
        return new PositionContext(
                Optional.empty(), Optional.empty(),
                Optional.of(new PositionContext.Reference(liveFrame, origin)),
                level.getGameTime(), arraySize, origin, Vec3.ZERO,
                liveFrame.normal(), 0.0, level.getRandom());
    }

    private static PositionedGlyph liveGlyph(ArrayObject array, PositionedGlyph glyph) {
        if (array == null || glyph == null) return glyph;
        if (array.rootCircleGlyph().glyphUuid().equals(glyph.glyphUuid())) {
            return array.rootCircleGlyph();
        }
        return array.boundGlyphs().stream()
                .filter(bound -> bound.glyphUuid().equals(glyph.glyphUuid()))
                .findFirst().orElse(glyph);
    }
}
