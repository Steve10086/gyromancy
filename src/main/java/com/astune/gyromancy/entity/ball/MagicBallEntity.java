package com.astune.gyromancy.entity.ball;

import com.astune.gyromancy.api.array.ArrayObject;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.network.MagicBallStateEventPacket;
import com.astune.gyromancy.compile.operator.EntityPayload;
import com.astune.gyromancy.compile.operator.ElementVolumeOp;
import com.astune.gyromancy.element.ElementStorageManager;
import com.astune.gyromancy.entity.MagicEntity;
import com.astune.gyromancy.entity.ArrayRelativePosition;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.registry.ModAttachments;
import com.astune.gyromancy.util.MagicBallGeometry;
import net.minecraft.core.BlockPos;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.network.syncher.EntityDataAccessor;
import net.minecraft.network.syncher.EntityDataSerializers;
import net.minecraft.network.syncher.SynchedEntityData;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.entity.*;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;
import net.minecraft.resources.ResourceLocation;
import org.jetbrains.annotations.NotNull;
import org.jetbrains.annotations.Nullable;

import java.util.List;
import java.util.UUID;

public abstract class MagicBallEntity extends MagicEntity {
    private static final EntityDataAccessor<Float> DATA_TARGET_SIZE =
            SynchedEntityData.defineId(MagicBallEntity.class, EntityDataSerializers.FLOAT);
    private static final EntityDataAccessor<Float> DATA_CURRENT_SIZE =
            SynchedEntityData.defineId(MagicBallEntity.class, EntityDataSerializers.FLOAT);
    protected static final float SPAWN_SIZE = 0.1F;
    private static final int GROWTH_RATE = 2;
    public static final int DEFAULT_READY_TO_DISCARD_MAX_LIFETIME = 200;
    public static final double MIN_LAUNCH_SIZE = 0.5f;
    public static final double DEFAULT_MAX_SPEED = 0.5;
    public static final double DEFAULT_MAX_DISTANCE = 128.0;
    private static final double DENSITY_SEARCH_HALF_SIZE = 2.5;
    private static final double MAX_NEARBY_PROJECTILE_VOLUME = 110;
    private ArrayRelativePosition arrayRelativePosition;
    private Vec3 parentRelativePosition;
    private SurfaceFrame creationArraySurface;
    private final ElementType targetElement;
    private double averageElementLevel;
    private boolean impactThisTick;
    private boolean blockImpactThisTick;
    Vec3 acceleration = Vec3.ZERO;
    private Vec3 pendingVelocity = Vec3.ZERO;
    private Vec3 pendingAcceleration = Vec3.ZERO;

    private boolean launched = false;
    private int lifetime;
    private boolean discardVisualEventSent;
    private boolean terminalRemoval;
    private boolean ignoreSameTypeProjectileContacts;

    private int maxLifetime = DEFAULT_READY_TO_DISCARD_MAX_LIFETIME;
    private double maxSpeed = DEFAULT_MAX_SPEED;
    private double maxDistance = DEFAULT_MAX_DISTANCE;
    private boolean creationConstraintsChecked;
    private boolean densityExceededAtCreation;

    public MagicBallEntity(EntityType<? extends MagicBallEntity> type, Level level, ElementType targetElement) {
        super(type, level);
        this.targetElement = targetElement;
        this.noPhysics = true;
        this.maxLifetime = (int) (getTargetBallSize() * DEFAULT_READY_TO_DISCARD_MAX_LIFETIME);
    }

    public MagicBallEntity(EntityType<? extends MagicBallEntity> type, Level level, ElementType targetElement, Vec3 velocity, Vec3 acceleration) {
        super(type, level);
        this.pendingVelocity = velocity;
        this.pendingAcceleration = acceleration;
        this.targetElement = targetElement;
        this.noPhysics = true;
        this.maxLifetime = (int) (getTargetBallSize() * DEFAULT_READY_TO_DISCARD_MAX_LIFETIME);
    }

