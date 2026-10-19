package com.astune.gyromancy.array.spell;

import com.mojang.serialization.Codec;
import net.minecraft.util.StringRepresentable;
import org.jetbrains.annotations.NotNull;

/**
 * Screen-space orientation of a configured rune inside its circle.
 *
 * <p>Directions use the glyph front convention shared with recognition:
 * (frontX, frontY) is expressed in canvas coordinates where +X points right
 * and +Y points down, so {@code UP} is (0, -1).
 */
public enum SpellSymbolOrientation implements StringRepresentable {
    UP("up", 0.0, -1.0, 0),
    RIGHT("right", 1.0, 0.0, 90),
    DOWN("down", 0.0, 1.0, 180),
    LEFT("left", -1.0, 0.0, 270);

    public static final Codec<SpellSymbolOrientation> CODEC =
            StringRepresentable.fromEnum(SpellSymbolOrientation::values);

    private final String name;
    private final double frontX;
    private final double frontY;
    private final int rotationDegrees;

    SpellSymbolOrientation(String name, double frontX, double frontY, int rotationDegrees) {
        this.name = name;
        this.frontX = frontX;
        this.frontY = frontY;
        this.rotationDegrees = rotationDegrees;
    }

    public double frontX() {
        return frontX;
    }

    public double frontY() {
        return frontY;
    }

    /** Clockwise rotation applied to the canonical template image. */
    public int rotationDegrees() {
        return rotationDegrees;
    }

    public SpellSymbolOrientation next() {
        return values()[(ordinal() + 1) % values().length];
    }

    @Override
    public @NotNull String getSerializedName() {
        return name;
    }
}
