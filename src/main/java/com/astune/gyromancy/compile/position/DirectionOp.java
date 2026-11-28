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
import com.mojang.serialization.Codec;
import com.mojang.serialization.codecs.RecordCodecBuilder;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.List;
import java.util.Optional;

/**
 * Vector-supplied direction operator ({@code arrow}): wraps {@code positions}
 * in {@code circle_outer} and adds the constant direction vector evaluated from
 * {@code vectors} in {@code outer_circle_1} (flipped when {@code revert} is
 * present). Automatically adds onto inner direction-contributing operators.
 */
public final class DirectionOp extends PositionOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "position_direction");
    private static final ResourceLocation ARROW =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "arrow");
    private static final ResourceLocation REVERT =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "revert");

    private static final OpFactorySchema SCHEMA = OpFactorySchema.builder()
            .parameter(OpFactoryParameter.rune("arrow", ARROW, 1, 1))
            .parameter(OpFactoryParameter.rune("revert", REVERT, 0, Integer.MAX_VALUE))
            .parameter(OpFactoryParameter.secretText("scale", 0, Integer.MAX_VALUE))
            .parameter(OpFactoryParameter.position("positions", 1, Integer.MAX_VALUE))
            .parameter(OpFactoryParameter.vector("vectors", 1, Integer.MAX_VALUE))
            .queue("inputs", "positions", "vectors")
            .build();

    public static final OpDefinition DEFINITION = FactoryOpDefinition.builder(ID)
            .schema(SCHEMA)
            .compile((context, boundary, matchedInputs, inputs, arguments) -> {
                List<PositionOp> positions = new ArrayList<>();
                for (OpFactoryArgument arg : arguments.all("positions")) {
                    if (!(arg.compiled() instanceof PositionOp pos)) {
                        return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                                "invalid_position_direction_source",
                                "Position direction input did not compile as a PositionOp")));
                    }
                    positions.add(pos);
                }
                List<VectorOp> vectors = new ArrayList<>();
                for (OpFactoryArgument arg : arguments.all("vectors")) {
                    if (!(arg.compiled() instanceof VectorOp vec)) {
                        return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                                "invalid_position_direction_vector",
                                "Position direction vector did not compile as a VectorOp")));
                    }
                    vectors.add(vec);
                }
                return new CompileResult.Success<>(new DirectionOp(
                        boundary, inputs, arguments.has("revert"),
                        PositionOp.secretScale(arguments),
                        positions, indicesOf(inputs, positions),
                        vectors, indicesOf(inputs, vectors),
                        null, Vec3.ZERO));
            })
            .build();

    public static final Codec<DirectionOp> CODEC = RecordCodecBuilder.create(instance -> instance.group(
            PositionOpSerialization.CODEC.fieldOf("position")
                    .forGetter(op -> PositionOpSerialization.encode(op.inner)
                            .orElseThrow(() -> new IllegalStateException(
                                    "DirectionOp has no serializable inner position"))),
            PositionOpSerialization.VEC3_CODEC.fieldOf("direction").forGetter(op -> op.fixedDirection)
    ).apply(instance, (serialized, direction) -> new DirectionOp(
            null, List.of(), false, 1.0, List.of(), List.of(), List.of(), List.of(),
            PositionOpSerialization.decode(serialized), direction)));

    private final boolean reverted;
    private final double weight;
    private final List<PositionOp> positions;
    private final List<Integer> positionIndices;
    private final List<VectorOp> vectors;
    private final List<Integer> vectorIndices;
    private final PositionOp inner;
    private final Vec3 fixedDirection;

    private DirectionOp(PositionedGlyph boundary, List<OpInput> inputs, boolean reverted,
                        double weight,
                        List<PositionOp> positions, List<Integer> positionIndices,
                        List<VectorOp> vectors, List<Integer> vectorIndices,
                        PositionOp inner, Vec3 fixedDirection) {
        super(ID, boundary, inputs, SymbolCatalog.glyphColorFor(ARROW));
        this.reverted = reverted;
        this.weight = weight;
        this.positions = List.copyOf(positions);
        this.positionIndices = List.copyOf(positionIndices);
        this.vectors = List.copyOf(vectors);
        this.vectorIndices = List.copyOf(vectorIndices);
        this.inner = inner;
        this.fixedDirection = fixedDirection == null ? Vec3.ZERO : fixedDirection;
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
        for (PositionOp child : positions) {
            if (child.containsPoint(point, context, extraOffset)) return true;
        }
        return false;
    }

    @Override
    public List<PositionOp> instantiate(PositionContext activationContext) {
        if (inner != null) return List.of(this);
        PositionContext effective = activationContext == null ? PositionContext.EMPTY : activationContext;
        Vec3 sum = Vec3.ZERO;
        var vectorCtx = effective.vectorContext();
        for (VectorOp vec : vectors) {
            Vec3 v = vec.provide(vectorCtx);
            if (v != null && Double.isFinite(v.x) && Double.isFinite(v.y) && Double.isFinite(v.z)) {
                sum = sum.add(v);
            }
        }
        sum = sum.scale(weight);
        if (reverted) sum = sum.scale(-1.0);

        List<PositionOp> instances = new ArrayList<>();
        for (PositionOp child : positions) {
            for (PositionOp nested : child.instantiate(effective)) {
                instances.add(new DirectionOp(boundary(), List.of(new OpInput.Op(nested)),
                        reverted, weight, List.of(nested), List.of(0), List.of(), List.of(), nested, sum));
            }
        }
        return List.copyOf(instances);
    }

    @Override
    protected Optional<PositionValue> providePosition(PositionContext context) {
        if (inner == null) return Optional.empty();
        PositionContext effective = context == null ? PositionContext.EMPTY : context;
        Optional<PositionValue> innerValue = inner.provide(effective);
        Vec3 pos = innerValue.map(PositionValue::position).orElse(effective.ownerPosition());
        Vec3 combined = (innerValue.isPresent() && inner.contributesDirection())
                ? innerValue.get().direction().add(fixedDirection) : fixedDirection;
        return Optional.of(new PositionValue(pos, combined));
    }

    @Override
    protected List<PositionOp> composedPositions() {
        return positions;
    }

    @Override
    public DirectionOp copyWithInputs(List<OpInput> inputs) {
        List<PositionOp> resolvedPos = new ArrayList<>(positionIndices.size());
        for (int idx : positionIndices) {
            if (idx < 0 || idx >= inputs.size()
                    || !(inputs.get(idx) instanceof OpInput.Op op)
                    || !(op.operator() instanceof PositionOp pos)) {
                throw new IllegalStateException("DirectionOp position binding moved");
            }
            resolvedPos.add(pos);
        }
        List<VectorOp> resolvedVec = new ArrayList<>(vectorIndices.size());
        for (int idx : vectorIndices) {
            if (idx < 0 || idx >= inputs.size()
                    || !(inputs.get(idx) instanceof OpInput.Op op)
                    || !(op.operator() instanceof VectorOp vec)) {
                throw new IllegalStateException("DirectionOp vector binding moved");
            }
            resolvedVec.add(vec);
        }
        return new DirectionOp(boundary(), inputs, reverted, weight, resolvedPos, positionIndices,
                resolvedVec, vectorIndices, inner, fixedDirection);
    }

    private static List<Integer> indicesOf(List<OpInput> inputs, List<?> targets) {
        List<Integer> indices = new ArrayList<>(targets.size());
        for (Object target : targets) {
            int found = -1;
            for (int i = 0; i < inputs.size(); i++) {
                if (inputs.get(i) instanceof OpInput.Op op && op.operator() == target) {
                    found = i;
                    break;
                }
            }
            indices.add(found);
        }
        return List.copyOf(indices);
    }
}
