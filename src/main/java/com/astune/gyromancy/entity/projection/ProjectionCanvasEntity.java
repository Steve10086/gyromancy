package com.astune.gyromancy.entity.projection;

import com.astune.gyromancy.api.effect.MagicEffect;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.canvas.CanvasCompileService;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.compile.operator.EntityPayload;
import com.astune.gyromancy.entity.EntityPayloadHost;
import com.astune.gyromancy.registry.ModAttachments;
import com.astune.gyromancy.registry.ModEntities;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.Vec3;

import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * A projection surface driven directly by an array effect.
 *
 * <p>Unlike the caster-bound wand projection, this entity can own runtime
 * payloads. Position and orientation live in {@link ProjectionSurfaceEntity};
 * this class only adds the {@link EntityPayload} lifecycle.</p>
 */
public class ProjectionCanvasEntity extends ProjectionSurfaceEntity implements MagicEffect {
    private static final String PAYLOAD_KEY = "PosePayload";
    private final Map<String, Object> payloadData = new HashMap<>();
    private final EntityPayloadHost payloadHost = new EntityPayloadHost();

    public ProjectionCanvasEntity(EntityType<? extends ProjectionCanvasEntity> type,
                                  Level level) {
        super(type, level);
    }

    /** Creates a projection plane that keeps the supplied frame and never follows a player. */
    public static ProjectionCanvasEntity createFixed(Level level,
                                                     SurfaceFrame frame,
                                                     CanvasDocument document) {
        ProjectionCanvasEntity canvas = new ProjectionCanvasEntity(
                ModEntities.CANVAS_PROJECTION.get(), level);
        canvas.initializeProjection(frame, document, 0.0F);
        return canvas;
    }

    @Override
    public boolean usesAlphaMaskMaterial() {
        return document().hasStructureButEmptyRaster();
    }

    /** Attaches pose payloads; only needed on the server side entity. */
    public void setPayload(List<? extends EntityPayload> newPayload) {
        payloadHost.setPayload(newPayload);
    }

    public List<EntityPayload> payload() {
        return payloadHost.payload();
    }

    public void bindPayloadToArray(UUID arrayId) {
        bindToArray(arrayId);
        payloadHost.bindToArray(level(), arrayId);
    }

    @Override
    public void setEffectDirection(Vec3 direction) {
        if (direction == null || direction.lengthSqr() < 1.0E-8) return;
        Vec3 normalized = direction.normalize();
        if (surfaceNormal().distanceToSqr(normalized) <= 1.0E-8) return;
        super.setEffectDirection(normalized);
        CanvasCompileService.markProjectionGeometryDirty(this);
    }

    @Override
    protected void tickServerProjection() {
        payloadHost.tick(this, payloadData);
    }

    @Override
    public void remove(Entity.RemovalReason reason) {
        payloadHost.onOwnerRemoved(level(), this);
        super.remove(reason);
    }

    @Override
    public void addAdditionalSaveData(CompoundTag compound) {
        super.addAdditionalSaveData(compound);
        payloadHost.save(compound, PAYLOAD_KEY);
    }

    @Override
    public void readAdditionalSaveData(CompoundTag compound) {
        super.readAdditionalSaveData(compound);
        payloadHost.load(compound, PAYLOAD_KEY, List.of());
    }

    @Override
    public final void tick() {
        if (!level().isClientSide && hasMissingEmitter()) {
            discard();
            return;
        }
        super.tick();
    }

    private boolean hasMissingEmitter() {
        UUID arrayId = boundArrayId();
        if (arrayId == null || !(level() instanceof ServerLevel serverLevel)) return false;
        return serverLevel.getData(ModAttachments.ARRAY_MANAGER).getArrayObj(arrayId) == null;
    }

}
