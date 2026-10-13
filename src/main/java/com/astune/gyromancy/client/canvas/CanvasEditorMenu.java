package com.astune.gyromancy.client.canvas;

import com.astune.gyromancy.ui.layout.UiLayout;
import com.astune.gyromancy.ui.layout.UiRect;
import net.minecraft.world.entity.player.Inventory;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.inventory.AbstractContainerMenu;
import net.minecraft.world.inventory.Slot;
import net.minecraft.world.item.ItemStack;

/**
 * Client-local container used by the canvas editor.
 *
 * <p>It deliberately has no registered menu type and sends no vanilla
 * container-click packets. The inherited menu logic still provides pickup,
 * split, quick-craft, double-click and hotbar swap behavior.
 */
final class CanvasEditorMenu extends AbstractContainerMenu {
    static final int MAIN_SLOT_COUNT = 27;
    static final int TOTAL_SLOT_COUNT = Inventory.INVENTORY_SIZE;
    private static final UiLayout UI_LAYOUT = UiLayout.load("canvas_editor");
    private static final int HOTBAR_SLOT_COUNT = 9;

    private final Inventory inventory;
    private boolean expanded;
    private boolean interactionFinished;

    CanvasEditorMenu(Inventory inventory) {
        super(null, -1);
        this.inventory = inventory;

        requireGridDimensions("inventory.main", 9, 3);
        requireGridDimensions("inventory.hotbar", HOTBAR_SLOT_COUNT, 1);
        for (int index = 0; index < MAIN_SLOT_COUNT; index++) {
            UiRect position = UI_LAYOUT.gridSlotOffset("inventory.main", index);
            addSlot(new MainInventorySlot(inventory, 9 + index,
                    position.x(), position.y(), this));
        }
        for (int index = 0; index < HOTBAR_SLOT_COUNT; index++) {
            UiRect position = UI_LAYOUT.gridSlotOffset("inventory.hotbar", index);
            addSlot(new Slot(inventory, index, position.x(), position.y()));
        }
    }

    private static void requireGridDimensions(String id, int columns, int rows) {
        UiLayout.Element grid = UI_LAYOUT.element(id);
        if (grid.columns() != columns || grid.rows() != rows) {
            throw new IllegalStateException("UI layout '" + UI_LAYOUT.id() + "' grid '"
                    + id + "' must be " + columns + " columns by " + rows + " rows, found "
                    + grid.columns() + " by " + grid.rows());
        }
    }

    Inventory inventory() {
        return inventory;
    }

    void setExpanded(boolean expanded) {
        this.expanded = expanded;
    }

    boolean isExpanded() {
        return expanded;
    }

    void finishInteraction(Player player) {
        if (interactionFinished) return;
        interactionFinished = true;
        ItemStack carried = getCarried();
        if (!carried.isEmpty()) {
            inventory.placeItemBackInInventory(carried, false);
            setCarried(ItemStack.EMPTY);
        }
    }

    @Override
    public ItemStack quickMoveStack(Player player, int slotIndex) {
        if (!expanded || slotIndex < 0 || slotIndex >= slots.size()) {
            return ItemStack.EMPTY;
        }

        Slot slot = slots.get(slotIndex);
        if (!slot.hasItem()) return ItemStack.EMPTY;
        ItemStack source = slot.getItem();
        ItemStack original = source.copy();
        boolean moved = slotIndex < MAIN_SLOT_COUNT
                ? moveItemStackTo(source, MAIN_SLOT_COUNT, TOTAL_SLOT_COUNT, false)
                : moveItemStackTo(source, 0, MAIN_SLOT_COUNT, false);
        if (!moved) return ItemStack.EMPTY;

        if (source.isEmpty()) {
            slot.setByPlayer(ItemStack.EMPTY, original);
        } else {
            slot.setChanged();
        }
        if (source.getCount() == original.getCount()) {
            return ItemStack.EMPTY;
        }
        slot.onTake(player, source);
        return original;
    }

    @Override
    public boolean stillValid(Player player) {
        return true;
    }

    @Override
    public void removed(Player player) {
        finishInteraction(player);
    }

    private static final class MainInventorySlot extends Slot {
        private final CanvasEditorMenu menu;

        private MainInventorySlot(Inventory inventory,
                                  int slot,
                                  int x,
                                  int y,
                                  CanvasEditorMenu menu) {
            super(inventory, slot, x, y);
            this.menu = menu;
        }

        @Override
        public boolean isActive() {
            return menu.isExpanded();
        }
    }
}
