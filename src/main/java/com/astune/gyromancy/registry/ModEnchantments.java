package com.astune.gyromancy.registry;

import com.astune.gyromancy.Gyromancy;
import net.minecraft.core.Holder;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.Registries;
import net.minecraft.resources.ResourceKey;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.enchantment.Enchantment;
import net.minecraft.world.item.enchantment.EnchantmentHelper;

import java.util.Optional;

/** Data-driven enchantment keys and helpers for Gyromancy. */
public final class ModEnchantments {
    public static final ResourceKey<Enchantment> MANA_SUPPRESSION = ResourceKey.create(
            Registries.ENCHANTMENT,
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "mana_suppression"));

    /** Magic damage reduction granted per piece of Mana Suppression I armor. */
    public static final float MAGIC_REDUCTION_PER_PIECE = 0.20F;
    /** Maximum cumulative magic damage reduction across a full armor set. */
    public static final float MAX_MAGIC_REDUCTION = 0.80F;

    private ModEnchantments() {}

    public static Optional<Holder.Reference<Enchantment>> manaSuppressionHolder(RegistryAccess registries) {
        if (registries == null) return Optional.empty();
        return registries.lookup(Registries.ENCHANTMENT)
                .flatMap(lookup -> lookup.get(MANA_SUPPRESSION));
    }

    /** Counts how many equipped armor slots carry Mana Suppression (level >= 1). */
    public static int countManaSuppressionArmorPieces(LivingEntity entity) {
        if (entity == null) return 0;
        Optional<Holder.Reference<Enchantment>> holder = manaSuppressionHolder(entity.level().registryAccess());
        if (holder.isEmpty()) return 0;
        int count = 0;
        for (ItemStack armor : entity.getArmorSlots()) {
            if (!armor.isEmpty() && EnchantmentHelper.getItemEnchantmentLevel(holder.get(), armor) > 0) {
                count++;
            }
        }
        return count;
    }

    public static boolean hasManaSuppressionArmor(LivingEntity entity) {
        return countManaSuppressionArmorPieces(entity) > 0;
    }

    /** Returns the remaining magic damage multiplier after Mana Suppression reduction. */
    public static float magicDamageMultiplier(int enchantedArmorPieces) {
        if (enchantedArmorPieces <= 0) return 1.0F;
        float reduction = Math.min(MAX_MAGIC_REDUCTION, enchantedArmorPieces * MAGIC_REDUCTION_PER_PIECE);
        return Math.max(0.0F, 1.0F - reduction);
    }
}
