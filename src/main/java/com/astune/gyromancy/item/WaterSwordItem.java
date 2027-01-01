package com.astune.gyromancy.item;

import net.minecraft.ChatFormatting;
import net.minecraft.core.particles.ParticleTypes;
import net.minecraft.network.chat.Component;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.sounds.SoundEvents;
import net.minecraft.sounds.SoundSource;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.SwordItem;
import net.minecraft.world.item.Tiers;
import net.minecraft.world.item.TooltipFlag;
import net.minecraft.world.phys.AABB;

import java.util.List;

/**
 * Tier-1 Water Crystal Sword: deals bonus damage while the attacker is in water
 * or rain, and unleashes an area knockback wave around struck targets.
 */
public final class WaterSwordItem extends SwordItem {
    public static final float WET_DAMAGE_BONUS = 4.0F;
    public static final double KNOCKBACK_RADIUS = 3.0;
    public static final double KNOCKBACK_STRENGTH = 1.2;

    public WaterSwordItem() {
        super(Tiers.IRON, new Properties()
                .durability(400)
                .attributes(SwordItem.createAttributes(Tiers.IRON, 3, -2.4F)));
    }

    /** True when it is raining in a rain-bearing biome (works cleanly even under tree canopies). */
    public static boolean isRainingForVfx(net.minecraft.world.level.Level level, net.minecraft.core.BlockPos pos) {
        if (!level.isRaining()) return false;
        return level.getBiome(pos).value().getPrecipitationAt(pos)
                == net.minecraft.world.level.biome.Biome.Precipitation.RAIN;
    }

    @Override
    public boolean hurtEnemy(ItemStack stack, LivingEntity target, LivingEntity attacker) {
        if (attacker.level() instanceof ServerLevel serverLevel) {
            AABB area = target.getBoundingBox().inflate(KNOCKBACK_RADIUS);
            List<LivingEntity> nearby = serverLevel.getEntitiesOfClass(
                    LivingEntity.class, area,
                    entity -> entity.isAlive()
                            && entity != attacker
                            && !attacker.isAlliedTo(entity));
            for (LivingEntity entity : nearby) {
                double dx = target.getX() - entity.getX();
                double dz = target.getZ() - entity.getZ();
                if (entity == target) {
                    dx = attacker.getX() - target.getX();
                    dz = attacker.getZ() - target.getZ();
                }
                if (dx * dx + dz * dz < 1.0E-6) {
                    dx = attacker.getX() - entity.getX();
                    dz = attacker.getZ() - entity.getZ();
                }
                entity.knockback(KNOCKBACK_STRENGTH, dx, dz);
            }
            serverLevel.sendParticles(ParticleTypes.SPLASH,
                    target.getX(), target.getY(0.5), target.getZ(),
                    16, 0.8, 0.4, 0.8, 0.15);
            serverLevel.playSound(null, target.blockPosition(),
                    SoundEvents.PLAYER_SPLASH, SoundSource.PLAYERS, 0.7F, 1.2F);
            if (attacker instanceof net.minecraft.server.level.ServerPlayer serverPlayer
                    && isRainingForVfx(serverLevel, serverPlayer.blockPosition())) {
                net.minecraft.world.phys.Vec3 origin = serverPlayer.getEyePosition().add(0.0, -0.55, 0.0);
                net.minecraft.world.phys.Vec3 look = serverPlayer.getLookAngle();
                com.astune.gyromancy.network.ToolVfxPacket.broadcast(
                        serverLevel, serverPlayer,
                        com.astune.gyromancy.network.ToolVfxPacket.KIND_WATER_RAIN_SLASH,
                        origin, origin, new net.minecraft.world.phys.Vec3(0, 1, 0), look);
            }
        }
        return super.hurtEnemy(stack, target, attacker);
    }

    @Override
    public void appendHoverText(ItemStack stack, TooltipContext context,
                                List<Component> tooltip, TooltipFlag flag) {
        super.appendHoverText(stack, context, tooltip, flag);
        tooltip.add(Component.translatable("item.gyromancy.water_sword.help")
                .withStyle(ChatFormatting.GRAY));
    }
}
