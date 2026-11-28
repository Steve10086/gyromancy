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
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.List;
import java.util.Optional;

/**
 * Live direction operator ({@code engaging + curl}): points each wrapped
 * position toward the source array's current origin (or away when {@code revert}
 * is present). Automatically adds onto inner direction-contributing operators.
 */
public final class TowardOriginOp extends PositionOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "position_toward_origin");
    private static final ResourceLocation ENGAGING =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "engaging");
    private static final ResourceLocation CURL =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "curl");
    private static final ResourceLocation REVERT =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "revert");

    private static final OpFactorySchema SCHEMA = OpFactorySchema.builder()
            .parameter(OpFactoryParameter.rune("engaging", ENGAGING, 1, 1))
            .parameter(OpFactoryParameter.rune("curl", CURL, 1, 1))
            .parameter(OpFactoryParameter.rune("revert", REVERT, 0, Integer.MAX_VALUE))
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
                                "invalid_toward_origin_position",
                                "Toward-origin input did not compile as a PositionOp")));
                    }
                    positions.add(pos);
                }
                List<Integer> indices = indicesOf(inputs, positions);
                return new CompileResult.Success<>(new TowardOriginOp(
                        boundary, inputs, arguments.has("revert"),
                        PositionOp.secretScale(arguments), positions, indices, null));
            })
            .build();

    public static final Codec<TowardOriginOp> CODEC = RecordCodecBuilder.create(instance -> instance.group(
            PositionOpSerialization.CODEC.fieldOf("position")
                    .forGetter(op -> PositionOpSerialization.encode(op.inner)
                            .orElseThrow(() -> new IllegalStateException(
                                    "TowardOriginOp has no serializable inner position"))),
            Codec.BOOL.optionalFieldOf("reverted", false).forGetter(op -> op.reverted),
            Codec.DOUBLE.optionalFieldOf("weight", 1.0).forGetter(op -> op.weight)
    ).apply(instance, (serialized, reverted, weight) -> new TowardOriginOp(
            null, List.of(), reverted, weight, List.of(), List.of(),
            PositionOpSerialization.decode(serialized))));

    private final boolean reverted;
    private final double weight;
    private final List<PositionOp> positions;
    private final List<Integer> positionIndices;
    private final PositionOp inner;

    private TowardOriginOp(PositionedGlyph boundary, List<OpInput> inputs, boolean reverted,
                           double weight, List<PositionOp> positions, List<Integer> positionIndices,
                           PositionOp inner) {
        super(ID, boundary, inputs, SymbolCatalog.glyphColorFor(ENGAGING));
        this.reverted = reverted;
        this.weight = weight;
        this.positions = List.copyOf(positions);
        this.positionIndices = List.copyOf(positionIndices);
        this.inner = inner;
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
        List<PositionOp> instances = new ArrayList<>();
        for (PositionOp child : positions) {
            for (PositionOp nested : child.instantiate(activationContext)) {
                instances.add(new TowardOriginOp(boundary(), List.of(new OpInput.Op(nested)),
                        reverted, weight, List.of(nested), List.of(0), nested));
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
        Vec3 delta = direction(effective.arrayOrigin(), pos);
        Vec3 combined = (innerValue.isPresent() && inner.contributesDirection())
                ? innerValue.get().direction().add(delta) : delta;
        return Optional.of(new PositionValue(pos, combined));
    }

    private Vec3 direction(Vec3 arrayOrigin, Vec3 currentPos) {
        Vec3 toOrigin = arrayOrigin.subtract(currentPos);
        Vec3 unit = toOrigin.lengthSqr() < 1.0E-8 ? Vec3.ZERO : toOrigin.normalize();
        Vec3 scaled = unit.scale(weight);
        return reverted ? scaled.scale(-1.0) : scaled;
    }

    @Override
    protected List<PositionOp> composedPositions() {
        return positions;
    }

    @Override
    public TowardOriginOp copyWithInputs(List<OpInput> inputs) {
        List<PositionOp> resolved = new ArrayList<>(positionIndices.size());
        for (int idx : positionIndices) {
            if (idx < 0 || idx >= inputs.size()
                    || !(inputs.get(idx) instanceof OpInput.Op op)
                    || !(op.operator() instanceof PositionOp pos)) {
                throw new IllegalStateException("TowardOriginOp position binding moved");
            }
            resolved.add(pos);
        }
        return new TowardOriginOp(boundary(), inputs, reverted, weight, resolved, positionIndices, inner);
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
