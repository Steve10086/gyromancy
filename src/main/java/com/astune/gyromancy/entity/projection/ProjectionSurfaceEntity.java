package com.astune.gyromancy.entity.projection;

import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.canvas.CanvasEntity;
import com.astune.gyromancy.canvas.CanvasTextureMode;
import com.astune.gyromancy.entity.ArrayFrameAccess;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.network.protocol.Packet;
import net.minecraft.network.protocol.game.ClientGamePacketListener;
import net.minecraft.network.protocol.game.ClientboundAddEntityPacket;
import net.minecraft.network.syncher.EntityDataAccessor;
import net.minecraft.network.syncher.EntityDataSerializers;
import net.minecraft.network.syncher.SynchedEntityData;
import net.minecraft.server.level.ServerEntity;
import net.minecraft.util.Mth;
import net.minecraft.world.damagesource.DamageSource;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.MoverType;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.material.PushReaction;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;

import java.util.List;
import java.util.UUID;

/**
 * Shared free-floating surface for every projection entity.
 *
 * <p>This class owns the degrees of freedom a projection has as an effect
 * surface: exact world position, client-side position interpolation, surface
 * normal/roll orientation, display size and the render-only entrance pose. It
 * does not own payload state; only the concrete projection entity that can
 * carry runtime payloads implements that lifecycle.</p>
 */
public abstract class ProjectionSurfaceEntity extends CanvasEntity {
    private static final EntityDataAccessor<Float> DATA_VIEW_YAW =
            SynchedEntityData.defineId(ProjectionSurfaceEntity.class, EntityDataSerializers.FLOAT);
    private static final EntityDataAccessor<Float> DATA_VIEW_PITCH =
            SynchedEntityData.defineId(ProjectionSurfaceEntity.class, EntityDataSerializers.FLOAT);
    private static final EntityDataAccessor<Float> DATA_NORMAL_X =
            SynchedEntityData.defineId(ProjectionSurfaceEntity.class, EntityDataSerializers.FLOAT);
    private static final EntityDataAccessor<Float> DATA_NORMAL_Y =
            SynchedEntityData.defineId(ProjectionSurfaceEntity.class, EntityDataSerializers.FLOAT);
    private static final EntityDataAccessor<Float> DATA_NORMAL_Z =
            SynchedEntityData.defineId(ProjectionSurfaceEntity.class, EntityDataSerializers.FLOAT);
    private static final EntityDataAccessor<Float> DATA_ROLL_DEGREES =
            SynchedEntityData.defineId(ProjectionSurfaceEntity.class, EntityDataSerializers.FLOAT);
    private static final EntityDataAccessor<Long> DATA_SPAWN_GAME_TICK =
            SynchedEntityData.defineId(ProjectionSurfaceEntity.class, EntityDataSerializers.LONG);
    /** Fractional display size override; 0 keeps the source document size. */
    private static final EntityDataAccessor<Float> DATA_PROJECTION_SIZE =
            SynchedEntityData.defineId(ProjectionSurfaceEntity.class, EntityDataSerializers.FLOAT);

    private boolean clientNormalSyncPending;
    private Vec3 previousRenderNormal;
    private Float previousRenderRoll;
    private float appliedProjectionRoll;
    private int clientLerpSteps;
    private double clientLerpX;
    private double clientLerpY;
    private double clientLerpZ;
    private UUID boundArrayId;

    protected ProjectionSurfaceEntity(EntityType<? extends ProjectionSurfaceEntity> type,
                                      Level level) {
        super(type, level);
        setNoGravity(true);
        noPhysics = true;
    }

