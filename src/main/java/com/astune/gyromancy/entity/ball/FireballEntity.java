package com.astune.gyromancy.entity.ball;

import com.astune.gyromancy.api.effect.MagicFusionEvent;
import com.astune.gyromancy.compile.operator.ExplosionOp;
import com.astune.gyromancy.compile.operator.FireProjectileOp;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.network.FireballStateEventPacket;
import com.astune.gyromancy.registry.ModEntities;
import com.astune.gyromancy.util.MagicBallGeometry;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.network.chat.Component;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.Vec3;
import org.jetbrains.annotations.NotNull;

import java.util.Map;
import java.util.WeakHashMap;

public class FireballEntity extends MagicBallEntity {
    public static final double HUGE_FIREBALL_DIAMETER = 6.0;
    private static final float DEFAULT_EXPLOSION_POWER = 1.5F;
    private static final MagicFusionEvent<FireballFusionContext> HUGE_FIREBALL_FUSION =
            new HugeFireballFusionEvent();
    private static final int UNSTABLE_NOTIFY_TICKS = 20;
    private static final double UNSTABLE_NOTIFY_RADIUS = 32.0;
    private static final double UNSTABLE_NOTIFY_RADIUS_SQR =
            UNSTABLE_NOTIFY_RADIUS * UNSTABLE_NOTIFY_RADIUS;
    private static final Map<ServerLevel, UnstableNotice> LAST_UNSTABLE_NOTICE = new WeakHashMap<>();

    private boolean fusionTriggered;
    private boolean unstable;

    public FireballEntity(EntityType<? extends FireballEntity> type, Level level) {
        super(type, level, ElementType.FIRE);
        initRuntimeData(DEFAULT_EXPLOSION_POWER);
    }

    public FireballEntity(Level level, Vec3 pos, Vec3 velocity, Vec3 acceleration, float size) {
        super(ModEntities.FIREBALL.get(), level, ElementType.FIRE, velocity, acceleration);
        setBallSize(size);
        initRuntimeData(Math.max(1.0F, size));
        this.acceleration = acceleration == null ? Vec3.ZERO : acceleration;
        setPos(pos);
        // A fireball spawned beyond its own transformation size can never stabilize.
        unstable = size > HUGE_FIREBALL_DIAMETER;
    }

    @Override
    protected void tickAfterPayload() {
        super.tickAfterPayload();
        if (!level().isClientSide && !fusionTriggered && shouldFuseAtSize()
                && getBallSize() >= HUGE_FIREBALL_DIAMETER) {
            fusionTriggered = true;
            if (unstable && level() instanceof ServerLevel serverLevel) {
                // Unstable fireballs collapse at full growth instead of fusing.
                notifyUnstableFire(serverLevel, position());
                readyToDiscard();
                return;
            }
            HUGE_FIREBALL_FUSION.trigger(new FireballFusionContext(
                    this, position(), FireballColorLevels.levelForAverage(getAverageElementLevel())));
        }
    }

    /** Normal fireballs fuse once their grown diameter reaches the threshold. */
    protected boolean shouldFuseAtSize() {
        return true;
    }

    @Override
    protected boolean exceedsNearbyProjectileVolumeLimit() {
        // Fireballs can grow beyond the generic nearby-volume cap before fusing at diameter six.
        return false;
    }

    @Override
    protected boolean handleSameTypeProjectileContact(MagicBallEntity other) {
        if (ignoresSameTypeProjectileContacts(other)) return true;
        if (!(other instanceof FireballEntity fireball) || !canMergeWith(fireball)) return false;

        boolean thisContainsOther = containsCenterOf(fireball);
        boolean otherContainsThis = fireball.containsCenterOf(this);
        if (!thisContainsOther && !otherContainsThis) return false;

        // One entity arbitrates each pair; the later entity tick then sees a removed victim.
        if (getId() > fireball.getId()) return true;

        FireballEntity survivor = survivorOf(this, fireball);
        FireballEntity consumed = survivor == this ? fireball : this;
        double combinedVolume = MagicBallGeometry.volume(survivor.getTargetBallSize())
                + MagicBallGeometry.volume(consumed.getTargetBallSize());
        survivor.setTargetVolume(combinedVolume);
        consumed.dissolve();
        return true;
    }

