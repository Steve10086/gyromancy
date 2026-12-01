package com.astune.gyromancy.item;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.registry.ModDataComponents;
import net.minecraft.ChatFormatting;
import net.minecraft.network.chat.Component;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.sounds.SoundEvents;
import net.minecraft.sounds.SoundSource;
import net.minecraft.util.Mth;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.EquipmentSlot;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.ArmorItem;
import net.minecraft.world.item.ArmorMaterial;
import net.minecraft.world.item.ArmorMaterials;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.item.TooltipFlag;
import net.minecraft.world.phys.Vec3;

import java.util.List;

/**
 * Tier-1 Wind Crystal Boots: while mid-air and holding jump, applies thrust
 * along the player's camera-up vector (capped at 16 blocks/s). Thrust itself
 * does not wear the boots; water or rain wears them faster (the "磨损" bar),
 * and they revert to vanilla leather boots when worn out. Cannot glide or hover indefinitely.
 */
public final class WindBootsItem extends ArmorItem {
    public static final int MAX_ENERGY = 600;
    public static final int WET_ENERGY_COST_PER_TICK = 4;
    public static final double THRUST_ACCEL_PER_TICK = 0.12;
    public static final double MAX_SPEED_PER_TICK = 16.0 / 20.0;
    public static final double ZERO_THRUST_SPEED_PER_TICK = 17.0 / 20.0;

    private static final ResourceLocation ARMOR_TEXTURE = ResourceLocation.fromNamespaceAndPath(
            Gyromancy.MODID, "textures/models/armor/wind_boots_layer_1.png");

    public WindBootsItem() {
        super(ArmorMaterials.LEATHER, ArmorItem.Type.BOOTS,
                new Properties()
                        .stacksTo(1)
                        .durability(ArmorItem.Type.BOOTS.getDurability(15))
                        .component(ModDataComponents.WIND_BOOTS_ENERGY.get(), MAX_ENERGY));
    }

    /**
     * Pure physics step: adds thrust along cameraUp based on the velocity
     * component in that direction. Full thrust up to 16 blocks/s, linearly
     * decaying to 0 at 17 blocks/s without clamping existing or lateral speed.
     */
    public static Vec3 applyThrust(Vec3 currentVelocity, Vec3 cameraUp) {
        if (cameraUp == null || cameraUp.lengthSqr() < 1.0E-8) return currentVelocity;
        Vec3 unitUp = cameraUp.normalize();
        double along = currentVelocity.dot(unitUp);
        if (along >= ZERO_THRUST_SPEED_PER_TICK) {
            return currentVelocity;
        }
        double scale = 1.0;
        if (along > MAX_SPEED_PER_TICK) {
            scale = (ZERO_THRUST_SPEED_PER_TICK - along)
                    / (ZERO_THRUST_SPEED_PER_TICK - MAX_SPEED_PER_TICK);
        }
        return currentVelocity.add(unitUp.scale(THRUST_ACCEL_PER_TICK * scale));
    }

    public static int getEnergy(ItemStack stack) {
        return Mth.clamp(
                stack.getOrDefault(ModDataComponents.WIND_BOOTS_ENERGY.get(), MAX_ENERGY),
                0, MAX_ENERGY);
    }

    public static void setEnergy(ItemStack stack, int energy) {
        stack.set(ModDataComponents.WIND_BOOTS_ENERGY.get(), Mth.clamp(energy, 0, MAX_ENERGY));
    }

    /** Consumes energy and reverts the worn boots back to vanilla leather boots on depletion. */
    public static void consumeEnergy(Player player, ItemStack stack, int amount) {
        if (player.getAbilities().instabuild || amount <= 0) return;
        int next = getEnergy(stack) - amount;
        if (next > 0) {
            setEnergy(stack, next);
            return;
        }
        player.setItemSlot(EquipmentSlot.FEET, new ItemStack(Items.LEATHER_BOOTS));
        player.level().playSound(null, player.blockPosition(),
                SoundEvents.AMETHYST_CLUSTER_BREAK, SoundSource.PLAYERS, 0.9F, 1.2F);
    }

    @Override
    public boolean canElytraFly(ItemStack stack, LivingEntity entity) {
        return false;
    }

    @Override
    public boolean isBarVisible(ItemStack stack) {
        return true;
    }

    @Override
    public int getBarWidth(ItemStack stack) {
        return Math.round(13.0F * getEnergy(stack) / (float) MAX_ENERGY);
    }

    @Override
    public int getBarColor(ItemStack stack) {
        return 0x66FFCC;
    }

    @Override
    public ResourceLocation getArmorTexture(ItemStack stack, Entity entity,
                                            EquipmentSlot slot,
                                            ArmorMaterial.Layer layer,
                                            boolean innerModel) {
        return ARMOR_TEXTURE;
    }

    @Override
    public void appendHoverText(ItemStack stack, TooltipContext context,
                                List<Component> tooltip, TooltipFlag flag) {
        super.appendHoverText(stack, context, tooltip, flag);
        tooltip.add(Component.translatable("item.gyromancy.wind_boots.help")
                .withStyle(ChatFormatting.GRAY));
        tooltip.add(Component.translatable("item.gyromancy.wind_boots.energy",
                        getEnergy(stack), MAX_ENERGY)
                .withStyle(ChatFormatting.AQUA));
    }
}
