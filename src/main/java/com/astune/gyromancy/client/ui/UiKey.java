package com.astune.gyromancy.client.ui;

import net.minecraft.client.gui.components.Button;

import java.util.Objects;

/** Stable, typed identifier for a widget declared by a screen layout. */
public record UiKey<T>(String id, Class<T> widgetType, String elementType) {
    public UiKey {
        if (id == null || id.isBlank()) throw new IllegalArgumentException("UI key id is empty");
        Objects.requireNonNull(widgetType, "widgetType");
        Objects.requireNonNull(elementType, "elementType");
    }

    public static UiKey<Button> button(String id) {
        return new UiKey<>(id, Button.class, "button");
    }
}
