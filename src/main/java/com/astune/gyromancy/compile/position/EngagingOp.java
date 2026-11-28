package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.CompileDiagnostic;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.opfactory.FactoryOpDefinition;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArgument;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArguments;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.symbol.SymbolCatalog;
import com.mojang.serialization.Codec;
import com.mojang.serialization.codecs.RecordCodecBuilder;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.List;
import java.util.Optional;

/**
 * Wraps one inner position and replaces its direction with the source array's
 * current facing.
 *
 * <p>Activation creates one wrapper per inner position instance. The wrapper
 * forwards the inner world position on its first evaluation, then keeps the
 * owner's current world position from {@link PositionContext#ownerPosition()}
 * while continuing to update direction.</p>
 */
public final class EngagingOp extends PositionOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "engaging");
    private static final ResourceLocation ENGAGING_SYMBOL =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "engaging");

    public static final OpDefinition DEFINITION = FactoryOpDefinition.create(ID,
            (context, boundary, matchedInputs, inputs, arguments) -> {
                List<OpInput.Op> positions = new ArrayList<>();
                for (OpFactoryArgument argument : arguments.all("positions")) {
                    if (!(argument.compiled() instanceof PositionOp position)) {
                        return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                                "invalid_engaging_position",
                                "Factory position parameter did not compile as a PositionOp")));
                    }
                    positions.add(new OpInput.Op(position, argument.sourceGroup()));
                }
                if (positions.isEmpty()) {
                    return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                            "missing_engaging_source",
                            "Engaging requires at least one nested position group")));
                }

                List<OpInput> resolved = new ArrayList<>();
                for (OpInput input : inputs) {
                    if (input instanceof OpInput.Rune rune) {
                        if ("engaging".equals(rune.symbolName())) continue;
                        resolved.add(input);
                    }
                }
                resolved.addAll(positions);
                List<PositionOp> innerPositions = positions.stream()
                        .map(input -> (PositionOp) input.operator())
                        .toList();
                List<Integer> positionIndices = indicesOf(resolved, positions);
                return new CompileResult.Success<>(new EngagingOp(
                        boundary, matchedInputs, resolved,
                        arguments.has("revert"), PositionOp.secretScale(arguments), innerPositions, positionIndices, null));
            });

    private static List<Integer> indicesOf(List<OpInput> inputs, List<OpInput.Op> targets) {
        List<Integer> indices = new ArrayList<>();
        for (OpInput target : targets) {
            int index = -1;
            for (int i = 0; i < inputs.size(); i++) {
                if (inputs.get(i) == target) {
                    index = i;
                    break;
                }
            }
            indices.add(index);
        }
        return List.copyOf(indices);
    }

    private final List<OpInput> matchedInputs;
    private final boolean reverted;
    private final double weight;
    private final List<PositionOp> positions;
    private final List<Integer> positionIndices;
    private final PositionOp inner;

    private EngagingOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                       List<OpInput> inputs, boolean reverted, double weight,
                       List<PositionOp> positions, List<Integer> positionIndices,
                       PositionOp inner) {
        super(ID, boundary, inputs, SymbolCatalog.glyphColorFor(ENGAGING_SYMBOL));
        this.matchedInputs = List.copyOf(matchedInputs);
        this.reverted = reverted;
        this.weight = weight;
        this.positions = List.copyOf(positions);
        this.positionIndices = List.copyOf(positionIndices);
        this.inner = inner;
    }

    public static final Codec<EngagingOp> CODEC = RecordCodecBuilder.create(instance -> instance.group(
            PositionOpSerialization.CODEC.fieldOf("position")
                    .forGetter(op -> PositionOpSerialization.encode(op.inner)
                            .orElseThrow(() -> new IllegalStateException(
                                    "EngagingOp has no serializable inner position"))),
            Codec.BOOL.optionalFieldOf("reverted", false).forGetter(op -> op.reverted),
            Codec.DOUBLE.optionalFieldOf("weight", 1.0).forGetter(op -> op.weight)
    ).apply(instance, (serialized, reverted, weight) -> new EngagingOp(
            null, List.of(), List.of(), reverted, weight, List.of(), List.of(),
            PositionOpSerialization.decode(serialized))));

    /**
     * Expands each nested position into an independent wrapper instance. A
     * wrapper only owns direction; the inner position owns its fixed world
     * position and reports it once at activation.
     */
    @Override
    public List<PositionOp> instantiate(PositionContext activationContext) {
        if (inner != null) return List.of(this);
        List<PositionOp> instances = new ArrayList<>();
        for (PositionOp position : positions) {
            for (PositionOp nested : position.instantiate(activationContext)) {
                List<OpInput> wrapped = List.of(new OpInput.Op(nested));
                instances.add(new EngagingOp(boundary(), matchedInputs, wrapped,
                        reverted, weight, List.of(nested), List.of(0), nested));
            }
        }
        return List.copyOf(instances);
    }

    @Override
    public boolean contributesDirection() {
        return true;
    }

    @Override
    public Optional<Vec3> initialPosition(PositionContext context) {
        return inner == null ? Optional.empty() : inner.initialPosition(context);
    }

    @Override
    public boolean containsPoint(Vec3 point, PositionContext context, Vec3 extraOffset) {
        if (inner != null) return inner.containsPoint(point, context, extraOffset);
        for (PositionOp position : positions) {
            if (position.containsPoint(point, context, extraOffset)) return true;
        }
        return false;
    }

    @Override
    protected Optional<PositionValue> providePosition(PositionContext context) {
        if (inner == null) return Optional.empty();
        PositionContext effective = context == null ? PositionContext.EMPTY : context;
        Vec3 delta = direction(effective);
        Optional<PositionValue> innerValue = inner.provide(effective);
        if (innerValue.isPresent()) {
            PositionValue value = innerValue.get();
            Vec3 combined = inner.contributesDirection()
                    ? value.direction().add(delta) : delta;
            return Optional.of(new PositionValue(value.position(), combined));
        }
        return Optional.of(new PositionValue(effective.ownerPosition(), delta));
    }

    private Vec3 direction(PositionContext context) {
        Vec3 facing = unit(reference(context).frame().normal());
        if (facing.lengthSqr() < 1.0E-8) facing = unit(context.facing());
        if (facing.lengthSqr() < 1.0E-8) facing = new Vec3(0.0, 0.0, 1.0);
        Vec3 scaled = facing.scale(weight);
        return reverted ? scaled.scale(-1.0) : scaled;
    }

    @Override
    public EngagingOp copyWithInputs(List<OpInput> inputs) {
        List<PositionOp> resolved = new ArrayList<>(positionIndices.size());
        for (int index : positionIndices) {
            if (index < 0 || index >= inputs.size()
                    || !(inputs.get(index) instanceof OpInput.Op op)
                    || !(op.operator() instanceof PositionOp position)) {
                throw new IllegalStateException("Engaging position binding moved");
            }
            resolved.add(position);
        }
        return new EngagingOp(boundary(), matchedInputs, inputs, reverted, weight,
                resolved, positionIndices, inner);
    }

    private static PositionContext.Reference reference(PositionContext context) {
        return context.live().or(() -> context.activation()).or(() -> context.compile())
                .orElseGet(() -> new PositionContext.Reference(
                        SurfaceFrame.facing(Vec3.ZERO,
                                new Vec3(0.0, 0.0, 1.0), new Vec3(0.0, 1.0, 0.0)),
                        Vec3.ZERO));
    }

    private static Vec3 unit(Vec3 vector) {
        return vector == null || !Double.isFinite(vector.x) || !Double.isFinite(vector.y)
                || !Double.isFinite(vector.z) || vector.lengthSqr() < 1.0E-8
                ? Vec3.ZERO : vector.normalize();
    }
}
