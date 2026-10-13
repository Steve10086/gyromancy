package com.astune.gyromancy.client.ui;

import com.astune.gyromancy.ui.layout.UiLayout;
import com.astune.gyromancy.ui.layout.UiRect;
import net.minecraft.client.gui.components.AbstractWidget;
import net.minecraft.client.gui.components.Button;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.network.chat.Component;

import java.util.Objects;
import java.util.Map;
import java.util.HashSet;
import java.util.Set;

/** Screen-local widget factory and key registry backed by a {@link UiLayout}. */
public final class ScreenUiLayout {
    private final Screen screen;
    private final UiLayout layout;
    private final int coordinateWidth;
    private final int coordinateHeight;
    private final UiKeyRegistry widgets;
    private final Map<String, UiRect> dynamicFrames = new java.util.HashMap<>();

    public ScreenUiLayout(Screen screen, String layoutId) {
        this(screen, layoutId, -1, -1);
    }

    public ScreenUiLayout(Screen screen, String layoutId,
                          int coordinateWidth, int coordinateHeight) {
        this.screen = Objects.requireNonNull(screen, "screen");
        this.layout = UiLayout.load(layoutId);
        this.widgets = new UiKeyRegistry(layout);
        this.coordinateWidth = coordinateWidth;
        this.coordinateHeight = coordinateHeight;
    }

    public UiLayout definition() {
        return layout;
    }

    public void setFrame(String id, UiRect bounds) {
        dynamicFrames.put(id, Objects.requireNonNull(bounds, "bounds"));
    }

    public UiRect bounds(String elementId) {
        return bounds(elementId, new HashSet<>());
    }

    private UiRect bounds(String elementId, Set<String> resolving) {
        UiRect runtimeFrame = dynamicFrames.get(elementId);
        if (runtimeFrame != null) return runtimeFrame;
        if (!resolving.add(elementId)) {
            throw new IllegalStateException("UI layout '" + layout.id()
                    + "' contains a parent cycle at element '" + elementId + "'");
        }
        UiLayout.Element element = layout.element(elementId);
        UiRect result;
        if (element.parent() != null) {
            UiRect parent = dynamicFrames.get(element.parent());
            if (parent == null) parent = bounds(element.parent(), resolving);
            result = layout.bounds(elementId, parent);
        } else {
            int width = coordinateWidth > 0 ? coordinateWidth : screen.width;
            int height = coordinateHeight > 0 ? coordinateHeight : screen.height;
            result = layout.bounds(elementId, width, height);
        }
        resolving.remove(elementId);
        return result;
    }

    public <T extends AbstractWidget> T addButton(UiKey<T> key, Button.OnPress onPress) {
        UiLayout.Element element = layout.element(key.id());
        widgets.validateElement(key);
        UiRect rect = bounds(key.id());
        Component message = element.text() == null || element.text().isBlank()
                ? Component.empty() : element.text().startsWith("literal:")
                ? Component.literal(element.text().substring("literal:".length()))
                : Component.translatable(element.text());
        Button button = Button.builder(message, onPress)
                .bounds(rect.x(), rect.y(), rect.width(), rect.height()).build();
        return register(key, key.widgetType().cast(button));
    }

    public <T extends AbstractWidget> T register(UiKey<T> key, T widget) {
        return widgets.register(key, widget);
    }

    public <T extends AbstractWidget> T require(UiKey<T> key) {
        return widgets.require(key);
    }
}
