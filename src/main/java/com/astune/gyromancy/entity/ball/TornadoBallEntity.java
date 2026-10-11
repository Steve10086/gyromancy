package com.astune.gyromancy.entity.ball;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.registry.ModEntities;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.Vec3;
import net.minecraft.resources.ResourceLocation;

/** A wind-element magic ball whose behaviour is supplied by its payload ops. */
public final class TornadoBallEntity extends MagicBallEntity {
    private static final ResourceLocation DISCARD_EFFECT =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "wind_tornado");
    private static final int DISCARD_EFFECT_COLOR = 0xFFB8F8FF;

    public TornadoBallEntity(EntityType<TornadoBallEntity> type, Level level) {
        super(type, level, ElementType.WIND);
    }

    public TornadoBallEntity(Level level, Vec3 pos, Vec3 velocity, Vec3 acceleration, float size) {
        super(ModEntities.TORNADO_BALL.get(), level, ElementType.WIND, velocity, acceleration);
        setBallSize(size);
        setPos(pos);
    }

    @Override
    protected ResourceLocation discardEffectId() {
        return DISCARD_EFFECT;
    }

    @Override
    protected int discardEffectColor() {
        return DISCARD_EFFECT_COLOR;
    }
}