    /**
     * Single creation sequence shared by every projection surface.
     *
     * <p>Callers only supply the pose and document; spawn tick, exact position,
     * orientation, view angles, roll target and bounding box are initialized in
     * one place.</p>
     */
    protected final void initializeProjection(Vec3 center, Direction facing,
                                              CanvasDocument document,
                                              Vec3 viewDirection,
                                              float viewYaw, float viewPitch,
                                              float roll) {
        setPos(center);
        setDocumentInternal(document, false);
        setDirection(facing);
        setProjectedOrientation(viewDirection, roll);
        setRollTarget(roll);
        setProjectionView(viewYaw, viewPitch);
        setSpawnGameTick(level().getGameTime());
        setPos(center);
        recalculateBoundingBox();
    }

    /** Variant that preserves an explicitly supplied surface frame axes. */
    protected final void initializeProjection(SurfaceFrame frame, CanvasDocument document,
                                              float roll) {
        setPos(frame.origin());
        setDocumentInternal(document, false);
        setDirection(Direction.getNearest(frame.normal()));
        setProjectedOrientation(frame.normal(), roll);
        setSurfaceOrientation(frame.normal(), frame.axisU(), frame.axisV());
        setRollTarget(roll);
        setProjectionView(0.0F, 0.0F);
        setSpawnGameTick(level().getGameTime());
        setPos(frame.origin());
        recalculateBoundingBox();
    }

    /** BlockAttachedEntity only updates its integer anchor; projections need exact coordinates. */
    @Override
    public void setPos(double x, double y, double z) {
        pos = BlockPos.containing(x, y, z);
        setPosRaw(x, y, z);
        recalculateBoundingBox();
        hasImpulse = true;
    }

    @Override
    public Vec3 trackingPosition() {
        return position();
    }

    @Override
    public CanvasTextureMode textureMode() {
        return usesAlphaMaskMaterial()
                ? CanvasTextureMode.ALPHA_MASK : CanvasTextureMode.OVERLAY;
    }

    /** Whether the client should use the stroke-only alpha mask material. */
    public boolean usesAlphaMaskMaterial() {
        return false;
    }

    /** Binds this surface to the array that emitted it. */
    public void bindToArray(UUID arrayId) {
        boundArrayId = arrayId;
    }

    /** The owning array, if this surface was emitted by one. */
    public UUID boundArrayId() {
        return boundArrayId;
    }

    /**
     * The emitting array frame used by operators attached to this projection.
     * Effects summoned by the projection's own array use that array's runtime
     * frame instead of this method.
     */
    public SurfaceFrame currentArrayFrame() {
        return ArrayFrameAccess.current(level(), boundArrayId);
    }

    public Vec3 effectFacing() {
        return surfaceNormal();
    }

    public void setEffectDirection(Vec3 direction) {
        if (direction == null || direction.lengthSqr() < 1.0E-8) return;
        setProjectedNormal(direction.normalize());
    }

    /** Projection planes are display surfaces, never physical breakable entities. */
    @Override
    public boolean hurt(DamageSource source, float amount) {
        return false;
    }

    @Override
    public boolean isInvulnerableTo(DamageSource source) {
        return true;
    }

    @Override
    public boolean isPickable() {
        return false;
    }

    @Override
    public boolean canBeHitByProjectile() {
        return false;
    }

    @Override
    public boolean canBeCollidedWith() {
        return false;
    }

    @Override
    public boolean isPushable() {
        return false;
    }

    @Override
    public boolean isPushedByFluid() {
        return false;
    }

    @Override
    public PushReaction getPistonPushReaction() {
        return PushReaction.IGNORE;
    }

    @Override
    public boolean skipAttackInteraction(Entity entity) {
        return true;
    }

    @Override
    public void push(Entity entity) {
        // Projection planes never participate in entity pushing.
    }

    @Override
    public void push(Vec3 movement) {
        // Projection planes never participate in entity pushing.
    }

    @Override
    public void push(double x, double y, double z) {
        // Projection planes never participate in entity pushing.
    }

    @Override
    public void move(MoverType type, Vec3 movement) {
        // Projection planes never participate in external movement.
    }

