package com.astune.gyromancy.client.ui;

import com.astune.gyromancy.ui.layout.UiLayout;
import com.astune.gyromancy.ui.layout.UiRect;

/**
 * Resolves the responsive canvas-screen regions using the legacy screen
 * placement rules and the values supplied by the screen's JSON layout.
 */
public record CanvasLayoutGeometry(
        UiRect viewport,
        UiRect canvas,
        UiRect toolbar,
        UiRect inventoryFrame,
        UiRect inventorySlotOrigin,
        UiRect inventoryToggle) {

    public static CanvasLayoutGeometry resolve(UiLayout layout,
                                               int screenWidth,
                                               int screenHeight,
                                               int contentWidth,
                                               int contentHeight,
                                               boolean inventoryExpanded) {
        int margin = layout.intMetric("margin");
        UiLayout.Element viewportDefinition = layout.element("canvas.viewport");
        UiLayout.Element toolbarDefinition = layout.element("toolbar");
        int toolbarWidth = (int) Math.round(toolbarDefinition.width());
        int toolbarHeight = (int) Math.round(toolbarDefinition.height());
        int sideGap = (int) Math.round(toolbarDefinition.x() - toolbarDefinition.width());
        UiRect inventoryFrame = null;
        UiRect inventorySlotOrigin = null;
        UiRect inventoryToggle = null;
        int inventoryY = screenHeight;
        int viewportX;
        int viewportY;
        int viewportWidth;
        int viewportHeight;

        if (layout.hasElement("inventory.frame")) {
            int inventoryWidth = (int) Math.round(layout.element("inventory.frame").width());
            int hotbarHeight = (int) Math.round(layout.element("inventory.frame").height());
            UiLayout.Element mainGrid = layout.element("inventory.main");
            int expandedHeight = mainGrid.rows() * mainGrid.stepY() + hotbarHeight;
            int resolvedInventoryHeight = inventoryExpanded ? expandedHeight : hotbarHeight;
            inventoryFrame = layout.bounds("inventory.frame", screenWidth, screenHeight,
                    inventoryWidth, resolvedInventoryHeight);
            inventoryY = inventoryFrame.y();
            int slotOriginY = inventoryY + (inventoryExpanded
                    ? resolvedInventoryHeight - hotbarHeight : 0);
            inventorySlotOrigin = new UiRect(inventoryFrame.x(), slotOriginY,
                    inventoryWidth, hotbarHeight);
            inventoryToggle = layout.bounds("inventory.toggle", inventoryFrame);

            int widthLimit = Math.max(1,
                    screenWidth - margin * 2 - toolbarWidth - sideGap);
            int preferredWidth = (int) Math.round(screenWidth
                    * viewportDefinition.width() / layout.designWidth());
            viewportWidth = Math.max(1, Math.min(preferredWidth, widthLimit));
            viewportY = layout.bounds("canvas.viewport", screenWidth, screenHeight,
                    1, 1).y();
            int heightLimit = inventoryY - viewportY - layout.intMetric("bottomLabelSpace");
            int preferredHeight = (int) Math.round(viewportDefinition.height()
                    + screenHeight - layout.designHeight());
            viewportHeight = Math.max(1, Math.min(preferredHeight, heightLimit));
            int contentLayoutWidth = viewportWidth + sideGap + toolbarWidth;
            UiRect preferredViewport = layout.bounds("canvas.viewport", screenWidth,
                    screenHeight, viewportWidth, viewportHeight);
            int minimumX = margin;
            int maximumX = Math.max(minimumX,
                    screenWidth - margin - contentLayoutWidth);
            viewportX = clamp(preferredViewport.x(), minimumX, maximumX);
        } else {
            int drawingRight = Math.max(margin + 1,
                    screenWidth - margin - toolbarWidth - sideGap);
            int maximumWidth = Math.max(1, drawingRight - margin);
            int preferredWidth = (int) Math.round(viewportDefinition.width()
                    + screenWidth - layout.designWidth());
            viewportWidth = Math.max(1, Math.min(maximumWidth, preferredWidth));
            viewportY = layout.bounds("canvas.viewport", screenWidth, screenHeight,
                    1, 1).y();
            int bottomReserved = layout.designHeight()
                    - (int) Math.round(viewportDefinition.y() + viewportDefinition.height());
            int maximumHeight = screenHeight - viewportY - bottomReserved;
            int preferredHeight = (int) Math.round(viewportDefinition.height()
                    + screenHeight - layout.designHeight());
            viewportHeight = Math.max(1, Math.min(maximumHeight, preferredHeight));
            int contentLayoutWidth = viewportWidth + sideGap + toolbarWidth;
            UiRect preferredViewport = layout.bounds("canvas.viewport", screenWidth,
                    screenHeight, viewportWidth, viewportHeight);
            int minimumX = margin;
            int maximumX = Math.max(minimumX,
                    screenWidth - margin - contentLayoutWidth);
            viewportX = clamp(preferredViewport.x(), minimumX, maximumX);
        }

        UiRect viewport = new UiRect(viewportX, viewportY, viewportWidth, viewportHeight);
        double aspect = contentWidth > 0 && contentHeight > 0
                ? (double) contentWidth / contentHeight : 1.0;
        int canvasWidth = viewportWidth;
        int canvasHeight = Math.max(1, (int) Math.round(canvasWidth / aspect));
        if (canvasHeight > viewportHeight) {
            canvasHeight = viewportHeight;
            canvasWidth = Math.max(1, (int) Math.round(canvasHeight * aspect));
        }
        UiRect canvas = new UiRect(viewportX + (viewportWidth - canvasWidth) / 2,
                viewportY + (viewportHeight - canvasHeight) / 2,
                canvasWidth, canvasHeight);

        UiRect preferredToolbar = layout.bounds("toolbar", viewport);
        int toolbarY;
        if (inventoryFrame != null) {
            int bottomInset = (int) Math.round(
                    layout.metrics().getOrDefault("toolbarBottomInset", 0.0));
            toolbarY = clamp(canvas.y(), viewportY,
                    inventoryY - toolbarHeight + bottomInset);
        } else {
            toolbarY = clamp(canvas.y(), viewportY,
                    screenHeight - margin - toolbarHeight);
        }
        UiRect toolbar = new UiRect(preferredToolbar.x(), toolbarY,
                preferredToolbar.width(), preferredToolbar.height());
        return new CanvasLayoutGeometry(viewport, canvas, toolbar,
                inventoryFrame, inventorySlotOrigin, inventoryToggle);
    }

    private static int clamp(int value, int minimum, int maximum) {
        return Math.max(minimum, Math.min(value, maximum));
    }
}
