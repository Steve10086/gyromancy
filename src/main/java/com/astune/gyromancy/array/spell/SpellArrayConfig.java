package com.astune.gyromancy.array.spell;

import com.mojang.serialization.Codec;
import com.mojang.serialization.codecs.RecordCodecBuilder;
import io.netty.buffer.ByteBuf;
import net.minecraft.network.codec.ByteBufCodecs;
import net.minecraft.network.codec.StreamCodec;

import java.util.List;

/**
 * Item-persisted spell array structure: one root circle plus an ordered tree
 * of runes and nested sub-circles.
 *
 * <p>The physical size of the root circle is user-configured; nested circle
 * radii are derived by {@link SpellArrayLayout} so the configured tree maps
 * onto correctly nested canvas glyph geometry.
 */
public record SpellArrayConfig(double rootSize, List<SpellArrayNodeSpec> children) {
    public static final double MIN_ROOT_SIZE = 1.0;
    public static final double MAX_ROOT_SIZE = 16.0;
    public static final double ROOT_SIZE_STEP = 0.5;
    public static final double DEFAULT_ROOT_SIZE = 4.0;

    public static final Codec<SpellArrayConfig> CODEC = RecordCodecBuilder.create(instance ->
            instance.group(
                    Codec.DOUBLE.optionalFieldOf("root_size", DEFAULT_ROOT_SIZE)
                            .forGetter(SpellArrayConfig::rootSize),
                    SpellArrayNodeSpec.CODEC.listOf()
                            .optionalFieldOf("children", List.of())
                            .forGetter(SpellArrayConfig::children))
                    .apply(instance, SpellArrayConfig::new));

    public static final StreamCodec<ByteBuf, SpellArrayConfig> STREAM_CODEC =
            ByteBufCodecs.fromCodec(CODEC);

    public static final SpellArrayConfig EMPTY =
            new SpellArrayConfig(DEFAULT_ROOT_SIZE, List.of());

    public SpellArrayConfig {
        rootSize = Math.clamp(rootSize, MIN_ROOT_SIZE, MAX_ROOT_SIZE);
        children = children == null ? List.of() : List.copyOf(children);
    }

    public boolean isEmpty() {
        return children.isEmpty();
    }

    public int nodeCount() {
        return countNodes(children);
    }

    public int runeCount() {
        return countRunes(children);
    }

    private static int countNodes(List<SpellArrayNodeSpec> nodes) {
        int total = 0;
        for (SpellArrayNodeSpec node : nodes) {
            total++;
            if (node instanceof SpellArrayNodeSpec.Group group) {
                total += countNodes(group.children());
            }
        }
        return total;
    }

    private static int countRunes(List<SpellArrayNodeSpec> nodes) {
        int total = 0;
        for (SpellArrayNodeSpec node : nodes) {
            if (node instanceof SpellArrayNodeSpec.Group group) {
                total += countRunes(group.children());
            } else {
                total++;
            }
        }
        return total;
    }
}
