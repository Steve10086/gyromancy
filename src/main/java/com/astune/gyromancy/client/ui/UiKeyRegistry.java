package com.astune.gyromancy.client.ui;

import com.astune.gyromancy.ui.layout.UiLayout;

import java.util.HashMap;
import java.util.Map;
import java.util.Objects;

/** Validates layout-backed keys and resolves registered values by stable ID. */
public final class UiKeyRegistry {
    private final UiLayout layout;
    private final Map<String, Object> values = new HashMap<>();

    public UiKeyRegistry(UiLayout layout) {
        this.layout = Objects.requireNonNull(layout, "layout");
    }

    public <T> T register(UiKey<T> key, T value) {
        validateElement(key);
        if (value == null || !key.widgetType().isInstance(value)) {
            String actual = value == null ? "null" : value.getClass().getSimpleName();
            throw new IllegalStateException("UI layout '" + layout.id() + "' key '"
                    + key.id() + "' expected " + key.widgetType().getSimpleName()
                    + " but got " + actual);
        }
        if (values.putIfAbsent(key.id(), value) != null) {
            throw new IllegalStateException("UI layout '" + layout.id()
                    + "' registered widget key '" + key.id() + "' more than once");
        }
        return key.widgetType().cast(value);
    }

    public <T> T require(UiKey<T> key) {
        validateElement(key);
        Object value = values.get(key.id());
        if (value == null) {
            throw new IllegalStateException("UI layout '" + layout.id()
                    + "' has no registered widget for key '" + key.id() + "'");
        }
        if (!key.widgetType().isInstance(value)) {
            throw new IllegalStateException("UI layout '" + layout.id() + "' key '"
                    + key.id() + "' expected " + key.widgetType().getSimpleName()
                    + " but got " + value.getClass().getSimpleName());
        }
        return key.widgetType().cast(value);
    }

    public void validateElement(UiKey<?> key) {
        Objects.requireNonNull(key, "key");
        UiLayout.Element element = layout.element(key.id());
        if (!key.elementType().equals(element.type())) {
            throw new IllegalStateException("UI layout '" + layout.id() + "' element '"
                    + key.id() + "' is type '" + element.type() + "', expected '"
                    + key.elementType() + "'");
        }
    }
}
