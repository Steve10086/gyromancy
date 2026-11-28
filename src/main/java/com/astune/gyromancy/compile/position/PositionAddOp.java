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
import com.mojang.serialization.Codec;
import com.mojang.serialization.codecs.RecordCodecBuilder;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.List;
import java.util.Optional;

/**
 * Pure outer-circle position union: merges the instantiated outputs of one or
 * more nested {@link PositionOp}s and optionally translates every output by a
 * {@link VectorOp} supplied in {@code outer_circle_1}.
 */
public final class PositionAddOp extends PositionOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "position_add");

    private static final OpFactorySchema SCHEMA = OpFactorySchema.builder()
            .parameter(OpFactoryParameter.position("positions", 1, Integer.MAX_VALUE))
            .parameter(OpFactoryParameter.vector("offset", 0, 1))
            .queue("inputs", "positions", "offset")
            .build();

    public static final OpDefinition DEFINITION = FactoryOpDefinition.builder(ID)
            .schema(SCHEMA)
            .compile((context, boundary, matchedInputs, inputs, arguments) -> {
                List<PositionOp> positions = new ArrayList<>();
                for (OpFactoryArgument arg : arguments.all("positions")) {
                    if (!(arg.compiled() instanceof PositionOp pos)) {
                        return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                                "invalid_position_add",
                                "Position add input did not compile as a PositionOp")));
                    }
                    positions.add(pos);
                }
                OpFactoryArgument offsetArg = arguments.first("offset").orElse(null);
                VectorOp offset = offsetArg == null ? null : (VectorOp) offsetArg.compiled();
                if (offsetArg != null && offset == null) {
                    return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                            "invalid_position_add_offset",
                            "Position add offset did not compile as a VectorOp")));
                }
                List<Integer> positionIndices = indicesOf(inputs, positions);
                int offsetIndex = indexOf(inputs, offset);
                return new CompileResult.Success<>(new PositionAddOp(
                        boundary, inputs, positions, positionIndices, offset, offsetIndex, null, Vec3.ZERO));
            })
            .build();

    public static final Codec<PositionAddOp> CODEC = RecordCodecBuilder.create(instance -> instance.group(
            PositionOpSerialization.CODEC.fieldOf("position")
                    .forGetter(op -> PositionOpSerialization.encode(op.inner)
                            .orElseThrow(() -> new IllegalStateException(
                                    "PositionAddOp has no serializable inner position"))),
            PositionOpSerialization.VEC3_CODEC.fieldOf("shift").forGetter(op -> op.fixedShift)
    ).apply(instance, (serialized, shift) -> new PositionAddOp(
            null, List.of(), List.of(), List.of(), null, -1,
            PositionOpSerialization.decode(serialized), shift)));

    private final List<PositionOp> positions;
    private final List<Integer> positionIndices;
    private final VectorOp offset;
    private final int offsetIndex;
    private final PositionOp inner;
    private final Vec3 fixedShift;

    private PositionAddOp(PositionedGlyph boundary, List<OpInput> inputs,
                          List<PositionOp> positions, List<Integer> positionIndices,
                          VectorOp offset, int offsetIndex,
                          PositionOp inner, Vec3 fixedShift) {
        super(ID, boundary, inputs, 0xFFFFFF);
        this.positions = List.copyOf(positions);
        this.positionIndices = List.copyOf(positionIndices);
        this.offset = offset;
        this.offsetIndex = offsetIndex;
        this.inner = inner;
        this.fixedShift = fixedShift == null ? Vec3.ZERO : fixedShift;
    }

    @Override
    public List<PositionOp> instantiate(PositionContext activationContext) {
        if (inner != null) return List.of(this);
        PositionContext effective = activationContext == null ? PositionContext.EMPTY : activationContext;
        Vec3 shift = resolveOffset(effective);
        boolean hasShift = shift.lengthSqr() >= 1.0E-12;
        List<PositionOp> instances = new ArrayList<>();
        for (PositionOp child : positions) {
            for (PositionOp nested : child.instantiate(effective)) {
                if (hasShift) {
                    instances.add(new PositionAddOp(boundary(), List.of(new OpInput.Op(nested)),
                            List.of(nested), List.of(0), null, -1, nested, shift));
                } else {
                    instances.add(nested);
                }
            }
        }
        return List.copyOf(instances);
    }

    @Override
    public boolean contributesDirection() {
        return inner != null && inner.contributesDirection();
    }

    @Override
    public Optional<Vec3> initialPosition(PositionContext context) {
        if (inner == null) return Optional.empty();
        return inner.initialPosition(context).map(pos -> pos.add(fixedShift));
    }

    @Override
    public boolean containsPoint(Vec3 point, PositionContext context, Vec3 extraOffset) {
        if (point == null) return false;
        Vec3 totalShift = (extraOffset == null ? Vec3.ZERO : finiteOrZero(extraOffset))
                .add(inner != null ? fixedShift : resolveOffset(context));
        if (inner != null) return inner.containsPoint(point, context, totalShift);
        for (PositionOp child : positions) {
            if (child.containsPoint(point, context, totalShift)) return true;
        }
        return false;
    }

    @Override
    protected Optional<PositionValue> providePosition(PositionContext context) {
        if (inner == null) return Optional.empty();
        return inner.provide(context)
                .map(value -> new PositionValue(value.position().add(fixedShift), value.direction()));
    }

    @Override
    protected List<PositionOp> composedPositions() {
        return positions;
    }

    @Override
    public PositionAddOp copyWithInputs(List<OpInput> inputs) {
        List<PositionOp> resolved = new ArrayList<>(positionIndices.size());
        for (int idx : positionIndices) {
            if (idx < 0 || idx >= inputs.size()
                    || !(inputs.get(idx) instanceof OpInput.Op op)
                    || !(op.operator() instanceof PositionOp pos)) {
                throw new IllegalStateException("PositionAddOp position binding moved");
            }
            resolved.add(pos);
        }
        VectorOp resolvedOffset = offset;
        if (offsetIndex >= 0) {
            if (offsetIndex >= inputs.size()
                    || !(inputs.get(offsetIndex) instanceof OpInput.Op op)
                    || !(op.operator() instanceof VectorOp vec)) {
                throw new IllegalStateException("PositionAddOp offset binding moved");
            }
            resolvedOffset = vec;
        }
        return new PositionAddOp(boundary(), inputs, resolved, positionIndices,
                resolvedOffset, offsetIndex, inner, fixedShift);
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
