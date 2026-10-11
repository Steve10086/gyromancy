package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.array.compile.CompileDiagnostic;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.PositionCompiler;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.compile.operator.OpResolveContext;

import java.util.ArrayList;
import java.util.List;

/** Shared nested-group forwarding for definitions that consume PositionOps. */
public final class PositionInputCompiler {
    private PositionInputCompiler() {}

    public static CompileResult<List<PositionOp>> groups(List<OpInput> inputs,
                                                         PositionCompiler compiler) {
        return groups(inputs, compiler, OpResolveContext.forPosition(null));
    }

    public static CompileResult<List<PositionOp>> groups(List<OpInput> inputs,
                                                         PositionCompiler compiler,
                                                         OpResolveContext context) {
        CompileResult<List<OpInput.Op>> compiledGroups = compileGroups(inputs, compiler, context);
        if (compiledGroups instanceof CompileResult.Failure<List<OpInput.Op>> failure) {
            return new CompileResult.Failure<>(failure.diagnostics());
        }
        return new CompileResult.Success<>(((CompileResult.Success<List<OpInput.Op>>) compiledGroups)
                .value().stream()
                .map(input -> (PositionOp) input.operator())
                .toList());
    }

    /** Compiles direct group inputs and retains their source groups for later forwarding. */
    public static CompileResult<List<OpInput.Op>> compileGroups(
            List<OpInput> inputs, PositionCompiler compiler, OpResolveContext context) {
        List<PositionOp> result = new ArrayList<>();
        for (OpInput input : inputs) {
            if (!(input instanceof OpInput.RawGroup) && !(input instanceof OpInput.Op)) continue;

            CompileResult<CompiledOp> compiled = compiler.compile(input, context);
            if (compiled instanceof CompileResult.Success<CompiledOp> success
                    && success.value() instanceof PositionOp position) {
                result.add(position);
            } else if (input instanceof OpInput.Op op
                    && op.operator() instanceof PositionOp position) {
                result.add(position);
            } else {
                Gyromancy.LOGGER.debug("[Position] group rejected input={} result={}",
                        describe(input), compiled);
                if (compiled instanceof CompileResult.Failure<CompiledOp> failure) {
                    return new CompileResult.Failure<>(failure.diagnostics());
                }
                return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                        "missing_position_source_group",
                        "Position compilation requires a position group input")));
            }
        }

        List<OpInput.Op> compiledInputs = new ArrayList<>(result.size());
        int positionIndex = 0;
        for (OpInput input : inputs) {
            if (!(input instanceof OpInput.RawGroup) && !(input instanceof OpInput.Op)) continue;
            PositionOp position = result.get(positionIndex++);
            GroupNode sourceGroup = switch (input) {
                case OpInput.RawGroup raw -> raw.group();
                case OpInput.Op op -> op.sourceGroup();
                case OpInput.Rune ignored -> null;
            };
            compiledInputs.add(new OpInput.Op(position, sourceGroup));
        }
        return new CompileResult.Success<>(List.copyOf(compiledInputs));
    }

    private static String describe(OpInput input) {
        return switch (input) {
            case OpInput.RawGroup raw -> "RawGroup(" + raw.boundary().symbolId().getPath()
                    + "#" + raw.boundary().glyphId() + ")";
            case OpInput.Op op -> "Op(" + op.operator().getClass().getSimpleName() + ")";
            case OpInput.Rune rune -> "Rune(" + rune.symbolName() + ")";
        };
    }
}
