package com.astune.gyromancy;

import java.util.List;
import java.util.Set;
import java.util.stream.Collectors;

import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.item.Item;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.fml.common.EventBusSubscriber;
import net.neoforged.fml.event.config.ModConfigEvent;
import net.neoforged.neoforge.common.ModConfigSpec;

// An example config class. This is not required, but it's a good idea to have one to keep your config organized.
// Demonstrates how to use Neo's config APIs
public class Config {
    private static final ModConfigSpec.Builder BUILDER = new ModConfigSpec.Builder();

    public static final ModConfigSpec.BooleanValue ENABLE_ELEMENT_TICK = BUILDER
            .comment("Whether to enable element sparing behaviour")
            .define("enableElementTick", true);

    public static final ModConfigSpec.BooleanValue ENABLE_ELEMENT_DIFFUSION = BUILDER
            .comment("Whether elements spread to nearby positions during element ticks")
            .define("enableElementDiffusion", true);

    public static final ModConfigSpec.BooleanValue ENABLE_SYMBOL_MATCH_DEBUG_OUTPUT = BUILDER
            .comment("Whether to save every glyph rasterized by the symbol matching pipeline for debugging")
            .define("enableSymbolMatchDebugOutput", false);

    public static boolean isSymbolMatchDebugOutputEnabled() {
        return SPEC.isLoaded() && ENABLE_SYMBOL_MATCH_DEBUG_OUTPUT.get();
    }

    public static final ModConfigSpec.DoubleValue PAINT_CAMERA_PAN_RANGE = BUILDER
            .comment("The side length, in blocks, of the paint camera panning area.")
            .defineInRange("paintCameraPanRange", 4.0, 0.0, 64.0);

    public static final ModConfigSpec.DoubleValue PAINT_CAMERA_ZOOM_RANGE = BUILDER
            .comment("The maximum extra camera distance, in blocks, used for paint camera zooming.")
            .defineInRange("paintCameraZoomRange", 2.0, 0.0, 16.0);

    public static final ModConfigSpec.BooleanValue ENABLE_ELEMENT_VISION = BUILDER
            .comment("Whether the element-resonance glasses render the world element field.")
            .define("enableElementVision", true);

    public static final ModConfigSpec.IntValue ELEMENT_VISION_NEAR_DISTANCE = BUILDER
            .comment("Distance in blocks at which element vision switches from particles to patches.")
            .defineInRange("elementVisionNearDistance", 16, 1, 128);

    public static final ModConfigSpec.IntValue ELEMENT_VISION_MID_DISTANCE = BUILDER
            .comment("Distance in blocks at which far patches merge into 3x3x3 clusters.")
            .defineInRange("elementVisionMidDistance", 64, 1, 512);

    public static final ModConfigSpec.IntValue ELEMENT_VISION_FAR_DISTANCE = BUILDER
            .comment("Distance in blocks at which far patches merge into 5x5x5 clusters.")
            .defineInRange("elementVisionFarDistance", 256, 1, 2048);

    public static final ModConfigSpec.IntValue ELEMENT_VISION_LOW_THRESHOLD = BUILDER
            .comment("Concentration below which the low-step particle count applies.")
            .defineInRange("elementVisionLowThreshold", 10000, 1, 1000000);

    public static final ModConfigSpec.IntValue ELEMENT_VISION_LOW_STEP = BUILDER
            .comment("Concentration per additional particle up to the low threshold.")
            .defineInRange("elementVisionLowStep", 1000, 1, 1000000);

    public static final ModConfigSpec.IntValue ELEMENT_VISION_HIGH_STEP = BUILDER
            .comment("Concentration per additional particle above the low threshold.")
            .defineInRange("elementVisionHighStep", 2000, 1, 1000000);

    public static final ModConfigSpec.IntValue ELEMENT_VISION_TARGET_PER_CELL = BUILDER
            .comment("Target element count used to normalize far-patch opacity.")
            .defineInRange("elementVisionTargetPerCell", 20, 1, 255);

    public static final ModConfigSpec.IntValue ELEMENT_VISION_MAX_ENTRIES = BUILDER
            .comment("Maximum sparse LOD entries sent with one element-vision snapshot.")
            .defineInRange("elementVisionMaxEntries", 8192, 64, 65536);

    public static final ModConfigSpec.IntValue ELEMENT_VISION_UPDATE_TICKS = BUILDER
            .comment("Ticks between element-vision snapshots.")
            .defineInRange("elementVisionUpdateTicks", 10, 1, 100);

    public static final ModConfigSpec.IntValue ELEMENT_VISION_MAX_NEAR_POINTS = BUILDER
            .comment("Maximum near-field points expanded by the client.")
            .defineInRange("elementVisionMaxNearPoints", 500000, 1000, 2000000);

    static final ModConfigSpec SPEC = BUILDER.build();
}
