package com.astune.gyromancy.wand;

import com.astune.gyromancy.item.CanvasItem;
import com.astune.gyromancy.item.CreativeWandItem;
import com.astune.gyromancy.item.WandItem;
import com.astune.gyromancy.registry.ModMenus;
import com.astune.gyromancy.ui.layout.UiLayout;
import com.astune.gyromancy.ui.layout.UiRect;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.entity.player.Inventory;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.Container;
import net.minecraft.world.inventory.AbstractContainerMenu;
import net.minecraft.world.inventory.MenuType;
import net.minecraft.world.inventory.Slot;
import net.minecraft.world.item.ItemStack;

/** Server-synchronised screen container for a wand's canvas slots. */
public final class WandMenu extends AbstractContainerMenu {
    private static final UiLayout UI_LAYOUT = UiLayout.load("wand");
    private static final int PLAYER_MAIN_SLOT_COUNT = 27;
    private static final int HOTBAR_SLOT_COUNT = 9;
    private static final int PLAYER_SLOT_COUNT = PLAYER_MAIN_SLOT_COUNT + HOTBAR_SLOT_COUNT;
    public static final int SLOT_SIZE = (int) Math.round(UI_LAYOUT.element("wand.shard").width());
    public static final int SCREEN_WIDTH = UI_LAYOUT.designWidth();
    public static final int SCREEN_HEIGHT = UI_LAYOUT.designHeight();
    public static final int INVENTORY_LEFT = UI_LAYOUT.gridSlot("player.main", 0).x();
    public static final int INVENTORY_TOP = UI_LAYOUT.gridSlot("player.main", 0).y();
    public static final int SHARD_SLOT_X = UI_LAYOUT.bounds(
            "wand.shard", SCREEN_WIDTH, SCREEN_HEIGHT).x();
    public static final int SHARD_SLOT_Y = UI_LAYOUT.bounds(
            "wand.shard", SCREEN_WIDTH, SCREEN_HEIGHT).y();

    private final Inventory playerInventory;
    private final InteractionHand hand;
    private final ItemStack wandStack;
    private final WandContainer wandContainer;
    private final WandLayout layout;
    private final int canvasSlotCount;
    private final int shardSlotCount;
    private final int playerInventoryStart;
    private final int playerInventoryEnd;

    public WandMenu(int containerId, Inventory inventory, InteractionHand hand) {
        super(menuType(inventory, hand), containerId);
        this.playerInventory = inventory;
        this.hand = hand;
        this.wandStack = inventory.player.getItemInHand(hand);
        this.layout = wandStack.getItem() instanceof WandItem item
                ? item.layout() : WandLayout.DEFAULT;
        this.shardSlotCount = wandStack.getItem() instanceof WandItem item
                ? item.shardSlotCount() : 0;
        this.wandContainer = new WandContainer(wandStack, layout);
        this.canvasSlotCount = layout.totalCapacity();

        int slotIndex = canvasSlotStart();
        for (int slot = 0; slot < layout.slotCount(); slot++) {
            for (int entry = 0; entry < layout.slotCapacity(slot); entry++) {
                addSlot(new CanvasSlot(wandContainer, slotIndex++, canvasSlotX(layout, slot, entry),
                        canvasSlotY(layout, slot, entry)));
            }
        }
        for (int i = 0; i < shardSlotCount; i++) {
            addSlot(new ElementShardSlot(wandContainer, canvasSlotCount + i,
                    shardSlotX(i), SHARD_SLOT_Y));
        }
        this.playerInventoryStart = canvasSlotCount + shardSlotCount;

        requireGridDimensions("player.main", 9, 3);
        requireGridDimensions("player.hotbar", HOTBAR_SLOT_COUNT, 1);
        for (int index = 0; index < PLAYER_MAIN_SLOT_COUNT; index++) {
            UiRect position = UI_LAYOUT.gridSlot("player.main", index);
            addSlot(new Slot(inventory, 9 + index, position.x(), position.y()));
        }
        for (int index = 0; index < HOTBAR_SLOT_COUNT; index++) {
            UiRect position = UI_LAYOUT.gridSlot("player.hotbar", index);
            addSlot(new Slot(inventory, index, position.x(), position.y()));
        }
        this.playerInventoryEnd = slots.size();
        if (playerInventoryEnd - playerInventoryStart != PLAYER_SLOT_COUNT) {
            throw new IllegalStateException("Wand menu player inventory slot count changed");
        }
    }

