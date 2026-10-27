package com.astune.gyromancy.array.compile;

import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.compile.operator.OpResolveContext;
import com.astune.gyromancy.compile.position.PositionOp;

import java.util.Collection;
import java.util.List;

/** Independent second-pass compiler for position structures. */
public final class PositionCompiler extends GroupCompiler {
    public static final int MAX_DEPTH = 1;

    public PositionCompiler() {
        this(com.astune.gyromancy.compile.position.PositionOpDefinitions.definitions());
    }

    public PositionCompiler(Collection<? extends OpDefinition> definitions) {
        super(definitions, MAX_DEPTH);
    }

    public CompileResult<CompiledOp> compile(OpInput.RawGroup rawGroup) {
        return compile(rawGroup, OpResolveContext.forPosition(
                rawGroup == null ? null : rawGroup.boundary()));
    }

    public CompileResult<CompiledOp> compile(OpInput.RawGroup rawGroup,
                                             OpResolveContext context) {
        if (rawGroup == null || rawGroup.boundary() == null
                || rawGroup.boundary().role() != SymbolRole.OUTER_CIRCLE) {
            return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                    "invalid_position_boundary",
                    "Position compilation requires a circle boundary")));
        }
        return compile(rawGroup.group(), context);
    }

    /** Compiles a preserved source group or forwards an already compiled PositionOp. */
    public CompileResult<CompiledOp> compile(OpInput input) {
        PositionedGlyph targetBoundary = input == null ? null : switch (input) {
            case OpInput.RawGroup rawGroup -> rawGroup.boundary();
            case OpInput.Op op -> op.operator().boundary();
            case OpInput.Rune ignored -> null;
        };
        return compile(input, OpResolveContext.forPosition(targetBoundary));
    }

    public CompileResult<CompiledOp> compile(OpInput input, OpResolveContext context) {
        if (input instanceof OpInput.Op op) {
            if (op.sourceGroup() != null) {
                return compile(new OpInput.RawGroup(op.sourceGroup(), List.of()), context);
            }
            if (op.operator() instanceof PositionOp position) {
                return new CompileResult.Success<>(position);
            }
        }
        return compileUnresolved(input, context);
    }

    private CompileResult<CompiledOp> compileUnresolved(OpInput input,
                                                        OpResolveContext context) {
        if (input instanceof OpInput.RawGroup rawGroup) return compile(rawGroup, context);
        return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                "missing_position_source_group",
                "Position compilation requires a position group input")));
    }
}
