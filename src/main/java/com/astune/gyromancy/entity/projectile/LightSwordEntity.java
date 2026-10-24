package com.astune.gyromancy.entity.projectile;

import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.element.ElementStorageManager;
import com.astune.gyromancy.item.LightCrystalItem;
import com.astune.gyromancy.registry.ModEntities;
import com.astune.gyromancy.registry.ModItems;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.Registries;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.nbt.NbtUtils;
import net.minecraft.network.syncher.EntityDataAccessor;
import net.minecraft.network.syncher.EntityDataSerializers;
import net.minecraft.network.syncher.SynchedEntityData;
import net.minecraft.server.level.ChunkLevel;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.damagesource.DamageTypes;
import net.minecraft.world.effect.MobEffectInstance;
import net.minecraft.world.effect.MobEffects;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.EntityDimensions;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.Pose;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.level.ChunkPos;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.EntityHitResult;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;
import net.neoforged.neoforge.event.level.ChunkTicketLevelUpdatedEvent;
import org.joml.Vector3f;

import java.util.Optional;
import java.util.UUID;

/**
 * Fixed-speed, ownerless sword. This is deliberately a plain Entity: it has no
 * magic-effect parent, payload, arrow pickup, drag, or inherited projectile logic.
 * Its position is the blade tip; its visual body extends backwards from it.
 */
public final class LightSwordEntity extends Entity {
    private static final byte FLYING = 0;
    private static final byte IN_BLOCK = 1;
    private static final byte IN_PLAYER = 2;
    private static final EntityDataAccessor<Float> SIZE =
            SynchedEntityData.defineId(LightSwordEntity.class, EntityDataSerializers.FLOAT);
    private static final EntityDataAccessor<Vector3f> FACING =
            SynchedEntityData.defineId(LightSwordEntity.class, EntityDataSerializers.VECTOR3);
    private static final EntityDataAccessor<Byte> MODE =
            SynchedEntityData.defineId(LightSwordEntity.class, EntityDataSerializers.BYTE);
    private static final EntityDataAccessor<Integer> PLAYER_ID =
            SynchedEntityData.defineId(LightSwordEntity.class, EntityDataSerializers.INT);
    private static final EntityDataAccessor<Vector3f> PLAYER_OFFSET =
            SynchedEntityData.defineId(LightSwordEntity.class, EntityDataSerializers.VECTOR3);
    private static final EntityDataAccessor<Vector3f> PLAYER_FACING =
            SynchedEntityData.defineId(LightSwordEntity.class, EntityDataSerializers.VECTOR3);

    private int age;
    private BlockPos supportingPos;
    private BlockState supportingState;
    private UUID attachedPlayer;
    private boolean anchorRegistered;
    private Vec3 lerpTarget;
    private int lerpSteps;
    private long tickingChunk = Long.MIN_VALUE;

    public LightSwordEntity(EntityType<? extends LightSwordEntity> type, Level level) {
        super(type, level);
        noPhysics = true;
        setNoGravity(true);
    }

    public LightSwordEntity(Level level, Vec3 position, float size, Vec3 facing) {
        this(ModEntities.LIGHT_SWORD.get(), level);
        entityData.set(SIZE, LightSwordLogic.safeSize(size));
        entityData.set(FACING, LightSwordLogic.direction(facing).toVector3f());
        refreshDimensions();
        setPos(position);
        setDeltaMovement(direction().scale(LightSwordLogic.SPEED));
        updateRotation();
    }

    @Override
    protected void defineSynchedData(SynchedEntityData.Builder builder) {
        builder.define(SIZE, 1.0F);
        builder.define(FACING, new Vector3f(0.0F, 0.0F, 1.0F));
        builder.define(MODE, FLYING);
        builder.define(PLAYER_ID, -1);
        builder.define(PLAYER_OFFSET, new Vector3f());
        builder.define(PLAYER_FACING, new Vector3f(0.0F, 0.0F, 1.0F));
    }

    public float swordSize() { return entityData.get(SIZE); }

