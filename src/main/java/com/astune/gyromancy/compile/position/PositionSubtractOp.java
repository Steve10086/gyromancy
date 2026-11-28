package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.CompileDiagnostic;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.opfactory.FactoryOpDefinition;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArgument;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryParameter;
import com.astune.gyromancy.array.compile.opfactory.OpFactorySchema;
import com.astune.gyromancy.compile.vector.VectorOp;
import com.astune.gyromancy.symbol.SymbolCatalog;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.List;
import java.util.Optional;

/**
 * Spatial subtraction ({@code eliminate}): instantiates all {@code base}
 * positions in {@code circle_outer} and discards any point falling inside the
 * {@code subtract} position space in {@code outer_circle_1}. An optional
 * {@link VectorOp} in {@code outer_circle_2} translates the subtracted space.
 */
public final class PositionSubtractOp extends PositionOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "position_subtract");
    private static final ResourceLocation ELIMINATE =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "eliminate");

    private static final OpFactorySchema SCHEMA = OpFactorySchema.builder()
            .parameter(OpFactoryParameter.rune("eliminate", ELIMINATE, 1, 1))
            .parameter(OpFactoryParameter.position("base", 1, Integer.MAX_VALUE))
            .parameter(OpFactoryParameter.position("subtract", 1, 1))
            .parameter(OpFactoryParameter.vector("offset", 0, 1))
            .queue("inputs", "base", "subtract", "offset")
            .build();

    public static final OpDefinition DEFINITION = FactoryOpDefinition.builder(ID)
            .schema(SCHEMA)
            .compile((context, boundary, matchedInputs, inputs, arguments) -> {
                List<PositionOp> base = new ArrayList<>();
                for (OpFactoryArgument arg : arguments.all("base")) {
                    if (!(arg.compiled() instanceof PositionOp pos)) {
                        return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                                "invalid_position_subtract_base",
                                "Position subtract base did not compile as a PositionOp")));
                    }
                    base.add(pos);
                }
                OpFactoryArgument subArg = arguments.first("subtract").orElse(null);
                if (subArg == null || !(subArg.compiled() instanceof PositionOp subtract)) {
                    return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                            "missing_position_subtract_target",
                            "Position subtract requires one subtract PositionOp in outer_circle_1")));
                }
                OpFactoryArgument offsetArg = arguments.first("offset").orElse(null);
                VectorOp offset = offsetArg == null ? null : (VectorOp) offsetArg.compiled();
                if (offsetArg != null && offset == null) {
                    return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                            "invalid_position_subtract_offset",
                            "Position subtract offset did not compile as a VectorOp")));
                }
                return new CompileResult.Success<>(new PositionSubtractOp(
                        boundary, inputs, base, indicesOf(inputs, base),
                        subtract, indexOf(inputs, subtract), offset, indexOf(inputs, offset)));
            })
            .build();

    private final List<PositionOp> base;
    private final List<Integer> baseIndices;
    private final PositionOp subtract;
    private final int subtractIndex;
    private final VectorOp offset;
    private final int offsetIndex;

    private PositionSubtractOp(PositionedGlyph boundary, List<OpInput> inputs,
                               List<PositionOp> base, List<Integer> baseIndices,
                               PositionOp subtract, int subtractIndex,
                               VectorOp offset, int offsetIndex) {
        super(ID, boundary, inputs, SymbolCatalog.glyphColorFor(ELIMINATE));
        this.base = List.copyOf(base);
        this.baseIndices = List.copyOf(baseIndices);
        this.subtract = subtract;
        this.subtractIndex = subtractIndex;
        this.offset = offset;
        this.offsetIndex = offsetIndex;
    }

    @Override
    public List<PositionOp> instantiate(PositionContext activationContext) {
        PositionContext effective = activationContext == null ? PositionContext.EMPTY : activationContext;
        Vec3 subtractShift = resolveOffset(effective);
        List<PositionOp> kept = new ArrayList<>();
        for (PositionOp child : base) {
            for (PositionOp instance : child.instantiate(effective)) {
                Optional<Vec3> pos = instance.initialPosition(effective);
                if (pos.isPresent() && subtract.containsPoint(pos.get(), effective, subtractShift)) {
                    continue;
                }
                kept.add(instance);
            }
        }
        return List.copyOf(kept);
    }

    @Override
    public boolean containsPoint(Vec3 point, PositionContext context, Vec3 extraOffset) {
        if (point == null) return false;
        Vec3 shift = extraOffset == null ? Vec3.ZERO : finiteOrZero(extraOffset);
        boolean inBase = false;
        for (PositionOp child : base) {
            if (child.containsPoint(point, context, shift)) {
                inBase = true;
                break;
            }
        }
        if (!inBase) return false;
        Vec3 subtractShift = shift.add(resolveOffset(context));
        return !subtract.containsPoint(point, context, subtractShift);
    }

    @Override
    protected Optional<PositionValue> providePosition(PositionContext context) {
        return Optional.empty();
    }

    @Override
    protected List<PositionOp> composedPositions() {
        List<PositionOp> all = new ArrayList<>(base.size() + 1);
        all.addAll(base);
        all.add(subtract);
        return List.copyOf(all);
    }

    @Override
    public PositionSubtractOp copyWithInputs(List<OpInput> inputs) {
        List<PositionOp> resolvedBase = new ArrayList<>(baseIndices.size());
        for (int idx : baseIndices) {
            if (idx < 0 || idx >= inputs.size()
                    || !(inputs.get(idx) instanceof OpInput.Op op)
                    || !(op.operator() instanceof PositionOp pos)) {
                throw new IllegalStateException("PositionSubtractOp base binding moved");
            }
            resolvedBase.add(pos);
        }
        if (subtractIndex < 0 || subtractIndex >= inputs.size()
                || !(inputs.get(subtractIndex) instanceof OpInput.Op subOp)
                || !(subOp.operator() instanceof PositionOp resolvedSubtract)) {
            throw new IllegalStateException("PositionSubtractOp subtract binding moved");
        }
        VectorOp resolvedOffset = offset;
        if (offsetIndex >= 0) {
            if (offsetIndex >= inputs.size()
                    || !(inputs.get(offsetIndex) instanceof OpInput.Op vecOp)
                    || !(vecOp.operator() instanceof VectorOp vec)) {
                throw new IllegalStateException("PositionSubtractOp offset binding moved");
            }
            resolvedOffset = vec;
        }
        return new PositionSubtractOp(boundary(), inputs, resolvedBase, baseIndices,
                resolvedSubtract, subtractIndex, resolvedOffset, offsetIndex);
    }

    private Vec3 resolveOffset(PositionContext context) {
        if (offset == null) return Vec3.ZERO;
        PositionContext effective = context == null ? PositionContext.EMPTY : context;
        return finiteOrZero(offset.provide(effective.vectorContext()));
    }

    private static Vec3 finiteOrZero(Vec3 v) {
        return v == null || !Double.isFinite(v.x) || !Double.isFinite(v.y) || !Double.isFinite(v.z)
                ? Vec3.ZERO : v;
    }

    private static List<Integer> indicesOf(List<OpInput> inputs, List<PositionOp> targets) {
        List<Integer> indices = new ArrayList<>(targets.size());
        for (PositionOp target : targets) indices.add(indexOf(inputs, target));
        return List.copyOf(indices);
    }

    private static int indexOf(List<OpInput> inputs, Object target) {
        if (target == null) return -1;
        for (int i = 0; i < inputs.size(); i++) {
            if (inputs.get(i) instanceof OpInput.Op op && op.operator() == target) return i;
        }
        return -1;
    }
}
