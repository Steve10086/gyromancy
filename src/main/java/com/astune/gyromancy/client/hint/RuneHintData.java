package com.astune.gyromancy.client.hint;

import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.hint.SyntaxModel;
import net.minecraft.resources.ResourceLocation;

import java.util.Optional;

/** Acquisition result consumed by the presentation layer. */
public record RuneHintData(
        ResourceLocation symbolId,
        SymbolRole role,
        Optional<SyntaxModel.Hover> hint
) {
    public RuneHintData {
        hint = hint == null ? Optional.empty() : hint;
        role = role == null ? SymbolRole.UNKNOWN : role;
    }

    public static RuneHintData runeOnly(ResourceLocation symbolId, SymbolRole role) {
        return new RuneHintData(symbolId, role, Optional.empty());
    }

    public boolean hasStructure() {
        return hint.isPresent();
    }
}