    public Vec3 direction() {
        if (entityData.get(MODE) == IN_PLAYER
                && level().getEntity(entityData.get(PLAYER_ID)) instanceof Player player) {
            return LightSwordLogic.direction(LightSwordLogic.fromPlayerFrame(
                    new Vec3(entityData.get(PLAYER_FACING)), player.yBodyRot));
        }
        return LightSwordLogic.direction(new Vec3(entityData.get(FACING)));
    }

    @Override
    public EntityDimensions getDimensions(Pose pose) {
        float size = entityData == null ? 1.0F : swordSize();
        float width = 0.15F * LightSwordLogic.safeSize(size);
        return EntityDimensions.scalable(width, width);
    }

    @Override
    public AABB getBoundingBoxForCulling() {
        return getBoundingBox().inflate(swordSize());
    }

    @Override
    public boolean shouldRenderAtSqrDistance(double distance) {
        double range = Math.max(1.0, swordSize() * 10.0) * 64.0 * getViewScale();
        return distance < range * range;
    }

    @Override
    public void onSyncedDataUpdated(EntityDataAccessor<?> accessor) {
        super.onSyncedDataUpdated(accessor);
        if (SIZE.equals(accessor)) refreshDimensions();
    }

    @Override
    public void onAddedToLevel() {
        super.onAddedToLevel();
        if (!level().isClientSide && !isInTickingChunk()) discard();
    }

    @Override
    public boolean shouldBeSaved() {
        return level() instanceof ServerLevel serverLevel
                && serverLevel.getChunkSource().chunkMap.getDistanceManager()
                        .inEntityTickingRange(chunkPosition().toLong());
    }

    private boolean isInTickingChunk() {
        long chunk = chunkPosition().toLong();
        if (chunk == tickingChunk) return true;
        if (level() instanceof ServerLevel serverLevel
                && serverLevel.getChunkSource().chunkMap.getDistanceManager()
                        .inEntityTickingRange(chunk)) {
            tickingChunk = chunk;
            return true;
        }
        return false;
    }

    public static void onChunkTicketLevelUpdated(ChunkTicketLevelUpdatedEvent event) {
        if (!ChunkLevel.isEntityTicking(event.getOldTicketLevel())
                || ChunkLevel.isEntityTicking(event.getNewTicketLevel())) return;
        ServerLevel level = event.getLevel();
        ChunkPos chunk = new ChunkPos(event.getChunkPos());
        double margin = LightSwordLogic.LIFETIME * LightSwordLogic.SPEED;
        AABB bounds = new AABB(
                chunk.getMinBlockX(), level.getMinBuildHeight() - margin, chunk.getMinBlockZ(),
                chunk.getMaxBlockX() + 1.0, level.getMaxBuildHeight() + margin,
                chunk.getMaxBlockZ() + 1.0);
        for (LightSwordEntity sword : level.getEntities(
                ModEntities.LIGHT_SWORD.get(), bounds, sword -> true)) {
            sword.discard();
        }
    }

    @Override
    public void tick() {
        super.tick();
        if (!isAlive()) return;
        if (level().isClientSide) {
            tickClient();
            return;
        }

        // Validate the support before expiry: a destroyed block never grants a drop.
        if (entityData.get(MODE) == IN_BLOCK) {
            if (!hasIntactSupport()) { discard(); return; }
            if (!anchorRegistered) {
                LightSwordBlockDamage.registerAnchor((ServerLevel) level(), this,
                        supportingPos, supportingState);
                anchorRegistered = true;
            }
            setDeltaMovement(Vec3.ZERO);
        } else if (entityData.get(MODE) == IN_PLAYER) {
            if (!followPlayer()) { discard(); return; }
        }

        if (age >= LightSwordLogic.LIFETIME) { expire(); return; }
        if (entityData.get(MODE) == FLYING) fly();
        if (isAlive() && !isInTickingChunk()) { discard(); return; }
        if (isAlive() && ++age >= LightSwordLogic.LIFETIME) expire();
    }

    private void tickClient() {
        if (entityData.get(MODE) == IN_PLAYER) {
            followPlayer();
        } else if (lerpSteps > 0 && lerpTarget != null) {
            setPos(position().lerp(lerpTarget, 1.0 / lerpSteps--));
        } else if (entityData.get(MODE) == FLYING) {
            setPos(position().add(direction().scale(LightSwordLogic.SPEED)));
        }
        updateRotation();
    }

