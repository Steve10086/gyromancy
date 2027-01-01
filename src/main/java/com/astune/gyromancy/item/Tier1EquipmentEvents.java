package com.astune.gyromancy.item;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.network.SyncWindBootsPosePacket;
import com.astune.gyromancy.registry.ModEnchantments;
import com.astune.gyromancy.registry.ModMobEffects;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.tags.DamageTypeTags;
import net.minecraft.world.damagesource.DamageSource;
import net.minecraft.world.damagesource.DamageTypes;
import net.minecraft.world.entity.EquipmentSlot;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.ItemStack;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.fml.common.EventBusSubscriber;
import net.neoforged.neoforge.event.entity.living.LivingIncomingDamageEvent;
import net.neoforged.neoforge.event.entity.living.MobEffectEvent;
import net.neoforged.neoforge.event.entity.player.PlayerEvent;
import net.neoforged.neoforge.event.tick.PlayerTickEvent;
import net.neoforged.neoforge.network.PacketDistributor;

import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;

/** Server-side gameplay hooks for Tier-1 elemental equipment and Mana Suppression armor. */
@EventBusSubscriber(modid = Gyromancy.MODID)
public final class Tier1EquipmentEvents {
    private static final int WIND_BOOTS_TIMEOUT_TICKS = 3;
    private static final Map<UUID, WindBootsFlightState> WIND_BOOTS_FLIGHT = new ConcurrentHashMap<>();

    private record WindBootsFlightState(boolean flying, float leanPitch, long lastTick) {}

    private Tier1EquipmentEvents() {}

    public static void updateWindBootsFlight(ServerPlayer player, boolean flying, float leanPitch) {
        if (player == null) return;
        UUID id = player.getUUID();
        long tick = player.level().getGameTime();
        WindBootsFlightState previous = WIND_BOOTS_FLIGHT.get(id);
        if (!flying) {
            if (previous != null && previous.flying()) {
                WIND_BOOTS_FLIGHT.remove(id);
                PacketDistributor.sendToPlayersTrackingEntity(
                        player, new SyncWindBootsPosePacket(player.getId(), false, 0.0F));
            }
            return;
        }
        WIND_BOOTS_FLIGHT.put(id, new WindBootsFlightState(true, leanPitch, tick));
        if (previous == null || !previous.flying()) {
            com.astune.gyromancy.network.ToolVfxPacket.broadcast(
                    player.serverLevel(), player,
                    com.astune.gyromancy.network.ToolVfxPacket.KIND_WIND_WHIRLWIND,
                    player.position(), player.position(),
                    new net.minecraft.world.phys.Vec3(0, 1, 0), player.getLookAngle());
        }
        if (previous == null || !previous.flying() || Math.abs(previous.leanPitch() - leanPitch) > 0.25F) {
            PacketDistributor.sendToPlayersTrackingEntity(
                    player, new SyncWindBootsPosePacket(player.getId(), true, leanPitch));
        }
    }

    @SubscribeEvent
    static void onPlayerTick(PlayerTickEvent.Post event) {
        Player player = event.getEntity();
        if (player.level().isClientSide) return;
        ItemStack boots = player.getItemBySlot(EquipmentSlot.FEET);
        if (boots.getItem() instanceof WindBootsItem && player.isInWaterOrRain()) {
            WindBootsItem.consumeEnergy(player, boots, WindBootsItem.WET_ENERGY_COST_PER_TICK);
        }
        if (player instanceof ServerPlayer serverPlayer) {
            WindBootsFlightState state = WIND_BOOTS_FLIGHT.get(serverPlayer.getUUID());
            if (state != null && state.flying()) {
                boolean invalid = !(boots.getItem() instanceof WindBootsItem)
                        || serverPlayer.onGround()
                        || serverPlayer.getAbilities().flying
                        || serverPlayer.isFallFlying()
                        || serverPlayer.isPassenger()
                        || WindBootsItem.getEnergy(boots) <= 0
                        || (serverPlayer.level().getGameTime() - state.lastTick()) > WIND_BOOTS_TIMEOUT_TICKS;
                if (invalid) {
                    updateWindBootsFlight(serverPlayer, false, 0.0F);
                }
            }
        }
        if (player.hasEffect(ModMobEffects.MANAIFICATION)
                && ModEnchantments.hasManaSuppressionArmor(player)) {
            player.removeEffect(ModMobEffects.MANAIFICATION);
        }
    }

    @SubscribeEvent
    static void onStartTracking(PlayerEvent.StartTracking event) {
        if (!(event.getEntity() instanceof ServerPlayer tracker)) return;
        if (!(event.getTarget() instanceof ServerPlayer target)) return;
        WindBootsFlightState state = WIND_BOOTS_FLIGHT.get(target.getUUID());
        if (state != null && state.flying()) {
            PacketDistributor.sendToPlayer(
                    tracker, new SyncWindBootsPosePacket(target.getId(), true, state.leanPitch()));
        }
    }

    @SubscribeEvent
    static void onPlayerLoggedOut(PlayerEvent.PlayerLoggedOutEvent event) {
        WIND_BOOTS_FLIGHT.remove(event.getEntity().getUUID());
    }

    @SubscribeEvent
    static void onPlayerChangedDimension(PlayerEvent.PlayerChangedDimensionEvent event) {
        if (event.getEntity() instanceof ServerPlayer player) {
            updateWindBootsFlight(player, false, 0.0F);
        }
    }

    @SubscribeEvent
    static void onMobEffectApplicable(MobEffectEvent.Applicable event) {
        LivingEntity entity = event.getEntity();
        if (entity.level().isClientSide) return;
        if (event.getEffectInstance().getEffect().equals(ModMobEffects.MANAIFICATION)
                && ModEnchantments.hasManaSuppressionArmor(entity)) {
            event.setResult(MobEffectEvent.Applicable.Result.DO_NOT_APPLY);
        }
    }

    @SubscribeEvent
    static void onLivingIncomingDamage(LivingIncomingDamageEvent event) {
        LivingEntity target = event.getEntity();
        if (target.level().isClientSide) return;

        if (event.getSource().getDirectEntity() instanceof LivingEntity attacker
                && attacker.getMainHandItem().getItem() instanceof WaterSwordItem
                && attacker.isInWaterOrRain()) {
            event.setAmount(event.getAmount() + WaterSwordItem.WET_DAMAGE_BONUS);
        }

        if (isMagicDamage(event.getSource())) {
            int pieces = ModEnchantments.countManaSuppressionArmorPieces(target);
            if (pieces > 0) {
                event.setAmount(event.getAmount() * ModEnchantments.magicDamageMultiplier(pieces));
            }
        }
    }

    private static boolean isMagicDamage(DamageSource source) {
        return source.is(DamageTypeTags.WITCH_RESISTANT_TO)
                || source.is(DamageTypes.MAGIC)
                || source.is(DamageTypes.INDIRECT_MAGIC);
    }
}