    @Override
    protected boolean tickBeforePayload() {
        if (advanceDiscardTimer()) return false;

        impactThisTick = false;
        blockImpactThisTick = false;
        updateArrayRelativePosition();

        if (!level().isClientSide && !creationConstraintsChecked) {
            creationConstraintsChecked = true;
            densityExceededAtCreation = exceedsNearbyProjectileVolumeLimit();
            if (touchesSameTypeProjectile(getBoundingBox())) readyToDiscard();
            if (!isAlive()) return false;
        }

        growIntoTargetSize();

        if (!launched && getTargetBallSize() < MIN_LAUNCH_SIZE){
            launchIfReady();
        }

        if (!launched && !isFullyGrown()) {
            setDeltaMovement(Vec3.ZERO);
            return false;
        }
        launchIfReady();

        if (!level().isClientSide && launched
                && (getDeltaMovement().lengthSqr() > maxSpeed * maxSpeed
                || exceedsArrayDistance(position()))) {
            requestLimitDiscard();
        }

        Vec3 start = position();
        Vec3 end = start.add(velocityThisTick);
        HitResult blockHit = level().clip(new ClipContext(start, end, ClipContext.Block.COLLIDER,
                ClipContext.Fluid.NONE, this));
        if (blockHit.getType() != HitResult.Type.MISS) {
            end = blockHit.getLocation();
        }

        if (!level().isClientSide && launched) {
            if (touchesSameTypeProjectileDuringMovement(start, end)) readyToDiscard();
            if (!isAlive()) return false;
        }

        setPos(end);
        if (!level().isClientSide && launched && exceedsArrayDistance(end)) {
            requestLimitDiscard();
        }
        blockImpactThisTick = blockHit.getType() != HitResult.Type.MISS;
        impactThisTick = blockImpactThisTick || hitLivingEntity(velocityThisTick);

        addDeltaMovement(acceleration);
        applyGravity();

        return true;
    }

    /** Starts this projectile's deferred cleanup timer. */
    public void readyToDiscard() {
        if (lifetime > 0) return;
        if (!launched) {
            lifetime = maxLifetime;
        }else{
            lifetime = 1;
        }
    }

    public final int lifetime() {
        return lifetime;
    }

    public final int maxLifetime() {
        return maxLifetime;
    }

    public int getMaxLifetime() {
        return maxLifetime;
    }
    public final void setMaxLifetime(int maxLifetime) {
        this.maxLifetime = Math.max(0, maxLifetime);
    }

    private boolean advanceDiscardTimer() {
        if (level().isClientSide || lifetime <= 0) return false;
        if (++lifetime <= maxLifetime) return false;
        dissolve();
        return true;
    }

    /** Ends this projectile through its explosion terminal state. */
    public final void explosion() {
        terminate("explosion");
    }

    /** Ends this projectile through its discard terminal state. */
    public final void dissolve() {
        terminate("discard");
    }

    /** Routes vanilla and payload direct-discard requests to the discard state. */
    public boolean onDiscardRequested() {
        if (terminalRemoval) return false;
        dissolve();
        return true;
    }

    private void terminate(String eventName) {
        if (terminalRemoval || isRemoved()) return;
        terminalRemoval = true;
        try {
            sendTerminalStateEvent(eventName);
            onProjectileTerminating(eventName);
        } finally {
            discard();
        }
    }

    /** Lets projectile variants use their own terminal-state packet and visuals. */
    protected void sendTerminalStateEvent(String eventName) {
        sendVisualStateEvent(eventName);
    }

    /** Called before this projectile is removed by {@link #explosion()} or {@link #dissolve()}. */
    protected void onProjectileTerminating(String eventName) {
    }

    /** Override for ball types whose existing Photon effect has a discard state. */
    @Nullable
    protected ResourceLocation discardEffectId() {
        return null;
    }

    /** Color used when the client receives the terminal event after this entity has vanished. */
    protected int discardEffectColor() {
        return 0xFFFFFFFF;
    }

    private void sendVisualStateEvent(String eventName) {
        ResourceLocation effectId = discardEffectId();
        if (discardVisualEventSent || level().isClientSide || isRemoved() || effectId == null) return;
        discardVisualEventSent = true;
        MagicBallStateEventPacket.broadcast(this, eventName, effectId, discardEffectColor());
    }

