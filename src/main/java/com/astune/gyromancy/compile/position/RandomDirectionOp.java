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
import com.astune.gyromancy.symbol.SymbolCatalog;
import com.mojang.serialization.Codec;
import com.mojang.serialization.codecs.RecordCodecBuilder;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.util.RandomSource;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.List;
import java.util.Optional;

/**
 * Per-instance random 3D direction operator ({@code split}): wraps one or more
 * {@link PositionOp}s and assigns each instantiated position an independent
 * uniformly random 3D unit direction (scaled by optional secret-text weight).
 * Automatically adds onto inner direction-contributing operators.
 */
public final class RandomDirectionOp extends PositionOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "position_random_direction");
    private static final ResourceLocation SPLIT =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "split");

    private static final OpFactorySchema SCHEMA = OpFactorySchema.builder()
            .parameter(OpFactoryParameter.rune("split", SPLIT, 1, 1))
            .parameter(OpFactoryParameter.secretText("scale", 0, Integer.MAX_VALUE))
            .parameter(OpFactoryParameter.position("positions", 1, Integer.MAX_VALUE))
            .build();

    public static final OpDefinition DEFINITION = FactoryOpDefinition.builder(ID)
            .schema(SCHEMA)
            .compile((context, boundary, matchedInputs, inputs, arguments) -> {
                List<PositionOp> positions = new ArrayList<>();
                for (OpFactoryArgument arg : arguments.all("positions")) {
                    if (!(arg.compiled() instanceof PositionOp pos)) {
                        return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                                "invalid_random_direction_position",
                                "Random direction input did not compile as a PositionOp")));
                    }
                    positions.add(pos);
                }
                return new CompileResult.Success<>(new RandomDirectionOp(
                        boundary, inputs, PositionOp.secretScale(arguments),
                        positions, indicesOf(inputs, positions), null, Vec3.ZERO));
            })
            .build();

    public static final Codec<RandomDirectionOp> CODEC = RecordCodecBuilder.create(instance -> instance.group(
            PositionOpSerialization.CODEC.fieldOf("position")
                    .forGetter(op -> PositionOpSerialization.encode(op.inner)
                            .orElseThrow(() -> new IllegalStateException(
                                    "RandomDirectionOp has no serializable inner position"))),
            PositionOpSerialization.VEC3_CODEC.fieldOf("direction").forGetter(op -> op.fixedDirection)
    ).apply(instance, (serialized, direction) -> new RandomDirectionOp(
            null, List.of(), 1.0, List.of(), List.of(),
            PositionOpSerialization.decode(serialized), direction)));

    private final double weight;
    private final List<PositionOp> positions;
    private final List<Integer> positionIndices;
    private final PositionOp inner;
    private final Vec3 fixedDirection;

    private RandomDirectionOp(PositionedGlyph boundary, List<OpInput> inputs, double weight,
                              List<PositionOp> positions, List<Integer> positionIndices,
                              PositionOp inner, Vec3 fixedDirection) {
        super(ID, boundary, inputs, SymbolCatalog.glyphColorFor(SPLIT));
        this.weight = weight;
        this.positions = List.copyOf(positions);
        this.positionIndices = List.copyOf(positionIndices);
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
        RandomSource random = effective.random();
        List<PositionOp> instances = new ArrayList<>();
        for (PositionOp child : positions) {
            for (PositionOp nested : child.instantiate(effective)) {
                Vec3 dir = randomUnitDirection(random).scale(weight);
                instances.add(new RandomDirectionOp(boundary(), List.of(new OpInput.Op(nested)),
                        weight, List.of(nested), List.of(0), nested, dir));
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
    public RandomDirectionOp copyWithInputs(List<OpInput> inputs) {
        List<PositionOp> resolved = new ArrayList<>(positionIndices.size());
        for (int idx : positionIndices) {
            if (idx < 0 || idx >= inputs.size()
                    || !(inputs.get(idx) instanceof OpInput.Op op)
                    || !(op.operator() instanceof PositionOp pos)) {
                throw new IllegalStateException("RandomDirectionOp position binding moved");
            }
            resolved.add(pos);
        }
        return new RandomDirectionOp(boundary(), inputs, weight, resolved, positionIndices,
                inner, fixedDirection);
    }

    private static Vec3 randomUnitDirection(RandomSource random) {
        double z = random.nextDouble() * 2.0 - 1.0;
        double theta = random.nextDouble() * (Math.PI * 2.0);
        double r = Math.sqrt(Math.max(0.0, 1.0 - z * z));
        return new Vec3(r * Math.cos(theta), z, r * Math.sin(theta));
    }

    private static List<Integer> indicesOf(List<OpInput> inputs, List<PositionOp> targets) {
        List<Integer> indices = new ArrayList<>(targets.size());
        for (PositionOp target : targets) {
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
