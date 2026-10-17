package com.astune.gyromancy.item;

import com.astune.gyromancy.ink.InkRegistry;
import net.minecraft.network.chat.Component;
import net.minecraft.world.item.ItemStack;

/** A wand with built-in creative mana and no elemental crystal socket. */
public final class CreativeWandItem extends WandItem {
    public CreativeWandItem() {
        super();
    }

    @Override
    public int getManaId() {
        return InkRegistry.CREATIVE_MANA_ID;
    }

    @Override
    public int getManaId(ItemStack stack) {
        return InkRegistry.CREATIVE_MANA_ID;
    }

    @Override
    protected boolean hasShardSocket() {
        return false;
    }

    @Override
    protected Component menuTitle() {
        return Component.translatable("screen.gyromancy.creative_wand");
    }
}
