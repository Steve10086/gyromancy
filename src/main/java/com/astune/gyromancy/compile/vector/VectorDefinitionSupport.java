package com.astune.gyromancy.compile.vector;

import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.VectorCompiler;

import java.util.List;

final class VectorDefinitionSupport {
    private VectorDefinitionSupport() {}

    static VectorCompiler compiler() {
        return new VectorCompiler(VectorOpDefinitions.definitions());
    }

    static boolean containsRune(List<OpInput> inputs, String name) {
        return inputs.stream()
                .filter(OpInput.Rune.class::isInstance)
                .map(OpInput.Rune.class::cast)
                .anyMatch(rune -> name.equals(rune.symbolName()));
    }
}
