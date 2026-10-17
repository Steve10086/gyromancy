package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.field.CircularFieldShape;
import com.astune.gyromancy.api.field.MagicFieldShape;
import com.astune.gyromancy.api.field.ShapeOrientation;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.ArrayNode;
import com.astune.gyromancy.array.compile.CompileDiagnostic;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.GroupStructureMatcher;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.LocalCompileContext;
import com.astune.gyromancy.array.compile.LocalCompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.OpInputMatcher;
import com.astune.gyromancy.array.compile.SequenceNode;
import com.astune.gyromancy.array.compile.SymbolNode;
import com.astune.gyromancy.array.compile.VectorCompiler;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.compile.operator.OpResolveContext;
import com.astune.gyromancy.compile.operator.ShapeOp;
import com.astune.gyromancy.compile.vector.VectorOp;
import com.astune.gyromancy.compile.vector.VectorOpDefinitions;
import com.astune.gyromancy.symbol.SecretTextSymbol;
import com.astune.gyromancy.symbol.SymbolCatalog;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.util.RandomSource;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.List;

/** Samples positions inside a shape, optionally translated by a nested vector. */
public final class SpacingOp extends PositionOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "spacing");

    private static final VectorCompiler VECTOR_COMPILER =
            new VectorCompiler(VectorOpDefinitions.definitions());

    public static final OpDefinition DEFINITION = new OpDefinition() {
        @Override
        public ResourceLocation id() {
            return ID;
        }

        @Override
        public List<OpInputMatcher> match() {
            return List.of(OpInputMatcher.rune("fix"), OpInputMatcher.secretText());
        }

        @Override
        public List<OpInputMatcher> accepted() {
            return List.of(
                    OpInputMatcher.secretText(),
                    OpInputMatcher.rune("engaging"),
                    OpInputMatcher.rune("revert"),
                    OpInputMatcher.op(ShapeOp.class),
                    OpInputMatcher.op(VectorOp.class),
                    OpInputMatcher.rawGroup());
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
                PositionedGlyph boundary, List<OpInput> matchedInputs, List<OpInput> inputs) {
            return create(boundary, matchedInputs, inputs);
        }
    };

    private final List<OpInput> matchedInputs;
    private final ShapeOp shapeOp;
    private final VectorOp vectorOp;
    private final long quantity;
    private final boolean engaging;
    private final boolean reverted;

    private SpacingOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                      List<OpInput> inputs, ShapeOp shapeOp, VectorOp vectorOp,
                      long quantity, boolean engaging, boolean reverted) {
        super(ID, boundary, inputs,
                SymbolCatalog.glyphColorFor(ResourceLocation.fromNamespaceAndPath(
                        Gyromancy.MODID, "fix")));
        this.matchedInputs = List.copyOf(matchedInputs);
        this.shapeOp = shapeOp;
        this.vectorOp = vectorOp;
        this.quantity = quantity;
        this.engaging = engaging;
        this.reverted = reverted;
    }

    private static CompileResult<CompiledOp> create(PositionedGlyph boundary,
            List<OpInput> matchedInputs, List<OpInput> inputs) {
        List<OpInput> resolvedInputs = new ArrayList<>(inputs.size());
        ShapeOp shape = null;
        VectorOp vector = null;
        long quantity = 0L;
        boolean engaging = false;
        boolean reverted = false;

        for (OpInput input : inputs) {
            if (input instanceof OpInput.Rune rune) {
                resolvedInputs.add(input);
                SecretTextSymbol secretText = SecretTextSymbol.fromId(rune.glyph().symbolId());
                if (secretText != null) quantity += secretText.type().ordinal() + 1L;
                engaging |= "engaging".equals(rune.symbolName());
                reverted |= "revert".equals(rune.symbolName());
                continue;
            }

            GroupNode sourceGroup = input instanceof OpInput.RawGroup raw
                    ? raw.group() : ((OpInput.Op) input).sourceGroup();
            CompileResult<CompiledOp> nestedResult = input instanceof OpInput.Op op
                    && (op.operator() instanceof ShapeOp || op.operator() instanceof VectorOp)
                    ? new CompileResult.Success<>(op.operator())
                    : compileNested(sourceGroup);
            if (nestedResult instanceof CompileResult.Failure<CompiledOp> failure) {
                return new CompileResult.Failure<>(failure.diagnostics());
            }
            CompiledOp nested = ((CompileResult.Success<CompiledOp>) nestedResult).value();
            if (nested instanceof ShapeOp nestedShape) {
                if (shape != null) {
                    return failure("duplicate_spacing_shape",
                            "Spacing accepts only one shape operator");
                }
                shape = nestedShape;
            } else if (nested instanceof VectorOp nestedVector) {
                if (vector != null) {
                    return failure("duplicate_spacing_vector",
                            "Spacing accepts only one vector operator");
                }
                vector = nestedVector;
            } else {
                return failure("invalid_spacing_input",
                        "Spacing accepts only nested shape and vector operations");
            }
            resolvedInputs.add(new OpInput.Op(nested, sourceGroup));
        }

        if (quantity <= 0L) {
            return failure("missing_spacing_quantity", "Spacing requires at least one secret-text rune");
        }
        if (quantity > Integer.MAX_VALUE) {
            return failure("spacing_quantity_too_large", "Spacing quantity exceeds the supported limit");
        }
        return new CompileResult.Success<>(new SpacingOp(boundary, matchedInputs,
                resolvedInputs, shape, vector, quantity, engaging, reverted));
    }

    private static CompileResult<CompiledOp> compileNested(GroupNode sourceGroup) {
        if (sourceGroup == null) {
            return failure("missing_spacing_source_group",
                    "Spacing needs source groups for nested shape and vector operators");
        }
        java.util.Optional<GroupNode> vectorGroup =
                GroupStructureMatcher.moreThanNLayer(sourceGroup, 2);
        if (vectorGroup.isPresent()) {
            GroupNode compilerInput = vectorGroup.get();
            CompileResult<CompiledOp> result = VECTOR_COMPILER.compile(
                    new OpInput.RawGroup(compilerInput, List.of()),
                    OpResolveContext.forVector(compilerInput.boundary()));
            if (result instanceof CompileResult.Success<CompiledOp> success
                    && success.value() instanceof VectorOp) return result;
            return result instanceof CompileResult.Failure<CompiledOp> failed
                    ? new CompileResult.Failure<>(failed.diagnostics())
                    : failure("invalid_spacing_vector", "Nested structure did not compile as a vector");
        }
        return compileShape(sourceGroup);
    }

    private static CompileResult<CompiledOp> compileShape(GroupNode group) {
        if (!(group.body() instanceof SequenceNode sequence)) {
            return failure("invalid_spacing_shape", "Shape group has no sequence body");
        }
        List<OpInput> inputs = new ArrayList<>();
        List<OpInput> matched = new ArrayList<>();
        int fixCount = 0;
        for (ArrayNode child : sequence.children()) {
            if (child instanceof SymbolNode symbol) {
                OpInput.Rune rune = new OpInput.Rune(symbol.glyph());
                inputs.add(rune);
                if ("fix".equals(rune.symbolName())) {
                    fixCount++;
                    if (matched.isEmpty()) matched.add(rune);
                }
            } else if (child instanceof GroupNode nested) {
                inputs.add(new OpInput.RawGroup(nested, List.of()));
            }
        }
        if (fixCount != 1) {
            return failure("invalid_spacing_shape",
                    "Shape child requires exactly one direct fix rune");
        }
        return ShapeOp.DEFINITION.compile(OpResolveContext.forPosition(group.boundary()),
                group.boundary(), matched, inputs);
    }

    private static CompileResult<CompiledOp> failure(String code, String message) {
        return new CompileResult.Failure<>(List.of(new CompileDiagnostic(code, message)));
    }

    @Override
    protected List<PositionValue> providePositions(PositionContext context) {
        PositionContext effective = context == null ? PositionContext.EMPTY : context;
        Vec3 arrayOrigin = effective.arrayOrigin();
        Vec3 arrayFacing = unit(reference(effective).frame().normal());
        if (arrayFacing.lengthSqr() < 1.0E-8) arrayFacing = directionFallback();

        Vec3 displacement = vectorOp == null ? Vec3.ZERO
                : finiteOrZero(vectorOp.provide(effective.vectorContext()));
        Vec3 shapeForward = displacement.lengthSqr() >= 1.0E-8
                ? displacement.normalize().scale(-1.0) : arrayFacing;
        ShapeOrientation orientation = new ShapeOrientation(shapeForward, 0.0F);
        MagicFieldShape shape = shapeOp == null ? defaultShape(effective)
                : shapeOp.materializedShape().orElseGet(() -> defaultShape(effective));
        Vec3 shapeCenter = arrayOrigin.add(displacement);
        AABB localBounds = shape.bounds(ShapeOrientation.IDENTITY);
        List<PositionValue> result = new ArrayList<>((int) quantity);
        RandomSource random = effective.random();

        for (int index = 0; index < (int) quantity; index++) {
            Vec3 position;
            Vec3 fieldOffset;
            do {
                Vec3 local = new Vec3(
                        randomBetween(random, localBounds.minX, localBounds.maxX),
                        randomBetween(random, localBounds.minY, localBounds.maxY),
                        randomBetween(random, localBounds.minZ, localBounds.maxZ));
                fieldOffset = orientation.toFieldSpace(local);
            } while (!shape.isInside(fieldOffset, orientation));

            position = shapeCenter.add(fieldOffset);
            Vec3 direction = engaging ? unit(arrayOrigin.subtract(position)) : arrayFacing;
            if (direction.lengthSqr() < 1.0E-8) direction = arrayFacing;
            if (reverted) direction = direction.scale(-1.0);
            result.add(new PositionValue(position, direction));
        }
        return List.copyOf(result);
    }

    /**
     * Samples the local offsets once per activation and remaps them through
     * the live frame on every evaluation, so slot identity and count stay
     * stable while the array moves.
     */
    @Override
    public PoseSampler openSampler(PositionContext initialContext) {
        PositionContext initial = initialContext == null ? PositionContext.EMPTY : initialContext;
        Vec3 arrayFacing = unit(reference(initial).frame().normal());
        if (arrayFacing.lengthSqr() < 1.0E-8) arrayFacing = directionFallback();

        Vec3 displacement = vectorOp == null ? Vec3.ZERO
                : finiteOrZero(vectorOp.provide(initial.vectorContext()));
        Vec3 shapeForward = displacement.lengthSqr() >= 1.0E-8
                ? displacement.normalize().scale(-1.0) : arrayFacing;
        MagicFieldShape shape = shapeOp == null ? defaultShape(initial)
                : shapeOp.materializedShape().orElseGet(() -> defaultShape(initial));
        ShapeOrientation orientation = new ShapeOrientation(shapeForward, 0.0F);
        AABB localBounds = shape.bounds(ShapeOrientation.IDENTITY);
        RandomSource random = initial.random();
        List<Vec3> localOffsets = new ArrayList<>((int) quantity);

        for (int index = 0; index < (int) quantity; index++) {
            Vec3 local;
            Vec3 fieldOffset;
            do {
                local = new Vec3(
                        randomBetween(random, localBounds.minX, localBounds.maxX),
                        randomBetween(random, localBounds.minY, localBounds.maxY),
                        randomBetween(random, localBounds.minZ, localBounds.maxZ));
                fieldOffset = orientation.toFieldSpace(local);
            } while (!shape.isInside(fieldOffset, orientation));
            localOffsets.add(local);
        }
        return new SpacingPoseSampler(List.copyOf(localOffsets));
    }

    private final class SpacingPoseSampler implements PoseSampler {
        private final List<Vec3> localOffsets;

        private SpacingPoseSampler(List<Vec3> localOffsets) {
            this.localOffsets = localOffsets;
        }

        @Override
        public int slotCount() {
            return localOffsets.size();
        }

        @Override
        public java.util.Optional<PositionValue> pose(int slot, PositionContext context) {
            if (slot < 0 || slot >= localOffsets.size()) return java.util.Optional.empty();
            PositionContext effective = context == null ? PositionContext.EMPTY : context;

            Vec3 arrayOrigin = effective.arrayOrigin();
            Vec3 arrayFacing = unit(reference(effective).frame().normal());
            if (arrayFacing.lengthSqr() < 1.0E-8) arrayFacing = directionFallback();

            Vec3 displacement = vectorOp == null ? Vec3.ZERO
                    : finiteOrZero(vectorOp.provide(effective.vectorContext()));
            Vec3 shapeForward = displacement.lengthSqr() >= 1.0E-8
                    ? displacement.normalize().scale(-1.0) : arrayFacing;
            ShapeOrientation orientation = new ShapeOrientation(shapeForward, 0.0F);
            Vec3 position = arrayOrigin.add(displacement)
                    .add(orientation.toFieldSpace(localOffsets.get(slot)));
            if (!isFinite(position)) return java.util.Optional.empty();

            Vec3 direction = engaging ? unit(arrayOrigin.subtract(position)) : arrayFacing;
            if (direction.lengthSqr() < 1.0E-8) direction = arrayFacing;
            if (reverted) direction = direction.scale(-1.0);
            return java.util.Optional.of(new PositionValue(position, direction));
        }
    }

    private static boolean isFinite(Vec3 vector) {
        return vector != null && Double.isFinite(vector.x)
                && Double.isFinite(vector.y) && Double.isFinite(vector.z);
    }

    private static PositionContext.Reference reference(PositionContext context) {
        return context.live().or(() -> context.activation()).or(() -> context.compile())
                .orElseGet(() -> new PositionContext.Reference(
                        SurfaceFrame.facing(
                                Vec3.ZERO, new Vec3(0.0, 0.0, 1.0), new Vec3(0.0, 1.0, 0.0)),
                        Vec3.ZERO));
    }

    private MagicFieldShape defaultShape(PositionContext context) {
        double size = context.arraySize();
        if (!Double.isFinite(size) || size <= 0.0) {
            size = boundary() == null ? CircularFieldShape.DEFAULT_SIZE
                    : Math.max(boundary().length(), boundary().width());
        }
        size = Math.min(CircularFieldShape.MAX_SIZE,
                Math.max(0.01, size));
        float diameter = (float) size;
        return new CircularFieldShape(diameter, diameter, diameter);
    }

    private static Vec3 unit(Vec3 vector) {
        return vector == null || !Double.isFinite(vector.x) || !Double.isFinite(vector.y)
                || !Double.isFinite(vector.z) || vector.lengthSqr() < 1.0E-8
                ? Vec3.ZERO : vector.normalize();
    }

    private static Vec3 finiteOrZero(Vec3 vector) {
        return vector == null || !Double.isFinite(vector.x) || !Double.isFinite(vector.y)
                || !Double.isFinite(vector.z) ? Vec3.ZERO : vector;
    }

    private static Vec3 directionFallback() {
        return new Vec3(0.0, 0.0, 1.0);
    }

    private static double randomBetween(RandomSource random, double minimum, double maximum) {
        return minimum + random.nextDouble() * (maximum - minimum);
    }

    @Override
    public ManaElements getCost() {
        double[] cost = DEFAULT_COST.values();
        cost[ElementType.MANA.ordinal()] += quantity * 10.0;
        return new ManaElements(cost);
    }

    @Override
    public LocalCompileResult localCompile(LocalCompileContext context) {
        List<OpInput> materialized = new ArrayList<>(rawInputs().size());
        for (OpInput input : rawInputs()) materialized.add(context.materialize(input));
        return LocalCompileResult.success(copy(materialized));
    }

    @Override
    public SpacingOp copyWithInputs(List<OpInput> inputs) {
        return copy(inputs);
    }

    private SpacingOp copy(List<OpInput> inputs) {
        ShapeOp shape = inputs.stream()
                .filter(OpInput.Op.class::isInstance)
                .map(OpInput.Op.class::cast)
                .map(OpInput.Op::operator)
                .filter(ShapeOp.class::isInstance)
                .map(ShapeOp.class::cast)
                .findFirst().orElse(null);
        VectorOp vector = inputs.stream()
                .filter(OpInput.Op.class::isInstance)
                .map(OpInput.Op.class::cast)
                .map(OpInput.Op::operator)
                .filter(VectorOp.class::isInstance)
                .map(VectorOp.class::cast)
                .findFirst().orElse(null);
        return new SpacingOp(boundary(), matchedInputs, inputs, shape, vector,
                quantity, engaging, reverted);
    }
}