    /** Marks a one-shot effect that should not collide with sibling projectiles of its type. */
    public final void setIgnoreSameTypeProjectileContacts(boolean ignore) {
        ignoreSameTypeProjectileContacts = ignore;
    }

    @Override
    public Vec3 effectVelocity() {
        return velocityThisTick();
    }

    @Override
    public Vec3 effectAcceleration() {
        return payloadAcceleration();
    }

    @Override
    public boolean hasImpact() {
        return hasImpactThisTick();
    }

    @Override
    public boolean hasBlockImpact() {
        return hasBlockImpactThisTick();
    }

    @Override
    public float effectSize() {
        return getBallSize();
    }

    @Override
    public float targetEffectSize() {
        return getTargetBallSize();
    }

    @Override
    public double averageElementLevel() {
        return getAverageElementLevel();
    }

    @Override
    protected List<? extends EntityPayload> defaultPayload() {
        return List.of(ElementVolumeOp.stability(targetElement));
    }

    @Override
    protected boolean canTransferAdditionalFusionStateTo(MagicEntity target) {
        return target instanceof MagicBallEntity;
    }

    @Override
    protected void copyAdditionalFusionStateTo(MagicEntity target) {
        MagicBallEntity ball = (MagicBallEntity) target;
        ball.boundArrayId = boundArrayId;
        ball.arrayRelativePosition = arrayRelativePosition;
        ball.parentRelativePosition = parentRelativePosition;
        ball.creationArraySurface = creationArraySurface;
        ball.averageElementLevel = averageElementLevel;
        ball.acceleration = acceleration;
        ball.pendingVelocity = pendingVelocity;
        ball.pendingAcceleration = pendingAcceleration;
        ball.launched = launched;
        ball.lifetime = lifetime;
        ball.maxLifetime = maxLifetime;
        ball.maxSpeed = maxSpeed;
        ball.maxDistance = maxDistance;
        ball.creationConstraintsChecked = creationConstraintsChecked;
        ball.densityExceededAtCreation = densityExceededAtCreation;
        ball.ignoreSameTypeProjectileContacts = ignoreSameTypeProjectileContacts;
        ball.impactThisTick = false;
        ball.blockImpactThisTick = false;
        ball.entityData.set(DATA_TARGET_SIZE, getTargetBallSize());
        ball.entityData.set(DATA_CURRENT_SIZE, getBallSize());
        ball.refreshDimensions();
    }

    @Override
    protected void onFusionPositionAssigned() {
        arrayRelativePosition = null;
        parentRelativePosition = null;
    }

    @Override
    protected UUID payloadArrayIdForFusion() {
        return boundArrayId != null ? boundArrayId : super.payloadArrayIdForFusion();
    }

    protected Vec3 payloadAcceleration() {
        return acceleration;
    }

    @Override
    protected void defineSynchedData(SynchedEntityData.@NotNull Builder builder) {
        super.defineSynchedData(builder);
        builder.define(DATA_TARGET_SIZE, SPAWN_SIZE);
        builder.define(DATA_CURRENT_SIZE, SPAWN_SIZE);
    }
    public boolean hasImpactThisTick() {
        return impactThisTick;
    }

    public boolean hasBlockImpactThisTick() {
        return blockImpactThisTick;
    }

    private boolean hitLivingEntity(Vec3 velocity) {
        var searchBox = getBoundingBox().expandTowards(velocity).inflate(0.1);
        return !level().getEntitiesOfClass(LivingEntity.class, searchBox,
                LivingEntity::isAlive).isEmpty();
    }

    public float getBallSize() {
        return entityData.get(DATA_CURRENT_SIZE);
    }

    public float getTargetBallSize() {
        return entityData.get(DATA_TARGET_SIZE);
    }

    public float getTargetSize() {
        return getTargetBallSize();
    }

    public boolean isFullyGrown() {
        return getBallSize() >= getTargetBallSize();
    }
    public boolean isLaunched() {
        return launched;
    }
    public int getGrowthTicks() {
        return getTargetBallSize() <= SPAWN_SIZE ? 0 : (int)Math.ceil(100.0F / GROWTH_RATE);
    }

    public void setBallSize(float size) {
        setTargetSize(size);
    }

