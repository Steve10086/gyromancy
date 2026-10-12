package com.astune.gyromancy.wand;

import com.mojang.serialization.Codec;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.world.item.ItemStack;

import java.util.List;

/** The single elemental crystal stored by a wand. */
public record WandShardContents(ItemStack stack) {
    public static final WandShardContents EMPTY = new WandShardContents(ItemStack.EMPTY);

    public static final Codec<WandShardContents> CODEC = ItemStack.OPTIONAL_CODEC
            .xmap(WandShardContents::new, WandShardContents::stack);

    public static final StreamCodec<RegistryFriendlyByteBuf, WandShardContents> STREAM_CODEC =
            ItemStack.OPTIONAL_LIST_STREAM_CODEC.map(
                    stacks -> new WandShardContents(stacks.isEmpty()
                            ? ItemStack.EMPTY : stacks.get(0)),
                    contents -> contents.stack().isEmpty()
                            ? List.of() : List.of(contents.stack()));

    public WandShardContents {
        if (stack == null || stack.isEmpty()) {
            stack = ItemStack.EMPTY;
        } else {
            stack = stack.copy();
            stack.setCount(1);
        }
    }

    @Override
    public ItemStack stack() {
        return stack.copy();
    }
}