    public static WandMenu fromNetwork(int containerId, Inventory inventory,
                                       RegistryFriendlyByteBuf buffer) {
        return new WandMenu(containerId, inventory, buffer.readEnum(InteractionHand.class));
    }

    public WandContainer wandContainer() {
        return wandContainer;
    }

    public WandLayout layout() {
        return layout;
    }

    public ItemStack wandStack() {
        return wandStack;
    }

    public InteractionHand hand() {
        return hand;
    }

    /**
     * The menu index at which the wand's canvas slots begin.
     *
     * <p>Keeping this range explicit is important because all vanilla
     * container shortcuts eventually operate on menu slot indexes rather
     * than on the backing inventory's indexes.</p>
     */
    public static int canvasSlotStart() {
        return 0;
    }

    public int canvasSlotCount() {
        return canvasSlotCount;
    }

    public boolean hasShardSlot() {
        return shardSlotCount > 0;
    }

    public int shardSlotCount() {
        return shardSlotCount;
    }

    public static int shardSlotX(int index) {
        return SHARD_SLOT_X + index * 20;
    }

    public int playerInventoryStart() {
        return playerInventoryStart;
    }

    public int playerInventoryEnd() {
        return playerInventoryEnd;
    }

    public int playerMainInventoryStart() {
        return playerInventoryStart;
    }

    public int hotbarStart() {
        return playerInventoryStart + PLAYER_MAIN_SLOT_COUNT;
    }

    public boolean isPlayerMainInventorySlot(int menuSlot) {
        return menuSlot >= playerMainInventoryStart()
                && menuSlot < hotbarStart();
    }

    public boolean isHotbarSlot(int menuSlot) {
        return menuSlot >= hotbarStart() && menuSlot < playerInventoryEnd;
    }

    public boolean isCanvasSlot(int menuSlot) {
        return menuSlot >= canvasSlotStart()
                && menuSlot < canvasSlotStart() + canvasSlotCount;
    }

    public boolean isShardSlot(int menuSlot) {
        return menuSlot >= canvasSlotCount && menuSlot < canvasSlotCount + shardSlotCount;
    }

    public int shardSlotIndex() {
        return shardSlotCount > 0 ? canvasSlotCount : -1;
    }

    public static int screenWidth(WandLayout layout) {
        return UI_LAYOUT.designWidth();
    }

    public static int upperHeight(WandLayout layout) {
        return UI_LAYOUT.gridSlot("player.main", 0).y();
    }

    public static int inventoryTop(WandLayout layout) {
        return UI_LAYOUT.gridSlot("player.main", 0).y();
    }

    public static int screenHeight(WandLayout layout) {
        return UI_LAYOUT.designHeight();
    }

    public static int inventoryLeft(WandLayout layout) {
        return UI_LAYOUT.gridSlot("player.main", 0).x();
    }

    private static void requireGridDimensions(String id, int columns, int rows) {
        UiLayout.Element grid = UI_LAYOUT.element(id);
        if (grid.columns() != columns || grid.rows() != rows) {
            throw new IllegalStateException("UI layout '" + UI_LAYOUT.id() + "' grid '"
                    + id + "' must be " + columns + " columns by " + rows + " rows, found "
                    + grid.columns() + " by " + grid.rows());
        }
    }

    public static int canvasSlotX(WandLayout layout, int slot, int entry) {
        return canvasSlotBounds(layout, slot, entry).x();
    }

    public static int canvasSlotY(WandLayout layout, int slot, int entry) {
        return canvasSlotBounds(layout, slot, entry).y();
    }

    public static UiRect canvasSlotBounds(WandLayout layout, int slot, int entry) {
        int position = positionIndex(layout, slot, entry);
        if (position < 4) {
            return UI_LAYOUT.bounds("wand.canvas." + position,
                    SCREEN_WIDTH, SCREEN_HEIGHT);
        }
        return new UiRect(fallbackSlotX(slot), fallbackSlotY(entry), SLOT_SIZE, SLOT_SIZE);
    }

    private static int positionIndex(WandLayout layout, int slot, int entry) {
        int index = entry;
        for (int previous = 0; previous < slot; previous++) {
            index += layout.slotCapacity(previous);
        }
        return index;
    }

