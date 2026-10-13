package com.astune.gyromancy.client.canvas;

import com.astune.gyromancy.api.canvas.StampCanvasMaterial;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.client.ui.ScreenUiLayout;
import com.astune.gyromancy.client.ui.UiKey;
import com.astune.gyromancy.client.ui.CanvasLayoutGeometry;
import com.astune.gyromancy.network.SubmitStampCarvingPacket;
import com.astune.gyromancy.ui.layout.UiLayout;
import com.astune.gyromancy.ui.layout.UiRect;
import net.minecraft.client.gui.GuiGraphics;
import net.minecraft.client.gui.components.Button;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.network.chat.Component;
import net.minecraft.world.InteractionHand;
import net.neoforged.neoforge.network.PacketDistributor;

import java.util.Arrays;
import java.util.List;

/**
 * Stamp-local carving editor.
 *
 * <p>This screen intentionally has no container menu, slots, hotbar, player
 * inventory snapshot, or inventory submission path. It reuses only the canvas
 * coordinate, history, zoom, and dynamic-texture helpers from painting mode.
 */
public final class StampCarvingScreen extends Screen {
    private static final UiLayout UI_LAYOUT = UiLayout.load("stamp_carving");
    private static final UiKey<Button> UNDO = UiKey.button("undo");
    private static final UiKey<Button> REDO = UiKey.button("redo");
    private static final UiKey<Button> CLEAR = UiKey.button("clear");
    private static final UiKey<Button> DONE = UiKey.button("done");
    private static final UiLayout.Element CANVAS_VIEWPORT = UI_LAYOUT.element("canvas.viewport");
    private static final UiLayout.Element TOOLBAR_LAYOUT = UI_LAYOUT.element("toolbar");
    private static final int MARGIN = UI_LAYOUT.intMetric("margin");
    private static final int SIDE_GAP = (int) Math.round(
            TOOLBAR_LAYOUT.x() - TOOLBAR_LAYOUT.width());
    private static final int SIDE_TOOLBAR_WIDTH = (int) Math.round(TOOLBAR_LAYOUT.width());
    private static final int BOTTOM_RESERVED_SPACE = UI_LAYOUT.designHeight()
            - (int) Math.round(CANVAS_VIEWPORT.y() + CANVAS_VIEWPORT.height());

    private final InteractionHand hand;
    private final int baseRevision;
    private final int physicalWidth;
    private final int physicalHeight;
    private final int initialScale;
    private final int[] initialColors;
    private final int[] initialEffects;
    private final StampCanvasMaterial material;
    private final CanvasEditHistory history = new CanvasEditHistory();
    private final CanvasViewState viewState = new CanvasViewState();

    private CanvasDynamicTexture carvingTexture;
    private int scale;
    private int[] colors;
    private int[] effects;
    private boolean changed;
    private boolean strokeActive;
    private int strokeButton = -1;
    private int lastStrokeX = -1;
    private int lastStrokeY = -1;
    private boolean panning;
    private boolean viewModifierHeld;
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
    private Button undoButton;
    private Button redoButton;
    private Button clearButton;
    private ScreenUiLayout ui;

    public StampCarvingScreen(InteractionHand hand,
                              int baseRevision,
                              CanvasDocument document,
                              StampCanvasMaterial material) {
        super(Component.translatable("screen.gyromancy.stamp_carving"));
        this.hand = hand;
        this.baseRevision = baseRevision;
        this.physicalWidth = document.physicalWidth();
        this.physicalHeight = document.physicalHeight();
        this.scale = document.resolutionScale();
        this.colors = document.colors();
        this.effects = document.strokeEffects();
        this.initialScale = scale;
        this.initialColors = colors.clone();
        this.initialEffects = effects.clone();
        this.material = material;
    }

    @Override
    protected void init() {
        ui = new ScreenUiLayout(this, "stamp_carving");
        layoutPanel();
        undoButton = addRenderableWidget(ui.addButton(UNDO, button -> undo()));
        redoButton = addRenderableWidget(ui.addButton(REDO, button -> redo()));
        clearButton = addRenderableWidget(ui.addButton(CLEAR, button -> clearCanvas()));
        addRenderableWidget(ui.addButton(DONE, button -> onClose()));
        updateActionButtons();
    }