    @Override
    public void lerpTo(double x, double y, double z, float yaw, float pitch, int steps) {
        lerpTarget = new Vec3(x, y, z);
        lerpSteps = Math.max(1, steps);
    }

    private void fly() {
        Vec3 velocity = direction().scale(LightSwordLogic.SPEED);
        setDeltaMovement(velocity);
        Vec3 start = position();
        Vec3 end = start.add(velocity);
        BlockHitResult blockHit = level().clip(new ClipContext(start, end,
                ClipContext.Block.COLLIDER, ClipContext.Fluid.NONE, this));
        if (blockHit.getType() != HitResult.Type.MISS) end = blockHit.getLocation();

        EntityHitResult entityHit = firstEntityHit(start, end);
        if (entityHit != null) {
            hitEntity(entityHit);
        } else if (blockHit.getType() != HitResult.Type.MISS) {
            hitBlock(blockHit);
        } else {
            setPos(end);
        }
    }

    private EntityHitResult firstEntityHit(Vec3 start, Vec3 end) {
        double radius = Math.max(0.01, swordSize() * 0.075);
        AABB sweep = new AABB(start, end).inflate(radius);
        EntityHitResult nearest = null;
        double distance = Double.MAX_VALUE;
        for (Entity target : level().getEntities(this, sweep, entity ->
                !(entity instanceof LightSwordEntity) && entity.canBeHitByProjectile())) {
            AABB targetBounds = target.getBoundingBox().inflate(radius);
            Optional<Vec3> intersection = targetBounds.contains(start)
                    ? Optional.of(start) : targetBounds.clip(start, end);
            if (intersection.isEmpty()) continue;
            double candidateDistance = start.distanceToSqr(intersection.get());
            if (candidateDistance >= distance) continue;
            distance = candidateDistance;
            nearest = new EntityHitResult(target, intersection.get());
        }
        return nearest;
    }

    private void hitEntity(EntityHitResult hit) {
        Entity target = hit.getEntity();
        setPos(hit.getLocation());
        boolean damaged = target.hurt(damageSources().source(DamageTypes.ARROW, this, null),
                LightSwordLogic.damage(swordSize()));
        if (damaged && target instanceof LivingEntity living) {
            living.addEffect(new MobEffectInstance(MobEffects.GLOWING,
                    LightSwordLogic.GLOWING_DURATION, 0), this);
        }
        if (!(target instanceof Player player) || !player.isAlive()) {
            discard();
            return;
        }
        attachedPlayer = player.getUUID();
        entityData.set(PLAYER_ID, player.getId());
        entityData.set(PLAYER_OFFSET, LightSwordLogic.toPlayerFrame(
                position().subtract(player.position()), player.yBodyRot).toVector3f());
        entityData.set(PLAYER_FACING, LightSwordLogic.toPlayerFrame(
                direction(), player.yBodyRot).toVector3f());
        entityData.set(MODE, IN_PLAYER);
        setDeltaMovement(Vec3.ZERO);
    }

    private void hitBlock(BlockHitResult hit) {
        supportingPos = hit.getBlockPos().immutable();
        supportingState = level().getBlockState(supportingPos);
        setPos(hit.getLocation().add(Vec3.atLowerCornerOf(hit.getDirection().getNormal()).scale(0.01)));
        entityData.set(MODE, IN_BLOCK);
        setDeltaMovement(Vec3.ZERO);
        anchorRegistered = true;
        LightSwordBlockDamage.hit((ServerLevel) level(), this, supportingPos, supportingState);
    }

    private boolean followPlayer() {
        Player player = level().getEntity(entityData.get(PLAYER_ID)) instanceof Player found
                ? found : null;
        if (player == null && !level().isClientSide && attachedPlayer != null) {
            Entity resolved = ((ServerLevel) level()).getEntity(attachedPlayer);
            if (resolved instanceof Player found) {
                player = found;
                entityData.set(PLAYER_ID, player.getId());
            }
        }
        if (player == null || !player.isAlive() || player.isRemoved()) return false;
        Vec3 offset = LightSwordLogic.fromPlayerFrame(
                new Vec3(entityData.get(PLAYER_OFFSET)), player.yBodyRot);
        setPos(player.position().add(offset));
        setDeltaMovement(Vec3.ZERO);
        updateRotation();
        return true;
    }

