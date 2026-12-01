package com.astune.gyromancy.registry;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.canvas.StampCanvasMaterial;
import com.astune.gyromancy.api.ink.PenProperties;
import com.astune.gyromancy.array.spell.SpellArrayConfig;
import com.astune.gyromancy.block.StoredCanvasData;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.item.CompassContents;
import com.astune.gyromancy.wand.WandContents;
import com.astune.gyromancy.wand.WandShardContents;
import com.astune.gyromancy.wand.WandSlotSnapshots;
import com.astune.painter.api.CanvasData;
import com.astune.painter.api.CanvasFace;
import com.mojang.serialization.Codec;
import net.minecraft.core.Direction;
import net.minecraft.core.component.DataComponentType;
import net.minecraft.core.registries.Registries;
import net.minecraft.network.codec.ByteBufCodecs;
import net.minecraft.resources.ResourceLocation;
import net.neoforged.neoforge.registries.DeferredRegister;

import java.util.function.Supplier;

/**
 * DataComponentType registrations for Gyromancy items.
 * Data components store ink type, pen properties, and other item state.
 */
public final class ModDataComponents {

    private ModDataComponents() {}

    public static final DeferredRegister<DataComponentType<?>> DATA_COMPONENTS =
            DeferredRegister.create(Registries.DATA_COMPONENT_TYPE, Gyromancy.MODID);

    /** Stores the ink type identifier on ink bottle items */
    public static final Supplier<DataComponentType<ResourceLocation>> INK_TYPE =
            DATA_COMPONENTS.register("ink_type", () ->
                    DataComponentType.<ResourceLocation>builder()
                            .persistent(ResourceLocation.CODEC)
                            .networkSynchronized(ResourceLocation.STREAM_CODEC)
                            .build()
            );

    /** Stores pen properties on pen/brush items */
    public static final Supplier<DataComponentType<PenProperties>> PEN_PROPERTIES =
            DATA_COMPONENTS.register("pen_properties", () ->
                    DataComponentType.<PenProperties>builder()
                            .persistent(PenProperties.CODEC)
                            .networkSynchronized(ByteBufCodecs.fromCodec(PenProperties.CODEC))
                            .build()
            );

    /** Persistent radius selected on compass items. */
    public static final Supplier<DataComponentType<Double>> COMPASS_RADIUS =
            DATA_COMPONENTS.register("compass_radius", () ->
                    DataComponentType.<Double>builder()
                            .persistent(Codec.DOUBLE)
                            .networkSynchronized(ByteBufCodecs.DOUBLE)
                            .build()
            );

    /** The single pen stored by a compass. */
    public static final Supplier<DataComponentType<CompassContents>> COMPASS_PEN =
            DATA_COMPONENTS.register("compass_pen", () ->
                    DataComponentType.<CompassContents>builder()
                            .persistent(CompassContents.CODEC)
                            .networkSynchronized(CompassContents.STREAM_CODEC)
                            .build()
            );

    /** Remaining ink charges on a pen item */
    public static final Supplier<DataComponentType<Integer>> INK_REMAINING =
            DATA_COMPONENTS.register("ink_remaining", () ->
                    DataComponentType.<Integer>builder()
                            .persistent(Codec.INT)
                            .networkSynchronized(ByteBufCodecs.INT)
                            .build()
            );

    /** Portable raster, glyph cache, and compiled-array cache for a canvas item. */
    public static final Supplier<DataComponentType<CanvasDocument>> CANVAS_DOCUMENT =
            DATA_COMPONENTS.register("canvas_document", () ->
                    DataComponentType.<CanvasDocument>builder()
                            .persistent(CanvasDocument.CODEC)
                            .networkSynchronized(ByteBufCodecs.fromCodec(CanvasDocument.CODEC))
                            .build()
            );

    /**
     * The document's local +V direction captured when a canvas is broken. The
     * bottom edge faces the breaker, so placing it again keeps the drawing
     * readable from the placing side.
     */
    public static final Supplier<DataComponentType<Direction>> CANVAS_ORIENTATION =
            DATA_COMPONENTS.register("canvas_orientation", () ->
                    DataComponentType.<Direction>builder()
                            .persistent(Direction.CODEC)
                            .networkSynchronized(ByteBufCodecs.fromCodec(Direction.CODEC))
                            .build()
            );

    /** 64x64 carving canvas and recognized rune cache stored by copper rings. */
    public static final Supplier<DataComponentType<CanvasDocument>> CARVING_DOCUMENT =
            DATA_COMPONENTS.register("carving_document", () ->
                    DataComponentType.<CanvasDocument>builder()
                            .persistent(CanvasDocument.CODEC)
                            .networkSynchronized(ByteBufCodecs.fromCodec(CanvasDocument.CODEC))
                            .build()
            );

    /** Painter canvas face captured by a stamp, including its pixel and effect data. */
    public static final Supplier<DataComponentType<CanvasFace>> STAMP_FACE =
            DATA_COMPONENTS.register("stamp_face", () ->
                    DataComponentType.<CanvasFace>builder()
                            .persistent(CanvasFace.CODEC)
                            .networkSynchronized(CanvasFace.STREAM_CODEC)
                            .build()
            );

