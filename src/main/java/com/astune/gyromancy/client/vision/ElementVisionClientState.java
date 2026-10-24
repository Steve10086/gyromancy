package com.astune.gyromancy.client.vision;

import com.astune.gyromancy.network.SyncElementVisionPacket;
import net.minecraft.core.BlockPos;

import java.util.ArrayList;
import java.util.List;

public final class ElementVisionClientState {

    public static final Snapshot EMPTY =
            new Snapshot(BlockPos.ZERO, -1, 20, 16, List.of());

    private static volatile Snapshot current = EMPTY;

    private ElementVisionClientState() {}

    public static Snapshot current() {
        return current;
    }

    public static void accept(SyncElementVisionPacket packet) {
        if (packet.revision() < current.revision()) return;

        List<Cell> cells = new ArrayList<>(packet.entries().size());
        for (SyncElementVisionPacket.Entry entry : packet.entries()) {
            BlockPos pos = packet.origin().offset(entry.dx(), entry.dy(), entry.dz());
            cells.add(new Cell(pos, entry.lodSize(), entry.counts().clone()));
        }
        current = new Snapshot(
                packet.origin(),
                packet.revision(),
                packet.targetPerCell(),
                packet.nearDistance(),
                List.copyOf(cells));
    }

    public static void clear() {
        current = EMPTY;
    }

    public record Snapshot(
            BlockPos origin,
            int revision,
            int targetPerCell,
            int nearDistance,
            List<Cell> cells
    ) {}

    public record Cell(BlockPos pos, int lodSize, byte[] counts) {
        public Cell {
            counts = counts.clone();
        }
    }
}
