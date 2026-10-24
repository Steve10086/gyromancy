package com.astune.gyromancy.registry;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.array.MagicArrayManager;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.runtime.wireless.WirelessRegistry;
import com.astune.gyromancy.canvas.CanvasToolSettingsData;
import com.astune.gyromancy.element.ElementChunkData;
import com.mojang.serialization.Codec;
import net.minecraft.network.codec.ByteBufCodecs;
import net.neoforged.neoforge.attachment.AttachmentType;
import net.neoforged.neoforge.registries.DeferredRegister;
import net.neoforged.neoforge.registries.NeoForgeRegistries;

import java.util.HashMap;
import java.util.UUID;
import java.util.function.Supplier;

/**
 * Registry for NeoForge AttachmentType definitions.
 * Attachments are the primary storage mechanism for per-chunk element overrides
 * and per-level entity/array managers.
 */
public final class ModAttachments {

    private ModAttachments() {}

    public static final DeferredRegister<AttachmentType<?>> ATTACHMENTS =
            DeferredRegister.create(NeoForgeRegistries.ATTACHMENT_TYPES, Gyromancy.MODID);

    /**
     * Per-chunk element concentration overrides.
     * Only positions that have been explicitly modified by magical effects are stored here.
     * Unmodified positions return their biome-default concentrations.
     */
    public static final Supplier<AttachmentType<ElementChunkData>>
            ELEMENT_OVERRIDES = ATTACHMENTS.register("element_overrides",
            () -> AttachmentType.builder(ElementChunkData::new)
                    .serialize(ElementChunkData.CODEC)
                    .build()
    );

    /**
     * Per-chunk persisted glyphs touching this chunk.
     * Cross-chunk glyphs are duplicated by UUID in every touched chunk.
     */
    public static final Supplier<AttachmentType<HashMap<UUID, PositionedGlyph>>>
            CHUNK_GLYPHS = ATTACHMENTS.register("chunk_glyphs",
            () -> AttachmentType.builder(() -> new HashMap<UUID, PositionedGlyph>())
                    .serialize(PositionedGlyph.mapCodec())
                    .build()
    );

    /**
     * Per-level magic array manager. Tracks all active arrays in a dimension.
     */
    public static final Supplier<AttachmentType<MagicArrayManager>>
            ARRAY_MANAGER = ATTACHMENTS.register("array_manager",
            () -> AttachmentType.builder(() -> new MagicArrayManager())
                    .serialize(MagicArrayManager.CODEC)
                    .build()
    );

    /**
     * Per-level persisted Wireless directory. Runtime subscriber ids are
     * intentionally omitted by {@link WirelessRegistry#CODEC}.
     */
    public static final Supplier<AttachmentType<WirelessRegistry>>
            WIRELESS_REGISTRY = ATTACHMENTS.register("wireless_registry",
            () -> AttachmentType.builder(WirelessRegistry::new)
                    .serialize(WirelessRegistry.CODEC)
                    .build()
    );

    /**
     * Per-player canvas editor preferences. Persisted with the player, copied
     * on death, and synced so the local editor screens read the authoritative
     * values.
     */
    public static final Supplier<AttachmentType<CanvasToolSettingsData>>
            CANVAS_TOOL_SETTINGS = ATTACHMENTS.register("canvas_tool_settings",
            () -> AttachmentType.builder(() -> CanvasToolSettingsData.DEFAULT)
                    .serialize(CanvasToolSettingsData.CODEC)
                    .sync(ByteBufCodecs.fromCodec(CanvasToolSettingsData.CODEC))
                    .copyOnDeath()
                    .build()
    );

    /** True while the player wears the element resonance glasses in the head slot. */
    public static final Supplier<AttachmentType<Boolean>>
            RUNE_HINTS_ENABLED = ATTACHMENTS.register("rune_hints_enabled",
            () -> AttachmentType.builder(() -> false)
                    .serialize(Codec.BOOL)
                    .sync(ByteBufCodecs.BOOL)
                    .copyOnDeath()
                    .build()
    );

    /** True while the element-resonance vision overlay is enabled for this player. */
    public static final Supplier<AttachmentType<Boolean>>
            ELEMENT_VISION_ENABLED = ATTACHMENTS.register("element_vision_enabled",
            () -> AttachmentType.builder(() -> false)
                    .serialize(Codec.BOOL)
                    .sync(ByteBufCodecs.BOOL)
                    .copyOnDeath()
                    .build()
    );
}
