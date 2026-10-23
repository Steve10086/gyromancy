package com.astune.gyromancy.client.canvas;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.canvas.CanvasEditorTool;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.canvas.CanvasRasterTransform;
import com.astune.gyromancy.client.hint.RuneHintData;
import com.astune.gyromancy.client.hint.RuneHintPresenter;
import com.astune.gyromancy.client.ui.ScreenUiLayout;
import com.astune.gyromancy.hint.RuneHintState;
import com.astune.gyromancy.client.ui.UiKey;
import com.astune.gyromancy.client.ui.CanvasLayoutGeometry;
import com.astune.gyromancy.ui.layout.UiLayout;
import com.astune.gyromancy.ui.layout.UiRect;
import com.astune.gyromancy.network.SubmitCanvasEditPacket;
import com.astune.gyromancy.network.FinishCanvasEditPacket;
import com.astune.gyromancy.network.SubmitCanvasInventoryPacket;
import com.mojang.blaze3d.systems.RenderSystem;
import com.mojang.blaze3d.platform.InputConstants;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.Font;
import net.minecraft.client.gui.GuiGraphics;
import net.minecraft.client.gui.components.Button;
import net.minecraft.client.gui.components.Tooltip;
import net.minecraft.client.gui.screens.inventory.AbstractContainerScreen;
import net.minecraft.client.renderer.Rect2i;
import net.minecraft.network.chat.Component;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.entity.player.Inventory;
import net.minecraft.world.inventory.ClickType;
import net.minecraft.world.inventory.Slot;
import net.minecraft.world.item.ItemStack;
import net.neoforged.neoforge.network.PacketDistributor;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.BitSet;
import java.util.List;
import java.util.Objects;
import java.util.concurrent.CompletableFuture;

