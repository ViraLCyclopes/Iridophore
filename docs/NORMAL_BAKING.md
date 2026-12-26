# Baking body maps

1. Configure Cobra Tools and the extracted swatch library in JWE3 Variant Tools.
2. Open the 3D Viewport sidebar with N. Under **JWE3 → JWE3 Variants**, set **Species** to the extracted folder containing `models.ms2`, the body and layer FGMs, `.dinosaurmateriallayers`, channel-split blend masks, and any warp RG PNG. Combined mode also needs the base normal RG PNG.
3. Click **Bake Layer Maps**. Choose a new PNG path. In the file browser options choose 2K, 4K or 8K, **Base + layers** or **Layers only**, and OpenGL (+Y) or DirectX (-Y). Press Esc in the viewport to cancel a running bake.
4. Load the OpenGL PNG as **Non-Color** with **Repeat** extension. Use the original **UV0** for both the Image Texture and the tangent-space Normal Map node. Switch older previews from LayerBake to UV0 and remove any U scaling. For numbered maps, open the `.1001.png` file with **Detect UDIMs** on, and Blender loads the set as one tiled image on the same UV0. Apply a combined bake once. Detail-only contains layer relief without base wrinkles.

**Use this button, not Blender's own Bake.** Blender's Bake on the live skin draws hard, stepped lines where two kinds of
scale meet. The game does not have them. On juvenile Spinosaurus frame 16351, an 8K map with such lines was 9.8 degrees off
the game along them, and the map from **Bake Layer Maps** 2.1 degrees.

Each map is one square. 4K gives 4096 × 4096. By default the baker writes only the first UV0 square, as `name.png`. Many bodies shift the second side one square over in U, so it reuses the same texture through Repeat. Use this single map for painting in Substance Painter.

In game the two sides have different scales. Projected layers follow the position on the body, and UV layers with fractional tiling land differently when U moves by one. A shared map cannot hold both, so the second side shows believable scales in the wrong places. In Deinosuchus captures 24480 and 25643 its median error was 4.49 degrees with the shared map and 1.80 with its own.

Turn on **Separate map per UV square (UDIM)** only when both sides must match the game. It saves one map per square with Blender's UDIM numbers: `name.1001.png`, `name.1002.png` and, for Indominus rex, `name.1003.png`. A species with one square still saves `name.png`.

## Colour and roughness

**Colour and roughness** is on by default and saves four more maps beside the normal, on the same UV0 square:

| File | Holds | Load as |
|---|---|---|
| `name_BaseColor.png` | Final skin colour: base texture, layers, palette and pattern, without AO | sRGB |
| `name_Roughness.png` | Final roughness: the layers on top of the body's own roughness map | Non-Color |
| `name_LayerColor.png` | Layer colour before the base texture and palette | sRGB |
| `name_LayerData.exr` | Layer height (R), palette weight (G), roughness (B) | Non-Color |

Substance Painter needs the normal, `_BaseColor` and `_Roughness`. These are finished maps, so do not add the body's own colour or roughness map again. The `_Layer` maps are for the live material, which adds the base texture, palette and pattern itself, so you can still switch skins. If the normal's name ends in "normal", the other names leave that word out. **Layers only** changes the normal map alone.

**Use the loaded skin** colours `_BaseColor` with the skin and pattern shown on the selected body. It reads the saved files, so save your edits in the Variant Editor first. With it off, with nothing loaded, or with a different dinosaur selected, the map holds the base texture and layers only. The result line names the skin. "Palette not measured" there means the game's gradient for that seed is unknown, so the skin's tint is missing from `_BaseColor`.

A skin can also replace a layer's remap row and colour weight. The bake and the live layers both apply them. Skin files hold a saturation and a contrast for each layer too, but the game ignores those (see [PALETTE.md](PALETTE.md), step 2), so the tools do as well. The `_Layer` maps hold one skin's settings, so loading a skin with different ones gives a warning.

On Deinosuchus capture 24480 (skin 0, pattern 0) the baked colour had a median error of 1.8 out of 255 and no colour cast. The live layers had 5.1. Roughness had a median error of 0.015. On the side that shares its map (25643) these were 3.8 and 0.032. No capture has checked a skin that replaces layer settings.

## In the live material

**Use in the live material** shows the finished maps on the selected body, and they stay when you switch skins. **Use Baked Maps** does the same with a normal map you already have, plus the `_LayerColor` and `_LayerData` maps saved beside it. The X beside it returns to the live layers. This works in EEVEE and on the GPU. Without a baked map the live layers follow the game's shader but skip two things: its texture mips, and the warp texture that shifts some species' scales a little. On juvenile Spinosaurus frame 16351, which has no warp, the live relief scored 3.3 degrees and the baked map 1.9.

If a body turns solid pink in EEVEE, the live layers need more textures than Blender's OpenGL backend allows (64 against 32 on Deinosuchus). The importer warns about this. For colours only, tick **Light (colours only)** in the JWE3 panel (see [GUIDE.md](GUIDE.md)). Otherwise switch the render engine to Cycles and use the **Rendered** view, use the baked maps, or set **Preferences → System → Backend** to Vulkan and restart Blender.