    private static int fallbackSlotX(int slot) {
        return (slot & 1) == 0 ? UI_LAYOUT.intMetric("fallbackSlotLeftX")
                : UI_LAYOUT.intMetric("fallbackSlotRightX");
    }

    private static int fallbackSlotY(int entry) {
        return UI_LAYOUT.intMetric("fallbackSlotY")
                + entry * UI_LAYOUT.intMetric("fallbackSlotSpacingY");
    }

    @Override
    public ItemStack quickMoveStack(Player player, int slotIndex) {
        if (slotIndex < 0 || slotIndex >= playerInventoryEnd) return ItemStack.EMPTY;
        Slot sourceSlot = slots.get(slotIndex);
        if (!sourceSlot.hasItem()) return ItemStack.EMPTY;
        ItemStack source = sourceSlot.getItem();
        ItemStack original = source.copy();

        boolean moved;
        if (isCanvasSlot(slotIndex)) {
            // Match the vanilla chest/inventory routing: merge into existing
            // stacks first, then search the player inventory backwards so the
            // hotbar is preferred for a newly moved stack.
            moved = moveItemStackTo(source, playerInventoryStart,
                    playerInventoryEnd, true);
        } else if (isShardSlot(slotIndex)) {
            moved = moveItemStackTo(source, playerInventoryStart,
                    playerInventoryEnd, true);
        } else if (isPlayerMainInventorySlot(slotIndex)
                || isHotbarSlot(slotIndex)) {
            // Canvas and crystal items get their matching wand socket first.
            // If it is full, fall back to the normal player-inventory routing.
            moved = shardSlotCount > 0 && WandElementShard.elementOf(source) != null
                    && moveItemStackTo(source, canvasSlotCount,
                    canvasSlotCount + shardSlotCount, false);
            if (!moved && source.getItem() instanceof CanvasItem) {
                moved = moveItemStackTo(source, canvasSlotStart(),
                        canvasSlotCount, false);
            }
            if (!moved) {
                moved = isPlayerMainInventorySlot(slotIndex)
                        ? moveItemStackTo(source, hotbarStart(),
                        playerInventoryEnd, false)
                        : moveItemStackTo(source, playerMainInventoryStart(),
                        hotbarStart(), false);
            }
        } else {
            return ItemStack.EMPTY;
        }

        if (!moved) return ItemStack.EMPTY;
        if (source.isEmpty()) {
            sourceSlot.setByPlayer(ItemStack.EMPTY);
        } else {
            sourceSlot.setChanged();
        }
        if (source.getCount() == original.getCount()) return ItemStack.EMPTY;
        sourceSlot.onTake(player, source);
        return original;
    }

    @Override
    public boolean stillValid(Player player) {
        return player.getItemInHand(hand).getItem() instanceof WandItem;
    }

    private static MenuType<?> menuType(Inventory inventory, InteractionHand hand) {
        return inventory.player.getItemInHand(hand).getItem() instanceof CreativeWandItem
                ? ModMenus.CREATIVE_WAND.get() : ModMenus.WAND.get();
    }

    @Override
    public void removed(Player player) {
        ItemStack carried = getCarried();
        if (!carried.isEmpty()) {
            player.getInventory().placeItemBackInInventory(carried, false);
            setCarried(ItemStack.EMPTY);
        }
        if (!player.level().isClientSide) {
            wandContainer.rebuildSlotSnapshots(layout);
        }
        super.removed(player);
    }

    private static final class CanvasSlot extends Slot {
        private CanvasSlot(Container container, int slot, int x, int y) {
            super(container, slot, x, y);
        }

        @Override
        public boolean mayPlace(ItemStack stack) {
            return stack.isEmpty() || stack.getItem() instanceof CanvasItem;
        }
    }

    private static final class ElementShardSlot extends Slot {
        private ElementShardSlot(Container container, int slot, int x, int y) {
            super(container, slot, x, y);
        }

        @Override
        public boolean mayPlace(ItemStack stack) {
            return stack.isEmpty() || WandElementShard.elementOf(stack) != null;
        }

        @Override
        public int getMaxStackSize() {
            return 1;
        }

        @Override
        public int getMaxStackSize(ItemStack stack) {
            return 1;
        }
    }
}
