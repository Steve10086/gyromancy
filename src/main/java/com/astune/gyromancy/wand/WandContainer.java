package com.astune.gyromancy.wand;

import com.astune.gyromancy.item.CanvasItem;
import com.astune.gyromancy.item.CreativeWandItem;
import com.astune.gyromancy.registry.ModDataComponents;
import net.minecraft.world.Container;
import net.minecraft.world.SimpleContainer;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.ItemStack;

/** A menu-facing inventory that writes every change back to the held wand. */
final class WandContainer extends SimpleContainer {
    private final ItemStack wandStack;
    private final int canvasSlotCount;
    private final boolean hasShardSlot;
    private boolean initialized;

    WandContainer(ItemStack wandStack, WandLayout layout) {
        super(layout.totalCapacity() + (hasShardSlot(wandStack) ? 1 : 0));
        this.wandStack = wandStack;
        this.canvasSlotCount = layout.totalCapacity();
        this.hasShardSlot = hasShardSlot(wandStack);
        WandContents contents = wandStack.getOrDefault(
                ModDataComponents.WAND_CONTENTS.get(), WandContents.EMPTY)
                .withSize(canvasSlotCount);
        for (int slot = 0; slot < canvasSlotCount; slot++) {
            super.setItem(slot, contents.get(slot));
        }
        if (hasShardSlot) {
            super.setItem(shardSlot(), wandStack.getOrDefault(
                    ModDataComponents.WAND_SHARD.get(), WandShardContents.EMPTY).stack());
        }
        initialized = true;
    }

    @Override
    public boolean canPlaceItem(int slot, ItemStack stack) {
        if (hasShardSlot && slot == shardSlot()) {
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
        if (hasShardSlot) {
            wandStack.set(ModDataComponents.WAND_SHARD.get(),
                    new WandShardContents(getItem(shardSlot())));
        }
    }

    private int shardSlot() {
        return canvasSlotCount;
    }

    private static boolean hasShardSlot(ItemStack wandStack) {
        return !(wandStack.getItem() instanceof CreativeWandItem);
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
