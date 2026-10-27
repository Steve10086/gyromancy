package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.opfactory.FactoryOpDefinition;
import com.astune.gyromancy.array.compile.RegisteredOp;
import net.minecraft.resources.ResourceLocation;

/** Global definitions and compile-time input resolution for MomentumOp. */
@RegisteredOp(definitions = {"MOTION_DEFINITION"})
public final class MomentumDefinitions {
    public static final ResourceLocation MOTION_DEFINITION_ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "momentum_motion");

    private MomentumDefinitions() {}

    public static final OpDefinition MOTION_DEFINITION = FactoryOpDefinition.create(
            MOTION_DEFINITION_ID,
            (context, boundary, matchedInputs, inputs, arguments) ->
                    MomentumOp.create(boundary, matchedInputs, inputs, arguments));
}
