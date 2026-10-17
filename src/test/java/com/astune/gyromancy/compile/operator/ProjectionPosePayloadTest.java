package com.astune.gyromancy.compile.operator;

import net.minecraft.nbt.CompoundTag;
import org.junit.jupiter.api.Test;

import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;

class ProjectionPosePayloadTest {
    @Test
    void payloadCodecRoundTripsRoutingIdentity() {
        UUID arrayId = UUID.randomUUID();
        ProjectionPosePayload payload = new ProjectionPosePayload(
                arrayId, 2, 3, MomentumOp.UpdateMode.SNAPSHOT);

        CompoundTag saved = payload.savePayload();
        ProjectionPosePayload loaded = assertInstanceOf(ProjectionPosePayload.class,
                EntityPayload.loadPayload(saved).orElseThrow());

        assertEquals(ProjectionPosePayload.ID, loaded.typeId());
        assertEquals(arrayId, loaded.arrayId());
        assertEquals(2, loaded.positionIndex());
        assertEquals(3, loaded.slot());
        assertEquals(MomentumOp.UpdateMode.SNAPSHOT, loaded.updateMode());
    }

    @Test
    void updateModeDefaultsToDynamicWhenAbsent() {
        UUID arrayId = UUID.randomUUID();
        CompoundTag data = new CompoundTag();
        data.putString("array_id", arrayId.toString());
        data.putInt("position_index", 0);
        data.putInt("slot", 1);
        CompoundTag tag = new CompoundTag();
        tag.putString("type", ProjectionPosePayload.ID.toString());
        tag.put("data", data);

        ProjectionPosePayload loaded = assertInstanceOf(ProjectionPosePayload.class,
                EntityPayload.loadPayload(tag).orElseThrow());

        assertEquals(MomentumOp.UpdateMode.DYNAMIC, loaded.updateMode());
        assertEquals(0, loaded.positionIndex());
        assertEquals(1, loaded.slot());
    }
}
