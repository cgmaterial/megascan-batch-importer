# Megascan Batch Importer

Turn local Quixel Megascans downloads into a reusable Blender Asset Browser library. Import a folder of ZIPs from Fab or point the extension at the files already downloaded by Epic Games Launcher. The importer builds materials, marks assets, renders thumbnails and organizes the results into catalogs.

**Blender 5.2 LTS or later** · Windows x64, macOS Apple Silicon and Linux x64

[Install](#installation) · [Quick start](#quick-start) · [ZIP Archives](#zip-archives) · [Fab Library](#fab-library) · [Settings](#settings) · [Updates and retries](#updates-and-retries) · [Troubleshooting](#troubleshooting)

> [!WARNING]
> **Save your work and start a separate Blender session with a new file.** Batch processing clears the working scene and removes local data between packages. Opening an empty scene inside a project you want to keep is unsafe. Cancelling does not restore the original project.

## Installation

1. Get **`megascan_batch_importer.zip`**. From [GitHub Releases](https://github.com/cgmaterial/megascan-batch-importer/releases/latest).
2. Leave the extension ZIP intact. In Blender, open **Edit → Preferences → Get Extensions**.
3. Open the menu in the upper-right corner and choose **Install from Disk**. Select the extension ZIP and confirm.
4. In the 3D Viewport, press **N** to open the sidebar and select **Megascans**. If the tab is missing, check that **Megascan Batch Importer** is enabled in **Preferences → Add-ons**.

See [Blender's extension installation guide](https://docs.blender.org/manual/en/5.2/editors/preferences/extensions.html) for installation options.

## Quick start

1. Open the **Megascans** sidebar in a dedicated Blender session.
2. Select the source that matches your downloads.

   | What you have | Select | Source folder | Output folder |
   | --- | --- | --- | --- |
   | Megascans ZIPs from the Fab website | **ZIP Archives** | Folder containing the ZIPs | Optional. Blank saves alongside the ZIPs |
   | Extracted listings from Epic Games Launcher | **Fab Library** | Parent folder containing the listing folders | Required. Choose a separate folder |

3. For a first run, leave **Settings** at their defaults. Click **Start Batch Process** and confirm the scene will be cleared.
4. When the batch finishes, switch an editor to **Asset Browser** and select **Megascans** or your chosen library name. Drag a mesh or decal into the viewport, or drop a material onto an object.

Press **Esc** between operations to cancel. Completed packages stay on disk. After a successful batch, Blender opens an empty file with the current layout and importer settings. Relative folder selections carry over as absolute paths. Cleanup switches reset to off. If every package is skipped, you cancel, or a save fails, the current scene stays open.

## ZIP Archives

### Download from the Fab website

1. Sign in at [Fab](https://www.fab.com/) and open a Megascans listing you own or add it to **My Library**.
2. Open the download options. For a model or plant, choose **FBX** at your preferred quality. For a surface or decal, choose the texture set at the desired resolution.
3. Put the downloaded asset ZIPs directly in one folder. Leave them zipped. Keep the Blender extension installer outside this folder.

See [Epic's guide to downloading assets from Fab](https://dev.epicgames.com/documentation/fab/purchasing-and-downloading-assets-in-fab) for details.

### Choose how files are grouped

Select **ZIP Archives** and set **ZIP Folder** to the folder containing the downloads. Each ZIP at the top level produces its own `.blend`. To combine several ZIPs into one file, put them together in a direct subfolder.

```text
Downloads/                        ← ZIP Folder
├── Rock.zip
├── Chipped_Paint.zip
└── Ground_Surfaces/
    ├── Sand.zip
    └── Gravel.zip

BlenderLibrary/                   ← Output Folder
├── Rock.blend
├── Chipped_Paint.blend
├── Ground_Surfaces.blend
└── blender_assets.cats.txt
```

The example omits the import records and texture files. With **Output Folder** blank, the generated files go in `Downloads/`. Extraction takes place beside each ZIP even when the output is elsewhere, so the source folder must be writable.

**Adding more downloads:** Drop new ZIPs into the main ZIP folder and run the batch again. Existing outputs are skipped by default. To add a ZIP to an already compiled group, see [Updates and retries](#updates-and-retries).

## Fab Library

### Download through Epic Games Launcher

1. Open **Fab** in Epic Games Launcher. In **Fab Settings → Download**, choose the download location, preferred format and Megascans quality tier.
2. Choose **FBX** for meshes and plants, or a texture set for surfaces and decals. Use **Download only** on a listing or the download icon in **My Library**.
3. Wait for the download to finish. If you already exported the asset to Blender, you can reuse the downloaded files. Use **Go to files** on the listing to locate them.

Epic's [Fab in Launcher guide](https://dev.epicgames.com/documentation/en-us/fab/exporting-assets-from-fab-in-launcher) covers download locations and formats. You do not need to export each asset into an open Blender session.

### Point Blender at the library

Select **Fab Library**. Choose the folder **above** the individual listings. Leave the launcher's folder structure intact.

```text
D:/FabLibrary/                    ← Fab Library Folder
├── Cardboard Box-2c0f2400/
│   └── cardboard_box_uevjedeva_mid/
├── Rhazya-6ba3da12/
│   └── rhazya_xdjmfeqqx_mid/
└── Junkyard-a984aac1/
    └── junkyard_low/

D:/BlenderLibrary/                ← Output Folder
```

Choose a separate **Output Folder**. Neither folder can contain the other. The importer reads the launcher downloads without changing or deleting them and creates one `.blend` per listing. A pack such as Junkyard can contain many individually usable assets in that file.

When several downloads are available for one listing, the importer prefers FBX and chooses the highest recognized quality available. The **LOD** setting selects a mesh level within that download.

## What gets imported

| Source | Result in Blender |
| --- | --- |
| FBX model | Mesh objects with materials, applied rotation and scale for static meshes, and individual previews |
| Multi-part FBX | Individual mesh assets. The parts keep their relative placement in the generated file |
| Plant | One mesh level per variation, with shared materials where applicable. Billboard textures are excluded |
| Surface | A material asset with a sphere preview. The preview plane stays in the generated file |
| Decal | A plane asset with opacity, shadows disabled and physical dimensions from metadata where available |

**FBX is the only supported mesh format.** Texture-only surfaces and decals do not need an FBX. The importer checks ZIP contents before extraction and skips recognized unsupported models such as glTF, GLB, OBJ and USD. In mixed packages it looks for supported members and avoids treating an unsupported model's textures as standalone materials.

Materials are built from available maps, including base color, ambient occlusion, roughness, metallic, specular, normals, displacement, opacity and translucency. The importer can use packed ORM channels and inverted gloss when appropriate. Plant leaves use a separate translucency and opacity setup when both maps are present.

Quixel metadata helps distinguish surfaces, decals and plants. For both ZIP and Launcher imports, standalone texture sets without an asset type become decals if they include an opacity map and materials otherwise. This can also classify untyped masked materials and atlases as decals.

Meshes and standalone surfaces with a height map use **Displacement and Bump**. When the importer cannot verify the displacement scale from metadata, it uses an editable scale of 0.01 and midlevel of 0.5.

## Settings

Expand **Settings** below **Start Batch Process**.

| Setting | Default | Effect |
| --- | --- | --- |
| **Library Name** | `Megascans` | Name shown in Blender's Asset Browser. Editing it can rename the library already registered at the output path |
| **Textures** | External – Original for ZIPs, Packed for Fab Library | Controls where the material images live. See the comparison below |
| **LOD** | `0` | Selects one level of detail per variation. If unavailable, the importer uses the most detailed level present |
| **Compress Blend Files** | Off | Uses Blender's file compression. This can reduce file size at the cost of extra save time |
| **Update Changed Assets** | Off | Rebuilds changed packages and retries partial imports in either source mode |
| **Delete Original ZIPs** | Off | Permanently removes source ZIPs after a successful package save |
| **Delete Extracted Folders** | Off | Removes extraction folders created by this run after a successful save. Disabled for External – Original |

### Texture storage

| Mode | Best for | What to keep |
| --- | --- | --- |
| **Packed** | A portable, self-contained blend file | The used textures are embedded in the `.blend`. Keeping the downloads uses additional disk space |
| **External – Original** | Small blend files with no additional texture copies | Keep the original extracted or launcher image files at their current paths |
| **External – Organized** | A movable library with smaller blend files | Keep the generated `Textures/` folder alongside the blend files. Images are linked using relative paths |

Organized mode copies the images used by imported materials into `Textures/<package>/`. Different versions of a texture can coexist, so rebuilding may leave older copies on disk. File compression and texture storage are independent. Neither setting reduces the original mesh density or image resolution.

### ZIP cleanup

Cleanup applies only to ZIP imports. Both options are independent and run **per package** after saving. Partial imports retain their sources. The importer also checks for source changes before deleting files. Folders from earlier runs are left alone.

> [!CAUTION]
> Deleting both the ZIP and its extraction folder removes the original package, including unused maps and other LODs. Keep the ZIP if you may need to rebuild. With **External – Original**, deleting the ZIP is safe for the imported materials only while the extracted textures remain in place.

## Asset Browser and catalogs

The importer registers the output directory as a Blender asset library. Select it from the library menu in the Asset Browser. Only populated categories appear.

- **Meshes** contains models and plant variations.
- **Materials** contains standalone surfaces.
- **Decals** contains ready-to-place decal planes.

A single asset appears directly under its category. A package with multiple assets of the same type gets a subcatalog such as **Meshes → Junkyard**. Materials attached to a mesh are not separately marked as surface assets.

Keep `blender_assets.cats.txt` with the library. It holds the catalog paths and IDs. Existing catalog layouts are preserved. If you move the library, update its path in **Preferences → File Paths → Asset Libraries**.

## Updates and retries

Each generated blend file has a companion record such as `Rock.megascans.json`. Keep it beside `Rock.blend`. The importer uses it to recognize changes and distinguish its outputs from unrelated files.

| Situation | What to do |
| --- | --- |
| New ZIP or launcher listing | Run normally. No update option is needed |
| Corrected ZIP, changed group contents or higher launcher quality | Enable **Update Changed Assets** and run again |
| Different LOD, texture storage or compression desired | Change the setting and enable **Update Changed Assets** |
| One member of a pack failed | Check the console, correct the source and retry with **Update Changed Assets** |
| Existing blend file has no import record | Use a fresh output folder. The importer leaves the existing file alone |
| Nothing changed | The importer skips completed packages even with updates enabled |

**Updates rebuild the affected blend file.** Save any manual edits elsewhere first. Keep all original ZIPs when updating a grouped library. The importer avoids replacing a group if a previously imported archive is missing or unreadable. ZIP retries use fresh extraction folders so older linked textures remain available.

If a member fails, the importer logs the reason and continues with the remaining assets. A new partial package can still be saved. A package with no usable assets leaves the existing output untouched. A partial ZIP retry that would drop previously recorded assets also preserves the earlier file.

## Troubleshooting

| Problem | What to check |
| --- | --- |
| No new packages found | Check the source mode and folder level. Existing ZIP outputs are skipped unless updates are enabled |
| A model was skipped | Confirm the download contains FBX. A glTF or Unreal-only download needs a separate FBX download |
| Missing base color | Check that the matching base color, albedo or diffuse map is present. The console identifies the affected asset |
| Pink materials after moving files | Restore the original image paths or move the organized `Textures/` folder back beside the blend files |
| Library missing or previews out of date | Check the registered output path, select the correct library and refresh the Asset Browser |
| Working scene still open | Check for cancellation, a skipped batch or a save error. Verify write access and free space before retrying |
| A listing is still downloading | Wait for the launcher to finish and run the batch again |

Blender's system console reports skipped assets, errors and time spent generating previews. On Windows, open **Window → Toggle System Console**.

## Credits and license

Maintained by [CGMaterial](https://cgmaterial.netlify.app/). This independent Blender extension works with Quixel Megascans content obtained through [Fab](https://www.fab.com/).

The extension is licensed under [GPL-2.0-or-later](https://spdx.org/licenses/GPL-2.0-or-later.html). Downloaded assets remain subject to their respective licenses.
