package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.compile.operator.CompiledOp;
import net.minecraft.resources.ResourceLocation;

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
}
