package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.RegisteredOp;
import com.astune.gyromancy.array.compile.opfactory.FactoryOpDefinition;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArgument;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArguments;
import com.astune.gyromancy.symbol.SecretText;
import com.astune.gyromancy.symbol.SecretTextSymbol;
import com.astune.gyromancy.symbol.SymbolCatalog;
import net.minecraft.resources.ResourceLocation;

import java.util.List;

/** A structural value decoded from one or more secret-text runes. */
@RegisteredOp
public final class SecretTextOp implements CompiledOp, ValueProvider {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "secret_text");

    public static final OpDefinition DEFINITION = FactoryOpDefinition.create(ID,
            (context, boundary, matchedInputs, inputs, arguments) ->
                    create(boundary, matchedInputs, inputs, arguments));

    private static CompileResult<CompiledOp> create(PositionedGlyph boundary,
                                                    List<OpInput> matchedInputs,
                                                    List<OpInput> inputs,
                                                    OpFactoryArguments arguments) {
        int mask = 0;
        ResourceLocation firstSecret = null;
        for (OpFactoryArgument argument : arguments.all("value")) {
            if (!(argument.originalInput() instanceof OpInput.Rune rune)) continue;
            SecretTextSymbol secret = SecretTextSymbol.fromId(rune.glyph().symbolId());
            if (secret == null) continue;
            if (firstSecret == null) firstSecret = secret.id();
            mask |= 1 << secret.type().ordinal();
        }
        int color = firstSecret == null
                ? SymbolCatalog.DEFAULT_GLYPH_COLOR : SymbolCatalog.glyphColorFor(firstSecret);
        return new CompileResult.Success<>(new SecretTextOp(
                boundary, matchedInputs, inputs, mask, color));
    }

    private final PositionedGlyph boundary;
    private final List<OpInput> matchedInputs;
    private final List<OpInput> inputs;
    private final double value;
    private final int color;

    private SecretTextOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                         List<OpInput> inputs, double value, int color) {
        this.boundary = boundary;
        this.matchedInputs = List.copyOf(matchedInputs);
        this.inputs = List.copyOf(inputs);
        this.value = value;
        this.color = color;
    }

    public static int valueFor(List<SecretText> bits) {
        int mask = 0;
        for (SecretText bit : bits) mask |= 1 << bit.ordinal();
        return mask;
    }

    public List<OpInput> matchedInputs() {
        return matchedInputs;
    }

    @Override
    public double provide() {
        return value;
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
    public ManaElements getCost() {
        return ManaElements.EMPTY;
    }

    @Override
    public int color() {
        return color;
    }
}
