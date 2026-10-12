package com.astune.gyromancy.entity.ball;

import com.astune.gyromancy.api.effect.MagicFusionEvent;

/** Creates a huge fireball at the detection point and transfers the source state. */
public final class HugeFireballFusionEvent implements MagicFusionEvent<FireballFusionContext> {
    @Override
    public void trigger(FireballFusionContext context) {
        FireballEntity source = context.fireball();
        HugeFireballEntity huge = new HugeFireballEntity(
                source.level(), context.position(), context.hugeFireballLevel());
        if (context.spawnTransferred(huge)) source.dissolve();
    }
}
