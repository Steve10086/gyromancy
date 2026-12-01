package com.astune.gyromancy.wand;

import com.astune.gyromancy.item.CanvasItem;
import com.astune.gyromancy.item.WandItem;
import com.astune.gyromancy.registry.ModDataComponents;
import net.minecraft.world.SimpleContainer;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.ItemStack;

/** A menu-facing inventory that writes every change back to the held wand. */
final class WandContainer extends SimpleContainer {
    private final ItemStack wandStack;
    private final int canvasSlotCount;
    private final int shardSlotCount;
    private boolean initialized;

    WandContainer(ItemStack wandStack, WandLayout layout) {
        super(layout.totalCapacity() + shardSlotCount(wandStack));
        this.wandStack = wandStack;
        this.canvasSlotCount = layout.totalCapacity();
        this.shardSlotCount = shardSlotCount(wandStack);
        WandContents contents = wandStack.getOrDefault(
                ModDataComponents.WAND_CONTENTS.get(), WandContents.EMPTY)
                .withSize(canvasSlotCount);
        for (int slot = 0; slot < canvasSlotCount; slot++) {
            super.setItem(slot, contents.get(slot));
        }
        if (shardSlotCount >= 1) {
            super.setItem(shardSlot(0), wandStack.getOrDefault(
                    ModDataComponents.WAND_SHARD.get(), WandShardContents.EMPTY).stack());
        }
        if (shardSlotCount >= 2) {
            super.setItem(shardSlot(1), wandStack.getOrDefault(
                    ModDataComponents.WAND_SHARD_2.get(), WandShardContents.EMPTY).stack());
        }
        initialized = true;
    }

    @Override
    public boolean canPlaceItem(int slot, ItemStack stack) {
        if (slot >= canvasSlotCount && slot < canvasSlotCount + shardSlotCount) {
            return stack.isEmpty() || WandElementShard.elementOf(stack) != null;
        }
        return slot >= 0 && slot < canvasSlotCount
                && (stack.isEmpty() || stack.getItem() instanceof CanvasItem);
    }

    @Override
    public void setItem(int slot, ItemStack stack) {
        super.setItem(slot, stack);
        saveToWand();
    }

    @Override
    public void setChanged() {
        super.setChanged();
        saveToWand();
    }

    private void saveToWand() {
        if (!initialized) return;
        WandContents contents = WandContents.EMPTY;
        for (int slot = 0; slot < canvasSlotCount; slot++) {
            contents = contents.with(slot, getItem(slot));
        }
        wandStack.set(ModDataComponents.WAND_CONTENTS.get(), contents);
        if (shardSlotCount >= 1) {
            wandStack.set(ModDataComponents.WAND_SHARD.get(),
                    new WandShardContents(getItem(shardSlot(0))));
        }
        if (shardSlotCount >= 2) {
            wandStack.set(ModDataComponents.WAND_SHARD_2.get(),
                    new WandShardContents(getItem(shardSlot(1))));
        }
    }

    private int shardSlot(int index) {
        return canvasSlotCount + index;
    }

    private static int shardSlotCount(ItemStack wandStack) {
        return wandStack.getItem() instanceof WandItem item ? item.shardSlotCount() : 0;
    }

    void rebuildSlotSnapshots(WandLayout layout) {
        WandContents contents = wandStack.getOrDefault(
                ModDataComponents.WAND_CONTENTS.get(), WandContents.EMPTY);
        WandSlotSnapshots previous = wandStack.getOrDefault(
                ModDataComponents.WAND_SLOT_SNAPSHOTS.get(), WandSlotSnapshots.EMPTY);
        WandSlotSnapshots next = WandSlotCompiler.refresh(previous, contents, layout);
        if (!next.equals(previous)) {
            wandStack.set(ModDataComponents.WAND_SLOT_SNAPSHOTS.get(), next);
        }
    }

    @Override
    public boolean stillValid(Player player) {
        return wandStack.getItem() instanceof com.astune.gyromancy.item.WandItem;
    }
}
