package com.astune.gyromancy.compile.vector;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.opfactory.FactoryOpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import net.minecraft.resources.ResourceLocation;

import java.util.List;

final class StaticRotationVectorDefinition {
    static final ResourceLocation ID = ResourceLocation.fromNamespaceAndPath(
            Gyromancy.MODID, "vector_static_rotation");

    static final OpDefinition DEFINITION = FactoryOpDefinition.create(ID,
            (context, boundary, matchedInputs, inputs, arguments) -> {
                CompileResult<List<VectorComposition.Input>> resolved =
                        VectorInputCompiler.boundAll(boundary, arguments);
                if (resolved instanceof CompileResult.Failure<
                        List<VectorComposition.Input>> failure) {
                    return new CompileResult.Failure<>(failure.diagnostics());
                }
                return new CompileResult.Success<>(new StaticRotationVectorOp(
                        ID, boundary, inputs, 0,
                        ((CompileResult.Success<List<VectorComposition.Input>>) resolved)
                                .value(),
                        VectorDefinitionSupport.containsRune(inputs, "curl"),
                        VectorOp.secretScale(inputs),
                        VectorDefinitionSupport.containsRune(inputs, "revert")));
            });

    private StaticRotationVectorDefinition() {}
}
