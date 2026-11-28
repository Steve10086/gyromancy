package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.array.compile.OpDefinition;

import java.util.List;

/** Explicit definition set supplied to PositionCompiler. */
public final class PositionOpDefinitions {
    private PositionOpDefinitions() {}

    public static List<OpDefinition> definitions() {
        return List.of(
                SpacingFactoryDefinition.INSTANCE,
                TowardOriginOp.DEFINITION,
                EngagingOp.DEFINITION,
                DirectionOp.DEFINITION,
                RandomDirectionOp.DEFINITION,
                PositionSubtractOp.DEFINITION,
                PositionAddOp.DEFINITION
        );
    }
}
