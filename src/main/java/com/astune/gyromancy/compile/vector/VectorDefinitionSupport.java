package com.astune.gyromancy.compile.vector;

import com.astune.gyromancy.array.compile.OpInput;

import java.util.List;

final class VectorDefinitionSupport {
    private VectorDefinitionSupport() {}

    static boolean containsRune(List<OpInput> inputs, String name) {
        return inputs.stream()
                .filter(OpInput.Rune.class::isInstance)
                .map(OpInput.Rune.class::cast)
                .anyMatch(rune -> name.equals(rune.symbolName()));
    }
}
