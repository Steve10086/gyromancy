package com.astune.gyromancy.entity.ball;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.compile.operator.ExplosionOp;
import com.astune.gyromancy.registry.ModEntities;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.network.syncher.EntityDataAccessor;
import net.minecraft.network.syncher.EntityDataSerializers;
import net.minecraft.network.syncher.SynchedEntityData;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.level.Level;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.jetbrains.annotations.NotNull;

import java.util.List;

/** A fixed-level fire projectile produced by fireball fusion. */
public final class HugeFireballEntity extends FireballEntity {
    private static final EntityDataAccessor<Integer> DATA_FIXED_LEVEL =
            SynchedEntityData.defineId(HugeFireballEntity.class, EntityDataSerializers.INT);
    private static final double MIN_SCATTER_COUNT_SIZE = 6.0;
    private static final double MAX_SCATTER_COUNT_SIZE = 12.0;
    private boolean scatterSpawned;

    public HugeFireballEntity(EntityType<HugeFireballEntity> type, Level level) {
        this(type, level, 1);
    }

    private HugeFireballEntity(EntityType<HugeFireballEntity> type, Level level, int fixedLevel) {
        super(type, level);
        entityData.set(DATA_FIXED_LEVEL, clampLevel(fixedLevel));
    }

    public HugeFireballEntity(Level level, Vec3 position, int fixedLevel) {
        this(ModEntities.HUGE_FIREBALL.get(), level, fixedLevel);
        setBallSize((float) HUGE_FIREBALL_DIAMETER);
        setPos(position);
    }

    @Override
    protected void defineSynchedData(SynchedEntityData.@NotNull Builder builder) {
        super.defineSynchedData(builder);
        builder.define(DATA_FIXED_LEVEL, 1);
    }

    public int fixedLevel() {
        return entityData.get(DATA_FIXED_LEVEL);
    }

    @Override
    protected boolean shouldFuseAtSize() {
        return false;
    }

    @Override
    protected boolean canMergeWith(FireballEntity other) {
        return false;
    }

    @Override
    protected ResourceLocation discardEffectId() {
        return ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "fire_ball");
    }

    @Override
    protected int discardEffectColor() {
        return FireballColorLevels.colorForLevel(fixedLevel());
    }

    @Override
    protected void onProjectileTerminating(String eventName) {
        if (scatterSpawned || !(level() instanceof ServerLevel serverLevel)) return;
        scatterSpawned = true;

        int count = scatterCount(getBallSize());
        for (int i = 0; i < count; i++) {
            Vec3 direction = randomDirection();
            Vec3 spawnPosition = position().add(direction.scale(Math.max(0.5, getBallSize() * 0.2)));
            Vec3 velocity = direction.scale(0.35 + random.nextDouble() * 0.15);
            FireballEntity fragment = new FireballEntity(serverLevel, spawnPosition,
                    velocity, Vec3.ZERO, 0.5F);
            fragment.setParentBindingAllowed(false);
            fragment.setIgnoreSameTypeProjectileContacts(true);
            fragment.setAverageElementLevel(averageElementLevelForLevel(fixedLevel()));
            fragment.setPayload(List.of(new ExplosionOp()));
            fragment.prepareImmediateLaunch(0.5F, velocity, Vec3.ZERO);
            serverLevel.addFreshEntity(fragment);
        }
    }

    @Override
    protected void addAdditionalSaveData(@NotNull CompoundTag tag) {
        super.addAdditionalSaveData(tag);
        tag.putInt("FixedFireLevel", fixedLevel());
    }

    @Override
    protected void readAdditionalSaveData(@NotNull CompoundTag tag) {
        super.readAdditionalSaveData(tag);
        entityData.set(DATA_FIXED_LEVEL, clampLevel(tag.getInt("FixedFireLevel")));
    }

    private static int scatterCount(float diameter) {
        double progress = Math.max(0.0, Math.min(1.0,
                (diameter - MIN_SCATTER_COUNT_SIZE) / (MAX_SCATTER_COUNT_SIZE - MIN_SCATTER_COUNT_SIZE)));
        return 5 + (int) Math.round(progress * 5.0);
    }

    private static int clampLevel(int level) {
        return Math.max(1, Math.min(FireballColorLevels.colorCount(), level));
    }

    private static double averageElementLevelForLevel(int level) {
        // Keep the one-shot fragments in the same visual color tier as their parent.
        double tier = level;
        return 1000.0 * tier * tier;
    }

    private Vec3 randomDirection() {
        double x = random.nextDouble() * 2.0 - 1.0;
        double y = random.nextDouble() * 2.0 - 1.0;
        double z = random.nextDouble() * 2.0 - 1.0;
        Vec3 direction = new Vec3(x, y, z);
        return direction.lengthSqr() < 1.0E-8 ? new Vec3(1, 0, 0) : direction.normalize();
    }
}