    /** Keeps server-driven projection movement visually smooth between updates. */
    @Override
    public void lerpTo(double x, double y, double z, float yaw, float pitch, int steps) {
        if (!level().isClientSide) {
            setPos(x, y, z);
            return;
        }
        Vec3 target = new Vec3(x, y, z);
        if (position().distanceToSqr(target)
                >= CanvasProjectionMotion.TELEPORT_SNAP_DISTANCE
                * CanvasProjectionMotion.TELEPORT_SNAP_DISTANCE) {
            clientLerpSteps = 0;
            setPos(target);
            return;
        }
        clientLerpX = x;
        clientLerpY = y;
        clientLerpZ = z;
        clientLerpSteps = Math.max(1, steps);
    }

    @Override
    public Packet<ClientGamePacketListener> getAddEntityPacket(ServerEntity entity) {
        return new ClientboundAddEntityPacket(
                this, entity, CanvasEntity.attachmentData(getDirection(), orientation()));
    }

    @Override
    public void addAdditionalSaveData(net.minecraft.nbt.CompoundTag compound) {
        super.addAdditionalSaveData(compound);
        compound.putDouble("surface_normal_x", surfaceNormal().x);
        compound.putDouble("surface_normal_y", surfaceNormal().y);
        compound.putDouble("surface_normal_z", surfaceNormal().z);
        compound.putFloat("surface_roll", projectionRoll());
        compound.putLong("spawn_game_tick", entityData.get(DATA_SPAWN_GAME_TICK));
        compound.putFloat("projection_size", projectionSize());
        if (boundArrayId != null) compound.putUUID("bound_array_id", boundArrayId);
    }

    @Override
    public void readAdditionalSaveData(net.minecraft.nbt.CompoundTag compound) {
        super.readAdditionalSaveData(compound);
        if (compound.contains("surface_normal_x")) {
            float roll = compound.getFloat("surface_roll");
            setProjectedOrientation(new Vec3(
                    compound.getDouble("surface_normal_x"),
                    compound.getDouble("surface_normal_y"),
                    compound.getDouble("surface_normal_z")),
                    roll);
            setRollTarget(roll);
        }
        if (compound.contains("spawn_game_tick")) {
            entityData.set(DATA_SPAWN_GAME_TICK, compound.getLong("spawn_game_tick"));
        }
        if (compound.contains("projection_size")) {
            entityData.set(DATA_PROJECTION_SIZE, compound.getFloat("projection_size"));
        }
        if (compound.hasUUID("bound_array_id")) {
            boundArrayId = compound.getUUID("bound_array_id");
        }
    }

    public float projectionYaw() {
        return entityData.get(DATA_VIEW_YAW);
    }

    public float projectionPitch() {
        return entityData.get(DATA_VIEW_PITCH);
    }

    public void setProjectionView(float viewYaw, float viewPitch) {
        entityData.set(DATA_VIEW_YAW, viewYaw);
        entityData.set(DATA_VIEW_PITCH, viewPitch);
    }

    protected final void setSpawnGameTick(long gameTick) {
        entityData.set(DATA_SPAWN_GAME_TICK, gameTick);
    }

    @Override
    protected void defineSynchedData(SynchedEntityData.Builder builder) {
        super.defineSynchedData(builder);
        builder.define(DATA_VIEW_YAW, 0.0F);
        builder.define(DATA_VIEW_PITCH, 0.0F);
        builder.define(DATA_NORMAL_X, 0.0F);
        builder.define(DATA_NORMAL_Y, 0.0F);
        builder.define(DATA_NORMAL_Z, -1.0F);
        builder.define(DATA_ROLL_DEGREES, 0.0F);
        builder.define(DATA_SPAWN_GAME_TICK, Long.MIN_VALUE);
        builder.define(DATA_PROJECTION_SIZE, 0.0F);
    }

    /** Display size override; {@code 0} keeps the source document size. */
    public float projectionSize() {
        return entityData.get(DATA_PROJECTION_SIZE);
    }

