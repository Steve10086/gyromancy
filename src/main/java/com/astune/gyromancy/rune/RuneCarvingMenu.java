package com.astune.gyromancy.rune;

import com.astune.gyromancy.api.canvas.Carvable;
import com.astune.gyromancy.canvas.CanvasCompileService;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.registry.ModBlocks;
import com.astune.gyromancy.registry.ModMenus;
import com.astune.gyromancy.ui.layout.UiLayout;
import com.astune.gyromancy.ui.layout.UiRect;
import net.minecraft.core.BlockPos;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.world.entity.player.Inventory;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.inventory.ContainerLevelAccess;
import net.minecraft.world.inventory.ItemCombinerMenu;
import net.minecraft.world.inventory.ItemCombinerMenuSlotDefinition;
import net.minecraft.world.inventory.Slot;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.block.state.BlockState;

/**
 * Server-synchronised table menu. The carving slot is managed by
 * {@link ItemCombinerMenu}, so it gets the same container callbacks, click
 * handling, quick-move behaviour and close-time item return as an anvil.
 *
 * <p>The result slot remains empty because carving updates the input item in
 * place; it exists only because {@code ItemCombinerMenu} requires a result
 * definition.</p>
 */
public final class RuneCarvingMenu extends ItemCombinerMenu {
    private static final UiLayout UI_LAYOUT = UiLayout.load("rune_carving");
    public static final int INPUT_SLOT = 0;
    public static final int RESULT_SLOT = 1;
    public static final int PLAYER_SLOT_START = RESULT_SLOT + 1;
    private static final int MAIN_SLOT_COUNT = 27;
    private static final int HOTBAR_SLOT_COUNT = 9;

    private final BlockPos tablePos;
    private boolean expanded;
    private int lastCarvingSequence = -1;

    public RuneCarvingMenu(int containerId, Inventory inventory, BlockPos tablePos) {
        this(containerId, inventory, tablePos, ContainerLevelAccess.NULL);
    }

    public RuneCarvingMenu(int containerId,
                           Inventory inventory,
                           BlockPos tablePos,
                           ContainerLevelAccess access) {
        super(ModMenus.RUNE_CARVING.get(), containerId, inventory, access);
        this.tablePos = tablePos;
        replaceInventorySlots(inventory);
        replaceInputSlot();
    }

    public static RuneCarvingMenu fromNetwork(int containerId,
                                              Inventory inventory,
                                              RegistryFriendlyByteBuf buffer) {
        return new RuneCarvingMenu(containerId, inventory, buffer.readBlockPos());
    }

    @Override
    protected ItemCombinerMenuSlotDefinition createInputSlotDefinitions() {
        return ItemCombinerMenuSlotDefinition.create()
                .withSlot(INPUT_SLOT, -100, -100,
                        stack -> stack.getItem() instanceof Carvable)
                .withResultSlot(RESULT_SLOT, -101, -101)
                .build();
    }

    @Override
    protected boolean isValidBlock(BlockState state) {
        return state.is(ModBlocks.RUNE_CARVING_TABLE.get());
    }

    @Override
    protected boolean mayPickup(Player player, boolean hasStack) {
        return false;
    }

    @Override
    protected void onTake(Player player, ItemStack stack) {
        // The carving editor writes to the input item in place. There is no
        // output item to consume from the compatibility result slot.
    }

    @Override
    public void createResult() {
        // The table has no result slot; carving is submitted live by packet.
        resultSlots.setItem(0, ItemStack.EMPTY);
    }

    public BlockPos tablePos() {
        return tablePos;
    }

    public ItemStack carvingStack() {
        return inputSlots.getItem(INPUT_SLOT);
    }

    public int menuId() {
        return containerId;
    }

    public void setExpanded(boolean expanded) {
        this.expanded = expanded;
        for (int index = PLAYER_SLOT_START; index < slots.size(); index++) {
            Slot slot = slots.get(index);
            if (slot instanceof MainInventorySlot mainInventorySlot) {
                mainInventorySlot.setActive(expanded);
            }
        }
    }

