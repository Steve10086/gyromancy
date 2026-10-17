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
 * Op-compatible provider of zero or more position-and-direction values.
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

    /**
     * Stable per-activation pose slots. Slot identity and count stay fixed
     * while {@link #pose(int, PositionContext)} returns the current pose of
     * that slot on every evaluation.
     */
    public interface PoseSampler {
        /** Number of slots; fixed for the lifetime of this sampler. */
        int slotCount();

        /** Current pose for one slot; empty when that slot is temporarily invalid. */
        Optional<PositionValue> pose(int slot, PositionContext context);
    }

    /**
     * Opens a stable sampler for one activation. The default implementation
     * freezes {@link #provide(PositionContext)} into per-slot constants, so
     * every provider stays usable without overriding this method.
     */
    public PoseSampler openSampler(PositionContext initialContext) {
        List<PositionValue> snapshot = provide(initialContext);
        return new PoseSampler() {
            @Override
            public int slotCount() {
                return snapshot.size();
            }

            @Override
            public Optional<PositionValue> pose(int slot, PositionContext context) {
                if (slot < 0 || slot >= snapshot.size()) return Optional.empty();
                return Optional.of(snapshot.get(slot));
            }
        };
    }

    /** Returns an immutable snapshot of this provider's results. */
    public final List<PositionValue> provide(PositionContext context) {
        return List.copyOf(providePositions(context));
    }

    protected abstract List<PositionValue> providePositions(PositionContext context);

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