    public void setTargetVolume(double volume) {
        Vec3 velocity = getDeltaMovement();
        setTargetSize((float)MagicBallGeometry.sizeForVolume(volume, SPAWN_SIZE));
        setDeltaMovement(velocity);
    }

    protected void setTargetSize(float size) {
        float targetSize = Math.max(SPAWN_SIZE, size);
        entityData.set(DATA_TARGET_SIZE, targetSize);
        refreshDimensions();
    }

    protected void growIntoTargetSize() {
        float cur = getBallSize();
        float targetSize = getTargetBallSize();
        if (cur == targetSize) return;

        float step = Math.max(0.001F, (Math.max(cur, targetSize) - SPAWN_SIZE) * GROWTH_RATE / 100);
        entityData.set(DATA_CURRENT_SIZE, cur < targetSize
                ? Math.min(targetSize, cur + step)
                : Math.max(targetSize, cur - step));
        refreshDimensions();
    }

    private void launchIfReady() {
        if (launched) return;

        rotatePendingMotionToCurrentArraySurface();
        launched = true;

        acceleration = pendingAcceleration;
        setDeltaMovement(pendingVelocity);
        if (!level().isClientSide
                && (densityExceededAtCreation || exceedsNearbyProjectileVolumeLimit())) {
            readyToDiscard();
        }
    }

    /** Maximum permitted projectile speed in blocks per tick. */
    public final double getMaxSpeed() {
        return maxSpeed;
    }

    public final void setMaxSpeed(double maxSpeed) {
        if (!Double.isFinite(maxSpeed) || maxSpeed < 0.0) {
            throw new IllegalArgumentException("Maximum projectile speed must be finite and non-negative");
        }
        this.maxSpeed = maxSpeed;
    }

    /** Maximum distance from the bound array's root circle, in blocks. */
    public final double getMaxDistance() {
        return maxDistance;
    }

    public final void setMaxDistance(double maxDistance) {
        if (!Double.isFinite(maxDistance) || maxDistance < 0.0) {
            throw new IllegalArgumentException("Maximum projectile distance must be finite and non-negative");
        }
        this.maxDistance = maxDistance;
    }

    private void requestLimitDiscard() {
        readyToDiscard();
    }

    private boolean exceedsArrayDistance(Vec3 location) {
        if (!(level() instanceof ServerLevel serverLevel) || boundArrayId == null) return false;
        ArrayObject array = serverLevel.getData(ModAttachments.ARRAY_MANAGER).getArrayObj(boundArrayId);
        return array != null
                && location.distanceToSqr(array.rootCircleGlyph().center()) > maxDistance * maxDistance;
    }

    private boolean touchesSameTypeProjectile(AABB sweptBounds) {
        for (MagicBallEntity other : level().getEntitiesOfClass(MagicBallEntity.class, sweptBounds,
                candidate -> candidate != this && candidate.isAlive() && candidate.getType() == getType())) {
            if (!handleSameTypeProjectileContact(other)) return true;
            if (!isAlive()) return false;
        }
        return false;
    }

    private boolean touchesSameTypeProjectileDuringMovement(Vec3 start, Vec3 end) {
        AABB ownBounds = getBoundingBox();
        Vec3 movement = end.subtract(start);
        Vec3 startCenter = new Vec3(
                (ownBounds.minX + ownBounds.maxX) * 0.5,
                (ownBounds.minY + ownBounds.maxY) * 0.5,
                (ownBounds.minZ + ownBounds.maxZ) * 0.5);
        Vec3 endCenter = startCenter.add(movement);
        double halfWidth = ownBounds.getXsize() * 0.5;
        double halfHeight = ownBounds.getYsize() * 0.5;
        AABB sweptBounds = ownBounds.expandTowards(movement);
        for (MagicBallEntity other : level().getEntitiesOfClass(MagicBallEntity.class, sweptBounds,
                candidate -> candidate != this && candidate.isAlive() && candidate.getType() == getType())) {
            if (segmentIntersectsAabb(startCenter, endCenter,
                    other.getBoundingBox().inflate(halfWidth, halfHeight, halfWidth))) {
                return !handleSameTypeProjectileContact(other);
            }
        }
        return false;
    }