The base normal texture is weaker than the game on its own, because the scale layers add much of the relief. In the hip folds of that capture the base tilts about 8 degrees, the game 16 and the combined bake 17.

## Accuracy and limits

The worker uses Cycles CPU with OSL. Normals are 16-bit PNG, colour and roughness 8-bit PNG, layer data 16-bit float EXR. It loads the largest layered LOD0 part from disk. Changes made only in the open scene are excluded. Lighting, pose and species viewer presets have no effect.

Skins that replace layer settings were checked on Herrerasaurus frame 9600 and Indoraptor frames 8365 and 9597 (2026-12-21, variant 00, pattern 00). Median colour error was 2.5, 4.8 and 4.7 of 255, and 4.2 instead of 2.7 on a 2K Herrerasaurus when the skin's settings were left out. Median normal error was 2.16, 3.42 and 3.09 degrees.

The game can look rougher than `_Roughness`, mostly on scales, quills and claws. That is not in the map: the shader writes `max(roughness, max(|ddx N|², |ddy N|²)^0.333)` to stop shimmer, so it depends on the camera. With that rule added, Indoraptor's mean roughness error went from -0.028 to +0.003.

Version 1.8.0 adds light mode, which shows skins from a small map it bakes itself. See [GUIDE.md](GUIDE.md), section 3.

Versions 1.7.0 and 1.8.0 drew many bodies solid black in Cycles on Blender 4.5, because the live layers did not fit in
its shader stack. 1.8.1 fixes that. The console line to look for is `out of SVM stack space`.

Version 1.7.0 corrects skin colours and the live layers:

- A skin's per-layer saturation and contrast are no longer applied. The game never uploads them: all 1536 values were "use the layer's own" across 48 skins in captures of Herrerasaurus, Indoraptor and Spinosaurus. Applying them drew dark outlines around the scales. On juvenile Spinosaurus frame 16351 the median colour error fell from 3.2 to 1.5 of 255. Bake colour maps again for skins that set them, such as those of Atrociraptor, Brachiosaurus, Deinonychus, Herrerasaurus, Parasaurolophus and the juvenile Spinosaurus. Normal and roughness maps are not affected.
- The live layers turn, stretch and centre each swatch as the shader does. Turned layers used to smear into long bands on the flanks, and their relief had about half its strength. `diagnostics/check_live_projection.py` covers this.
- A model whose sex has no layer file gets one from its own folder. Before, a juvenile silently used the female's layers.

Version 1.6.2 bakes bodies whose second side sits left of the first UV square, such as Indoraptor. Leave **Separate map per UV square** off for them, because UDIM has no number for that square. It also fixes normals that pointed into the body in tight creases, on 0.05% to 0.4% of the skin, so bake normal maps again. Colour and roughness maps from 1.6.1 are fine. `diagnostics/check_bake_tilt.py` covers this.

Version 1.6.1 fixes thin dark lines in the colour and roughness maps where a layer's texture repeats, so bake those maps again. Normal maps never had them. It also takes 16 samples per pixel at 2K and 4 at 4K, because fine scratches broke into dots at 2K. Colour and roughness maps now take about two minutes at either size. The live layers now follow the skin's own layer settings, and the editor's **Layer colour weights** sliders update Blender. `diagnostics/check_layer_colour.py` and `diagnostics/check_skin_layers.py` cover this.

Version 1.6.0 adds the colour and roughness maps. `diagnostics/check_layer_colour.py` and `diagnostics/check_baked_layers.py` cover the new maps.

Version 1.5.0 fixes bakes that failed with "Invalid tangent normals" on species with a layer warp texture, such as Deinosuchus and T. rex. Cycles sometimes returned garbage for that texture's derivative. Maps that baked with 1.3.3 and pass the check are fine: Deinosuchus, T. rex, Spinosaurus and Acrocanthosaurus came out the same. `diagnostics/check_warp_slopes.py` covers this.

Version 1.3.3 fixes steep normals. Earlier bakes flattened anything tilted past 45 degrees, mostly deep wrinkles and scale edges, so rebake maps made with 1.3.0 to 1.3.2. `diagnostics/check_bake_tilt.py` checks this in Blender.

The full-size map holds the wrinkles at full strength. Seen from a distance, any baked normal map looks softer than the live layers because shrinking it averages normals, while the game averages heights first. In the Spinosaurus T-pose capture this hid about 5% of the fold depth. Do not raise the bake strength to compensate, as close-ups would then be too strong.

Spinosaurus frames 8479 and 34537 confirm the projection centre and scale taken from the MS2 bounding box match the values the game uses. Projection uses the stored MS2 bounding box, packed rest positions, UVs and tangent signs. Deinosuchus frame 13174 provided the coordinate reference. The baker uses extracted height textures. Game mip selection and screen derivatives can differ. Negative UVs (Indoraptor), a second row of squares, and triangles crossing a square's edge are unsupported.
