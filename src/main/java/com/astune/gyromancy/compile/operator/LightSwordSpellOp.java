package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.effect.InstantEffect;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.compile.CompileDiagnostic;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.opfactory.FactoryOpDefinition;
import com.astune.gyromancy.array.compile.opfactory.OpFactoryArguments;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.RegisteredOp;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import com.astune.gyromancy.array.runtime.RuntimeHandle;
import com.astune.gyromancy.entity.projectile.LightSwordLogic;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.phys.Vec3;

import java.util.List;
import java.util.Map;

/** A star + motion instant spell with no accepted modifiers or child structures. */
@RegisteredOp
public final class LightSwordSpellOp extends EntityEffectOp {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "light_sword");
    public static final OpDefinition DEFINITION = FactoryOpDefinition.create(ID,
            (context, boundary, matchedInputs, inputs, arguments) ->
                    LightSwordSpellOp.create(boundary, matchedInputs, inputs, arguments));

    private LightSwordSpellOp(PositionedGlyph boundary, List<OpInput> matchedInputs,
                              List<OpInput> inputs) {
        super(ID, ElementType.LIGHT, boundary, matchedInputs, inputs);
    }

    public static CompileResult<CompiledOp> create(PositionedGlyph boundary,
                                                  List<OpInput> matchedInputs,
                                                  List<OpInput> inputs,
                                                  OpFactoryArguments arguments) {
        if (arguments.count("star") != 1 || arguments.count("motion") != 1) {
            return new CompileResult.Failure<>(List.of(new CompileDiagnostic(
                    "definition_rejected", "Light sword requires only star and motion")));
        }
        return new CompileResult.Success<>(new LightSwordSpellOp(boundary, matchedInputs, inputs));
    }

    @Override
    public LightSwordSpellOp copyWithInputs(List<OpInput> inputs) {
        return new LightSwordSpellOp(boundary(), matchedInputs(), inputs);
    }

    @Override
    public ManaElements getCost() { return elementCost(20.0); }

    @Override
    public RuntimeHandle activate(OpRuntimeContext context) {
        SummonParameters summon = summonParameters(context);
        new InstantEffect(context.level(), summon.position(), summon.size(), summon.facing(),
                List.of(new SummonLightSwordOp(summon.size()))).executeOnce();
        return instantHandle(context);
    }

    @Override
    public boolean isAlive(OpRuntimeContext context, Map<String, Object> scratchData) {
        return instantAlive(context, scratchData, LightSwordLogic.LIFETIME);
    }

    /** Captures the source array geometry once; later array movement cannot steer the sword. */
    public SummonParameters summonParameters(OpRuntimeContext context) {
        float size = scale(context);
        Vec3 facing = LightSwordLogic.direction(context.normalFor(boundary()));
        // The sword starts at its own boundary, never at the array root or an
        // activation origin supplied by a parent effect.
        Vec3 base = context.livePositionFor(boundary());
        Vec3 position = base.add(facing.scale(size));
        return new SummonParameters(position, size, facing);
    }

    public record SummonParameters(Vec3 position, float size, Vec3 facing) {}

    @Override
    public void deactivate(OpRuntimeContext context, Map<String, Object> scratchData) {
        // The independent sword keeps its own lifetime after this instant finishes.
    }
}