    protected boolean canMergeWith(FireballEntity other) {
        return getType() == other.getType();
    }

    private boolean containsCenterOf(FireballEntity other) {
        double radius = getBallSize() * 0.5;
        return position().add(0.0, radius, 0.0).distanceToSqr(other.position().add(0.0,
                other.getBallSize() * 0.5, 0.0)) <= radius * radius;
    }

    private static FireballEntity survivorOf(FireballEntity first, FireballEntity second) {
        int concentrationOrder = Double.compare(first.getAverageElementLevel(), second.getAverageElementLevel());
        if (concentrationOrder != 0) return concentrationOrder > 0 ? first : second;

        int volumeOrder = Float.compare(first.getTargetBallSize(), second.getTargetBallSize());
        if (volumeOrder != 0) return volumeOrder > 0 ? first : second;
        return first.getId() <= second.getId() ? first : second;
    }

    @Override
    protected void sendTerminalStateEvent(String eventName) {
        if (this instanceof HugeFireballEntity) {
            super.sendTerminalStateEvent(eventName);
            return;
        }
        FireballStateEventPacket.broadcast(this, "explosion".equals(eventName));
    }

    private void initRuntimeData(float explosionPower) {
        runtimeData().putIfAbsent(FireProjectileOp.STORED_MANA_KEY, 0L);
        runtimeData().put(ExplosionOp.EXPLOSION_POWER_KEY, explosionPower);
    }

    /** One throttled action-bar warning per area so loop and fan emissions cannot spam it. */
    private static void notifyUnstableFire(ServerLevel level, Vec3 position) {
        long gameTime = level.getGameTime();
        UnstableNotice last = LAST_UNSTABLE_NOTICE.get(level);
        if (last != null && gameTime - last.gameTime() < UNSTABLE_NOTIFY_TICKS
                && last.position().distanceToSqr(position) <= UNSTABLE_NOTIFY_RADIUS_SQR) {
            return;
        }
        LAST_UNSTABLE_NOTICE.put(level, new UnstableNotice(gameTime, position));
        Component message = Component.translatable("message.gyromancy.fireball.unstable");
        for (ServerPlayer player : level.players()) {
            if (player.position().distanceToSqr(position) <= UNSTABLE_NOTIFY_RADIUS_SQR) {
                player.displayClientMessage(message, true);
            }
        }
    }

    private record UnstableNotice(long gameTime, Vec3 position) {}

    @Override
    protected void readAdditionalSaveData(@NotNull CompoundTag tag) {
        super.readAdditionalSaveData(tag);
        unstable = tag.getBoolean("Unstable");
        if (tag.contains("ExplosionPower")) {
            runtimeData().put(ExplosionOp.EXPLOSION_POWER_KEY, tag.getFloat("ExplosionPower"));
        }
        if (tag.contains("AccelX")) {
            acceleration = new Vec3(tag.getDouble("AccelX"), tag.getDouble("AccelY"), tag.getDouble("AccelZ"));
        }
        if (tag.contains("StoredMana")) {
            runtimeData().put(FireProjectileOp.STORED_MANA_KEY, tag.getLong("StoredMana"));
        }
    }

    @Override
    protected void addAdditionalSaveData(@NotNull CompoundTag tag) {
        super.addAdditionalSaveData(tag);
        tag.putBoolean("Unstable", unstable);
        tag.putFloat("ExplosionPower", ((Number) runtimeData().getOrDefault(
                ExplosionOp.EXPLOSION_POWER_KEY, DEFAULT_EXPLOSION_POWER)).floatValue());
        tag.putDouble("AccelX", acceleration.x);
        tag.putDouble("AccelY", acceleration.y);
        tag.putDouble("AccelZ", acceleration.z);
        tag.putLong("StoredMana", ((Number) runtimeData().getOrDefault(
                FireProjectileOp.STORED_MANA_KEY, 0L)).longValue());
    }
}
