package com.astune.gyromancy.array.compile;

import com.astune.gyromancy.compile.operator.CompiledOp;

import java.util.ArrayList;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;

/**
 * First-stage replacement pass. It rewrites factory-bound operators from the
 * real static structure before the legacy local compiler runs. Operators which
 * are not factory-bound are left untouched.
 */
public final class FactoryRuntimeParser {
    private final Map<CompiledOp, CompileResult<CompiledOp>> cache = new IdentityHashMap<>();

    public CompileResult<CompiledArray> parse(CompiledArray model) {
        CompileResult<CompiledOp> root = rewrite(model.root());
        if (root instanceof CompileResult.Failure<CompiledOp> failure) {
            return new CompileResult.Failure<>(failure.diagnostics());
        }
        return new CompileResult.Success<>(new CompiledArray(
                ((CompileResult.Success<CompiledOp>) root).value(),
                model.rootCircleGlyph(),
                model.boundGlyphs(),
                model.color(),
                model.wirelessDependencyKeys(),
                model.manaElements()));
    }

    private CompileResult<CompiledOp> rewrite(CompiledOp operator) {
        CompileResult<CompiledOp> cached = cache.get(operator);
        if (cached != null) return cached;

        List<OpInput> rewritten = new ArrayList<>(operator.inputs().size());
        boolean changed = false;
        for (OpInput input : operator.inputs()) {
            if (!(input instanceof OpInput.Op child)) {
                rewritten.add(input);
                continue;
            }
            CompileResult<CompiledOp> resolved = rewrite(child.operator());
            if (resolved instanceof CompileResult.Failure<CompiledOp> failure) {
                cache.put(operator, failure);
                return failure;
            }
            CompiledOp replacement = ((CompileResult.Success<CompiledOp>) resolved).value();
            if (replacement != child.operator()) {
                changed = true;
                rewritten.add(new OpInput.Op(replacement, child.sourceGroup()));
            } else {
                rewritten.add(input);
            }
        }

        CompiledOp rebuilt = changed ? operator.copyWithInputs(List.copyOf(rewritten)) : operator;
        if (changed && rebuilt == operator) {
            CompileResult<CompiledOp> failure = new CompileResult.Failure<>(List.of(
                    new CompileDiagnostic("factory_child_not_replaceable",
                            "Operator " + operator.getClass().getName()
                                    + " replaced a child but copyWithInputs returned itself")));
            cache.put(operator, failure);
            return failure;
        }

        CompileResult<CompiledOp> result;
        if (rebuilt instanceof FactoryRuntimeOp factory && factory.needsFactoryResolution()) {
            result = factory.resolveFactory();
        } else {
            result = new CompileResult.Success<>(rebuilt);
        }
        cache.put(operator, result);
        return result;
    }
}