    public boolean acceptCarvingSequence(int sequence) {
        if (sequence <= lastCarvingSequence) return false;
        lastCarvingSequence = sequence;
        return true;
    }

    @Override
    public void removed(Player player) {
        if (!player.level().isClientSide) compileCarvingAst(carvingStack());
        super.removed(player);
    }

    private static void compileCarvingAst(ItemStack stack) {
        if (stack.isEmpty() || !(stack.getItem() instanceof Carvable carvable)) return;
        try {
            CanvasDocument document = carvable.carvingCanvas(stack);
            if (document == null) return;
            // AST compilation is deferred to the table boundary, but it must
            // consume the glyph cache produced by the live incremental path.
            carvable.setCompiledAst(stack,
                    CanvasCompileService.compilePortableAsts(document));
        } catch (RuntimeException exception) {
            // A malformed drawing must not prevent the table from returning
            // the input item to its owner.
            com.astune.gyromancy.Gyromancy.LOGGER.warn(
                    "Rune carving AST compilation failed for {}", stack.getItem(), exception);
        }
    }

    private void replaceInputSlot() {
        Slot original = slots.get(INPUT_SLOT);
        CarvingInputSlot replacement = new CarvingInputSlot(
                inputSlots, INPUT_SLOT, original.x, original.y);
        replacement.index = INPUT_SLOT;
        slots.set(INPUT_SLOT, replacement);
    }

    @Override
    protected boolean canMoveIntoInputSlots(ItemStack stack) {
        // ItemCombinerMenu uses this hook before attempting a shift-click from
        // either player-inventory section. Returning false lets ordinary
        // items follow the parent's normal main-inventory/hotbar routing
        // instead of being rejected merely because this table has a filtered
        // input slot.
        return stack.getItem() instanceof Carvable;
    }

    /**
     * ItemCombinerMenu creates the inventory slots with the vanilla positions.
     * Replace only those slot objects so the canvas screen can retain its
     * responsive 20x22 inventory layout and collapsible main inventory while
     * keeping the parent menu's slot indexes and state synchronization.
     */
    private void replaceInventorySlots(Inventory inventory) {
        requireGridDimensions("inventory.main", 9, 3);
        requireGridDimensions("inventory.hotbar", HOTBAR_SLOT_COUNT, 1);
        for (int index = 0; index < MAIN_SLOT_COUNT; index++) {
            int menuSlot = PLAYER_SLOT_START + index;
            UiRect position = UI_LAYOUT.gridSlotOffset("inventory.main", index);
            MainInventorySlot replacement = new MainInventorySlot(inventory,
                    9 + index, position.x(), position.y());
            replacement.index = menuSlot;
            slots.set(menuSlot, replacement);
        }
        for (int index = 0; index < HOTBAR_SLOT_COUNT; index++) {
            int menuSlot = PLAYER_SLOT_START + MAIN_SLOT_COUNT + index;
            UiRect position = UI_LAYOUT.gridSlotOffset("inventory.hotbar", index);
            Slot replacement = new Slot(inventory, index,
                    position.x(), position.y());
            replacement.index = menuSlot;
            slots.set(menuSlot, replacement);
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

    private final class MainInventorySlot extends Slot {
        private boolean active;

        private MainInventorySlot(Inventory inventory, int slot, int x, int y) {
            super(inventory, slot, x, y);
        }

        private void setActive(boolean active) {
            this.active = active;
        }

        @Override
        public boolean isActive() {
            return active;
        }
    }

    private final class CarvingInputSlot extends Slot {
        private CarvingInputSlot(net.minecraft.world.Container container,
                                 int slot, int x, int y) {
            super(container, slot, x, y);
        }

        @Override
        public boolean mayPlace(ItemStack stack) {
            return stack.getItem() instanceof Carvable;
        }

        @Override
        public void onTake(Player player, ItemStack stack) {
            if (!player.level().isClientSide) compileCarvingAst(stack);
            super.onTake(player, stack);
        }
    }
}
