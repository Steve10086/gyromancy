package com.astune.gyromancy.canvas;

/**
 * Selects the client texture/material used to draw a canvas surface.
 *
 * <p>Source canvases use the opaque paper composite. Free projection
 * surfaces use the transparent stroke overlay; the wand projection may opt
 * into the stroke-only alpha mask used for debugging array material.</p>
 */
public enum CanvasTextureMode {
    /** Opaque canvas paper plus strokes. */
    SOURCE(false, false),
    /** Transparent stroke overlay for a projection surface. */
    OVERLAY(true, false),
    /** Stroke-only alpha mask for a projection surface. */
    ALPHA_MASK(true, true);

    private final boolean transparent;
    private final boolean alphaMask;

    CanvasTextureMode(boolean transparent, boolean alphaMask) {
        this.transparent = transparent;
        this.alphaMask = alphaMask;
    }

    public boolean transparent() {
        return transparent;
    }

    public boolean alphaMask() {
        return alphaMask;
    }
}
