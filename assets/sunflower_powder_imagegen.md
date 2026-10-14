# Sunflower powder texture

Built-in ImageGen edit of `src/main/resources/assets/gyromancy/textures/item/silver_powder.png`.

Final asset: `src/main/resources/assets/gyromancy/textures/item/sunflower_powder.png`.

The generated golden palette is mapped onto the original nine shade colors in luminance order. The original 16x16 pixel positions and alpha are preserved exactly.

## Prompt

Use case: precise-object-edit. Asset type: Minecraft item texture, sunflower powder. Input image is the edit target silver_powder.png, a 16 by 16 pixel RGBA sprite. Primary request: recolor ONLY the existing silver powder into warm golden yellow sunflower powder. Preserve every source pixel location, exact pile silhouette, scattered grains, pixel grid, dark outline, shade structure, and all transparent pixels. Change the pale silver palette to sunflower yellow: pale cream highlights, golden yellow midtones, warm ochre shadows. No new objects, no sunflower flower shape, no glow, no text. Keep actual transparent background. Output the same 16x16 texture if supported; otherwise scale the entire exact 16x16 canvas uniformly with nearest-neighbor pixel edges, without cropping or recentering. This is a strict palette swap.