    public void setProjectionSize(float size) {
        entityData.set(DATA_PROJECTION_SIZE, size > 0.0F ? size : 0.0F);
        recalculateBoundingBox();
    }

    @Override
    public double worldWidth() {
        float size = projectionSize();
        return size > 0.0F ? size : super.worldWidth();
    }

    @Override
    public double worldHeight() {
        float size = projectionSize();
        return size > 0.0F ? size : super.worldHeight();
    }

    public List<BlockPos> listInside() {
        return List.of();
    }

    public AABB bounds() {
        return getBoundingBox();
    }

    public void setProjectedNormal(Vec3 normal) {
        setProjectedOrientation(normal, projectionRoll());
    }

    public float projectionRoll() {
        return appliedProjectionRoll;
    }

    protected final float projectionRollTarget() {
        return entityData.get(DATA_ROLL_DEGREES);
    }

    protected final void setRollTarget(float rollDegrees) {
        entityData.set(DATA_ROLL_DEGREES, Mth.wrapDegrees(rollDegrees));
    }

    protected final void setProjectedOrientation(Vec3 normal, float rollDegrees) {
        Vec3 normalized = normal.normalize();
        entityData.set(DATA_NORMAL_X, (float) normalized.x);
        entityData.set(DATA_NORMAL_Y, (float) normalized.y);
        entityData.set(DATA_NORMAL_Z, (float) normalized.z);
        applyProjectedOrientation(normalized, rollDegrees);
    }

    protected final void applyProjectedOrientation(Vec3 normal, float rollDegrees) {
        SurfaceFrame frame = WandProjectionVisuals.rolledFrame(
                SurfaceFrame.facing(position(), normal, new Vec3(0.0, 1.0, 0.0)),
                rollDegrees);
        appliedProjectionRoll = Mth.wrapDegrees(rollDegrees);
        setSurfaceOrientation(frame.normal(), frame.axisU(), frame.axisV());
    }

    /** Frame used only for rendering between client ticks. */
    public SurfaceFrame renderSurfaceFrame(float partialTick) {
        Vec3 current = surfaceNormal();
        Vec3 previous = previousRenderNormal == null ? current : previousRenderNormal;
        Vec3 rendered = CanvasProjectionMotion.interpolateDirection(
                previous, current, partialTick);
        return renderSurfaceFrameAt(partialTick, renderCenter(partialTick), rendered);
    }

    /**
     * Builds a frame from a render-time predicted pose. The server-synchronized
     * roll is still interpolated, while position and normal may come from the
     * local player's current render frame.
     */
    public SurfaceFrame renderSurfaceFrameAt(float partialTick, Vec3 center, Vec3 normal) {
        float currentRoll = projectionRoll();
        float previousRoll = previousRenderRoll == null ? currentRoll : previousRenderRoll;
        float renderedRoll = CanvasProjectionMotion.interpolateRoll(
                previousRoll, currentRoll, partialTick);
        return WandProjectionVisuals.rolledFrame(
                SurfaceFrame.facing(
                        center, normal, new Vec3(0.0, 1.0, 0.0)),
                renderedRoll);
    }

    /** Render-only scale; compiler geometry always remains at full size. */
    public float renderEntranceScale(float partialTick) {
        long spawnTick = entityData.get(DATA_SPAWN_GAME_TICK);
        double age = spawnTick == Long.MIN_VALUE
                ? tickCount + partialTick
                : level().getGameTime() + partialTick - spawnTick;
        return WandProjectionVisuals.entranceScale(age);
    }

    /** Exact interpolated center shared by the canvas and its client effects. */
    public Vec3 renderCenter(float partialTick) {
        return new Vec3(
                Mth.lerp(partialTick, xo, getX()),
                Mth.lerp(partialTick, yo, getY()),
                Mth.lerp(partialTick, zo, getZ()));
    }