    /** Returns true when a projectile-specific collision rule handled the contact. */
    protected boolean handleSameTypeProjectileContact(MagicBallEntity other) {
        return ignoreSameTypeProjectileContacts || other.ignoreSameTypeProjectileContacts;
    }

    protected final boolean ignoresSameTypeProjectileContacts(MagicBallEntity other) {
        return ignoreSameTypeProjectileContacts || other.ignoreSameTypeProjectileContacts;
    }

    /** Makes a fresh ball fully grown and moving on its first tick. */
    public final void prepareImmediateLaunch(float size, Vec3 velocity, Vec3 launchAcceleration) {
        float initialSize = Math.max(SPAWN_SIZE, size);
        entityData.set(DATA_TARGET_SIZE, initialSize);
        entityData.set(DATA_CURRENT_SIZE, initialSize);
        refreshDimensions();
        pendingVelocity = Vec3.ZERO;
        pendingAcceleration = Vec3.ZERO;
        acceleration = launchAcceleration == null ? Vec3.ZERO : launchAcceleration;
        launched = true;
        creationConstraintsChecked = true;
        densityExceededAtCreation = false;
        lifetime = 0;
        maxLifetime = Math.max(1, (int) (initialSize * DEFAULT_READY_TO_DISCARD_MAX_LIFETIME));
        setDeltaMovement(velocity == null ? Vec3.ZERO : velocity);
        velocityThisTick = getDeltaMovement();
    }

    private static boolean segmentIntersectsAabb(Vec3 start, Vec3 end, AABB bounds) {
        double[] origin = {start.x, start.y, start.z};
        double[] direction = {end.x - start.x, end.y - start.y, end.z - start.z};
        double[] minimum = {bounds.minX, bounds.minY, bounds.minZ};
        double[] maximum = {bounds.maxX, bounds.maxY, bounds.maxZ};
        double entry = 0.0;
        double exit = 1.0;
        for (int axis = 0; axis < 3; axis++) {
            if (Math.abs(direction[axis]) < 1.0E-9) {
                if (origin[axis] < minimum[axis] || origin[axis] > maximum[axis]) return false;
                continue;
            }
            double first = (minimum[axis] - origin[axis]) / direction[axis];
            double second = (maximum[axis] - origin[axis]) / direction[axis];
            if (first > second) {
                double swap = first;
                first = second;
                second = swap;
            }
            entry = Math.max(entry, first);
            exit = Math.min(exit, second);
            if (entry > exit) return false;
        }
        return true;
    }

    protected boolean exceedsNearbyProjectileVolumeLimit() {
        AABB nearbyBounds = new AABB(
                getX() - DENSITY_SEARCH_HALF_SIZE,
                getY() - DENSITY_SEARCH_HALF_SIZE,
                getZ() - DENSITY_SEARCH_HALF_SIZE,
                getX() + DENSITY_SEARCH_HALF_SIZE,
                getY() + DENSITY_SEARCH_HALF_SIZE,
                getZ() + DENSITY_SEARCH_HALF_SIZE);
        double totalVolume = MagicBallGeometry.volume(getTargetBallSize());
        for (MagicBallEntity other : level().getEntitiesOfClass(MagicBallEntity.class, nearbyBounds,
                candidate -> candidate != this && candidate.getType() == getType())) {
            totalVolume += MagicBallGeometry.volume(other.getTargetBallSize());
            if (totalVolume > MAX_NEARBY_PROJECTILE_VOLUME) return true;
        }
        return totalVolume > MAX_NEARBY_PROJECTILE_VOLUME;
    }

    @Override
    protected void onBoundToArray(ServerLevel serverLevel, ArrayObject array) {
        captureArrayRelativePosition();
    }

