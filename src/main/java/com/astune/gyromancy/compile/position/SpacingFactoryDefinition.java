package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.array.compile.CompileDiagnostic;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.opfactory.FactoryOpDefinition;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArgument;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArguments;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryParameter;
import com.astune.gyromancy.array.compile.opfactory.OpFactorySchema;
import com.astune.gyromancy.compile.operator.ShapeOp;
import com.astune.gyromancy.compile.vector.VectorOp;
import com.astune.gyromancy.symbol.SecretText;
import com.astune.gyromancy.symbol.SecretTextSymbol;
import net.minecraft.resources.ResourceLocation;

import java.util.List;

/** Static factory definition for the migrated Spacing parameter layout. */
public final class SpacingFactoryDefinition {
    private static final ResourceLocation FIX = id("fix");
    private static final ResourceLocation REVERT = id("revert");
    private static final ResourceLocation SPLIT = id("split");

    private static final OpFactorySchema SCHEMA = OpFactorySchema.builder()
            .parameter(OpFactoryParameter.rune("fix", FIX, 1, 1))
            .parameter(OpFactoryParameter.secretText("quantity", 1, Integer.MAX_VALUE))
            .parameter(OpFactoryParameter.rune("revert", REVERT, 0, Integer.MAX_VALUE))
            .parameter(OpFactoryParameter.rune("split", SPLIT, 0, Integer.MAX_VALUE))
            .parameter(OpFactoryParameter.shape("shape", 0, 1))
            .parameter(OpFactoryParameter.vector("vector", 0, 1))
            .queue("structure", "shape", "vector")
            .build();

    public static final OpDefinition INSTANCE = FactoryOpDefinition.builder(SpacingOp.ID)
            .schema(SCHEMA)
            .compile((context, boundary, matchedInputs, inputs, arguments) -> {
                CompileResult<SpacingFactoryBinding> binding = binding(arguments);
                if (binding instanceof CompileResult.Failure<SpacingFactoryBinding> failure) {
                    return new CompileResult.Failure<>(failure.diagnostics());
                }
                return new CompileResult.Success<>(SpacingOp.fromFactory(
                        boundary, matchedInputs, inputs,
                        ((CompileResult.Success<SpacingFactoryBinding>) binding).value()));
            })
            .build();

    private SpacingFactoryDefinition() {}

    private static CompileResult<SpacingFactoryBinding> binding(OpFactoryArguments arguments) {
        long quantity = 0L;
        for (OpFactoryArgument argument : arguments.all("quantity")) {
            SecretTextSymbol secret = SecretTextSymbol.fromId(
                    ((OpInput.Rune) argument.originalInput()).glyph().symbolId());
            if (secret == null) {
                return failure("invalid_spacing_quantity",
                        "Spacing quantity must be a secret-text rune");
            }
            SecretText type = secret.type();
            quantity += type.ordinal() + 1L;
        }
        if (quantity <= 0L) {
            return failure("missing_spacing_quantity",
                    "Spacing requires at least one secret-text rune");
        }
        if (quantity > Integer.MAX_VALUE) {
            return failure("spacing_quantity_too_large",
                    "Spacing quantity exceeds the supported limit");
        }

        boolean reverted = !arguments.all("revert").isEmpty();
        boolean uniform = !arguments.all("split").isEmpty();
        OpFactoryArgument shapeArgument = arguments.first("shape").orElse(null);
        OpFactoryArgument vectorArgument = arguments.first("vector").orElse(null);
        ShapeOp shape = shapeArgument == null
                ? null : (ShapeOp) shapeArgument.compiled();
        VectorOp vector = vectorArgument == null
                ? null : (VectorOp) vectorArgument.compiled();
        if (shapeArgument != null && shape == null) {
            return failure("invalid_spacing_shape",
                    "Factory shape parameter did not compile as a ShapeOp");
        }
        if (vectorArgument != null && vector == null) {
            return failure("invalid_spacing_vector",
                    "Factory vector parameter did not compile as a VectorOp");
        }
        return new CompileResult.Success<>(new SpacingFactoryBinding(
                shape, vector, quantity, reverted, uniform));
    }

    private static ResourceLocation id(String path) {
        return ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, path);
    }

    private static <T> CompileResult<T> failure(String code, String message) {
        return new CompileResult.Failure<>(List.of(new CompileDiagnostic(code, message)));
    }
}