    @Override
    public void onSyncedDataUpdated(EntityDataAccessor<?> key) {
        super.onSyncedDataUpdated(key);
        if (DATA_NORMAL_X.equals(key) || DATA_NORMAL_Y.equals(key)
                || DATA_NORMAL_Z.equals(key) || DATA_ROLL_DEGREES.equals(key)) {
            if (level().isClientSide) {
                // All normal components and the roll target are sent as entity
                // metadata. Defer reading them until tick so no mixed
                // intermediate normal can reach the renderer.
                clientNormalSyncPending = true;
            }
        }
        if (DATA_PROJECTION_SIZE.equals(key)) {
            recalculateBoundingBox();
        }
    }

    @Override
    protected void recalculateBoundingBox() {
        // Entity's base constructor calls setPos(), which dispatches here before
        // CanvasEntity's direction field has been initialized. Do not inspect
        // the projection plane until construction has reached CanvasEntity.
        if (getDirection() == null) return;
        double width = worldWidth();
        double height = worldHeight();
        Vec3 widthAxis = surfaceWidthAxis();
        Vec3 heightAxis = surfaceHeightAxis();
        Vec3 normal = surfaceNormal();
        double sizeX = Math.abs(widthAxis.x) * width
                + Math.abs(heightAxis.x) * height + Math.abs(normal.x) * DEPTH;
        double sizeY = Math.abs(widthAxis.y) * width
                + Math.abs(heightAxis.y) * height + Math.abs(normal.y) * DEPTH;
        double sizeZ = Math.abs(widthAxis.z) * width
                + Math.abs(heightAxis.z) * height + Math.abs(normal.z) * DEPTH;
        setBoundingBox(AABB.ofSize(position(), sizeX, sizeY, sizeZ));
    }

    @Override
    public boolean survives() {
        // Projection planes intentionally occupy the same space as the caster's
        // view volume and are not physical hanging entities.
        return true;
    }

    @Override
    public void tick() {
        if (level().isClientSide) {
            previousRenderNormal = surfaceNormal();
            previousRenderRoll = appliedProjectionRoll;
        }
        super.tick();
        if (level().isClientSide) {
            tickClientInterpolation();
            tickClientPositionInterpolation();
        } else {
            tickServerProjection();
        }
    }

    /** Server-side per-tick behaviour supplied by the concrete projection type. */
    protected void tickServerProjection() {
    }

    private void tickClientPositionInterpolation() {
        if (clientLerpSteps <= 0) return;
        double divisor = clientLerpSteps;
        setPos(
                getX() + (clientLerpX - getX()) / divisor,
                getY() + (clientLerpY - getY()) / divisor,
                getZ() + (clientLerpZ - getZ()) / divisor);
        clientLerpSteps--;
    }

    private void tickClientInterpolation() {
        Vec3 nextNormal = surfaceNormal();
        if (clientNormalSyncPending) {
            clientNormalSyncPending = false;
            Vec3 synced = new Vec3(
                    entityData.get(DATA_NORMAL_X), entityData.get(DATA_NORMAL_Y),
                    entityData.get(DATA_NORMAL_Z));
            if (synced.lengthSqr() > 1.0E-12) nextNormal = synced.normalize();
        }

        float nextRoll = CanvasProjectionMotion.smoothRoll(
                projectionRoll(), projectionRollTarget());
        if (nextNormal.distanceToSqr(surfaceNormal()) > 1.0E-12
                || Math.abs(Mth.wrapDegrees(nextRoll - projectionRoll())) > 1.0E-5F) {
            applyProjectedOrientation(nextNormal, nextRoll);
        }
    }

    @Override
    public void dropItem(Entity brokenEntity) {
        // A projection is a spell surface, not a breakable hanging canvas.
    }

    @Override
    public net.minecraft.world.InteractionResult interact(
            net.minecraft.world.entity.player.Player player,
            net.minecraft.world.InteractionHand hand) {
        return net.minecraft.world.InteractionResult.PASS;
    }
}
