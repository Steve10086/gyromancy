package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.field.CircularFieldShape;
import com.astune.gyromancy.api.field.MagicFieldShape;
import com.astune.gyromancy.api.field.RectangularFieldShape;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.CompileDiagnostic;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.RegisteredOp;
import com.astune.gyromancy.array.compile.SequenceNode;
import com.astune.gyromancy.array.compile.opfactory.FactoryOpDefinition;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArguments;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArgument;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import com.astune.gyromancy.array.runtime.OpRuntimeFailure;
import com.astune.gyromancy.symbol.SecretText;
import com.astune.gyromancy.symbol.SymbolCatalog;
import net.minecraft.resources.ResourceLocation;

import java.util.List;
import java.util.Optional;

/** Selects the immutable shape used by a magic field from three secret-text values. */
@RegisteredOp
public final class ShapeOp implements CompiledOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "field_shape");

    public static final OpDefinition DEFINITION = FactoryOpDefinition.create(ID,
            (context, boundary, matchedInputs, inputs, arguments) ->
                    create(boundary, matchedInputs, inputs, arguments));

    private enum Kind {
        RECTANGULAR,
        CIRCULAR
    }

    private final PositionedGlyph boundary;
    private final List<OpInput> matchedInputs;
    private final List<OpInput> inputs;
    private final Kind kind;
    private final Optional<MagicFieldShape> materializedShape;
    private final int color;

    private ShapeOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                    List<OpInput> inputs, Kind kind,
                    Optional<MagicFieldShape> materializedShape) {
        this.boundary = boundary;
        this.matchedInputs = List.copyOf(matchedInputs);
        this.inputs = List.copyOf(inputs);
        this.kind = kind;
        this.materializedShape = materializedShape == null
                ? Optional.empty() : materializedShape;
        this.color = SymbolCatalog.glyphColorFor(ResourceLocation.fromNamespaceAndPath(
                Gyromancy.MODID, "fix"));
    }

    private static CompileResult<CompiledOp> create(PositionedGlyph boundary,
                                                     List<OpInput> matchedInputs,
                                                     List<OpInput> inputs,
                                                     OpFactoryArguments arguments) {
        boolean split = arguments.has("split");
        boolean circular = arguments.has("circular");
        if (split == circular) {
            return failure("invalid_field_shape",
                    "Field shape requires either split or one empty outer-circle selector");
        }

        Double length = value(arguments, "length");
        Double width = value(arguments, "width");
        Double height = value(arguments, "height");
        if (length == null || width == null || height == null) {
            return failure("invalid_field_shape",
                    "Field shape requires three SecretTextOp size values");
        }

        Kind kind = circular ? Kind.CIRCULAR : Kind.RECTANGULAR;
        MagicFieldShape shape = kind == Kind.CIRCULAR
                ? new CircularFieldShape(toSize(length), toSize(width), toSize(height))
                : new RectangularFieldShape(toSize(length), toSize(width), toSize(height));
        return new CompileResult.Success<>(new ShapeOp(
                boundary, matchedInputs, inputs, kind, Optional.of(shape)));
    }

    private static Double value(
            OpFactoryArguments arguments, String name) {
        OpFactoryArgument argument = arguments.first(name).orElse(null);
        if (argument == null || !(argument.compiled() instanceof SecretTextOp value)) {
            return null;
        }
        return value.provide();
    }

    public static float sizeForBits(List<SecretText> bits) {
        return toSize(SecretTextOp.valueFor(bits));
    }

    private static float toSize(double rawValue) {
        double size = rawValue / 4.0;
        return (float) Math.min(RectangularFieldShape.MAX_SIZE,
                Math.max(0.0, size));
    }

    /** True for the empty outer-circle shape selector. */
    public static boolean isCircularSelector(GroupNode group) {
        return group != null
                && group.boundary() != null
                && group.boundary().role() == SymbolRole.OUTER_CIRCLE
                && group.body() instanceof SequenceNode sequence
                && sequence.children().isEmpty();
    }

    public List<OpInput> matchedInputs() {
        return matchedInputs;
    }

    public Optional<MagicFieldShape> materializedShape() {
        return materializedShape;
    }

    @Override
    public ShapeOp copyWithInputs(List<OpInput> inputs) {
        return new ShapeOp(boundary, matchedInputs, inputs, kind, materializedShape);
    }

    /**
     * Resolves this op into its immutable shape. Factory-built shapes are
     * already materialized; the fallback is retained for direct construction.
     */
    public Optional<MagicFieldShape> resolveShape(OpRuntimeContext context) {
        if (materializedShape.isPresent()) return materializedShape;
        OpRuntimeFailure.terminate(context, this, OpRuntimeFailure.Kind.RUNTIME_ERROR,
                "Field shape has no materialized dimensions");
        return Optional.empty();
    }

    @Override
    public ResourceLocation id() {
        return ID;
    }

    @Override
    public PositionedGlyph boundary() {
        return boundary;
    }

    @Override
    public List<OpInput> inputs() {
        return inputs;
    }

    @Override
    public int color() {
        return color;
    }

    private static CompileResult<CompiledOp> failure(String code, String message) {
        return new CompileResult.Failure<>(List.of(new CompileDiagnostic(code, message)));
    }
}