    private void updateArrayRelativePosition() {
        if (parent() instanceof Entity parentEntity) {
            updateEntityRelativePosition(parentEntity);
            return;
        }
        if (!(parent() instanceof ArrayObject)
                || !(level() instanceof ServerLevel serverLevel)
                || boundArrayId == null) {
            arrayRelativePosition = null;
            return;
        }
        ArrayObject array = serverLevel.getData(ModAttachments.ARRAY_MANAGER)
                .getArrayObj(boundArrayId);
        if (array == null) {
            arrayRelativePosition = null;
            return;
        }
        if (launched) {
            arrayRelativePosition = null;
            return;
        }
        if (arrayRelativePosition == null) {
            arrayRelativePosition = ArrayRelativePosition.capture(
                    position(), array.rootCircleGlyph().center(),
                    array.rootCircleGlyph().surface());
        }
        setPos(arrayRelativePosition.resolve(
                array.rootCircleGlyph().center(), array.rootCircleGlyph().surface()));
    }

    private void updateEntityRelativePosition(Entity parentEntity) {
        if (launched || !parentEntity.isAlive() || parentEntity.level() != level()) {
            parentRelativePosition = null;
            return;
        }
        if (parentRelativePosition == null) {
            parentRelativePosition = position().subtract(parentEntity.position());
        }
        setPos(parentEntity.position().add(parentRelativePosition));
    }

    private void captureArrayRelativePosition() {
        if (!(level() instanceof ServerLevel serverLevel) || boundArrayId == null) return;
        ArrayObject array = serverLevel.getData(ModAttachments.ARRAY_MANAGER)
                .getArrayObj(boundArrayId);
        if (array == null) return;
        if (creationArraySurface == null) {
            creationArraySurface = array.rootCircleGlyph().surface();
        }
        arrayRelativePosition = ArrayRelativePosition.capture(
                position(), array.rootCircleGlyph().center(),
                array.rootCircleGlyph().surface());
    }

    /**
     * Reorients motion authored against the array's creation frame to the
     * frame that exists when this ball is actually launched.
     */
    private void rotatePendingMotionToCurrentArraySurface() {
        if (!(level() instanceof ServerLevel serverLevel)
                || boundArrayId == null || creationArraySurface == null) return;

        ArrayObject array = serverLevel.getData(ModAttachments.ARRAY_MANAGER)
                .getArrayObj(boundArrayId);
        if (array == null) return;

        SurfaceFrame currentSurface = array.rootCircleGlyph().surface();
        pendingVelocity = rotateBetweenArraySurfaces(
                pendingVelocity, creationArraySurface, currentSurface);
        //pendingAcceleration = rotateBetweenArraySurfaces(
        //        pendingAcceleration, creationArraySurface, currentSurface);
    }

    /**
     * Calculates the angle between two orthonormal array frames and applies
     * that frame rotation to a world-space vector using Rodrigues' formula.
     */
    private static Vec3 rotateBetweenArraySurfaces(
            Vec3 vector, SurfaceFrame from, SurfaceFrame to) {
        double trace = from.axisU().dot(to.axisU())
                + from.axisV().dot(to.axisV())
                + from.normal().dot(to.normal());
        double cosine = Math.max(-1.0, Math.min(1.0, (trace - 1.0) * 0.5));
        double angle = Math.acos(cosine);
        if (angle < 1.0E-10 || vector.lengthSqr() < 1.0E-12) return vector;

        Vec3 axis = from.axisU().cross(to.axisU())
                .add(from.axisV().cross(to.axisV()))
                .add(from.normal().cross(to.normal()));
        if (axis.lengthSqr() < 1.0E-12) {
            axis = halfTurnAxis(from.axisU(), to.axisU());
            if (axis.lengthSqr() < 1.0E-12) {
                axis = halfTurnAxis(from.axisV(), to.axisV());
            }
            if (axis.lengthSqr() < 1.0E-12) {
                axis = halfTurnAxis(from.normal(), to.normal());
            }
        }
        if (axis.lengthSqr() < 1.0E-12) return vector;

        axis = axis.normalize();
        double sine = Math.sin(angle);
        double cosineAngle = Math.cos(angle);
        return vector.scale(cosineAngle)
                .add(axis.cross(vector).scale(sine))
                .add(axis.scale(axis.dot(vector) * (1.0 - cosineAngle)));
    }

    private static Vec3 halfTurnAxis(Vec3 from, Vec3 to) {
        Vec3 axis = from.add(to);
        return axis.lengthSqr() < 1.0E-12 ? Vec3.ZERO : axis.normalize();
    }