    private void layoutPanel() {
        CanvasLayoutGeometry geometry = CanvasLayoutGeometry.resolve(UI_LAYOUT,
                width, height, physicalWidth, physicalHeight, false);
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
        ui.setFrame("canvas.viewport", geometry.viewport());
        ui.setFrame("toolbar", geometry.toolbar());
        viewState.clamp(fittedCanvasRect(), viewportRect());
    }

    @Override
    public void render(GuiGraphics graphics,
                       int mouseX,
                       int mouseY,
                       float partialTick) {
        super.render(graphics, mouseX, mouseY, partialTick);
    }

    @Override
    public void renderBackground(GuiGraphics graphics,
                                 int mouseX,
                                 int mouseY,
                                 float partialTick) {
        super.renderBackground(graphics, mouseX, mouseY, partialTick);
        renderCanvas(graphics);
        renderLabels(graphics);
    }

    private void renderLabels(GuiGraphics graphics) {
        int rasterWidth = CanvasDocument.PIXELS_PER_BLOCK * scale;
        int rasterHeight = CanvasDocument.PIXELS_PER_BLOCK * scale;
        UiRect titleBounds = ui.bounds("stamp.title");
        graphics.drawCenteredString(font, title,
                titleBounds.x() + titleBounds.width() / 2, titleBounds.y(), 0xFFFFFFFF);
        UiLayout.Element controlsTitleElement = UI_LAYOUT.element("stamp.controls_title");
        UiRect controlsTitleBounds = ui.bounds("stamp.controls_title");
        graphics.drawCenteredString(
                font,
                Component.translatable(controlsTitleElement.text()),
                controlsTitleBounds.x() + controlsTitleBounds.width() / 2,
                controlsTitleBounds.y(),
                0xFFBFBFBF);
        UiRect resolutionBounds = ui.bounds("canvas.resolution");
        graphics.drawString(font,
                Component.translatable("screen.gyromancy.canvas.resolution",
                        rasterWidth, rasterHeight, scale),
                resolutionBounds.x(),
                resolutionBounds.y(),
                0xFFE8E8E8);
        Component zoomLabel = Component.translatable(
                "screen.gyromancy.canvas.view_zoom",
                Math.round(viewState.zoom() * 100.0));
        UiRect zoomBounds = ui.bounds("canvas.zoom");
        graphics.drawString(font,
                zoomLabel,
                zoomBounds.right() - font.width(zoomLabel),
                zoomBounds.y(),
                0xFFBFBFBF);
    }

    private void renderCanvas(GuiGraphics graphics) {
        ensureCarvingTexture();
        CanvasViewState.DisplayRect display = displayRect();
        int canvasLeft = (int) Math.floor(display.x());
        int canvasTop = (int) Math.floor(display.y());
        int canvasRight = (int) Math.ceil(display.right());
        int canvasBottom = (int) Math.ceil(display.bottom());
        int canvasWidth = canvasRight - canvasLeft;
        int canvasHeight = canvasBottom - canvasTop;

        graphics.enableScissor(
                viewportX, viewportY,
                viewportX + viewportWidth, viewportY + viewportHeight);
        graphics.fill(canvasLeft - 2, canvasTop - 2,
                canvasRight + 2, canvasBottom + 2, 0xFF6E5432);
        carvingTexture.uploadIfDirty();
        graphics.blit(
                carvingTexture.location(),
                canvasLeft,
                canvasTop,
                canvasWidth,
                canvasHeight,
                0.0F,
                0.0F,
                carvingTexture.width(),
                carvingTexture.height(),
                carvingTexture.width(),
                carvingTexture.height());
        graphics.disableScissor();
    }

    @Override
    public boolean mouseClicked(double mouseX, double mouseY, int button) {
        if (button == 0 && isOverViewport(mouseX, mouseY)
                && isViewModifierActive()) {
            finishStroke();
            panning = true;
            return true;
        }
        if (isOverCanvas(mouseX, mouseY) && (button == 0 || button == 1)) {
            finishStroke();
            history.beginAction();
            strokeActive = true;
            strokeButton = button;
            paint(mouseX, mouseY, button);
            updateActionButtons();
            return true;
        }
        return super.mouseClicked(mouseX, mouseY, button);
    }

