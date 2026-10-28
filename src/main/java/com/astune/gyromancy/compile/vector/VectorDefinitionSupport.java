package com.astune.gyromancy.compile.vector;

import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArgument;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArguments;
import com.astune.gyromancy.symbol.SecretTextSymbol;

final class VectorDefinitionSupport {
    private VectorDefinitionSupport() {}

    static double secretScale(OpFactoryArguments arguments) {
        int mask = 0;
        for (OpFactoryArgument argument : arguments.all("scale")) {
            if (!(argument.originalInput() instanceof OpInput.Rune rune)) continue;
            SecretTextSymbol secret = SecretTextSymbol.fromId(rune.glyph().symbolId());
            if (secret == null) continue;
            mask |= 1 << secret.type().ordinal();
        }
        if (mask == 0) return 1.0;
        int size = mask >> 1;
        if (size == 0) return 1.0;
        return (mask & 1) != 0 ? 1.0 / size : size;
    }
}
