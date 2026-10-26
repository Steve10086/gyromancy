package com.astune.gyromancy.array.spell;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.symbol.CircleOuterSymbol;
import com.mojang.serialization.Codec;
import com.mojang.serialization.MapCodec;
import com.mojang.serialization.codecs.RecordCodecBuilder;
import net.minecraft.resources.ResourceLocation;

import java.util.List;

/**
 * One node of the user-configured spell array tree.
 *
 * <p>A {@link Rune} is a leaf symbol with a size and orientation; a
 * {@link Group} is a nested sub-circle that may contain further nodes.
 */
public sealed interface SpellArrayNodeSpec {

    Codec<SpellArrayNodeSpec> CODEC = Codec.lazyInitialized(SpellArrayNodeSpec::dispatchCodec);

    private static Codec<SpellArrayNodeSpec> dispatchCodec() {
        return Codec.STRING.dispatch("type",
                spec -> spec instanceof Group ? Group.TYPE : Rune.TYPE,
                type -> {
                    if (Group.TYPE.equals(type)) return Group.MAP_CODEC;
                    return Rune.MAP_CODEC;
                });
    }

    boolean isGroup();

    default List<SpellArrayNodeSpec> children() {
        return List.of();
    }

    /** A configured rune: symbol, physical size in blocks, and screen orientation. */
    record Rune(ResourceLocation symbolId, double size, SpellSymbolOrientation orientation)
            implements SpellArrayNodeSpec {
        public static final String TYPE = "rune";
        public static final double MIN_SIZE = 0.25;
        public static final double MAX_SIZE = 8.0;
        public static final double SIZE_STEP = 0.25;
        public static final double DEFAULT_SIZE = 1.0;

        public static final MapCodec<Rune> MAP_CODEC = RecordCodecBuilder.mapCodec(instance ->
                instance.group(
                        ResourceLocation.CODEC.fieldOf("symbol").forGetter(Rune::symbolId),
                        Codec.DOUBLE.optionalFieldOf("size", DEFAULT_SIZE)
                                .forGetter(Rune::size),
                        SpellSymbolOrientation.CODEC.optionalFieldOf(
                                        "orientation", SpellSymbolOrientation.UP)
                                .forGetter(Rune::orientation))
                        .apply(instance, Rune::new));

        public static final Codec<Rune> CODEC = MAP_CODEC.codec();

        public Rune {
            symbolId = symbolId == null
                    ? ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "star")
                    : symbolId;
            size = Math.clamp(size, MIN_SIZE, MAX_SIZE);
            orientation = orientation == null ? SpellSymbolOrientation.UP : orientation;
        }

        public Rune withSize(double newSize) {
            return new Rune(symbolId, newSize, orientation);
        }

        public Rune withOrientation(SpellSymbolOrientation next) {
            return new Rune(symbolId, size, next);
        }

        @Override
        public boolean isGroup() {
            return false;
        }
    }

    /**
     * A configured sub-circle containing its own ordered node list.
     *
     * <p>{@code size} is the sub-circle diameter in blocks; {@link #AUTO_SIZE}
     * keeps the layout-derived radius. Explicit sizes are requests: the parent
     * fit still shrinks them so containment invariants hold.
     */
    record Group(List<SpellArrayNodeSpec> children, double size,
                 ResourceLocation circleSymbolId) implements SpellArrayNodeSpec {
        public static final String TYPE = "group";
        public static final double MIN_SIZE = 0.5;
        public static final double MAX_SIZE = 8.0;
        public static final double SIZE_STEP = 0.25;
        /** Zero keeps the layout-derived radius. */
        public static final double AUTO_SIZE = 0.0;

        public static final MapCodec<Group> MAP_CODEC = RecordCodecBuilder.mapCodec(instance ->
                instance.group(
                        SpellArrayNodeSpec.CODEC.listOf()
                                .optionalFieldOf("children", List.of())
                                .forGetter(Group::children),
                        Codec.DOUBLE.optionalFieldOf("size", AUTO_SIZE)
                                .forGetter(Group::size),
                        ResourceLocation.CODEC.optionalFieldOf(
                                        "circle", CircleOuterSymbol.INSTANCE.id())
                                .forGetter(Group::circleSymbolId))
                        .apply(instance, Group::new));

        public static final Codec<Group> CODEC = MAP_CODEC.codec();

        /** Convenience constructor for a sub-circle with a derived size. */
        public Group(List<SpellArrayNodeSpec> children) {
            this(children, AUTO_SIZE);
        }

        public Group(List<SpellArrayNodeSpec> children, double size) {
            this(children, size, CircleOuterSymbol.INSTANCE.id());
        }

        public Group {
            children = children == null ? List.of() : List.copyOf(children);
            size = !Double.isFinite(size) || size <= 0.0
                    ? AUTO_SIZE : Math.clamp(size, MIN_SIZE, MAX_SIZE);
            circleSymbolId = circleSymbolId == null
                    ? CircleOuterSymbol.INSTANCE.id() : circleSymbolId;
        }

        public boolean hasExplicitSize() {
            return size > 0.0;
        }

        /** Explicit radius in blocks, or {@code 0} when the size is derived. */
        public double explicitRadius() {
            return size > 0.0 ? size * 0.5 : 0.0;
        }

        public Group withSize(double newSize) {
            return new Group(children, newSize, circleSymbolId);
        }

        public Group withChildren(List<SpellArrayNodeSpec> newChildren) {
            return new Group(newChildren, size, circleSymbolId);
        }

        public Group withCircleSymbol(ResourceLocation newCircleSymbolId) {
            return new Group(children, size, newCircleSymbolId);
        }

        @Override
        public boolean isGroup() {
            return true;
        }
    }
}
