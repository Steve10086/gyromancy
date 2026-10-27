package com.astune.gyromancy.compile.vector;

import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.CompileDiagnostic;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArgument;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArguments;

import java.util.ArrayList;
import java.util.List;

/** Converts factory-bound vector arguments into composition inputs. */
final class VectorInputCompiler {
    private VectorInputCompiler() {}

    static CompileResult<List<VectorComposition.Input>> boundAll(
            PositionedGlyph boundary, OpFactoryArguments arguments) {
        List<VectorComposition.Input> result = new ArrayList<>(
                boundDirect(boundary, arguments));
        CompileResult<List<VectorComposition.Input>> grouped = boundGroups(arguments);
        if (grouped instanceof CompileResult.Failure<List<VectorComposition.Input>> failure) {
            return new CompileResult.Failure<>(failure.diagnostics());
        }
        result.addAll(((CompileResult.Success<List<VectorComposition.Input>>) grouped).value());
        return new CompileResult.Success<>(List.copyOf(result));
    }

    static List<VectorComposition.Input> boundDirect(PositionedGlyph boundary,
                                                      OpFactoryArguments arguments) {
        List<VectorComposition.Input> result = new ArrayList<>();
        for (String name : List.of("arrow", "arrow_up")) {
            for (OpFactoryArgument argument : arguments.all(name)) {
                if (!(argument.originalInput() instanceof OpInput.Rune rune)) continue;
                StaticVectorDefinition.vectorFor(name, boundary, rune.glyph())
                        .ifPresent(vector -> result.add(new VectorComposition.Input(
                                vector, mode(name))));
            }
        }
        return result;
    }

    static CompileResult<List<VectorComposition.Input>> boundGroups(
            OpFactoryArguments arguments) {
        List<VectorComposition.Input> result = new ArrayList<>();
        for (String name : List.of("compiled", "raw")) {
            for (OpFactoryArgument argument : arguments.all(name)) {
                if (!(argument.compiled() instanceof VectorOp vector)) {
                    return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                            "missing_vector_source_group",
                            "Vector parameter did not compile as a VectorOp")));
                }
                result.add(new VectorComposition.Input(
                        vector, VectorComposition.Mode.DIRECT));
            }
        }
        return new CompileResult.Success<>(List.copyOf(result));
    }

    private static VectorComposition.Mode mode(String runeName) {
        return "arrow".equals(runeName)
                ? VectorComposition.Mode.TANGENTIAL
                : VectorComposition.Mode.DIRECT;
    }
}
