package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.opfactory.FactoryOpDefinition;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArgument;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.RegisteredOp;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import com.astune.gyromancy.symbol.SymbolCatalog;
import net.minecraft.resources.ResourceLocation;

import java.util.ArrayList;
import java.util.List;

/** Attaches entity effects which are emitted when the owning effect is discarded. */
@RegisteredOp
public final class OnDiscardOp implements CompiledOp, EntityPayloadContributor {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "on_discard");
    private static final ResourceLocation CROSS_SYMBOL =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "cross");

    public static final OpDefinition DEFINITION = FactoryOpDefinition.create(ID,
            (context, boundary, matchedInputs, inputs, arguments) -> {
                List<OpInput> effects = arguments.all("effects").stream()
                        .map(OpFactoryArgument::originalInput)
                        .toList();
                return new CompileResult.Success<>(new OnDiscardOp(
                        boundary, matchedInputs, inputs, effects));
            });

    private final PositionedGlyph boundary;
    private final List<OpInput> matchedInputs;
    private final List<OpInput> inputs;
    private final List<OpInput> discardInputs;
    private final List<Integer> discardIndices;

    private OnDiscardOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                        List<OpInput> inputs, List<OpInput> discardInputs) {
        this.boundary = boundary;
        this.matchedInputs = List.copyOf(matchedInputs);
        this.inputs = List.copyOf(inputs);
        this.discardInputs = List.copyOf(discardInputs);
        this.discardIndices = indicesOf(this.inputs, this.discardInputs);
    }

    private static List<Integer> indicesOf(List<OpInput> inputs, List<OpInput> targets) {
        List<Integer> indices = new ArrayList<>();
        for (OpInput target : targets) {
            int index = -1;
            for (int i = 0; i < inputs.size(); i++) {
                if (inputs.get(i) == target) {
                    index = i;
                    break;
                }
            }
            indices.add(index);
        }
        return List.copyOf(indices);
    }

    @Override
    public OnDiscardOp copyWithInputs(List<OpInput> inputs) {
        List<OpInput> effects = new ArrayList<>(discardIndices.size());
        for (int index : discardIndices) {
            if (index < 0 || index >= inputs.size()
                    || !(inputs.get(index) instanceof OpInput.Op)) {
                throw new IllegalStateException("OnDiscard effect binding moved");
            }
            effects.add(inputs.get(index));
        }
        return new OnDiscardOp(boundary, matchedInputs, inputs, effects);
    }

    /** Static child structure, resolved only when this handler is triggered. */
    public List<OpInput> discardInputs() {
        return discardInputs;
    }

    public List<OpInput> matchedInputs() {
        return matchedInputs;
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
    public int color() {
        return SymbolCatalog.glyphColorFor(CROSS_SYMBOL);
    }

    @Override
    public void contributeEntityPayloads(List<EntityPayload> payloads, OpRuntimeContext context) {
        payloads.add(new OnDiscardPayload(new OnDiscardContent(discardInputs, null), this));
    }
}