    /** Entity-independent canvas stored inside a stamp. */
    public static final Supplier<DataComponentType<CanvasDocument>> STAMP_CANVAS =
            DATA_COMPONENTS.register("stamp_canvas", () ->
                    DataComponentType.<CanvasDocument>builder()
                            .persistent(CanvasDocument.CODEC)
                            .networkSynchronized(ByteBufCodecs.fromCodec(CanvasDocument.CODEC))
                    .build()
            );

    /** Canvas stacks stored by a wand menu. */
    public static final Supplier<DataComponentType<WandContents>> WAND_CONTENTS =
            DATA_COMPONENTS.register("wand_contents", () ->
                    DataComponentType.<WandContents>builder()
                            .persistent(WandContents.CODEC)
                            .networkSynchronized(WandContents.STREAM_CODEC)
                            .build()
            );

    /** The first elemental crystal held by a wand. */
    public static final Supplier<DataComponentType<WandShardContents>> WAND_SHARD =
            DATA_COMPONENTS.register("wand_shard", () ->
                    DataComponentType.<WandShardContents>builder()
                            .persistent(WandShardContents.CODEC)
                            .networkSynchronized(WandShardContents.STREAM_CODEC)
                            .build()
            );

    /** The second elemental crystal held by a Tier-2 Mana Wand. */
    public static final Supplier<DataComponentType<WandShardContents>> WAND_SHARD_2 =
            DATA_COMPONENTS.register("wand_shard_2", () ->
                    DataComponentType.<WandShardContents>builder()
                            .persistent(WandShardContents.CODEC)
                            .networkSynchronized(WandShardContents.STREAM_CODEC)
                            .build()
            );

    /** Wand-owned combined slot materials and portable compilation caches. */
    public static final Supplier<DataComponentType<WandSlotSnapshots>> WAND_SLOT_SNAPSHOTS =
            DATA_COMPONENTS.register("wand_slot_snapshots", () ->
                    DataComponentType.<WandSlotSnapshots>builder()
                            .persistent(WandSlotSnapshots.CODEC)
                            .networkSynchronized(ByteBufCodecs.fromCodec(WandSlotSnapshots.CODEC))
                            .build()
            );

    /** Externally supplied surface texture and engraving mark properties. */
    public static final Supplier<DataComponentType<StampCanvasMaterial>> STAMP_MATERIAL =
            DATA_COMPONENTS.register("stamp_material", () ->
                    DataComponentType.<StampCanvasMaterial>builder()
                            .persistent(StampCanvasMaterial.CODEC)
                            .networkSynchronized(ByteBufCodecs.fromCodec(StampCanvasMaterial.CODEC))
                            .build()
            );

    /** Optimistic concurrency revision for stamp carving submissions. */
    public static final Supplier<DataComponentType<Integer>> STAMP_REVISION =
            DATA_COMPONENTS.register("stamp_revision", () ->
                    DataComponentType.<Integer>builder()
                            .persistent(Codec.INT)
                            .networkSynchronized(ByteBufCodecs.INT)
                            .build()
            );

    /** User-configured spell array tree stored by the array configurator item. */
    public static final Supplier<DataComponentType<SpellArrayConfig>> SPELL_ARRAY_CONFIG =
            DATA_COMPONENTS.register("spell_array_config", () ->
                    DataComponentType.<SpellArrayConfig>builder()
                            .persistent(SpellArrayConfig.CODEC)
                            .networkSynchronized(SpellArrayConfig.STREAM_CODEC)
                            .build()
            );

    /** Optimistic concurrency revision for spell array editor submissions. */
    public static final Supplier<DataComponentType<Integer>> SPELL_ARRAY_REVISION =
            DATA_COMPONENTS.register("spell_array_revision", () ->
                    DataComponentType.<Integer>builder()
                            .persistent(Codec.INT)
                            .networkSynchronized(ByteBufCodecs.INT)
                            .build()
            );

    /** Remaining wind-crystal energy bar stored on Wind Boots. */
    public static final Supplier<DataComponentType<Integer>> WIND_BOOTS_ENERGY =
            DATA_COMPONENTS.register("wind_boots_energy", () ->
                    DataComponentType.<Integer>builder()
                            .persistent(Codec.INT)
                            .networkSynchronized(ByteBufCodecs.INT)
                            .build()
            );

    /** Preserved Pigmentum canvas strokes carried by mined Mana-Infused Stone Bricks. */
    public static final Supplier<DataComponentType<StoredCanvasData>> STORED_CANVAS =
            DATA_COMPONENTS.register("stored_canvas", () ->
                    DataComponentType.<StoredCanvasData>builder()
                            .persistent(StoredCanvasData.CODEC)
                            .networkSynchronized(StoredCanvasData.STREAM_CODEC)
                            .build()
            );
}
