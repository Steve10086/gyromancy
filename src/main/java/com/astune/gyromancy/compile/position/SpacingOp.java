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
import com.astune.gyromancy.array.compile.FactoryRuntimeOp;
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
import com.astune.gyromancy.compile.operator.MomentumOp;
import com.astune.gyromancy.compile.operator.OpResolveContext;
import com.astune.gyromancy.compile.operator.ShapeOp;
import com.astune.gyromancy.compile.vector.VectorOp;
import com.astune.gyromancy.compile.vector.VectorOpDefinitions;
import com.astune.gyromancy.particle.ElementParticleOptions;
import com.astune.gyromancy.symbol.SecretTextSymbol;
import com.astune.gyromancy.symbol.SymbolCatalog;
import com.mojang.serialization.Codec;
import com.mojang.serialization.codecs.RecordCodecBuilder;
import net.minecraft.core.BlockPos;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.util.Mth;
import net.minecraft.util.RandomSource;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.List;
import java.util.Optional;

/** Samples positions inside a shape, optionally translated by a nested vector. */
public final class SpacingOp extends PositionOp implements FactoryRuntimeOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "spacing");

    private static final VectorCompiler VECTOR_COMPILER =
            new VectorCompiler(VectorOpDefinitions.definitions());
    private static final int ACTIVATION_PARTICLES_PER_BLOCK = 3;
    private static final int MAX_ACTIVATION_PARTICLES = 150;
    private static final float ACTIVATION_PARTICLE_SIZE = 1.0F / 64.0F;
    private static final int ACTIVATION_PARTICLE_COLOR = 0xFFFFFFFF;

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
    private final boolean reverted;
    private final PositionValue fixedValue;
    private final SpacingFactoryBinding factoryBinding;
    private boolean provided;
    private long lastActivationParticleTick = Long.MIN_VALUE;

    private SpacingOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                      List<OpInput> inputs, ShapeOp shapeOp, VectorOp vectorOp,
                      long quantity, boolean reverted, PositionValue fixedValue) {
        this(boundary, matchedInputs, inputs, shapeOp, vectorOp, quantity, reverted,
                fixedValue, null);
    }

    private SpacingOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                      List<OpInput> inputs, ShapeOp shapeOp, VectorOp vectorOp,
                      long quantity, boolean reverted, PositionValue fixedValue,
                      SpacingFactoryBinding factoryBinding) {
        super(ID, boundary, inputs,
                SymbolCatalog.glyphColorFor(ResourceLocation.fromNamespaceAndPath(
                        Gyromancy.MODID, "fix")));
        this.matchedInputs = List.copyOf(matchedInputs);
        this.shapeOp = shapeOp;
        this.vectorOp = vectorOp;
        this.quantity = quantity;
        this.reverted = reverted;
        this.fixedValue = fixedValue;
        this.factoryBinding = factoryBinding;
    }

    public static final Codec<SpacingOp> CODEC = RecordCodecBuilder.create(instance -> instance.group(
            PositionOpSerialization.VEC3_CODEC.fieldOf("position")
                    .forGetter(op -> op.fixedValue.position()),
            PositionOpSerialization.VEC3_CODEC.fieldOf("direction")
                    .forGetter(op -> op.fixedValue.direction())
    ).apply(instance, (position, direction) -> fixed(
            new PositionValue(position, direction))));

    public static SpacingOp fixed(PositionValue value) {
        return new SpacingOp(null, List.of(), List.of(), null, null, 1L, false, value);
    }

    static SpacingOp fromFactory(PositionedGlyph boundary, List<OpInput> matchedInputs,
                                 List<OpInput> inputs, SpacingFactoryBinding binding) {
        return new SpacingOp(boundary, matchedInputs, inputs, null, null,
                binding.quantity(), binding.reverted(), null, binding);
    }

    public SpacingFactoryBinding factoryBinding() {
        return factoryBinding;
    }

    private static CompileResult<CompiledOp> create(PositionedGlyph boundary,
            List<OpInput> matchedInputs, List<OpInput> inputs) {
        List<OpInput> resolvedInputs = new ArrayList<>(inputs.size());
        ShapeOp shape = null;
        VectorOp vector = null;
        long quantity = 0L;
        boolean reverted = false;

        for (OpInput input : inputs) {
            if (input instanceof OpInput.Rune rune) {
                resolvedInputs.add(input);
                SecretTextSymbol secretText = SecretTextSymbol.fromId(rune.glyph().symbolId());
                if (secretText != null) quantity += secretText.type().ordinal() + 1L;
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
                resolvedInputs, shape, vector, quantity, reverted, null));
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
    public List<PositionOp> instantiate(PositionContext activationContext) {
        if (fixedValue != null) return List.of(this);
        spawnActivationParticles(activationContext);
        List<PositionValue> sampled = sampleWorldPositions(activationContext);
        List<PositionOp> instances = new ArrayList<>(sampled.size());
        for (PositionValue value : sampled) {
            instances.add(new SpacingOp(boundary(), matchedInputs, List.of(),
                    null, null, 1L, reverted, value));
        }
        return List.copyOf(instances);
    }

    @Override
    protected Optional<PositionValue> providePosition(PositionContext context) {
        if (fixedValue == null || provided) return Optional.empty();
        provided = true;
        return Optional.of(fixedValue);
    }

    /** Samples one activation's world-space slots; only instantiation uses this. */
    private List<PositionValue> sampleWorldPositions(PositionContext context) {
        ShapeSample sample = shapeSample(context);
        AABB localBounds = sample.shape().bounds(ShapeOrientation.IDENTITY);
        List<PositionValue> result = new ArrayList<>((int) quantity);
        RandomSource random = (context == null ? PositionContext.EMPTY : context).random();

        for (int index = 0; index < (int) quantity; index++) {
            Vec3 position;
            Vec3 fieldOffset;
            do {
                Vec3 local = new Vec3(
                        randomBetween(random, localBounds.minX, localBounds.maxX),
                        randomBetween(random, localBounds.minY, localBounds.maxY),
                        randomBetween(random, localBounds.minZ, localBounds.maxZ));
                fieldOffset = sample.orientation().toFieldSpace(local);
            } while (!sample.shape().isInside(fieldOffset, sample.orientation()));

            position = sample.center().add(fieldOffset);
            Vec3 direction = sample.arrayFacing();
            if (reverted) direction = direction.scale(-1.0);
            result.add(new PositionValue(position, direction));
        }
        return List.copyOf(result);
    }

    /** Shape, orientation and centre shared by sampling and the activation burst. */
    private ShapeSample shapeSample(PositionContext context) {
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
        return new ShapeSample(shape, orientation, arrayOrigin.add(displacement), arrayFacing);
    }

    /** One burst per activation, randomly distributed through the sampled shape's air blocks. */
    private void spawnActivationParticles(PositionContext context) {
        if (context == null || !(context.level() instanceof ServerLevel level)) return;
        if (context.tick() == lastActivationParticleTick) return;
        lastActivationParticleTick = context.tick();

        ShapeSample sample = shapeSample(context);
        AABB bounds = sample.shape().bounds(sample.orientation()).move(sample.center());
        List<BlockPos> blocks = BlockPos.betweenClosedStream(bounds)
                .filter(level::hasChunkAt)
                .filter(level::isEmptyBlock)
                .filter(pos -> sample.shape().isInside(
                        pos.getCenter().subtract(sample.center()), sample.orientation()))
                .map(BlockPos::immutable)
                .toList();
        if (blocks.isEmpty()) return;

        int particleCount = Mth.clamp(blocks.size() * ACTIVATION_PARTICLES_PER_BLOCK,
                3, MAX_ACTIVATION_PARTICLES);
        RandomSource random = context.random();
        for (int index = 0; index < particleCount; index++) {
            BlockPos block = blocks.get(random.nextInt(blocks.size()));
            Vec3 position = new Vec3(
                    block.getX() + random.nextDouble(),
                    block.getY() + random.nextDouble(),
                    block.getZ() + random.nextDouble());
            level.sendParticles(new ElementParticleOptions(
                            ACTIVATION_PARTICLE_COLOR, ACTIVATION_PARTICLE_SIZE),
                    position.x, position.y, position.z, 1, 0.0, 0.0, 0.0, 0.0);
        }
    }

    private record ShapeSample(MagicFieldShape shape, ShapeOrientation orientation,
                               Vec3 center, Vec3 arrayFacing) {}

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
    public boolean needsFactoryResolution() {
        return factoryBinding != null;
    }

    @Override
    public CompileResult<CompiledOp> resolveFactory() {
        SpacingFactoryBinding binding = factoryBinding;
        if (binding == null) return new CompileResult.Success<>(this);

        ShapeOp resolvedShape = null;
        VectorOp resolvedVector = null;

        if (binding.shapeInput() instanceof OpInput.Op op) {
            if (op.operator() instanceof ShapeOp shape) {
                resolvedShape = shape;
            } else {
                return failure("invalid_spacing_shape",
                        "Factory shape parameter is not a ShapeOp");
            }
        } else if (binding.shapePayload() != null) {
            CompileResult<CompiledOp> compiled = compileShapePayload(binding.shapePayload());
            if (compiled instanceof CompileResult.Failure<CompiledOp> failed) {
                return new CompileResult.Failure<>(failed.diagnostics());
            }
            CompiledOp value = ((CompileResult.Success<CompiledOp>) compiled).value();
            if (!(value instanceof ShapeOp shape)) {
                return failure("invalid_spacing_shape",
                        "Factory shape payload did not compile as a ShapeOp");
            }
            resolvedShape = shape;
        }

        if (binding.vectorInput() instanceof OpInput.Op op) {
            if (op.operator() instanceof VectorOp vector) {
                resolvedVector = vector;
            } else {
                return failure("invalid_spacing_vector",
                        "Factory vector parameter is not a VectorOp");
            }
        } else if (binding.vectorPayload() != null) {
            CompileResult<CompiledOp> compiled = compileVectorPayload(binding.vectorPayload());
            if (compiled instanceof CompileResult.Failure<CompiledOp> failed) {
                return new CompileResult.Failure<>(failed.diagnostics());
            }
            CompiledOp value = ((CompileResult.Success<CompiledOp>) compiled).value();
            if (!(value instanceof VectorOp vector)) {
                return failure("invalid_spacing_vector",
                        "Factory vector payload did not compile as a VectorOp");
            }
            resolvedVector = vector;
        }

        List<OpInput> resolvedInputs = new ArrayList<>(inputs().size());
        for (OpInput input : inputs()) {
            if (input == binding.shapeInput()) {
                if (!(input instanceof OpInput.RawGroup raw)) {
                    resolvedInputs.add(input);
                    continue;
                }
                if (resolvedShape == null) {
                    return failure("missing_spacing_shape",
                            "Factory shape parameter has no compiled result");
                }
                resolvedInputs.add(new OpInput.Op(resolvedShape, raw.group()));
            } else if (input == binding.vectorInput()) {
                if (!(input instanceof OpInput.RawGroup raw)) {
                    resolvedInputs.add(input);
                    continue;
                }
                if (resolvedVector == null) {
                    return failure("missing_spacing_vector",
                            "Factory vector parameter has no compiled result");
                }
                resolvedInputs.add(new OpInput.Op(resolvedVector, raw.group()));
            } else {
                resolvedInputs.add(input);
            }
        }

        return new CompileResult.Success<>(new SpacingOp(
                boundary(), matchedInputs, resolvedInputs, resolvedShape, resolvedVector,
                binding.quantity(), binding.reverted(), fixedValue, null));
    }

    private static CompileResult<CompiledOp> compileShapePayload(GroupNode group) {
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

    private static CompileResult<CompiledOp> compileVectorPayload(GroupNode group) {
        CompileResult<CompiledOp> compiled = VECTOR_COMPILER.compile(
                new OpInput.RawGroup(group, List.of()),
                OpResolveContext.forVector(group.boundary()));
        if (compiled instanceof CompileResult.Success<CompiledOp> success
                && success.value() instanceof VectorOp) {
            return compiled;
        }
        if (compiled instanceof CompileResult.Failure<CompiledOp> failed) {
            return new CompileResult.Failure<>(failed.diagnostics());
        }
        return failure("invalid_spacing_vector",
                "Nested structure did not compile as a vector");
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
                quantity, reverted, fixedValue, factoryBinding);
    }
}
