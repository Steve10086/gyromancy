package com.astune.gyromancy.entity.ball;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.element.ElementEquilibriumSource;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.compile.operator.ExplosionOp;
import com.astune.gyromancy.registry.ModEntities;
import com.astune.gyromancy.util.MagicBallGeometry;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.core.BlockPos;
import net.minecraft.network.syncher.EntityDataAccessor;
import net.minecraft.network.syncher.EntityDataSerializers;
import net.minecraft.network.syncher.SynchedEntityData;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.tags.BlockTags;
import net.minecraft.core.particles.ParticleTypes;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.level.GameRules;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.world.level.material.Fluids;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.jetbrains.annotations.NotNull;

import java.util.ArrayList;
import java.util.List;
import java.util.OptionalLong;

/** A fixed-level fire projectile produced by fireball fusion. */
public final class HugeFireballEntity extends FireballEntity implements ElementEquilibriumSource {
    private static final EntityDataAccessor<Integer> DATA_FIXED_LEVEL =
            SynchedEntityData.defineId(HugeFireballEntity.class, EntityDataSerializers.INT);
    private static final double MIN_SCATTER_COUNT_SIZE = 6.0;
    private static final double MAX_SCATTER_COUNT_SIZE = 12.0;
    private static final long FIRE_EQUILIBRIUM = 1000L;
    private static final int RANDOM_TICK_SECTION_VOLUME = 16 * 16 * 16;
    private static final int MAX_WATER_SMOKE_CELLS_PER_TICK = 8;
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
    public List<BlockPos> equilibriumPositions() {
        return MagicBallGeometry.containedPositions(position(), getBallSize());
    }

    @Override
    public OptionalLong equilibriumAt(BlockPos pos, ElementType element) {
        if (element != ElementType.FIRE) return OptionalLong.empty();
        double radius = getBallSize() * 0.5;
        Vec3 center = position().add(0.0, radius, 0.0);
        return center.distanceToSqr(Vec3.atCenterOf(pos)) <= radius * radius
                ? OptionalLong.of(FIRE_EQUILIBRIUM)
                : OptionalLong.empty();
    }

    @Override
    protected void tickAfterPayload() {
        super.tickAfterPayload();
        if (level().isClientSide || !(level() instanceof ServerLevel serverLevel) || !isAlive()) return;
        affectInterior(serverLevel);
        dissolveOverlappingProjectiles(serverLevel);
    }

    @Override
    protected boolean handleSameTypeProjectileContact(
            com.astune.gyromancy.entity.ball.MagicBallEntity other) {
        // The exact sphere-distance pass below owns HugeFireBall's contact behavior.
        return true;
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
        return ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "fire_ball_large");
    }

    @Override
    protected int discardEffectColor() {
        return FireballColorLevels.colorForLevel(fixedLevel());
    }

    private void affectInterior(ServerLevel serverLevel) {
        List<BlockPos> waterSmokeCells = new ArrayList<>();
        int randomTickSpeed = serverLevel.getGameRules().getInt(GameRules.RULE_RANDOMTICKING);

        for (BlockPos pos : equilibriumPositions()) {
            BlockState state = serverLevel.getBlockState(pos);
            if (state.getFluidState().is(Fluids.WATER)) {
                if (state.hasProperty(BlockStateProperties.WATERLOGGED)) {
                    serverLevel.setBlock(pos,
                            state.setValue(BlockStateProperties.WATERLOGGED, false), 3);
                } else {
                    serverLevel.setBlock(pos, Blocks.AIR.defaultBlockState(), 3);
                }
                if (waterSmokeCells.size() < MAX_WATER_SMOKE_CELLS_PER_TICK) {
                    waterSmokeCells.add(pos);
                }
                continue;
            }

            if (randomTickSpeed > 0
                    && state.is(BlockTags.BASE_STONE_OVERWORLD)
                    && random.nextInt(RANDOM_TICK_SECTION_VOLUME) < randomTickSpeed) {
                serverLevel.setBlock(pos, Blocks.LAVA.defaultBlockState(), 3);
            }
        }

        if (tickCount % 5 == 0) {
            Vec3 center = position().add(0.0, getBallSize() * 0.5, 0.0);
            serverLevel.sendParticles(ParticleTypes.SMOKE, center.x, center.y, center.z,
                    2, getBallSize() * 0.15, getBallSize() * 0.15,
                    getBallSize() * 0.15, 0.01);
        }
        for (BlockPos pos : waterSmokeCells) {
            Vec3 center = Vec3.atCenterOf(pos);
            serverLevel.sendParticles(ParticleTypes.SMOKE, center.x, center.y, center.z,
                    3, 0.15, 0.15, 0.15, 0.01);
        }
    }

    private void dissolveOverlappingProjectiles(ServerLevel serverLevel) {
        Vec3 center = position().add(0.0, getBallSize() * 0.5, 0.0);
        double radius = getBallSize() * 0.5;
        List<MagicBallEntity> overlapping = new ArrayList<>();

        for (Entity entity : serverLevel.getAllEntities()) {
            if (!(entity instanceof MagicBallEntity projectile)
                    || projectile == this
                    || !projectile.isAlive()) {
                continue;
            }
            double otherRadius = projectile.getBallSize() * 0.5;
            Vec3 otherCenter = projectile.position().add(0.0, otherRadius, 0.0);
            double combinedRadius = radius + otherRadius;
            if (center.distanceToSqr(otherCenter) <= combinedRadius * combinedRadius) {
                overlapping.add(projectile);
            }
        }

        for (MagicBallEntity projectile : overlapping) {
            if (projectile.isAlive()) projectile.dissolve();
        }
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
