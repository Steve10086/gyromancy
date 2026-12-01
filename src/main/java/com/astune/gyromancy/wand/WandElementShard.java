package com.astune.gyromancy.wand;

import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.ink.InkRegistry;
import com.astune.gyromancy.registry.ModItems;
import net.minecraft.world.item.ItemStack;

/** Element mapping for crystal items accepted by the wand's shard socket. */
public final class WandElementShard {
    private WandElementShard() {}

    public static ElementType elementOf(ItemStack stack) {
        if (stack == null || stack.isEmpty()) return null;
        if (stack.is(ModItems.WIND_CRYSTAL.get())) return ElementType.WIND;
        if (stack.is(ModItems.FIRE_CRYSTAL.get())) return ElementType.FIRE;
        if (stack.is(ModItems.WATER_CRYSTAL.get())) return ElementType.WATER;
        if (stack.is(ModItems.EARTH_CRYSTAL.get())) return ElementType.EARTH;
        if (stack.is(ModItems.LIGHT_CRYSTAL.get())) return ElementType.LIGHT;
        if (stack.is(ModItems.DARK_CRYSTAL.get())) return ElementType.DARK;
        return null;
    }

    /** Returns the existing composite mana id for a supported crystal's element. */
    public static int manaIdForElement(ElementType element) {
        if (element == null) return InkRegistry.MANA_INK_ID;
        return switch (element) {
            case WIND -> InkRegistry.WIND_MANA_INK_ID;
            case FIRE -> InkRegistry.FIRE_MANA_INK_ID;
            case WATER -> InkRegistry.WATER_MANA_INK_ID;
            case EARTH -> InkRegistry.EARTH_MANA_INK_ID;
            case LIGHT -> InkRegistry.LIGHT_MANA_INK_ID;
            case DARK -> InkRegistry.DARK_MANA_INK_ID;
            case SPACE, TIME, MANA -> InkRegistry.MANA_INK_ID;
        };
    }

    /** Resolves an empty or unsupported stack to the wand's mana-only id. */
    public static int manaIdFor(ItemStack stack) {
        return manaIdForElement(elementOf(stack));
    }

    /** Resolves two optional crystal elements to the Tier-2 Mana Wand id (2x mana). */
    public static int tier2ManaIdForElements(ElementType first, ElementType second) {
        return com.astune.gyromancy.element.ManaIdTable.tier2WandManaId(first, second);
    }

    /** Resolves two optional crystal stacks to the Tier-2 Mana Wand id (2x mana). */
    public static int tier2ManaIdFor(ItemStack first, ItemStack second) {
        return tier2ManaIdForElements(elementOf(first), elementOf(second));
    }
}