    @Override
    public boolean mouseDragged(double mouseX,
                                double mouseY,
                                int button,
                                double dragX,
                                double dragY) {
        if (panning && button == 0) {
            viewState.panBy(dragX, dragY, fittedCanvasRect(), viewportRect());
            return true;
        }
        if (strokeActive) {
            paint(mouseX, mouseY, button);
            return true;
        }
        return super.mouseDragged(mouseX, mouseY, button, dragX, dragY);
    }

    @Override
    public boolean mouseReleased(double mouseX, double mouseY, int button) {
        if (panning && button == 0) {
            panning = false;
            return true;
        }
        if (strokeActive && (button == 0 || button == 1)) {
            finishStroke();
            return true;
        }
        return super.mouseReleased(mouseX, mouseY, button);
    }

    @Override
    public boolean mouseScrolled(double mouseX,
                                 double mouseY,
                                 double scrollX,
                                 double scrollY) {
        if (isOverViewport(mouseX, mouseY) && isViewModifierActive()) {
            double scroll = scrollY != 0.0 ? scrollY : -scrollX;
            if (scroll != 0.0) {
                double anchorX = Math.max(
                        viewportX, Math.min(viewportX + viewportWidth, mouseX));
                double anchorY = Math.max(
                        viewportY, Math.min(viewportY + viewportHeight, mouseY));
                viewState.zoomAt(
                        scroll, anchorX, anchorY,
                        fittedCanvasRect(), viewportRect());
                return true;
            }
        }
        return super.mouseScrolled(mouseX, mouseY, scrollX, scrollY);
    }

    @Override
    public boolean keyPressed(int keyCode, int scanCode, int modifiers) {
        // Undo and redo take priority over the view modifier tracking below.
        if (CanvasEditorKeyMappings.matchesUndo(keyCode, scanCode)) {
            undo();
            return true;
        }
        if (CanvasEditorKeyMappings.matchesRedo(keyCode, scanCode)) {
            redo();
            return true;
        }
        if (CanvasEditorKeyMappings.matchesViewModifier(keyCode, scanCode)) {
            viewModifierHeld = true;
        }
        return super.keyPressed(keyCode, scanCode, modifiers);
    }

    @Override
    public boolean keyReleased(int keyCode, int scanCode, int modifiers) {
        if (CanvasEditorKeyMappings.matchesViewModifier(keyCode, scanCode)) {
            viewModifierHeld = false;
        }
        return super.keyReleased(keyCode, scanCode, modifiers);
    }

    private boolean paint(double mouseX, double mouseY, int button) {
        if (!strokeActive || button != strokeButton) return false;
        if (!isOverCanvas(mouseX, mouseY)) {
            resetStrokePosition();
            return false;
        }

        int rasterWidth = CanvasDocument.PIXELS_PER_BLOCK * scale;
        int rasterHeight = CanvasDocument.PIXELS_PER_BLOCK * scale;
        CanvasViewState.DisplayRect display = displayRect();
        int screenX = Math.min(rasterWidth - 1,
                Math.max(0, (int) ((mouseX - display.x())
                        * rasterWidth / display.width())));
        int x = CanvasEditorCoordinates.matrixColumnForScreenColumn(
                screenX, rasterWidth);
        int y = Math.min(rasterHeight - 1,
                Math.max(0, (int) ((mouseY - display.y())
                        * rasterHeight / display.height())));
        int startX = lastStrokeX < 0 ? x : lastStrokeX;
        int startY = lastStrokeY < 0 ? y : lastStrokeY;
        CanvasStrokeInterpolator.visitLine(
                startX, startY, x, y,
                (pixelX, pixelY) -> applyCarvingPixel(
                        pixelX, pixelY, rasterWidth, button));
        lastStrokeX = x;
        lastStrokeY = y;
        updateChanged();
        updateActionButtons();
        return true;
    }

