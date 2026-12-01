package com.astune.gyromancy.item;

import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.element.ManaIdTable;
import com.astune.gyromancy.registry.ModDataComponents;
import com.astune.gyromancy.wand.WandElementShard;
import com.astune.gyromancy.wand.WandLayout;
import com.astune.gyromancy.wand.WandShardContents;
import net.minecraft.ChatFormatting;
import net.minecraft.network.chat.Component;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.TooltipFlag;

import java.util.List;

/**
 * Tier-2 Mana Wand crafted with Mana Crystals: supplies doubled mana per pixel
 * area and supports two elemental crystal sockets simultaneously.
 */
public final class ManaWandItem extends WandItem {
    public ManaWandItem() {
        super(WandLayout.DEFAULT);
    }

    @Override
    public int shardSlotCount() {
        return 2;
    }

    @Override
    public int getManaId() {
        return ManaIdTable.TIER2_WAND_MANA_BASE;
    }

    @Override
    public int getManaId(ItemStack stack) {
        ItemStack first = stack.getOrDefault(
                ModDataComponents.WAND_SHARD.get(), WandShardContents.EMPTY).stack();
        ItemStack second = stack.getOrDefault(
                ModDataComponents.WAND_SHARD_2.get(), WandShardContents.EMPTY).stack();
        return WandElementShard.tier2ManaIdFor(first, second);
    }

    @Override
    protected Component menuTitle() {
        return Component.translatable("screen.gyromancy.mana_wand");
    }

    @Override
    public void appendHoverText(ItemStack stack, TooltipContext context,
                                List<Component> tooltip, TooltipFlag flag) {
        tooltip.add(Component.translatable("item.gyromancy.wand.slots", layout().slotCount(),
                layout().totalCapacity()));
        tooltip.add(Component.translatable("item.gyromancy.wand.help"));
        ItemStack first = stack.getOrDefault(
                ModDataComponents.WAND_SHARD.get(), WandShardContents.EMPTY).stack();
        ItemStack second = stack.getOrDefault(
                ModDataComponents.WAND_SHARD_2.get(), WandShardContents.EMPTY).stack();
        ElementType e1 = WandElementShard.elementOf(first);
        ElementType e2 = WandElementShard.elementOf(second);
        if (e1 == null && e2 == null) {
            tooltip.add(Component.translatable("item.gyromancy.mana_wand.shard_help")
                    .withStyle(ChatFormatting.GRAY));
        } else if (e1 != null && e2 != null) {
            tooltip.add(Component.translatable("item.gyromancy.mana_wand.shard_bonus_two",
                            Component.translatable(e1.getTranslationKey()),
                            Component.translatable(e2.getTranslationKey()))
                    .withStyle(ChatFormatting.GRAY));
        } else {
            ElementType active = e1 != null ? e1 : e2;
            tooltip.add(Component.translatable("item.gyromancy.mana_wand.shard_bonus_one",
                            Component.translatable(active.getTranslationKey()))
                    .withStyle(ChatFormatting.GRAY));
        }
    }
}
