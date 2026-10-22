package com.astune.gyromancy.entity.projection;

import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.canvas.CanvasCompileService;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.item.ProjectionCastingItem;
import com.astune.gyromancy.registry.ModEntities;
import net.minecraft.core.Direction;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.network.syncher.EntityDataAccessor;
import net.minecraft.network.syncher.EntityDataSerializers;
import net.minecraft.network.syncher.SynchedEntityData;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.Vec3;

import java.util.Optional;
import java.util.UUID;

/** A projection canvas that follows its caster while a casting item is used. */
public class WandProjectionEntity extends ProjectionSurfaceEntity {
    private static final EntityDataAccessor<Float> DATA_PROJECTION_OFFSET =
            SynchedEntityData.defineId(WandProjectionEntity.class, EntityDataSerializers.FLOAT);
    private static final EntityDataAccessor<Optional<UUID>> DATA_OWNER =
            SynchedEntityData.defineId(WandProjectionEntity.class, EntityDataSerializers.OPTIONAL_UUID);
    private static final EntityDataAccessor<Boolean> DATA_MIRROR_OFFSET =
            SynchedEntityData.defineId(WandProjectionEntity.class, EntityDataSerializers.BOOLEAN);
    private static final EntityDataAccessor<Boolean> DATA_DEBUG_ARRAY_MATERIAL =
            SynchedEntityData.defineId(WandProjectionEntity.class, EntityDataSerializers.BOOLEAN);

    private UUID owner;
    private float projectionRollTarget;
    private boolean projectionRollTargetInitialized;

    public WandProjectionEntity(EntityType<? extends WandProjectionEntity> type, Level level) {
        super(type, level);
    }

    public static WandProjectionEntity create(Level level,
                                              Vec3 center,
                                              Direction facing,
                                              CanvasDocument document,
                                              UUID owner,
                                              Vec3 viewDirection,
                                              float viewYaw,
                                              float viewPitch,
                                              float projectionOffset,
                                              boolean mirrorOffset) {
        WandProjectionEntity projection = new WandProjectionEntity(
                ModEntities.WAND_PROJECTION.get(), level);
        projection.initialiseForCaster(owner, projectionOffset, mirrorOffset);
        projection.initializeProjection(center, facing, document, viewDirection.normalize(),
                viewYaw, viewPitch, 0.0F);
        return projection;
    }

    /** Shared pose computation for every caster-bound projection. */
    public static WandProjectionEntity createFor(ServerLevel level, Player player,
                                                 InteractionHand hand, double distance,
                                                 CanvasDocument document) {
        Vec3 view = player.getViewVector(1.0F).normalize();
        boolean mirror = WandProjectionPose.mirrorForHand(player.getMainArm(), hand);
        Vec3 center = WandProjectionPose.targetCenter(
                player.getEyePosition(), view, distance, player.getYRot(), mirror);
        return create(level, center, Direction.getNearest(view), document,
                player.getUUID(), view,
                player.getYRot() + 180.0F, player.getXRot(),
                (float) distance, mirror);
    }

    private void initialiseForCaster(UUID owner, float projectionOffset, boolean mirrorOffset) {
        this.owner = owner;
        entityData.set(DATA_OWNER, Optional.of(owner));
        entityData.set(DATA_PROJECTION_OFFSET, projectionOffset);
        entityData.set(DATA_MIRROR_OFFSET, mirrorOffset);
    }

    public UUID owner() {
        return owner != null ? owner : entityData.get(DATA_OWNER).orElse(null);
    }

    public float projectionOffset() {
        return entityData.get(DATA_PROJECTION_OFFSET);
    }

    public boolean mirrorsWandOffset() {
        return entityData.get(DATA_MIRROR_OFFSET);
    }

    public boolean usesDebugArrayMaterial() {
        return entityData.get(DATA_DEBUG_ARRAY_MATERIAL);
    }

    public void setDebugArrayMaterial(boolean enabled) {
        entityData.set(DATA_DEBUG_ARRAY_MATERIAL, enabled);
    }

    @Override
    public boolean usesAlphaMaskMaterial() {
        return usesDebugArrayMaterial();
    }

    @Override
    protected void tickServerProjection() {
        if (!(level() instanceof ServerLevel serverLevel) || owner == null) return;
        Player player = serverLevel.getPlayerByUUID(owner);
        if (player == null || !player.isUsingItem()
                || !(player.getUseItem().getItem() instanceof ProjectionCastingItem)) {
            discard();
            return;
        }

        Vec3 view = player.getViewVector(1.0F).normalize();
        Vec3 targetCenter = WandProjectionPose.targetCenter(
                player.getEyePosition(), view,
                projectionOffset(), player.getYRot(), mirrorsWandOffset());
        // The client predicts the pose every render frame. Keep the server
        // state authoritative and current as well, without adding a second
        // multi-tick smoothing delay here.
        if (!projectionRollTargetInitialized) {
            projectionRollTarget = projectionRoll();
            projectionRollTargetInitialized = true;
        }
        projectionRollTarget = CanvasProjectionMotion.advanceRollTarget(
                projectionRollTarget, CanvasProjectionMotion.ROLL_DEGREES_PER_TICK);
        setRollTarget(projectionRollTarget);
        float nextRoll = CanvasProjectionMotion.smoothRoll(
                projectionRoll(), projectionRollTarget);
        SurfaceFrame previous = surfaceFrame();
        setProjectionView(player.getYRot() + 180.0F, player.getXRot());
        setPos(targetCenter);
        setProjectedOrientation(view, nextRoll);
        SurfaceFrame current = surfaceFrame();
        if (previous.origin().distanceToSqr(current.origin()) > 1.0E-8
                || previous.normal().dot(current.normal()) < 1.0 - 1.0E-8
                || previous.axisU().dot(current.axisU()) < 1.0 - 1.0E-8) {
            CanvasCompileService.markProjectionGeometryDirty(this);
        }
    }

    @Override
    protected void defineSynchedData(SynchedEntityData.Builder builder) {
        super.defineSynchedData(builder);
        builder.define(DATA_PROJECTION_OFFSET, 1.0F);
        builder.define(DATA_OWNER, Optional.empty());
        builder.define(DATA_MIRROR_OFFSET, false);
        builder.define(DATA_DEBUG_ARRAY_MATERIAL, false);
    }

    @Override
    public void addAdditionalSaveData(CompoundTag compound) {
        super.addAdditionalSaveData(compound);
        if (owner != null) compound.putUUID("wand_owner", owner);
        compound.putFloat("projection_offset", projectionOffset());
        compound.putBoolean("mirror_offset", mirrorsWandOffset());
        compound.putBoolean("debug_array_material", usesDebugArrayMaterial());
    }

    @Override
    public void readAdditionalSaveData(CompoundTag compound) {
        super.readAdditionalSaveData(compound);
        owner = compound.hasUUID("wand_owner") ? compound.getUUID("wand_owner") : null;
        entityData.set(DATA_OWNER, owner == null
                ? Optional.empty() : Optional.of(owner));
        if (compound.contains("projection_offset")) {
            entityData.set(DATA_PROJECTION_OFFSET, compound.getFloat("projection_offset"));
        }
        if (compound.contains("mirror_offset")) {
            entityData.set(DATA_MIRROR_OFFSET, compound.getBoolean("mirror_offset"));
        }
        if (compound.contains("debug_array_material")) {
            entityData.set(DATA_DEBUG_ARRAY_MATERIAL,
                    compound.getBoolean("debug_array_material"));
        }
    }
}
