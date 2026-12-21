# Baking a body normal map

1. Configure Cobra Tools and the extracted swatch library in JWE3 Variant Tools.
2. Open the 3D Viewport sidebar with N. Under **JWE3 → JWE3 Variants**, set **Species** to the extracted folder containing `models.ms2`, the body and layer FGMs, `.dinosaurmateriallayers`, channel-split blend masks, and any warp RG PNG. Combined mode also needs the base normal RG PNG.
3. Click **Bake Layer Normal**. Choose a new PNG path. In the file browser options choose 2K, 4K or 8K, **Base + layers** or **Layers only**, and OpenGL (+Y) or DirectX (-Y). Press Esc in the viewport to cancel a running bake.
4. Load the OpenGL PNG as **Non-Color** with **Repeat** extension. Use the original **UV0** for both the Image Texture and the tangent-space Normal Map node. Switch older previews from LayerBake to UV0 and remove any U scaling. For numbered maps, open the `.1001.png` file with **Detect UDIMs** on, and Blender loads the set as one tiled image on the same UV0. Apply a combined bake once. Detail-only contains layer relief without base wrinkles.

Each map is one square. 4K gives 4096 × 4096. By default the baker writes only the first UV0 square, as `name.png`. Many bodies shift the second side one square over in U, so it reuses the same texture through Repeat. Use this single map for painting in Substance Painter.

In game the two sides have different scales. Projected layers follow the position on the body, and UV layers with fractional tiling land differently when U moves by one. A shared map cannot hold both, so the second side shows believable scales in the wrong places. In Deinosuchus captures 24480 and 25643 its median error was 4.49 degrees with the shared map and 1.80 with its own.

Turn on **Separate map per UV square (UDIM)** only when both sides must match the game. It saves one map per square with Blender's UDIM numbers: `name.1001.png`, `name.1002.png` and, for Indominus rex, `name.1003.png`. A species with one square still saves `name.png`.

The worker uses Cycles CPU with OSL and writes 16-bit RGB. It loads the largest layered LOD0 part from disk. Changes made only in the open scene are excluded. Lighting, pose and species viewer presets have no effect.

Version 1.3.3 fixes steep normals. Earlier bakes flattened anything tilted past 45 degrees, mostly deep wrinkles and scale edges, so rebake maps made with 1.3.0 to 1.3.2. `diagnostics/check_bake_tilt.py` checks this in Blender.

The full-size map holds the wrinkles at full strength. Seen from a distance, any baked normal map looks softer than the live layers because shrinking it averages normals, while the game averages heights first. In the Spinosaurus T-pose capture this hid about 5% of the fold depth. Do not raise the bake strength to compensate, as close-ups would then be too strong.

Spinosaurus frames 8479 and 34537 confirm the projection centre and scale taken from the MS2 bounding box match the values the game uses. Projection uses the stored MS2 bounding box, packed rest positions, UVs and tangent signs. Deinosuchus frame 13174 provided the coordinate reference. The baker uses extracted height textures. Game mip selection and screen derivatives can differ. Negative UVs (Indoraptor), a second row of squares, and triangles crossing a square's edge are unsupported.