    public void bindGeneratedEntity(MagicBallEntity entity, String scratchKey) {
        if (boundArrayId == null || !(level() instanceof ServerLevel serverLevel)) return;

        entity.bindToArray(boundArrayId);
        serverLevel.getData(ModAttachments.ARRAY_MANAGER)
                .setArrayScratchValue(boundArrayId, scratchKey, ArrayObject.EntityRef.of(entity));
    }

    public double getAverageElementLevel() {
        return averageElementLevel;
    }

    public void setAverageElementLevel(double averageElementLevel) {
        this.averageElementLevel = averageElementLevel;
    }

    public ElementType elementType() {
        return targetElement;
    }

    protected Vec3 launchVelocity(Vec3 velocity, double arrowSizeSum, double liftDirection) {
        double speed = velocity.length();
        double lift = ((arrowSizeSum - speed) + 0.2 * speed) * liftDirection;
        return velocity.add(0.0, lift, 0.0);
    }

    @Override
    public void onSyncedDataUpdated(@NotNull EntityDataAccessor<?> key) {
        super.onSyncedDataUpdated(key);
        if (DATA_TARGET_SIZE.equals(key)) {
            refreshDimensions();
        } else if (DATA_CURRENT_SIZE.equals(key)) {
            refreshDimensions();
        }
    }

    @Override
    public @NotNull EntityDimensions getDimensions(@NotNull Pose pose) {
        float size = getBallSize();
        return EntityDimensions.scalable(size, size);
    }

    @Override
    public boolean shouldRenderAtSqrDistance(double distance) {
        double size = Math.max(getBallSize(), getTargetBallSize());
        double range = Math.max(1.0, size * 10.0) * 64.0 * getViewScale();
        return distance < range * range;
    }

    @Override
    protected void readAdditionalSaveData(@NotNull CompoundTag tag) {
        super.readAdditionalSaveData(tag);
        if (tag.contains("Size")) setBallSize(tag.getFloat("Size"));
        if (tag.contains("CurrentSize")) entityData.set(DATA_CURRENT_SIZE, tag.getFloat("CurrentSize"));
        if (tag.hasUUID("ArrayId")) boundArrayId = tag.getUUID("ArrayId");
        if (tag.contains("ArrayRelativeU")) {
            arrayRelativePosition = new ArrayRelativePosition(
                    tag.getDouble("ArrayRelativeU"),
                    tag.getDouble("ArrayRelativeV"),
                    tag.getDouble("ArrayRelativeNormal"));
        }
        if (tag.contains("ArrayCreationAxisUX")) {
            Vec3 axisU = new Vec3(
                    tag.getDouble("ArrayCreationAxisUX"),
                    tag.getDouble("ArrayCreationAxisUY"),
                    tag.getDouble("ArrayCreationAxisUZ"));
            Vec3 axisV = new Vec3(
                    tag.getDouble("ArrayCreationAxisVX"),
                    tag.getDouble("ArrayCreationAxisVY"),
                    tag.getDouble("ArrayCreationAxisVZ"));
            Vec3 normal = new Vec3(
                    tag.getDouble("ArrayCreationNormalX"),
                    tag.getDouble("ArrayCreationNormalY"),
                    tag.getDouble("ArrayCreationNormalZ"));
            creationArraySurface = new SurfaceFrame(Vec3.ZERO, axisU, axisV, normal);
        }
        if (tag.contains("PendingVelX")) {
            pendingVelocity = new Vec3(tag.getDouble("PendingVelX"), tag.getDouble("PendingVelY"), tag.getDouble("PendingVelZ"));
        }
        if (tag.contains("PendingAccelX")) {
            pendingAcceleration = new Vec3(tag.getDouble("PendingAccelX"), tag.getDouble("PendingAccelY"), tag.getDouble("PendingAccelZ"));
        }
        launched = tag.getBoolean("Launched");
        lifetime = Math.max(0, tag.getInt("DiscardLifetime"));
        if (tag.contains("MaxDiscardLifetime")) {
            maxLifetime = Math.max(0, tag.getInt("MaxDiscardLifetime"));
        }
        if (tag.contains("MaxSpeed")) setMaxSpeed(tag.getDouble("MaxSpeed"));
        if (tag.contains("MaxDistance")) setMaxDistance(tag.getDouble("MaxDistance"));
        creationConstraintsChecked = tag.getBoolean("CreationConstraintsChecked");
        densityExceededAtCreation = tag.getBoolean("DensityExceededAtCreation");
        if (boundArrayId != null) {
            setArrayParentIfAbsent(boundArrayId);
            bindPayloadToArray(boundArrayId);
        }

    }