    private void applyCarvingPixel(int x, int y, int rasterWidth, int button) {
        int index = y * rasterWidth + x;
        int nextColor = button == 0 ? material.markColor() : 0;
        int nextEffect = button == 0 ? material.markEffect() : 0;
        if (colors[index] == nextColor && effects[index] == nextEffect) return;

        history.recordChange(
                index, colors[index], effects[index], nextColor, nextEffect);
        colors[index] = nextColor;
        effects[index] = nextEffect;
        if (carvingTexture != null) {
            carvingTexture.setCanvasPixel(x, y, nextColor);
        }
    }

    private CanvasDocument currentDocument() {
        return new CanvasDocument(
                physicalWidth, physicalHeight, scale,
                colors, effects, List.of(), List.of());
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
        rebuildCarvingTexture();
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
        refreshCarvingTexture();
        updateChanged();
        updateActionButtons();
    }

    private void finishStroke() {
        if (!strokeActive) return;
        history.commitAction();
        strokeActive = false;
        strokeButton = -1;
        resetStrokePosition();
        updateActionButtons();
    }

    private void resetStrokePosition() {
        lastStrokeX = -1;
        lastStrokeY = -1;
    }

    private void updateChanged() {
        changed = scale != initialScale
                || !Arrays.equals(colors, initialColors)
                || !Arrays.equals(effects, initialEffects);
    }

    private void updateActionButtons() {
        if (undoButton != null) undoButton.active = history.canUndo();
        if (redoButton != null) redoButton.active = history.canRedo();
        if (clearButton != null) clearButton.active = hasCanvasContent();
    }

    private boolean hasCanvasContent() {
        for (int index = 0; index < colors.length; index++) {
            if (colors[index] != 0 || effects[index] != 0) return true;
        }
        return false;
    }

    private boolean isViewModifierActive() {
        return viewModifierHeld
                || CanvasEditorKeyMappings.isViewModifierDown()
                || (CanvasEditorKeyMappings.usesDefaultViewModifier() && hasControlDown());
    }

    private boolean isOverCanvas(double mouseX, double mouseY) {
        return isOverViewport(mouseX, mouseY)
                && displayRect().contains(mouseX, mouseY);
    }

    private boolean isOverViewport(double mouseX, double mouseY) {
        return mouseX >= viewportX && mouseX < viewportX + viewportWidth
                && mouseY >= viewportY && mouseY < viewportY + viewportHeight;
    }

    private void ensureCarvingTexture() {
        int size = CanvasDocument.PIXELS_PER_BLOCK * scale;
        if (carvingTexture == null
                || carvingTexture.width() != size
                || carvingTexture.height() != size) {
            rebuildCarvingTexture();
        }
    }

    private void refreshCarvingTexture() {
        if (carvingTexture != null) carvingTexture.replacePixels(colors);
    }

    private void rebuildCarvingTexture() {
        if (carvingTexture != null) carvingTexture.close();
        carvingTexture = CanvasDynamicTexture.createWithMaterial(
                "stamp/"
                        + (hand == InteractionHand.MAIN_HAND ? "main" : "off")
                        + "/" + baseRevision,
                scale,
                colors,
                false,
                material.texture());
    }

    private CanvasViewState.Rect fittedCanvasRect() {
        return new CanvasViewState.Rect(panelX, panelY, panelWidth, panelHeight);
    }

    private CanvasViewState.Rect viewportRect() {
        return new CanvasViewState.Rect(
                viewportX, viewportY, viewportWidth, viewportHeight);
    }

    private CanvasViewState.DisplayRect displayRect() {
        return viewState.displayRect(fittedCanvasRect());
    }

    @Override
    public void onClose() {
        finishSession();
        if (minecraft != null) minecraft.setScreen(null);
    }

    private void finishSession() {
        if (sessionSubmitted) return;
        sessionSubmitted = true;
        finishStroke();
        if (!changed || minecraft == null || minecraft.getConnection() == null) return;
        PacketDistributor.sendToServer(new SubmitStampCarvingPacket(
                hand, baseRevision, scale, colors, effects));
    }

    @Override
    public void removed() {
        finishSession();
        if (carvingTexture != null) {
            carvingTexture.close();
            carvingTexture = null;
        }
        super.removed();
    }

    @Override
    public boolean isPauseScreen() {
        return false;
    }
}