    private boolean hasIntactSupport() {
        return supportingPos != null && supportingState != null
                && level().hasChunkAt(supportingPos)
                && !supportingState.isAir()
                && level().getBlockState(supportingPos).equals(supportingState);
    }

    /** The only drop path is natural expiry while still lodged in an intact block. */
    private void expire() {
        if (entityData.get(MODE) == IN_BLOCK && hasIntactSupport()) {
            long light = ElementStorageManager.INSTANCE.get(level(), blockPosition()).get(ElementType.LIGHT);
            if (random.nextDouble() < LightSwordLogic.fragmentChance(light)) {
                ItemEntity drop = spawnAtLocation(ModItems.LIGHT_CRYSTAL.get());
                if (drop != null) LightCrystalItem.markFragmentDrop(drop);
            }
        }
        discard();
    }

    private void updateRotation() {
        Vec3 facing = direction();
        setYRot((float) Math.toDegrees(Math.atan2(-facing.x, facing.z)));
        setXRot((float) Math.toDegrees(Math.asin(-facing.y)));
    }

    @Override
    public boolean isPushedByFluid() { return false; }

    @Override
    public void push(double x, double y, double z) { /* Fixed flight or fixed attachment. */ }

    @Override
    public void remove(RemovalReason reason) {
        if (!level().isClientSide && supportingPos != null) {
            LightSwordBlockDamage.removeAnchor((ServerLevel) level(), supportingPos, getUUID());
        }
        super.remove(reason);
    }

    @Override
    protected void addAdditionalSaveData(CompoundTag tag) {
        tag.putInt("Age", age);
        tag.putFloat("SwordSize", swordSize());
        tag.putByte("Mode", entityData.get(MODE));
        putVector(tag, "Facing", new Vec3(entityData.get(FACING)));
        if (supportingPos != null && supportingState != null) {
            tag.putLong("SupportingPos", supportingPos.asLong());
            tag.put("SupportingState", NbtUtils.writeBlockState(supportingState));
        }
        if (attachedPlayer != null) {
            tag.putUUID("AttachedPlayer", attachedPlayer);
            putVector(tag, "PlayerOffset", new Vec3(entityData.get(PLAYER_OFFSET)));
            putVector(tag, "PlayerFacing", new Vec3(entityData.get(PLAYER_FACING)));
        }
    }

    @Override
    protected void readAdditionalSaveData(CompoundTag tag) {
        age = Math.max(0, tag.getInt("Age"));
        entityData.set(SIZE, LightSwordLogic.safeSize(tag.getFloat("SwordSize")));
        entityData.set(FACING, LightSwordLogic.direction(readVector(tag, "Facing")).toVector3f());
        entityData.set(MODE, tag.getByte("Mode"));
        if (tag.contains("SupportingPos")) {
            supportingPos = BlockPos.of(tag.getLong("SupportingPos"));
            supportingState = NbtUtils.readBlockState(
                    level().registryAccess().lookupOrThrow(Registries.BLOCK), tag.getCompound("SupportingState"));
        }
        if (tag.hasUUID("AttachedPlayer")) {
            attachedPlayer = tag.getUUID("AttachedPlayer");
            entityData.set(PLAYER_OFFSET, readVector(tag, "PlayerOffset").toVector3f());
            entityData.set(PLAYER_FACING, readVector(tag, "PlayerFacing").toVector3f());
        }
        refreshDimensions();
    }

    private static void putVector(CompoundTag tag, String key, Vec3 vector) {
        CompoundTag value = new CompoundTag();
        value.putDouble("X", vector.x);
        value.putDouble("Y", vector.y);
        value.putDouble("Z", vector.z);
        tag.put(key, value);
    }

    private static Vec3 readVector(CompoundTag tag, String key) {
        CompoundTag value = tag.getCompound(key);
        return new Vec3(value.getDouble("X"), value.getDouble("Y"), value.getDouble("Z"));
    }
}
