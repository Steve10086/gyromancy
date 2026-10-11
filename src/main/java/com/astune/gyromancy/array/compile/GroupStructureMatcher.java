package com.astune.gyromancy.array.compile;

import com.astune.gyromancy.api.symbol.SymbolRole;

import java.util.Optional;

/** Structural helpers for matching nested array groups. */
public final class GroupStructureMatcher {
    private GroupStructureMatcher() {}

    /**
     * Returns the group remaining after removing the outer {@code layers - 1}
     * circles, provided the structure begins with at least {@code layers}
     * concentric outer-circle groups. Every removed layer must contain exactly
     * one direct child, and that child must itself be an outer circle.
     */
    public static Optional<GroupNode> moreThanNLayer(GroupNode structure, int layers) {
        if (structure == null || layers < 1) return Optional.empty();
        GroupNode current = structure;
        for (int removed = 0; removed < layers - 1; removed++) {
            if (!isOuterCircle(current)) return Optional.empty();
            Optional<GroupNode> nested = soleOuterCircleChild(current);
            if (nested.isEmpty()) return Optional.empty();
            current = nested.get();
        }
        return isOuterCircle(current) ? Optional.of(current) : Optional.empty();
    }

    /** Returns the sole direct outer-circle child when the structure has exactly one child. */
    public static Optional<GroupNode> soleOuterCircleChild(GroupNode structure) {
        if (structure == null || !(structure.body() instanceof SequenceNode sequence)
                || sequence.children().size() != 1
                || !(sequence.children().getFirst() instanceof GroupNode nested)
                || !isOuterCircle(nested)) {
            return Optional.empty();
        }
        return Optional.of(nested);
    }

    private static boolean isOuterCircle(GroupNode group) {
        return group != null && group.boundary() != null
                && group.boundary().role() == SymbolRole.OUTER_CIRCLE;
    }
}
