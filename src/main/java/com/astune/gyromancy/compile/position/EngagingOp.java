package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.CompileDiagnostic;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.LocalCompileContext;
import com.astune.gyromancy.array.compile.LocalCompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.OpInputMatcher;
import com.astune.gyromancy.array.compile.PositionCompiler;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.compile.operator.OpResolveContext;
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
    /**
     * Built lazily: {@link PositionOpDefinitions} creates this definition, so
     * a static compiler here would recurse into its own class initialization.
     */
    private static final class CompilerHolder {
        private static final PositionCompiler INSTANCE =
                new PositionCompiler(PositionOpDefinitions.definitions());
    }

    public static final OpDefinition DEFINITION = new OpDefinition() {
        @Override
        public ResourceLocation id() {
            return ID;
        }

        @Override
        public List<OpInputMatcher> match() {
            return List.of(OpInputMatcher.rune("engaging"));
        }

        @Override
        public List<OpInputMatcher> accepted() {
            return List.of(
                    OpInputMatcher.op(PositionOp.class),
                    OpInputMatcher.rawGroup(),
                    OpInputMatcher.rune("revert"));
        }

        @Override
        public CompileResult<CompiledOp> compile(PositionedGlyph boundary,
                                                  List<OpInput> matchedInputs,
                                                  List<OpInput> inputs) {
            return compile(OpResolveContext.forPosition(boundary), boundary,
                    matchedInputs, inputs);
        }

        @Override
        public CompileResult<CompiledOp> compile(OpResolveContext context,
                PositionedGlyph boundary, List<OpInput> matchedInputs,
                List<OpInput> inputs) {
            CompileResult<List<OpInput.Op>> compiled = PositionInputCompiler.compileGroups(
                    inputs, CompilerHolder.INSTANCE, OpResolveContext.forPosition(boundary));
            if (compiled instanceof CompileResult.Failure<List<OpInput.Op>> failure) {
                return new CompileResult.Failure<>(failure.diagnostics());
            }

            List<OpInput> resolved = new ArrayList<>();
            boolean reverted = false;
            for (OpInput input : inputs) {
                if (input instanceof OpInput.Rune rune) {
                    if ("engaging".equals(rune.symbolName())) continue;
                    if ("revert".equals(rune.symbolName())) reverted = true;
                    resolved.add(input);
                }
            }
            resolved.addAll(((CompileResult.Success<List<OpInput.Op>>) compiled).value());
            if (resolved.stream().noneMatch(input -> input instanceof OpInput.Op op
                    && op.operator() instanceof PositionOp)) {
                return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                        "missing_engaging_source",
                        "Engaging requires at least one nested position group")));
            }
            return new CompileResult.Success<>(new EngagingOp(
                    boundary, matchedInputs, resolved, reverted, null));
        }
    };

    private final List<OpInput> matchedInputs;
    private final boolean reverted;
    private final PositionOp inner;

    private EngagingOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                       List<OpInput> inputs, boolean reverted, PositionOp inner) {
        super(ID, boundary, inputs, SymbolCatalog.glyphColorFor(ENGAGING_SYMBOL));
        this.matchedInputs = List.copyOf(matchedInputs);
        this.reverted = reverted;
        this.inner = inner;
    }

    public static final Codec<EngagingOp> CODEC = RecordCodecBuilder.create(instance -> instance.group(
            PositionOpSerialization.CODEC.fieldOf("position")
                    .forGetter(op -> PositionOpSerialization.encode(op.inner)
                            .orElseThrow(() -> new IllegalStateException(
                                    "EngagingOp has no serializable inner position"))),
            Codec.BOOL.optionalFieldOf("reverted", false).forGetter(op -> op.reverted)
    ).apply(instance, (serialized, reverted) -> new EngagingOp(
            null, List.of(), List.of(), reverted, PositionOpSerialization.decode(serialized))));

    /**
     * Expands each nested position into an independent wrapper instance. A
     * wrapper only owns direction; the inner position owns its fixed world
     * position and reports it once at activation.
     */
    @Override
    public List<PositionOp> instantiate(PositionContext activationContext) {
        if (inner != null) return List.of(this);
        List<PositionOp> instances = new ArrayList<>();
        for (OpInput input : inputs()) {
            if (!(input instanceof OpInput.Op op)
                    || !(op.operator() instanceof PositionOp position)) continue;
            for (PositionOp nested : position.instantiate(activationContext)) {
                List<OpInput> wrapped = List.of(new OpInput.Op(nested));
                instances.add(new EngagingOp(boundary(), matchedInputs, wrapped,
                        reverted, nested));
            }
        }
        return List.copyOf(instances);
    }

    @Override
    protected Optional<PositionValue> providePosition(PositionContext context) {
        if (inner == null) return Optional.empty();
        PositionContext effective = context == null ? PositionContext.EMPTY : context;
        Vec3 direction = direction(effective);
        return inner.provide(effective)
                .map(value -> new PositionValue(value.position(), direction))
                .or(() -> Optional.of(new PositionValue(effective.ownerPosition(), direction)));
    }

    private Vec3 direction(PositionContext context) {
        Vec3 facing = unit(reference(context).frame().normal());
        if (facing.lengthSqr() < 1.0E-8) facing = unit(context.facing());
        if (facing.lengthSqr() < 1.0E-8) facing = new Vec3(0.0, 0.0, 1.0);
        return reverted ? facing.scale(-1.0) : facing;
    }

    @Override
    public LocalCompileResult localCompile(LocalCompileContext context) {
        List<OpInput> materialized = new ArrayList<>(inputs().size());
        for (OpInput input : inputs()) materialized.add(context.materialize(input));
        return LocalCompileResult.success(copy(materialized));
    }

    @Override
    public EngagingOp copyWithInputs(List<OpInput> inputs) {
        return copy(inputs);
    }

    private EngagingOp copy(List<OpInput> inputs) {
        boolean reverted = inputs.stream()
                .filter(OpInput.Rune.class::isInstance)
                .map(OpInput.Rune.class::cast)
                .anyMatch(rune -> "revert".equals(rune.symbolName()));
        return new EngagingOp(boundary(), matchedInputs, inputs, reverted, inner);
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