/** Simple pixel editor for an entity-backed canvas. */
public final class CanvasEditorScreen extends AbstractContainerScreen<CanvasEditorMenu>
        implements CanvasEditorTool.EditorContext {
    private static final UiLayout UI_LAYOUT = UiLayout.load("canvas_editor");
    private static final UiKey<Button> UNDO = UiKey.button("undo");
    private static final UiKey<Button> REDO = UiKey.button("redo");
    private static final UiKey<Button> CLEAR = UiKey.button("clear");
    private static final UiKey<Button> ROTATE_CCW = UiKey.button("rotate_ccw");
    private static final UiKey<Button> ROTATE_CW = UiKey.button("rotate_cw");
    private static final UiKey<Button> MIRROR_HORIZONTAL = UiKey.button("mirror_horizontal");
    private static final UiKey<Button> MIRROR_VERTICAL = UiKey.button("mirror_vertical");
    private static final UiLayout.Element CANVAS_VIEWPORT = UI_LAYOUT.element("canvas.viewport");
    private static final UiLayout.Element TOOLBAR_LAYOUT = UI_LAYOUT.element("toolbar");
    private static final int MARGIN = UI_LAYOUT.intMetric("margin");
    private static final int BOTTOM_LABEL_SPACE = UI_LAYOUT.intMetric("bottomLabelSpace");
    private static final int SIDE_GAP = (int) Math.round(
            TOOLBAR_LAYOUT.x() - TOOLBAR_LAYOUT.width());
    private static final double CANVAS_AREA_WIDTH_FRACTION =
            CANVAS_VIEWPORT.width() / UI_LAYOUT.designWidth();
    private static final int SIDE_TOOLBAR_WIDTH = (int) Math.round(TOOLBAR_LAYOUT.width());
    private static final int SIDE_TOOLBAR_HEIGHT = (int) Math.round(TOOLBAR_LAYOUT.height());
    private static final int TRANSFORM_BUTTON_SIZE = (int) Math.round(UI_LAYOUT.element("rotate_ccw").width());
    private static final int ICON_SIZE = 12;
    private static final int ICON_COLOR = 0xFFE8E8E8;
    private static final int ICON_DISABLED_COLOR = 0xFF7F7F7F;
    private static final int HOTBAR_WIDTH = (int) Math.round(UI_LAYOUT.element("inventory.frame").width());
    private static final int HOTBAR_HEIGHT = (int) Math.round(UI_LAYOUT.element("inventory.frame").height());
    private static final int MAIN_INVENTORY_ROWS = UI_LAYOUT.element("inventory.main").rows();
    private static final int MAIN_INVENTORY_STEP_Y = UI_LAYOUT.element("inventory.main").stepY();
    private static final int EXPANDED_INVENTORY_HEIGHT =
            MAIN_INVENTORY_ROWS * MAIN_INVENTORY_STEP_Y + HOTBAR_HEIGHT;
    private static final int INVENTORY_TOGGLE_WIDTH = (int) Math.round(UI_LAYOUT.element("inventory.toggle").width());
    private static final int INVENTORY_TOGGLE_HEIGHT = (int) Math.round(UI_LAYOUT.element("inventory.toggle").height());
    private static final long RUNE_PREVIEW_INTERVAL_NANOS = 75_000_000L;
    private static final ResourceLocation HOTBAR_SPRITE =
            ResourceLocation.withDefaultNamespace("hud/hotbar");
    private static final ResourceLocation HOTBAR_SELECTION_SPRITE =
            ResourceLocation.withDefaultNamespace("hud/hotbar_selection");

    private final int entityId;
    private final int baseRevision;
    private final int physicalWidth;
    private final int physicalHeight;
    private final int initialScale;
    private final int[] initialColors;
    private final int[] initialEffects;
    private final ItemStack[] initialInventory;
    private final CanvasEditHistory history = new CanvasEditHistory();
    private final CanvasViewport viewportController = new CanvasViewport();
    private final CanvasHotbarScroll hotbarScroll = new CanvasHotbarScroll();
    private CanvasDynamicTexture canvasTexture;
    private CanvasDynamicTexture previewTexture;
    private CanvasRunePreview runePreview = CanvasRunePreview.empty();
    private CanvasSyntaxHints syntaxHints = CanvasSyntaxHints.empty();
    private boolean hintsEnabledLast;
    private CompletableFuture<RunePreviewTaskResult> runePreviewTask;
    private long runePreviewGeneration;
    private long nextRunePreviewNanos;
    private boolean runePreviewDirty = true;
    private final BitSet runePreviewDirtyRegion = new BitSet();
    private int scale;
    private int[] colors;
    private int[] effects;
    private boolean changed;
    private CanvasEditorTool activeEditorTool;
    private boolean toolActionActive;
    private int toolActionButton = -1;
    private boolean inventoryExpanded;
    private boolean sessionSubmitted;
    private int panelX;
    private int panelY;
    private int panelWidth;
    private int panelHeight;
    private int viewportX;
    private int viewportY;
    private int viewportWidth;
    private int viewportHeight;
    private int toolbarX;
    private int toolbarY;
    private int inventoryX;
    private int inventoryY;
    private int inventoryToggleX;
    private int inventoryToggleY;
    private Button undoButton;
    private Button redoButton;
    private Button clearButton;
    private IconButton rotateCounterClockwiseButton;
    private IconButton rotateClockwiseButton;
    private IconButton mirrorHorizontalButton;
    private IconButton mirrorVerticalButton;
    private ScreenUiLayout ui;

    public CanvasEditorScreen(int entityId, int baseRevision, CanvasDocument document) {
        this(createMenu(), entityId, baseRevision, document);
    }

    private CanvasEditorScreen(CanvasEditorMenu menu,
                               int entityId,
                               int baseRevision,
                               CanvasDocument document) {
        super(menu, menu.inventory(), Component.translatable("screen.gyromancy.canvas"));
        this.entityId = entityId;
        this.baseRevision = baseRevision;
        this.physicalWidth = document.physicalWidth();
        this.physicalHeight = document.physicalHeight();
        this.scale = document.resolutionScale();
        this.colors = document.colors();
        this.effects = document.strokeEffects();
        this.initialScale = scale;
        this.initialColors = colors.clone();
        this.initialEffects = effects.clone();
        this.initialInventory = snapshotInventory(menu.inventory());
        this.imageWidth = HOTBAR_WIDTH;
        this.imageHeight = HOTBAR_HEIGHT;
    }

    private static CanvasEditorMenu createMenu() {
        Minecraft minecraft = Minecraft.getInstance();
        return new CanvasEditorMenu(Objects.requireNonNull(
                minecraft.player,
                "Canvas editor requires a client player").getInventory());
    }

    private static ItemStack[] snapshotInventory(Inventory inventory) {
        ItemStack[] snapshot = new ItemStack[Inventory.INVENTORY_SIZE];
        for (int slot = 0; slot < snapshot.length; slot++) {
            snapshot[slot] = inventory.getItem(slot).copy();
        }
        return snapshot;
    }

    @Override
    protected void init() {
        super.init();
        ui = new ScreenUiLayout(this, "canvas_editor");
        layoutPanel();
        menu.setExpanded(inventoryExpanded);
        undoButton = addRenderableWidget(ui.addButton(UNDO, button -> undo()));
        redoButton = addRenderableWidget(ui.addButton(REDO, button -> redo()));
        clearButton = addRenderableWidget(ui.addButton(CLEAR, button -> clearCanvas()));
        addRenderableWidget(ui.addButton(UiKey.button("scale_down"), button -> changeScale(-1)));
        addRenderableWidget(ui.addButton(UiKey.button("scale_up"), button -> changeScale(1)));
        addRenderableWidget(ui.addButton(UiKey.button("done"), button -> onClose()));
        rotateCounterClockwiseButton = addIconButton(ROTATE_CCW,
                Component.translatable("screen.gyromancy.canvas.rotate_ccw"),
                (graphics, x, y, color) -> paintRotateIcon(graphics, x, y, false, color),
                button -> rotateCanvas(false));
        rotateClockwiseButton = addIconButton(ROTATE_CW,
                Component.translatable("screen.gyromancy.canvas.rotate_cw"),
                (graphics, x, y, color) -> paintRotateIcon(graphics, x, y, true, color),
                button -> rotateCanvas(true));
        mirrorHorizontalButton = addIconButton(MIRROR_HORIZONTAL,
                Component.translatable("screen.gyromancy.canvas.mirror_horizontal"),
                (graphics, x, y, color) -> paintMirrorIcon(graphics, x, y, true, color),
                button -> mirrorCanvas(true));
        mirrorVerticalButton = addIconButton(MIRROR_VERTICAL,
                Component.translatable("screen.gyromancy.canvas.mirror_vertical"),
                (graphics, x, y, color) -> paintMirrorIcon(graphics, x, y, false, color),
                button -> mirrorCanvas(false));
        updateActionButtons();
    }

    private IconButton addIconButton(UiKey<Button> key, Component label,
                                     IconPainter painter, Button.OnPress onPress) {
        UiRect bounds = ui.bounds(key.id());
        IconButton button = addRenderableWidget(new IconButton(bounds.x(), bounds.y(),
                bounds.width(), bounds.height(), label, painter, onPress));
        ui.register(key, button);
        return button;
    }

    private void layoutPanel() {
        CanvasLayoutGeometry geometry = CanvasLayoutGeometry.resolve(UI_LAYOUT,
                width, height, physicalWidth, physicalHeight, inventoryExpanded);
        UiRect inventoryFrame = geometry.inventoryFrame();
        UiRect inventorySlotOrigin = geometry.inventorySlotOrigin();
        UiRect inventoryToggle = geometry.inventoryToggle();
        inventoryX = inventoryFrame.x();
        inventoryY = inventoryFrame.y();
        leftPos = inventoryX;
        topPos = inventorySlotOrigin.y();
        ui.setFrame("inventory.frame", new UiRect(inventoryX, inventoryY,
                inventoryFrame.width(), inventoryFrame.height()));
        ui.setFrame("inventory.slot_origin", inventorySlotOrigin);
        ui.setFrame("canvas.viewport", geometry.viewport());
        ui.setFrame("toolbar", geometry.toolbar());
        inventoryToggleX = inventoryToggle.x();
        inventoryToggleY = inventoryToggle.y();
        viewportX = geometry.viewport().x();
        viewportY = geometry.viewport().y();
        viewportWidth = geometry.viewport().width();
        viewportHeight = geometry.viewport().height();
        panelX = geometry.canvas().x();
        panelY = geometry.canvas().y();
        panelWidth = geometry.canvas().width();
        panelHeight = geometry.canvas().height();
        toolbarX = geometry.toolbar().x();
        toolbarY = geometry.toolbar().y();
        viewportController.layout(fittedCanvasRect(), viewportRect());
    }

    /** Area reserved for JEI's right-side ingredient panel. */
    public Rect2i jeiToolbarArea() {
        int padding = 3;
        return new Rect2i(toolbarX - padding, toolbarY - padding,
                SIDE_TOOLBAR_WIDTH + padding * 2, SIDE_TOOLBAR_HEIGHT + padding * 2);
    }

    private int inventoryBackgroundWidth() {
        return HOTBAR_WIDTH;
    }

    private int inventoryBackgroundHeight() {
        return inventoryExpanded ? EXPANDED_INVENTORY_HEIGHT : HOTBAR_HEIGHT;
    }

    private void changeScale(int direction) {
        finishStroke();
        int maxScale = CanvasDocument.maxScale();
        int next = direction > 0 ? Math.min(maxScale, scale * 2) : Math.max(1, scale / 2);
        if (next == scale) return;
        int previousScale = scale;
        int[] previousColors = colors;
        int[] previousEffects = effects;
        CanvasDocument resized = currentDocument().resample(next);
        scale = next;
        colors = resized.colors();
        effects = resized.strokeEffects();
        clearRunePreview();
        rebuildCanvasTexture();
        history.recordResolutionChange(
                previousScale, previousColors, previousEffects,
                scale, colors, effects);
        updateChanged();
        updateActionButtons();
    }

    private CanvasDocument currentDocument() {
        return new CanvasDocument(physicalWidth, physicalHeight, scale,
                colors, effects, java.util.List.of(), java.util.List.of());
    }

    @Override
    public void render(GuiGraphics graphics, int mouseX, int mouseY, float partialTick) {
        super.render(graphics, mouseX, mouseY, partialTick);
        renderTooltip(graphics, mouseX, mouseY);
        renderSyntaxHint(graphics, mouseX, mouseY);
    }

    @Override
    protected void renderBg(GuiGraphics graphics,
                            float partialTick,
                            int mouseX,
                            int mouseY) {
        renderCanvas(graphics, mouseX, mouseY);
        renderInventoryBackground(graphics);
        renderInventoryToggle(graphics);
    }

    @Override
    protected void renderLabels(GuiGraphics graphics, int mouseX, int mouseY) {
        int rasterWidth = CanvasDocument.PIXELS_PER_BLOCK * scale;
        int rasterHeight = CanvasDocument.PIXELS_PER_BLOCK * scale;

        UiRect titleBounds = ui.bounds("canvas.title");
        graphics.drawCenteredString(font, title,
                titleBounds.x() + titleBounds.width() / 2 - leftPos,
                titleBounds.y() - topPos, 0xFFFFFFFF);
        UiRect resolutionBounds = ui.bounds("canvas.resolution");
        graphics.drawString(font,
                Component.translatable("screen.gyromancy.canvas.resolution",
                        rasterWidth, rasterHeight, scale),
                resolutionBounds.x() - leftPos,
                resolutionBounds.y() - topPos,
                0xFFE8E8E8);
        Component zoomLabel = Component.translatable(
                "screen.gyromancy.canvas.view_zoom",
                Math.round(viewportController.zoom() * 100.0));
        UiRect zoomBounds = ui.bounds("canvas.zoom");
        graphics.drawString(font,
                zoomLabel,
                zoomBounds.right() - font.width(zoomLabel) - leftPos,
                zoomBounds.y() - topPos,
                0xFFBFBFBF);
        boolean hintsEnabled = minecraft != null && minecraft.player != null
                && RuneHintState.isEnabled(minecraft.player);
        CanvasRunePreview.RuneMatch hoveredRune = hintsEnabled
                ? null : hoveredRune(mouseX, mouseY);
        UiRect hoverBounds = ui.bounds("canvas.hover");
        int secondaryInfoY = hoverBounds.y() - topPos;
        if (hoveredRune != null) {
            Component runeName = Component.translatable(
                    "symbol." + hoveredRune.symbolId().getNamespace()
                            + "." + hoveredRune.symbolId().getPath());
            graphics.drawString(
                    font,
                    Component.translatable(
                            "screen.gyromancy.canvas.rune_hover", runeName),
                    hoverBounds.x() - leftPos,
                    secondaryInfoY,
                    0xFFE8E8E8);
            secondaryInfoY += 11;
        }
    }

    private void renderCanvas(GuiGraphics graphics, int mouseX, int mouseY) {
        updateRunePreview();
        ensureCanvasTexture();
        CanvasViewState.DisplayRect display = displayRect();
        int canvasLeft = (int) Math.floor(display.x());
        int canvasTop = (int) Math.floor(display.y());
        int canvasRight = (int) Math.ceil(display.right());
        int canvasBottom = (int) Math.ceil(display.bottom());

        graphics.enableScissor(
                viewportX, viewportY,
                viewportX + viewportWidth, viewportY + viewportHeight);
        graphics.fill(canvasLeft - 2, canvasTop - 2,
                canvasRight + 2, canvasBottom + 2, 0xFF5B3A29);
        canvasTexture.uploadIfDirty();
        graphics.blit(
                canvasTexture.location(),
                canvasLeft,
                canvasTop,
                canvasRight - canvasLeft,
                canvasBottom - canvasTop,
                0.0F,
                0.0F,
                canvasTexture.width(),
                canvasTexture.height(),
                canvasTexture.width(),
                canvasTexture.height());
        RenderSystem.enableBlend();
        RenderSystem.defaultBlendFunc();
        CanvasEditorTool tool = selectedEditorTool();
        if (tool != null && minecraft != null && minecraft.player != null) {
            tool.renderEditorPreview(
                    this,
                    minecraft.player.getMainHandItem(),
                    minecraft.player,
                    graphics,
                    mouseX,
                    mouseY,
                    canvasLeft,
                    canvasTop,
                    canvasRight - canvasLeft,
                    canvasBottom - canvasTop);
        }
        RenderSystem.disableBlend();
        graphics.disableScissor();
    }

    private void ensurePreviewTexture(int width,
                                      int height,
                                      int[] preview) {
        if (previewTexture == null
                || previewTexture.width() != width
                || previewTexture.height() != height) {
            closePreviewTexture();
            previewTexture = CanvasDynamicTexture.createOverlay(
                    "editor_preview/" + entityId,
                     width,
                    height,
                    preview,
                    false);
            return;
        }
        previewTexture.replacePixels(preview);
    }

    private int[] canvasPixelAt(double mouseX,
                                double mouseY,
                                int rasterWidth,
                                int rasterHeight) {
        CanvasViewState.DisplayRect display = displayRect();
        int screenX = Math.min(rasterWidth - 1,
                Math.max(0, (int) ((mouseX - display.x())
                        * rasterWidth / display.width())));
        int matrixX = screenX;
        int y = Math.min(rasterHeight - 1,
                Math.max(0, (int) ((mouseY - display.y())
                        * rasterHeight / display.height())));
        return new int[]{matrixX, y};
    }

    @Override
    public int[] canvasPixelAt(double mouseX, double mouseY) {
        return canvasPixelAt(mouseX, mouseY, rasterWidth(), rasterHeight());
    }

    @Override
    public boolean isOverCanvas(double mouseX, double mouseY) {
        return viewportController.isOverCanvas(mouseX, mouseY);
    }

    @Override
    public boolean isOverViewport(double mouseX, double mouseY) {
        return viewportController.isOverViewport(mouseX, mouseY);
    }

    @Override
    public boolean mouseClicked(double mouseX, double mouseY, int button) {
        if (button == 0 && isOverInventoryToggle(mouseX, mouseY)) {
            toggleInventory();
            return true;
        }
        if (viewportController.mouseClicked(mouseX, mouseY, button, hasControlDown())) {
            finishStroke();
            return true;
        }
        CanvasEditorTool tool = selectedEditorTool();
        if (tool != null && minecraft != null && minecraft.player != null) {
            ItemStack stack = minecraft.player.getMainHandItem();
            if (tool.editorMouseClicked(
                        this, stack, minecraft.player,
                        mouseX, mouseY, button)) {
                activeEditorTool = tool;
                return true;
            }
        }
        return super.mouseClicked(mouseX, mouseY, button);
    }

    @Override
    public boolean mouseDragged(double mouseX,
                                double mouseY,
                                int button,
                                double dragX,
                                double dragY) {
        if (viewportController.mouseDragged(button, dragX, dragY)) return true;
        CanvasEditorTool tool = activeEditorTool != null
                ? activeEditorTool : selectedEditorTool();
        if (tool != null && minecraft != null && minecraft.player != null) {
            ItemStack stack = minecraft.player.getMainHandItem();
            if (tool.editorMouseDragged(
                            this, stack, minecraft.player,
                            mouseX, mouseY, button, dragX, dragY)) {
                return true;
            }
        }
        return super.mouseDragged(mouseX, mouseY, button, dragX, dragY);
    }

    @Override
    public boolean mouseReleased(double mouseX, double mouseY, int button) {
        if (viewportController.mouseReleased(button)) return true;
        CanvasEditorTool tool = activeEditorTool != null
                ? activeEditorTool : selectedEditorTool();
        if (tool != null && minecraft != null && minecraft.player != null) {
            ItemStack stack = minecraft.player.getMainHandItem();
            boolean handled = tool.editorMouseReleased(
                            this, stack, minecraft.player,
                            mouseX, mouseY, button);
            if (handled) {
                activeEditorTool = null;
                return true;
            }
        }
        if (activeEditorTool != null) {
            finishStroke();
            activeEditorTool = null;
        }
        return super.mouseReleased(mouseX, mouseY, button);
    }

    @Override
    protected void slotClicked(Slot slot,
                               int slotId,
                               int mouseButton,
                               ClickType type) {
        if (slot != null) slotId = slot.index;
        if (slotId < 0
                || type == ClickType.THROW
                || type == ClickType.CLONE
                || (type == ClickType.SWAP && mouseButton == Inventory.SLOT_OFFHAND)
                || minecraft == null
                || minecraft.player == null) {
            return;
        }
        menu.clicked(slotId, mouseButton, type, minecraft.player);
    }

    @Override
    public boolean mouseScrolled(double mouseX,
                                 double mouseY,
                                 double scrollX,
                                 double scrollY) {
        if (viewportController.mouseScrolled(
                mouseX, mouseY, scrollX, scrollY, hasControlDown())) {
            hotbarScroll.reset();
            return true;
        }
        CanvasEditorTool tool = selectedEditorTool();
        if (tool != null && minecraft != null && minecraft.player != null) {
            ItemStack stack = minecraft.player.getMainHandItem();
            if (tool.editorMouseScrolled(
                    this, stack, minecraft.player,
                    mouseX, mouseY, scrollX, scrollY)) {
                hotbarScroll.reset();
                return true;
            }
        }
        // Modified wheel gestures belong to the canvas/tool controls. Never
        // let an unhandled Shift/Ctrl wheel event fall through to hotbar swap.
        if ((hasShiftDown() || hasControlDown())
                && (scrollX != 0.0 || scrollY != 0.0)) {
            hotbarScroll.reset();
            return true;
        }
        if (minecraft != null && minecraft.player != null) {
            int direction = hotbarScroll.add(scrollX, scrollY);
            if (direction != 0) {
                finishStroke();
                minecraft.player.getInventory().swapPaint(direction);
            }
            return scrollX != 0.0 || scrollY != 0.0;
        }
        return super.mouseScrolled(mouseX, mouseY, scrollX, scrollY);
    }

    @Override
    public boolean keyPressed(int keyCode, int scanCode, int modifiers) {
        // Undo and redo take priority so a tool cannot swallow Ctrl+Z/Ctrl+R.
        if (CanvasEditorKeyMappings.matchesUndo(keyCode, scanCode)) {
            undo();
            return true;
        }
        if (CanvasEditorKeyMappings.matchesRedo(keyCode, scanCode)) {
            redo();
            return true;
        }
        CanvasEditorTool tool = selectedEditorTool();
        if (tool != null && minecraft != null && minecraft.player != null
                && tool.editorKeyPressed(
                        this,
                        minecraft.player.getMainHandItem(),
                        minecraft.player,
                        keyCode,
                        scanCode,
                        modifiers)) {
            return true;
        }
        return super.keyPressed(keyCode, scanCode, modifiers);
    }

    @Override
    public boolean keyReleased(int keyCode, int scanCode, int modifiers) {
        CanvasEditorTool tool = selectedEditorTool();
        if (tool != null && minecraft != null && minecraft.player != null
                && tool.editorKeyReleased(
                        this,
                        minecraft.player.getMainHandItem(),
                        minecraft.player,
                        keyCode,
                        scanCode,
                        modifiers)) {
            return true;
        }
        return super.keyReleased(keyCode, scanCode, modifiers);
    }

    @Override
    protected boolean checkHotbarKeyPressed(int keyCode, int scanCode) {
        if (minecraft == null || minecraft.player == null) return false;
        InputConstants.Key key = InputConstants.getKey(keyCode, scanCode);
        for (int slot = 0; slot < minecraft.options.keyHotbarSlots.length; slot++) {
            if (minecraft.options.keyHotbarSlots[slot].isActiveAndMatches(key)) {
                finishStroke();
                minecraft.player.getInventory().selected = slot;
                return true;
            }
        }
        return false;
    }

    @Override
    public boolean isViewModifierActive() {
        return hasControlDown();
    }

    @Override
    public boolean isShiftDown() {
        return hasShiftDown();
    }

    private void finishStroke() {
        CanvasEditorTool tool = activeEditorTool != null
                ? activeEditorTool : selectedEditorTool();
        if (tool != null && minecraft != null && minecraft.player != null) {
            tool.finishEditorAction(
                    this,
                    minecraft.player.getMainHandItem(),
                    minecraft.player);
        } else if (toolActionActive) {
            finishToolAction();
        }
        activeEditorTool = null;
        if (runePreviewDirty) nextRunePreviewNanos = 0L;
        updateActionButtons();
    }

    private void undo() {
        finishStroke();
        CanvasEditHistory.RasterState state = history.undo(scale, colors, effects);
        if (state != null) {
            applyHistoryState(state);
            updateChanged();
        }
        updateActionButtons();
    }

    private void redo() {
        finishStroke();
        CanvasEditHistory.RasterState state = history.redo(scale, colors, effects);
        if (state != null) {
            applyHistoryState(state);
            updateChanged();
        }
        updateActionButtons();
    }

    private void applyHistoryState(CanvasEditHistory.RasterState state) {
        scale = state.scale();
        colors = state.colors();
        effects = state.effects();
        clearRunePreview();
        rebuildCanvasTexture();
    }

    private void clearCanvas() {
        finishStroke();
        history.beginAction();
        for (int index = 0; index < colors.length; index++) {
            if (colors[index] == 0 && effects[index] == 0) continue;
            history.recordChange(index, colors[index], effects[index], 0, 0);
            colors[index] = 0;
            effects[index] = 0;
        }
        history.commitAction();
        clearRunePreview();
        refreshCanvasTexture();
        updateChanged();
        updateActionButtons();
    }

    private void rotateCanvas(boolean clockwise) {
        finishStroke();
        int size = rasterWidth();
        applyTransform(
                clockwise
                        ? CanvasRasterTransform.rotateClockwise(colors, size)
                        : CanvasRasterTransform.rotateCounterClockwise(colors, size),
                clockwise
                        ? CanvasRasterTransform.rotateClockwise(effects, size)
                        : CanvasRasterTransform.rotateCounterClockwise(effects, size));
    }

    private void mirrorCanvas(boolean horizontal) {
        finishStroke();
        int size = rasterWidth();
        applyTransform(
                horizontal
                        ? CanvasRasterTransform.mirrorHorizontally(colors, size)
                        : CanvasRasterTransform.mirrorVertically(colors, size),
                horizontal
                        ? CanvasRasterTransform.mirrorHorizontally(effects, size)
                        : CanvasRasterTransform.mirrorVertically(effects, size));
    }

    private void applyTransform(int[] nextColors, int[] nextEffects) {
        if (Arrays.equals(colors, nextColors) && Arrays.equals(effects, nextEffects)) {
            return;
        }
        history.recordTransform(scale, colors, effects, nextColors, nextEffects);
        colors = nextColors;
        effects = nextEffects;
        clearRunePreview();
        rebuildCanvasTexture();
        updateChanged();
        updateActionButtons();
    }

    @Override
    public void updateChanged() {
        changed = scale != initialScale
                || !Arrays.equals(colors, initialColors)
                || !Arrays.equals(effects, initialEffects);
    }

    @Override
    public void updateActionButtons() {
        boolean hasContent = hasCanvasContent();
        if (undoButton != null) undoButton.active = history.canUndo();
        if (redoButton != null) redoButton.active = history.canRedo();
        if (clearButton != null) clearButton.active = hasContent;
        if (rotateCounterClockwiseButton != null) {
            rotateCounterClockwiseButton.active = hasContent;
        }
        if (rotateClockwiseButton != null) rotateClockwiseButton.active = hasContent;
        if (mirrorHorizontalButton != null) mirrorHorizontalButton.active = hasContent;
        if (mirrorVerticalButton != null) mirrorVerticalButton.active = hasContent;
    }

    private boolean hasCanvasContent() {
        for (int index = 0; index < colors.length; index++) {
            if (colors[index] != 0 || effects[index] != 0) return true;
        }
        return false;
    }

    private void renderInventoryBackground(GuiGraphics graphics) {
        Inventory inventory = menu.inventory();
        int mainRows = inventoryExpanded ? MAIN_INVENTORY_ROWS : 0;
        for (int row = 0; row < mainRows; row++) {
            graphics.blitSprite(
                    HOTBAR_SPRITE,
                    inventoryX, inventoryY + row * MAIN_INVENTORY_STEP_Y,
                    HOTBAR_WIDTH, HOTBAR_HEIGHT);
        }

        int hotbarBackgroundY = inventoryY + mainRows * MAIN_INVENTORY_STEP_Y;
        graphics.blitSprite(HOTBAR_SPRITE, inventoryX, hotbarBackgroundY,
                HOTBAR_WIDTH, HOTBAR_HEIGHT);
        UiRect selectedHotbarSlot = UI_LAYOUT.gridSlotOffset(
                "inventory.hotbar", inventory.selected);
        graphics.blitSprite(
                HOTBAR_SELECTION_SPRITE,
                inventoryX + selectedHotbarSlot.x() - 1,
                hotbarBackgroundY - 1,
                24, 23);
    }

    private void renderInventoryToggle(GuiGraphics graphics) {
        graphics.blitSprite(
                HOTBAR_SELECTION_SPRITE,
                inventoryToggleX, inventoryToggleY,
                INVENTORY_TOGGLE_WIDTH, INVENTORY_TOGGLE_HEIGHT);
        int arrowColor = 0xFF404040;
        if (inventoryExpanded) {
            graphics.fill(
                    inventoryToggleX + 1, inventoryToggleY + 2,
                    inventoryToggleX + 5, inventoryToggleY + 3,
                    arrowColor);
            graphics.fill(
                    inventoryToggleX + 2, inventoryToggleY + 3,
                    inventoryToggleX + 4, inventoryToggleY + 4,
                    arrowColor);
        } else {
            graphics.fill(
                    inventoryToggleX + 2, inventoryToggleY + 2,
                    inventoryToggleX + 4, inventoryToggleY + 3,
                    arrowColor);
            graphics.fill(
                    inventoryToggleX + 1, inventoryToggleY + 3,
                    inventoryToggleX + 5, inventoryToggleY + 4,
                    arrowColor);
        }
    }

    private boolean isOverInventoryToggle(double mouseX, double mouseY) {
        return mouseX >= inventoryToggleX
                && mouseX < inventoryToggleX + INVENTORY_TOGGLE_WIDTH
                && mouseY >= inventoryToggleY
                && mouseY < inventoryToggleY + INVENTORY_TOGGLE_HEIGHT;
    }

    private void toggleInventory() {
        inventoryExpanded = !inventoryExpanded;
        menu.setExpanded(inventoryExpanded);
        rebuildWidgets();
    }

    private void ensureCanvasTexture() {
        int size = CanvasDocument.PIXELS_PER_BLOCK * scale;
        if (canvasTexture == null
                || canvasTexture.width() != size
                || canvasTexture.height() != size) {
            rebuildCanvasTexture();
        }
    }

    private void refreshCanvasTexture() {
        if (canvasTexture != null) {
            canvasTexture.replacePixels(runePreview.colorize(colors));
        }
    }

    private void rebuildCanvasTexture() {
        if (canvasTexture != null) {
            canvasTexture.close();
        }
        closePreviewTexture();
        canvasTexture = CanvasDynamicTexture.create(
                "editor/" + entityId,
                scale,
                runePreview.colorize(colors),
                false);
    }

    @Override
    public void invalidateRunePreview() {
        runePreviewGeneration++;
        runePreviewDirty = true;
        markRunePreviewDirtyFully();
    }

    private void clearRunePreview() {
        runePreview = CanvasRunePreview.empty();
        syntaxHints = CanvasSyntaxHints.empty();
        invalidateRunePreview();
    }

    private void invalidateRunePreviewAt(int x, int y) {
        int width = rasterWidth();
        int height = rasterHeight();
        for (int dy = -1; dy <= 1; dy++) {
            for (int dx = -1; dx <= 1; dx++) {
                int nx = x + dx;
                int ny = y + dy;
                if (nx >= 0 && nx < width && ny >= 0 && ny < height) {
                    runePreviewDirtyRegion.set(ny * width + nx);
                }
            }
        }
        runePreviewGeneration++;
        runePreviewDirty = true;
    }

    private void markRunePreviewDirtyFully() {
        int size = rasterWidth() * rasterHeight();
        if (size > 0) runePreviewDirtyRegion.set(0, size);
    }

    private void updateRunePreview() {
        if (runePreviewTask != null && runePreviewTask.isDone()) {
            try {
                RunePreviewTaskResult result = runePreviewTask.join();
                if (result.generation() == runePreviewGeneration) {
                    runePreview = result.preview();
                    syntaxHints = result.hints();
                    refreshCanvasTexture();
                } else {
                    runePreviewDirty = true;
                    markRunePreviewDirtyFully();
                }
            } catch (RuntimeException exception) {
                Gyromancy.LOGGER.warn("Client canvas rune preview failed", exception);
                runePreviewDirty = true;
                markRunePreviewDirtyFully();
            } finally {
                runePreviewTask = null;
            }
        }

        boolean hintsEnabled = minecraft != null && minecraft.player != null
                && RuneHintState.isEnabled(minecraft.player);
        if (hintsEnabled != hintsEnabledLast) {
            hintsEnabledLast = hintsEnabled;
            runePreviewDirty = true;
            markRunePreviewDirtyFully();
        }

        long now = System.nanoTime();
        if (!runePreviewDirty || runePreviewTask != null
                || now < nextRunePreviewNanos) {
            return;
        }

        int rasterWidth = CanvasDocument.PIXELS_PER_BLOCK * scale;
        int rasterHeight = CanvasDocument.PIXELS_PER_BLOCK * scale;
        int[] effectSnapshot = effects.clone();
        BitSet dirtyRegion = (BitSet) runePreviewDirtyRegion.clone();
        runePreviewDirtyRegion.clear();
        CanvasRunePreview previousPreview = runePreview;
        long generation = runePreviewGeneration;
        runePreviewDirty = false;
        nextRunePreviewNanos = now + RUNE_PREVIEW_INTERVAL_NANOS;
        runePreviewTask = CompletableFuture.supplyAsync(() -> {
            CanvasRunePreview preview = CanvasRunePreview.compileIncremental(
                    rasterWidth, rasterHeight, effectSnapshot,
                    previousPreview, dirtyRegion);
            CanvasSyntaxHints hints = hintsEnabled
                    ? CanvasSyntaxHints.analyze(preview, physicalWidth, physicalHeight)
                    : CanvasSyntaxHints.empty();
            return new RunePreviewTaskResult(generation, preview, hints);
        });
    }

    private CanvasRunePreview.RuneMatch hoveredRune(
            double mouseX, double mouseY) {
        if (!isOverCanvas(mouseX, mouseY)) return null;
        int rasterWidth = CanvasDocument.PIXELS_PER_BLOCK * scale;
        int rasterHeight = CanvasDocument.PIXELS_PER_BLOCK * scale;
        int[] pixel = canvasPixelAt(
                mouseX, mouseY, rasterWidth, rasterHeight);
        return runePreview.runeAt(pixel[0], pixel[1]).orElse(null);
    }

    private void renderSyntaxHint(GuiGraphics graphics, int mouseX, int mouseY) {
        if (minecraft == null || minecraft.player == null
                || !RuneHintState.isEnabled(minecraft.player)) {
            return;
        }
        CanvasRunePreview.RuneMatch rune = hoveredRune(mouseX, mouseY);
        if (rune == null) return;
        RuneHintData data = syntaxHints.hintAt(rune);
        List<Component> lines = RuneHintPresenter.canvas(data);
        if (!lines.isEmpty()) {
            graphics.renderComponentTooltip(font, lines, mouseX, mouseY);
        }
    }

    private record RunePreviewTaskResult(
            long generation, CanvasRunePreview preview,
            CanvasSyntaxHints hints) {}

    private void closePreviewTexture() {
        if (previewTexture != null) {
            previewTexture.close();
            previewTexture = null;
        }
    }

    private CanvasViewState.Rect fittedCanvasRect() {
        return new CanvasViewState.Rect(panelX, panelY, panelWidth, panelHeight);
    }

    private CanvasViewState.Rect viewportRect() {
        return new CanvasViewState.Rect(
                viewportX, viewportY, viewportWidth, viewportHeight);
    }

    private CanvasViewState.DisplayRect displayRect() {
        return viewportController.displayRect();
    }

    @Override
    public int entityId() {
        return entityId;
    }

    @Override
    public int physicalWidth() {
        return physicalWidth;
    }

    @Override
    public int physicalHeight() {
        return physicalHeight;
    }

    @Override
    public int rasterWidth() {
        return CanvasDocument.PIXELS_PER_BLOCK * scale;
    }

    @Override
    public int rasterHeight() {
        return CanvasDocument.PIXELS_PER_BLOCK * scale;
    }

    @Override
    public double displayX() {
        return displayRect().x();
    }

    @Override
    public double displayY() {
        return displayRect().y();
    }

    @Override
    public double displayWidth() {
        return displayRect().width();
    }

    @Override
    public double displayHeight() {
        return displayRect().height();
    }

    @Override
    public boolean carriedItemEmpty() {
        return menu.getCarried().isEmpty();
    }

    @Override
    public void beginHistoryAction() {
        history.beginAction();
    }

    @Override
    public void beginToolAction(int button) {
        toolActionActive = true;
        toolActionButton = button;
    }

    @Override
    public boolean isToolActionActive() {
        return toolActionActive;
    }

    @Override
    public int toolActionButton() {
        return toolActionButton;
    }

    @Override
    public void finishToolAction() {
        history.commitAction();
        toolActionActive = false;
        toolActionButton = -1;
        updateChanged();
        updateActionButtons();
    }

    @Override
    public void writePixel(int x, int y, int color, int effect) {
        if (x < 0 || x >= rasterWidth() || y < 0 || y >= rasterHeight()) return;
        int index = y * rasterWidth() + x;
        if (colors[index] == color && effects[index] == effect) return;
        history.recordChange(index, colors[index], effects[index], color, effect);
        colors[index] = color;
        effects[index] = effect;
        invalidateRunePreviewAt(x, y);
        if (canvasTexture != null) canvasTexture.setCanvasPixel(x, y, color);
    }

    @Override
    public void visitLine(int startX,
                          int startY,
                          int endX,
                          int endY,
                          CanvasEditorTool.EditorContext.PixelVisitor visitor) {
        CanvasStrokeInterpolator.visitLine(startX, startY, endX, endY, visitor::accept);
    }

    @Override
    public void renderPreview(GuiGraphics graphics,
                              int[] pixels,
                              int canvasLeft,
                              int canvasTop,
                              int canvasWidth,
                              int canvasHeight) {
        ensurePreviewTexture(rasterWidth(), rasterHeight(), pixels);
        previewTexture.uploadIfDirty();
        graphics.blit(
                previewTexture.location(),
                canvasLeft,
                canvasTop,
                canvasWidth,
                canvasHeight,
                0.0F,
                0.0F,
                rasterWidth(),
                rasterHeight(),
                rasterWidth(),
                rasterHeight());
    }

    private CanvasEditorTool selectedEditorTool() {
        if (minecraft == null || minecraft.player == null) return null;
        return minecraft.player.getMainHandItem().getItem()
                instanceof CanvasEditorTool tool ? tool : null;
    }

    @Override
    public void onClose() {
        finishSession();
        if (minecraft != null) {
            minecraft.setScreen(null);
        }
    }

    private void finishSession() {
        if (sessionSubmitted) return;
        sessionSubmitted = true;
        finishStroke();
        if (minecraft == null || minecraft.player == null) return;
        menu.finishInteraction(minecraft.player);
        if (minecraft.getConnection() == null) return;

        if (changed) {
            PacketDistributor.sendToServer(new SubmitCanvasEditPacket(
                    entityId, baseRevision, scale, colors.clone(), effects.clone()));
        }
        // A collapsed canvas becomes active only after its editor session has
        // ended. This packet is intentionally also sent for regular canvases,
        // where it is a harmless no-op.
        PacketDistributor.sendToServer(new FinishCanvasEditPacket(entityId));
        List<SubmitCanvasInventoryPacket.SlotChange> inventoryChanges =
                inventoryChanges();
        if (!inventoryChanges.isEmpty()) {
            PacketDistributor.sendToServer(new SubmitCanvasInventoryPacket(
                    entityId, inventoryChanges));
        }
    }

    private List<SubmitCanvasInventoryPacket.SlotChange> inventoryChanges() {
        Inventory inventory = menu.inventory();
        List<SubmitCanvasInventoryPacket.SlotChange> changes = new ArrayList<>();
        for (int slot = 0; slot < initialInventory.length; slot++) {
            ItemStack current = inventory.getItem(slot);
            if (!ItemStack.matches(initialInventory[slot], current)) {
                changes.add(new SubmitCanvasInventoryPacket.SlotChange(
                        slot,
                        initialInventory[slot],
                        current));
            }
        }
        return changes;
    }

    @Override
    public void removed() {
        finishSession();
        runePreviewGeneration++;
        if (runePreviewTask != null) {
            runePreviewTask.cancel(true);
            runePreviewTask = null;
        }
        if (canvasTexture != null) {
            canvasTexture.close();
            canvasTexture = null;
        }
        closePreviewTexture();
        super.removed();
    }

    @Override
    public boolean isPauseScreen() {
        return false;
    }

    @FunctionalInterface
    private interface IconPainter {
        void paint(GuiGraphics graphics, int x, int y, int color);
    }

    /** A compact toolbar button that draws a painted icon instead of a label. */
    private static final class IconButton extends Button {
        private final IconPainter painter;

        private IconButton(int x, int y, int width, int height,
                           Component label, IconPainter painter, OnPress onPress) {
            super(x, y, width, height, label, onPress,
                    DEFAULT_NARRATION);
            this.painter = painter;
            setTooltip(Tooltip.create(label));
        }

        @Override
        protected void renderWidget(GuiGraphics graphics, int mouseX, int mouseY,
                                    float partialTick) {
            super.renderWidget(graphics, mouseX, mouseY, partialTick);
            int iconX = getX() + (getWidth() - ICON_SIZE) / 2;
            int iconY = getY() + (getHeight() - ICON_SIZE) / 2;
            painter.paint(graphics, iconX, iconY, active ? ICON_COLOR : ICON_DISABLED_COLOR);
        }

        @Override
        public void renderString(GuiGraphics graphics, Font font, int color) {
            // The icon replaces the text label.
        }
    }

    private static void paintRotateIcon(GuiGraphics graphics, int x, int y,
                                        boolean clockwise, int color) {
        int centerX = x + ICON_SIZE / 2;
        int centerY = y + ICON_SIZE / 2;
        double radius = 4.0;
        if (clockwise) {
            drawArc(graphics, centerX, centerY, radius, 300.0, 630.0, color);
            drawChevron(graphics, centerX + 1, centerY - (int) radius, true, color);
        } else {
            drawArc(graphics, centerX, centerY, radius, 240.0, -90.0, color);
            drawChevron(graphics, centerX - 1, centerY - (int) radius, false, color);
        }
    }

    private static void paintMirrorIcon(GuiGraphics graphics, int x, int y,
                                        boolean horizontal, int color) {
        int center = ICON_SIZE / 2;
        if (horizontal) {
            for (int offset = 0; offset < ICON_SIZE; offset += 3) {
                graphics.fill(x + center, y + offset, x + center + 1,
                        y + Math.min(ICON_SIZE, offset + 2), color);
            }
            paintHorizontalTriangle(graphics, x + 1, y + 3, 4, 6, false, color);
            paintHorizontalTriangle(graphics, x + ICON_SIZE - 5, y + 3, 4, 6, true, color);
        } else {
            for (int offset = 0; offset < ICON_SIZE; offset += 3) {
                graphics.fill(x + offset, y + center, x + Math.min(ICON_SIZE, offset + 2),
                        y + center + 1, color);
            }
            paintVerticalTriangle(graphics, x + 3, y + 1, 6, 4, false, color);
            paintVerticalTriangle(graphics, x + 3, y + ICON_SIZE - 5, 6, 4, true, color);
        }
    }

    private static void drawArc(GuiGraphics graphics, int centerX, int centerY,
                                double radius, double startDegrees, double endDegrees,
                                int color) {
        int steps = Math.max(16, (int) Math.round(Math.abs(endDegrees - startDegrees) / 6.0));
        for (int step = 0; step <= steps; step++) {
            double angle = Math.toRadians(startDegrees
                    + (endDegrees - startDegrees) * step / (double) steps);
            int x = centerX + (int) Math.round(Math.cos(angle) * radius);
            int y = centerY + (int) Math.round(Math.sin(angle) * radius);
            graphics.fill(x, y, x + 1, y + 1, color);
        }
    }

    private static void drawChevron(GuiGraphics graphics, int tipX, int tipY,
                                    boolean pointsRight, int color) {
        int direction = pointsRight ? 1 : -1;
        graphics.fill(tipX, tipY, tipX + 1, tipY + 1, color);
        graphics.fill(tipX - direction, tipY - 1, tipX - direction + 1, tipY, color);
        graphics.fill(tipX - direction, tipY + 1, tipX - direction + 1, tipY + 2, color);
        graphics.fill(tipX - direction * 2, tipY - 2, tipX - direction * 2 + 1, tipY - 1, color);
        graphics.fill(tipX - direction * 2, tipY + 2, tipX - direction * 2 + 1, tipY + 3, color);
    }

    private static void paintHorizontalTriangle(GuiGraphics graphics, int left, int top,
                                                int width, int height, boolean pointsRight,
                                                int color) {
        for (int row = 0; row < height; row++) {
            double normalized = (row + 0.5) / height;
            int extent = Math.max(1,
                    (int) Math.round((1.0 - Math.abs(normalized * 2.0 - 1.0)) * width));
            if (pointsRight) {
                graphics.fill(left, top + row, left + extent, top + row + 1, color);
            } else {
                graphics.fill(left + width - extent, top + row,
                        left + width, top + row + 1, color);
            }
        }
    }

    private static void paintVerticalTriangle(GuiGraphics graphics, int left, int top,
                                              int width, int height, boolean pointsDown,
                                              int color) {
        for (int column = 0; column < width; column++) {
            double normalized = (column + 0.5) / width;
            int extent = Math.max(1,
                    (int) Math.round((1.0 - Math.abs(normalized * 2.0 - 1.0)) * height));
            if (pointsDown) {
                graphics.fill(left + column, top, left + column + 1, top + extent, color);
            } else {
                graphics.fill(left + column, top + height - extent,
                        left + column + 1, top + height, color);
            }
        }
    }
}
