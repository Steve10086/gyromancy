package com.astune.gyromancy.ui.layout;

/** Immutable rectangle in Minecraft's logical GUI coordinate space. */
public record UiRect(int x, int y, int width, int height) {
    public int right() {
        return x + width;
    }

    public int bottom() {
        return y + height;
    }
}