    @Override
    protected void addAdditionalSaveData(@NotNull CompoundTag tag) {
        super.addAdditionalSaveData(tag);
        tag.putFloat("Size", getTargetBallSize());
        tag.putFloat("CurrentSize", getBallSize());
        if (boundArrayId != null) tag.putUUID("ArrayId", boundArrayId);
        if (arrayRelativePosition != null) {
            tag.putDouble("ArrayRelativeU", arrayRelativePosition.u());
            tag.putDouble("ArrayRelativeV", arrayRelativePosition.v());
            tag.putDouble("ArrayRelativeNormal", arrayRelativePosition.normal());
        }
        if (creationArraySurface != null) {
            tag.putDouble("ArrayCreationAxisUX", creationArraySurface.axisU().x);
            tag.putDouble("ArrayCreationAxisUY", creationArraySurface.axisU().y);
            tag.putDouble("ArrayCreationAxisUZ", creationArraySurface.axisU().z);
            tag.putDouble("ArrayCreationAxisVX", creationArraySurface.axisV().x);
            tag.putDouble("ArrayCreationAxisVY", creationArraySurface.axisV().y);
            tag.putDouble("ArrayCreationAxisVZ", creationArraySurface.axisV().z);
            tag.putDouble("ArrayCreationNormalX", creationArraySurface.normal().x);
            tag.putDouble("ArrayCreationNormalY", creationArraySurface.normal().y);
            tag.putDouble("ArrayCreationNormalZ", creationArraySurface.normal().z);
        }
        tag.putDouble("PendingVelX", pendingVelocity.x);
        tag.putDouble("PendingVelY", pendingVelocity.y);
        tag.putDouble("PendingVelZ", pendingVelocity.z);
        tag.putDouble("PendingAccelX", pendingAcceleration.x);
        tag.putDouble("PendingAccelY", pendingAcceleration.y);
        tag.putDouble("PendingAccelZ", pendingAcceleration.z);
        tag.putBoolean("Launched", launched);
        tag.putInt("DiscardLifetime", lifetime);
        tag.putInt("MaxDiscardLifetime", maxLifetime);
        tag.putDouble("MaxSpeed", maxSpeed);
        tag.putDouble("MaxDistance", maxDistance);
        tag.putBoolean("CreationConstraintsChecked", creationConstraintsChecked);
        tag.putBoolean("DensityExceededAtCreation", densityExceededAtCreation);

    }

    public boolean inSphere(Vec3 target, double radius) {
        return MagicBallGeometry.inSphere(position(), target, radius);
    }

    @Override
    public final List<BlockPos> listInside() {
        return containedPositions(getBallSize());
    }

    protected List<BlockPos> containedPositions(float size) {
        return MagicBallGeometry.containedPositions(position(), size);
    }

    protected void moveWithResistance(double factor, double constant) {
        Vec3 velocity = getDeltaMovement();
        setPos(position().add(velocity));
        double speed = velocity.length();
        if (speed == 0.0) return;

        double loss = Math.max(0.0, factor * speed - constant);
        setDeltaMovement(velocity.scale(Math.max(0.0, speed - loss) / speed));
    }

    protected long consumeElement(List<BlockPos> positions, ElementType type, long amount) {
        return ElementStorageManager.INSTANCE.consume(level(), positions, type, amount);
    }

    protected void reduceElementWithMana(ElementType type, long manaCost) {
        reduceElementWithMana(containedPositions(getTargetSize()), type, manaCost);
    }

    private void reduceElementWithMana(List<BlockPos> positions, ElementType type, long manaCost) {
        ElementStorageManager.INSTANCE.reduceWithMana(
                level(), positions, type, manaCost);
    }

}
