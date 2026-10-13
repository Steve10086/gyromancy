package com.astune.gyromancy.client.entity;

import com.astune.gyromancy.entity.ball.FireballColorLevels;
import com.astune.gyromancy.entity.ball.HugeFireballEntity;
import net.minecraft.client.renderer.entity.EntityRendererProvider;

/** Uses the standard element-ball renderer with the fireball Photon effect. */
public final class HugeFireballRenderer extends ElementBallRenderer<HugeFireballEntity> {
    public HugeFireballRenderer(EntityRendererProvider.Context context) {
        super(context, "fire_ball_large", FireballColorLevels.colorForLevel(1));
    }

    @Override
    protected int color(HugeFireballEntity entity) {
        return FireballColorLevels.colorForLevel(entity.fixedLevel());
    }
}
