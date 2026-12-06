"""Writes .meta files and URP materials for Assets/UserViewVisuals.
Usage: python3 -I gen_assets.py <project_root>
GUIDs are derived from the asset path, so re-running is stable."""
import hashlib, os, sys

ROOT = sys.argv[1]
A = os.path.join(ROOT, "Assets")
UV = "Assets/UserViewVisuals"
LIT = "933532a4fcc9baf4fa0491de14d08ed7"
PARTICLES_UNLIT = "0406db5a14f94604a8c57ccfbc9f3b46"
TEMPLATE_META = open(os.path.join(A, "Awbmecreations/Mobile Optimize-Free Low Poly Cars/Texture/Color.png.meta")).read()
TEMPLATE_META = TEMPLATE_META[:TEMPLATE_META.index("AssetOrigin:")]


def guid(rel):
    return hashlib.md5(("musca-user-view/" + rel).encode()).hexdigest()


def write(rel, text):
    p = os.path.join(ROOT, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", newline="\n") as f:
        f.write(text)


def folder_meta(rel):
    write(rel + ".meta", f"""fileFormatVersion: 2
guid: {guid(rel)}
folderAsset: yes
DefaultImporter:
  externalObjects: {{}}
  userData:
  assetBundleName:
  assetBundleVariant:
""")


def texture_meta(rel, srgb=True, normal=False, aniso=1, clamp=False, alpha_transparency=False, max_size=2048):
    m = TEMPLATE_META.replace("guid: c34a4dd41a9675643a9eef56e38c32c3", "guid: " + guid(rel))
    m = m.replace("    sRGBTexture: 1", f"    sRGBTexture: {1 if srgb and not normal else 0}")
    m = m.replace("  textureType: 0", f"  textureType: {1 if normal else 0}")
    m = m.replace("    aniso: 1", f"    aniso: {aniso}")
    w = 1 if clamp else 0
    m = m.replace("    wrapU: 0", f"    wrapU: {w}").replace("    wrapV: 0", f"    wrapV: {w}")
    m = m.replace("  alphaIsTransparency: 0", f"  alphaIsTransparency: {1 if alpha_transparency else 0}")
    m = m.replace("maxTextureSize: 2048", f"maxTextureSize: {max_size}")
    write(rel + ".meta", m)


def script_meta(rel):
    write(rel + ".meta", f"""fileFormatVersion: 2
guid: {guid(rel)}
MonoImporter:
  externalObjects: {{}}
  serializedVersion: 2
  defaultReferences: []
  executionOrder: 0
  icon: {{instanceID: 0}}
  userData:
  assetBundleName:
  assetBundleVariant:
""")


def native_meta(rel):
    write(rel + ".meta", f"""fileFormatVersion: 2
guid: {guid(rel)}
NativeFormatImporter:
  externalObjects: {{}}
  mainObjectFileID: 2100000
  userData:
  assetBundleName:
  assetBundleVariant:
""")


def tex_ref(rel):
    return "{fileID: 2800000, guid: %s, type: 3}" % guid(rel) if rel else "{fileID: 0}"


def material(rel, name, shader, textures, floats, colors, keywords, queue=-1, tags=None, disabled_passes=()):
    tex_lines = []
    for prop in sorted(textures):
        t, scale = textures[prop]
        tex_lines.append(f"""    - {prop}:
        m_Texture: {tex_ref(t)}
        m_Scale: {{x: {scale[0]}, y: {scale[1]}}}
        m_Offset: {{x: 0, y: 0}}""")
    fl = "\n".join(f"    - {k}: {v}" for k, v in sorted(floats.items()))
    co = "\n".join(f"    - {k}: {{r: {v[0]}, g: {v[1]}, b: {v[2]}, a: {v[3]}}}" for k, v in sorted(colors.items()))
    kw = "\n".join(f"  - {k}" for k in keywords) if keywords else ""
    kw_block = ("m_ValidKeywords:\n" + kw) if keywords else "m_ValidKeywords: []"
    tags = tags or {"RenderType": "Opaque"}
    tg = "\n".join(f"    {k}: {v}" for k, v in tags.items())
    dp = ("disabledShaderPasses:\n" + "\n".join(f"  - {p}" for p in disabled_passes)) if disabled_passes else "disabledShaderPasses: []"
    text = f"""%YAML 1.1
%TAG !u! tag:unity3d.com,2011:
--- !u!114 &-7130491846721094560
MonoBehaviour:
  m_ObjectHideFlags: 11
  m_CorrespondingSourceObject: {{fileID: 0}}
  m_PrefabInstance: {{fileID: 0}}
  m_PrefabAsset: {{fileID: 0}}
  m_GameObject: {{fileID: 0}}
  m_Enabled: 1
  m_EditorHideFlags: 0
  m_Script: {{fileID: 11500000, guid: d0353a89b1f911e48b9e16bdc9f2e058, type: 3}}
  m_Name:
  m_EditorClassIdentifier:
  version: 10
--- !u!21 &2100000
Material:
  serializedVersion: 8
  m_ObjectHideFlags: 0
  m_CorrespondingSourceObject: {{fileID: 0}}
  m_PrefabInstance: {{fileID: 0}}
  m_PrefabAsset: {{fileID: 0}}
  m_Name: {name}
  m_Shader: {{fileID: 4800000, guid: {shader}, type: 3}}
  m_Parent: {{fileID: 0}}
  m_ModifiedSerializedProperties: 0
  {kw_block}
  m_InvalidKeywords: []
  m_LightmapFlags: 4
  m_EnableInstancingVariants: 0
  m_DoubleSidedGI: 0
  m_CustomRenderQueue: {queue}
  stringTagMap:
{tg}
  {dp}
  m_LockedProperties:
  m_SavedProperties:
    serializedVersion: 3
    m_TexEnvs:
{chr(10).join(tex_lines)}
    m_Ints: []
    m_Floats:
{fl}
    m_Colors:
{co}
  m_BuildTextureStacks: []
  m_AllowLocking: 1
"""
    write(rel, text)
    native_meta(rel)


LIT_FLOATS = {
    "_AlphaClip": 0, "_AlphaToMask": 0, "_Blend": 0, "_BlendModePreserveSpecular": 1, "_BumpScale": 1,
    "_Cull": 2, "_Cutoff": 0.5, "_DetailAlbedoMapScale": 1, "_DetailNormalMapScale": 1, "_DstBlend": 0,
    "_DstBlendAlpha": 0, "_EnvironmentReflections": 1, "_Metallic": 0, "_OcclusionStrength": 1,
    "_QueueOffset": 0, "_ReceiveShadows": 1, "_Smoothness": 0.1, "_SmoothnessTextureChannel": 0,
    "_SpecularHighlights": 1, "_SrcBlend": 1, "_SrcBlendAlpha": 1, "_Surface": 0, "_WorkflowMode": 1, "_ZWrite": 1,
}


def lit(rel, name, base=None, bump=None, color=(1, 1, 1, 1), smooth=0.1, smooth_from_alpha=False,
        detail=None, detail_scale=(1, 1), alpha_clip=False, bump_scale=1.0):
    tex = {"_BaseMap": (base, (1, 1)), "_MainTex": (base, (1, 1)), "_BumpMap": (bump, (1, 1)),
           "_DetailAlbedoMap": (detail, detail_scale), "_DetailMask": (None, (1, 1)),
           "_DetailNormalMap": (None, (1, 1)), "_EmissionMap": (None, (1, 1)), "_MetallicGlossMap": (None, (1, 1)),
           "_OcclusionMap": (None, (1, 1)), "_ParallaxMap": (None, (1, 1)), "_SpecGlossMap": (None, (1, 1))}
    fl = dict(LIT_FLOATS)
    fl["_Smoothness"] = smooth
    fl["_BumpScale"] = bump_scale
    kws = []
    if bump:
        kws.append("_NORMALMAP")
    if smooth_from_alpha:
        fl["_SmoothnessTextureChannel"] = 1
        kws.append("_SMOOTHNESS_TEXTURE_ALBEDO_CHANNEL_A")
    if detail:
        kws.append("_DETAIL_MULX2")
    queue, tags = -1, {"RenderType": "Opaque"}
    if alpha_clip:
        fl["_AlphaClip"] = 1
        kws.append("_ALPHATEST_ON")
        queue, tags = 2450, {"RenderType": "TransparentCutout"}
    material(rel, name, LIT, tex, fl,
             {"_BaseColor": color, "_Color": color, "_EmissionColor": (0, 0, 0, 1), "_SpecColor": (0.2, 0.2, 0.2, 1)},
             sorted(kws), queue, tags, disabled_passes=["MOTIONVECTORS"])


def particles(rel, name, base, mode, color=(1, 1, 1, 1), soft=False):
    # mode: alpha | additive | multiply   (Unity BlendMode enum: One=1, DstColor=2, SrcAlpha=5, Zero=0, OneMinusSrcAlpha=10)
    src, dst, srca, dsta, blend = {"alpha": (5, 10, 1, 10, 0), "additive": (5, 1, 1, 1, 2),
                                   "multiply": (2, 0, 0, 1, 3)}[mode]
    fl = {"_AlphaClip": 0, "_Blend": blend, "_BlendOp": 0, "_CameraFadingEnabled": 0, "_CameraFarFadeDistance": 2,
          "_CameraNearFadeDistance": 1, "_ColorMode": 0, "_Cull": 0, "_Cutoff": 0.5,
          "_DistortionBlend": 0.5, "_DistortionEnabled": 0, "_DistortionStrength": 1, "_DistortionStrengthScaled": 0.1,
          "_DstBlend": dst, "_DstBlendAlpha": dsta, "_FlipbookBlending": 0, "_QueueOffset": 0, "_ReceiveFog": 1,
          "_SoftParticlesEnabled": 1 if soft else 0, "_SoftParticlesFarFadeDistance": 1,
          "_SoftParticlesNearFadeDistance": 0, "_SrcBlend": src, "_SrcBlendAlpha": srca, "_Surface": 1, "_ZWrite": 0}
    cols = {"_BaseColor": color, "_Color": color, "_BaseColorAddSubDiff": (0, 0, 0, 0),
            "_CameraFadeParams": (0, 0, 0, 0), "_EmissionColor": (0, 0, 0, 1),
            "_SoftParticleFadeParams": (0, 1, 0, 0) if soft else (0, 0, 0, 0)}
    kws = ["_SURFACE_TYPE_TRANSPARENT"]
    if mode == "multiply":
        kws.append("_ALPHAMODULATE_ON")
    if soft:
        kws.append("_SOFTPARTICLES_ON")
    tex = {"_BaseMap": (base, (1, 1)), "_MainTex": (base, (1, 1)), "_BumpMap": (None, (1, 1)), "_EmissionMap": (None, (1, 1))}
    material(rel, name, PARTICLES_UNLIT, tex, fl, cols, sorted(kws), 3000, {"RenderType": "Transparent"})


# ---------------------------------------------------------------- folders
for f in [UV, UV + "/Textures", UV + "/Resources", UV + "/Resources/UserViewVisuals", "Assets/Scripts/UserViewVisuals"]:
    folder_meta(f)

T = UV + "/Textures/"
for k in ["grey", "cream", "brick"]:
    texture_meta(T + f"facade_{k}_hq.png", aniso=4, max_size=1024)
    texture_meta(T + f"facade_{k}_hq_n.png", normal=True, aniso=4, max_size=1024)
texture_meta(T + "roof_hq.png", aniso=2, max_size=1024)
texture_meta(T + "roof_hq_n.png", normal=True, aniso=2, max_size=1024)
texture_meta(T + "ground_detail.png", srgb=False, aniso=4, max_size=512)
texture_meta(T + "tree_foliage.png", aniso=2, max_size=512)
texture_meta(T + "tree_foliage_n.png", normal=True, aniso=2, max_size=512)
texture_meta(T + "road_hq.png", aniso=8, max_size=512)
texture_meta(T + "road_hq_n.png", normal=True, aniso=8, max_size=512)
for fx in ["fx_smoke", "fx_fire", "fx_spark", "fx_scorch", "fx_oil", "fx_skid", "fx_glass"]:
    texture_meta(T + fx + ".png", clamp=True, alpha_transparency=True, max_size=512)

R = UV + "/Resources/UserViewVisuals/"
for k, nm in [("grey", "Grey"), ("cream", "Cream"), ("brick", "Brick")]:
    lit(R + f"HQ_Facade_{nm}.mat", f"HQ_Facade_{nm}", T + f"facade_{k}_hq.png", T + f"facade_{k}_hq_n.png",
        smooth=1.0, smooth_from_alpha=True, bump_scale=1.0)
lit(R + "HQ_Roof.mat", "HQ_Roof", T + "roof_hq.png", T + "roof_hq_n.png", smooth=1.0, smooth_from_alpha=True)
lit(R + "HQ_Walls.mat", "HQ_Walls", None, None, color=(0.70, 0.68, 0.64, 1), smooth=0.08)
lit(R + "HQ_Ground.mat", "HQ_Ground", None, None, smooth=0.12, detail=T + "ground_detail.png", detail_scale=(1, 1))
# untextured (map2model) cities: roads and trees, mapped by CityRemesher
lit(R + "HQ_Road.mat", "HQ_Road", T + "road_hq.png", T + "road_hq_n.png", smooth=1.0, smooth_from_alpha=True)
for nm, col in [("A", (1.0, 1.0, 1.0, 1)), ("B", (1.08, 1.02, 0.78, 1)), ("C", (0.78, 0.9, 0.82, 1))]:
    lit(R + f"HQ_Tree_{nm}.mat", f"HQ_Tree_{nm}", T + "tree_foliage.png", T + "tree_foliage_n.png", color=col,
        smooth=1.0, smooth_from_alpha=True, bump_scale=0.8)
lit(R + "HiddenForUserView.mat", "HiddenForUserView", None, None, color=(1, 1, 1, 0), alpha_clip=True)

particles(R + "FX_Smoke.mat", "FX_Smoke", T + "fx_smoke.png", "alpha", soft=True)
particles(R + "FX_Fire.mat", "FX_Fire", T + "fx_fire.png", "additive", color=(2.2, 1.6, 1.1, 1), soft=True)
particles(R + "FX_Spark.mat", "FX_Spark", T + "fx_spark.png", "additive", color=(3.0, 1.8, 0.8, 1))
particles(R + "Decal_Scorch.mat", "Decal_Scorch", T + "fx_scorch.png", "multiply")
particles(R + "Decal_Oil.mat", "Decal_Oil", T + "fx_oil.png", "multiply")
particles(R + "Decal_Skid.mat", "Decal_Skid", T + "fx_skid.png", "multiply")
particles(R + "Decal_Glass.mat", "Decal_Glass", T + "fx_glass.png", "alpha")

# script metas (scripts are written separately; GUIDs fixed here)
SC = "Assets/Scripts/UserViewVisuals/"
for s in ["ViewSplit.cs", "ViewSplitCamera.cs", "UserViewVisuals.cs", "CrashSiteDresser.cs", "CityGroundMap.cs", "FireFlicker.cs",
          "CityModel.cs", "CityRemesher.cs", "Map2ModelCity.cs"]:
    script_meta(SC + s)
    print(s, guid(SC + s))
