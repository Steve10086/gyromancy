package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArgument;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArguments;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.symbol.SecretTextSymbol;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.List;
import java.util.Optional;

/**
 * Op-compatible provider of one optional position-and-direction value.
 * Concrete position semantics are supplied by subclasses.
 */
public abstract class PositionOp implements CompiledOp {
    public static final ResourceLocation RUNTIME_ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "position_runtime");

    private final ResourceLocation id;
    private final PositionedGlyph boundary;
    private final List<OpInput> rawInputs;
    private final int color;

    protected PositionOp(ResourceLocation id, PositionedGlyph boundary,
                         List<OpInput> inputs, int color) {
        this.id = id;
        this.boundary = boundary;
        this.rawInputs = List.copyOf(inputs);
        this.color = color;
    }

    /** Returns this provider's current world-space result, if it has one. */
    public final Optional<PositionValue> provide(PositionContext context) {
        return providePosition(context);
    }

    protected abstract Optional<PositionValue> providePosition(PositionContext context);

    /**
     * Creates the concrete per-effect instances used at runtime. Compiled
     * providers are templates; stateful providers expand into independent
     * instances only when their effect activates.
     */
    public List<PositionOp> instantiate(PositionContext activationContext) {
        return List.of(this);
    }

    /**
     * Whether this operator explicitly authors a direction contribution.
     * Outer direction operators add their own direction vector onto inner
     * direction-contributing operators while overriding non-directional
     * position sources.
     */
    public boolean contributesDirection() {
        return false;
    }

    /**
     * Non-consuming peek at an instantiated position's initial world coordinate,
     * used by spatial filters such as {@link PositionSubtractOp}.
     */
    public Optional<Vec3> initialPosition(PositionContext context) {
        return Optional.empty();
    }

    /**
     * Whether {@code point} lies inside this position operator's spatial region
     * when shifted by {@code extraOffset}. Used by {@link PositionSubtractOp}.
     */
    public boolean containsPoint(Vec3 point, PositionContext context, Vec3 extraOffset) {
        return false;
    }

    @Override
    public final ResourceLocation id() {
        return id;
    }

    @Override
    public final PositionedGlyph boundary() {
        return boundary;
    }

    /** Authored inputs retained by this position operation. */
    protected final List<OpInput> rawInputs() {
        return rawInputs;
    }

    /** Nested position providers exposed as executable children in the Op tree. */
    protected List<PositionOp> composedPositions() {
        return List.of();
    }

    @Override
    public final List<OpInput> inputs() {
        List<PositionOp> composed = composedPositions();
        if (composed.isEmpty()) return rawInputs;

        List<OpInput> combined = new ArrayList<>(rawInputs.size() + composed.size());
        combined.addAll(rawInputs);
        for (PositionOp position : composed) {
            boolean present = combined.stream()
                    .filter(OpInput.Op.class::isInstance)
                    .map(OpInput.Op.class::cast)
                    .anyMatch(input -> input.operator() == position);
            if (!present) combined.add(new OpInput.Op(position));
        }
        return List.copyOf(combined);
    }

    @Override
    public final int color() {
        return color;
    }

    /** Resolves optional secret-text weight multiplier using the same bitmask encoding as VectorOp. */
    static double secretScale(OpFactoryArguments arguments) {
        int mask = 0;
        for (OpFactoryArgument argument : arguments.all("scale")) {
            if (!(argument.originalInput() instanceof OpInput.Rune rune)) continue;
            SecretTextSymbol secret = SecretTextSymbol.fromId(rune.glyph().symbolId());
            if (secret == null) continue;
            mask |= 1 << secret.type().ordinal();
        }
        if (mask == 0) return 1.0;
        int size = mask >> 1;
        if (size == 0) return 1.0;
        return (mask & 1) != 0 ? 1.0 / size : size;
    }
}
