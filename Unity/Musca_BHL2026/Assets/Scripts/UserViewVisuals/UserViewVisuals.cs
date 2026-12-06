using System.Collections;
using System.Collections.Generic;
using UnityEngine;
using UnityEngine.Rendering;
using UnityEngine.Rendering.Universal;

// Makes the scene look better for the people watching, and only for them.
//
// Person cameras (the Game view, the Scene view) get: detailed facades and roofs with normal maps,
// a painted ground (streets, pavements, courtyard grass), crash sites with smoke, fire, debris and
// marks on the road, anti-aliasing and a little colour grading.
// Machine cameras (the drone cameras and the find captures of DroneTrainingBridge, anything that
// renders into a texture) see the scene exactly as before and pay nothing for any of it: see ViewSplit.
// The one change both see: the crashed cars are knocked out of line (poseCarsAsCrashed).
//
// Runs at Play, one frame after Start, so DroneTrainingBridge has added its colliders and taken its
// target list first. Nothing is saved into the scene.
[DisallowMultipleComponent]
public class UserViewVisuals : MonoBehaviour
{
    [Header("What to improve (person cameras only)")]
    public bool betterCityTextures = true;
    [Tooltip("Paint streets, pavements and grass onto the flat green ground.")]
    public bool groundMap = true;
    public bool crashSites = true;
    [Tooltip("SMAA and a little colour grading on cameras that draw to the screen.")]
    public bool screenPostProcessing = true;

    [Header("City")]
    [Tooltip("Root of the city model; looked up by name if empty.")]
    public Transform cityRoot;
    public string cityRootName = "narutowicza_textured";
    [Tooltip("Ground texture detail (pixels per metre, capped at 2048 px).")]
    public float groundPixelsPerUnit = 8f;
    [Tooltip("Size of one repeat of the fine ground grain (m).")]
    public float groundGrainSize = 2.5f;
    public float pavementWidth = 0.9f;
    [Tooltip("Rays per metre used to find the buildings for the ground map (lower for big maps).")]
    public float groundRaysPerUnit = 3f;
    [Tooltip("Open space further than this from every wall is park or square.")]
    public float squareDistance = 6.5f;
    [Tooltip("Gaps narrower than this are passages into courtyards, not streets.")]
    public float minStreetGap = 1.2f;
    [Tooltip("Parks and squares reach the pavement of the buildings around them (good for spread-out maps).")]
    public bool parksReachWalls = false;

    [Header("Untextured city models (no UVs, e.g. map2model)")]
    [Tooltip("Height of one storey on the generated facades (scene units).")]
    public float floorHeight = 0.6f;
    public float roofTileSize = 6f;
    public float roadTileSize = 5f;
    [Tooltip("Cone-shaped solids no wider than this (scene units) are trees.")]
    public float treeMaxWidth = 15f;

    [Header("Crash sites (objects whose name starts with the prefix)")]
    public string crashNamePrefix = "CarCrash";
    [Tooltip("Knock the cars out of line. This is geometry, so drones see it too (no render cost).")]
    public bool poseCarsAsCrashed = true;
    [Tooltip("Dented bodywork (person cameras only). Builds need Read/Write on the car models.")]
    public bool dentCars = true;
    [Range(0f, 1f)] public float fireProbability = 0.75f;
    [Range(0f, 2f)] public float smokeAmount = 1f;
    [Range(0f, 2f)] public float fireAmount = 1f;
    public bool fireLights = true;

    const string ResourceFolder = "UserViewVisuals/";
    readonly List<Object> created = new List<Object>();
    readonly Dictionary<(Material, Color, float), Material> tintCache = new Dictionary<(Material, Color, float), Material>();
    readonly List<Collider> temporaryColliders = new List<Collider>();
    GameObject root;

    void Start()
    {
        StartCoroutine(SetUp());
    }

    IEnumerator SetUp()
    {
        yield return null;   // after every Start (DroneTrainingBridge adds the city colliders in its Start)
        var watch = System.Diagnostics.Stopwatch.StartNew();
        root = new GameObject("UserView Visuals (person cameras only)");
        root.layer = ViewSplit.Layer;

        if (cityRoot == null && !string.IsNullOrEmpty(cityRootName))
        {
            GameObject go = GameObject.Find(cityRootName);
            if (go != null) cityRoot = go.transform;
        }

        string summary = "";
        try
        {
            if (cityRoot != null && (betterCityTextures || groundMap))
            {
                EnsureCityColliders();
                summary += SetUpCity();
            }
            else if (cityRoot == null)
                Debug.LogWarning($"[UserViewVisuals] city '{cityRootName}' not found; city textures and ground left as they are.");
            if (crashSites) summary += SetUpCrashSites();
            if (screenPostProcessing) summary += SetUpScreenCameras();
        }
        finally
        {
            foreach (Collider c in temporaryColliders) if (c != null) Destroy(c);
            temporaryColliders.Clear();
        }
        Debug.Log($"[UserViewVisuals] ready in {watch.ElapsedMilliseconds} ms:{summary}. " +
                  "Drone and capture cameras still render the original scene.");
    }

    void OnDestroy()
    {
        ViewSplit.Clear();
        foreach (Object o in created) if (o != null) Destroy(o);
        created.Clear();
        tintCache.Clear();
        if (root != null) Destroy(root);
    }

    // ------------------------------------------------------------------ city
    string SetUpCity()
    {
        Material Load(string n)
        {
            var m = Resources.Load<Material>(ResourceFolder + n);
            if (m == null) Debug.LogWarning($"[UserViewVisuals] missing material Resources/{ResourceFolder}{n}");
            return m;
        }
        Material cream = Load("HQ_Facade_Cream"), grey = Load("HQ_Facade_Grey"), brick = Load("HQ_Facade_Brick");
        Material roof = Load("HQ_Roof"), walls = Load("HQ_Walls"), hidden = Load("HiddenForUserView");
        Material groundTemplate = Load("HQ_Ground");

        int swapped = 0;
        bool groundDone = false;
        string remeshed = "";
        foreach (MeshRenderer r in cityRoot.GetComponentsInChildren<MeshRenderer>())
        {
            var mf = r.GetComponent<MeshFilter>();
            if (mf != null && CityModel.IsUntextured(mf.sharedMesh) && mf.sharedMesh.isReadable &&
                RemeshUntextured(r, mf, ref groundDone, ref remeshed))
                continue;
            Material[] src = r.sharedMaterials;
            var user = (Material[])src.Clone();
            bool changed = false;
            for (int i = 0; i < src.Length; i++)
            {
                if (src[i] == null) continue;
                string key = (src[i].name + " " + (src[i].mainTexture != null ? src[i].mainTexture.name : "")).ToLowerInvariant();
                Material hq = null;
                if (key.Contains("ground"))
                {
                    if (groundMap && !groundDone && hidden != null && groundTemplate != null && BuildGround(r, i, groundTemplate))
                    {
                        user[i] = hidden;   // people see the painted ground quad instead
                        groundDone = true;
                        changed = true;
                    }
                    continue;
                }
                if (!betterCityTextures) continue;
                if (key.Contains("facade_cream")) hq = cream;
                else if (key.Contains("facade_grey")) hq = grey;
                else if (key.Contains("facade_brick")) hq = brick;
                else if (key.Contains("roof")) hq = roof;
                else if (key.Contains("buildings")) hq = walls;
                if (hq == null) continue;
                user[i] = WithTiling(hq, src[i]);
                changed = true;
                swapped++;
            }
            if (changed) ViewSplit.RegisterMaterials(r, user);
        }
        return $" {swapped} city materials upgraded,{remeshed}" + (groundDone ? " ground painted," : (groundMap ? " ground NOT painted," : ""));
    }

    // An untextured model (no UVs): people get a rebuilt mesh with UVs and its own materials
    // (facades, roofs, asphalt, trees); drones keep the original mesh. See CityRemesher.
    bool RemeshUntextured(MeshRenderer r, MeshFilter mf, ref bool groundDone, ref string summary)
    {
        CityModel.Result model = CityModel.Get(mf.sharedMesh)
                                 ?? CityModel.Analyse(mf, new CityModel.Settings { treeMaxWidth = treeMaxWidth });
        if (model == null) return false;
        Material hidden = Resources.Load<Material>(ResourceFolder + "HiddenForUserView");
        Material groundTemplate = Resources.Load<Material>(ResourceFolder + "HQ_Ground");
        bool painted = false;
        if (groundMap && !groundDone && model.groundSubmesh >= 0 && hidden != null && groundTemplate != null)
            painted = groundDone = BuildGround(r, model.groundSubmesh, groundTemplate);

        Mesh user = null;
        List<CityRemesher.Slot> slots = null;
        if (betterCityTextures)
        {
            var settings = new CityRemesher.Settings
            {
                floorHeight = floorHeight, roofTile = Mathf.Max(0.1f, roofTileSize), roadTile = Mathf.Max(0.1f, roadTileSize),
            };
            user = CityRemesher.Build(model, settings, out slots);
            created.Add(user);
        }
        CityModel.Forget(mf.sharedMesh);   // the analysis is large; the ground map was its last user

        Material originalGround = model.groundSubmesh >= 0 && model.groundSubmesh < r.sharedMaterials.Length
            ? r.sharedMaterials[model.groundSubmesh] : null;
        if (user == null)
        {
            if (!painted) return false;
            var mats = (Material[])r.sharedMaterials.Clone();
            mats[model.groundSubmesh] = hidden;
            ViewSplit.RegisterMaterials(r, mats);
            return true;
        }
        var userMats = new Material[slots.Count];
        for (int i = 0; i < slots.Count; i++)
            userMats[i] = slots[i] == CityRemesher.Slot.Ground ? (painted ? hidden : originalGround) : SlotMaterial(slots[i]);
        ViewSplit.RegisterMesh(mf, user);
        ViewSplit.RegisterMaterials(r, userMats);
        summary += $" '{model.mesh.name}' rebuilt for people ({model.buildings} buildings, {model.roads} road pieces, {model.trees} trees),";
        return true;
    }

    Material SlotMaterial(CityRemesher.Slot slot)
    {
        string n;
        switch (slot)
        {
            case CityRemesher.Slot.FacadeCream: n = "HQ_Facade_Cream"; break;
            case CityRemesher.Slot.FacadeGrey: n = "HQ_Facade_Grey"; break;
            case CityRemesher.Slot.FacadeBrick: n = "HQ_Facade_Brick"; break;
            case CityRemesher.Slot.Roof: n = "HQ_Roof"; break;
            case CityRemesher.Slot.Road: n = "HQ_Road"; break;
            case CityRemesher.Slot.TreeA: n = "HQ_Tree_A"; break;
            case CityRemesher.Slot.TreeB: n = "HQ_Tree_B"; break;
            default: n = "HQ_Tree_C"; break;
        }
        var m = Resources.Load<Material>(ResourceFolder + n);
        if (m == null) Debug.LogWarning($"[UserViewVisuals] missing material Resources/{ResourceFolder}{n}");
        return m;
    }

    // The HQ material with the original's texture tiling (the new textures share the old layout).
    Material WithTiling(Material hq, Material original)
    {
        if (!original.HasProperty("_BaseMap")) return hq;
        Vector2 sc = original.GetTextureScale("_BaseMap"), off = original.GetTextureOffset("_BaseMap");
        if (sc == Vector2.one && off == Vector2.zero) return hq;
        var m = new Material(hq) { name = hq.name + " (tiled)" };
        m.SetTextureScale("_BaseMap", sc);
        m.SetTextureOffset("_BaseMap", off);
        created.Add(m);
        return m;
    }

    bool BuildGround(MeshRenderer r, int submesh, Material template)
    {
        if (!CityGroundMap.TryFindGround(r, submesh, out CityGroundMap.Rect3 rect))
        {
            Debug.LogWarning("[UserViewVisuals] the ground is not a flat, level rectangle; leaving it as it is.");
            return false;
        }
        int mask = Physics.DefaultRaycastLayers & ~ViewSplit.Mask & ~(1 << 2);
        var settings = new CityGroundMap.Settings
        {
            pixelsPerUnit = groundPixelsPerUnit, pavementWidth = pavementWidth, cellsPerUnit = Mathf.Max(0.05f, groundRaysPerUnit),
            squareDistance = squareDistance, minStreetGap = minStreetGap, parksReachWalls = parksReachWalls,
            isBuilding = CityModel.IsBuildingHit,
        };
        Texture2D map = CityGroundMap.Paint(rect, cityRoot, mask, settings);
        created.Add(map);
        var mat = new Material(template) { name = "UserView Ground" };
        created.Add(mat);
        mat.SetTexture("_BaseMap", map);
        float grain = Mathf.Max(0.1f, groundGrainSize);
        mat.SetTextureScale("_DetailAlbedoMap", new Vector2(rect.SizeU / grain, rect.SizeV / grain));
        GameObject quad = CityGroundMap.CreateQuad(rect, mat, 0.004f, root.transform);
        created.Add(quad.GetComponent<MeshFilter>().sharedMesh);
        return true;
    }

    // Colliders for the ground-map rays when nobody else added them (DroneTrainingBridge normally does).
    void EnsureCityColliders()
    {
        if (cityRoot.GetComponentInChildren<Collider>() != null) return;
        foreach (MeshFilter mf in cityRoot.GetComponentsInChildren<MeshFilter>())
        {
            if (mf.sharedMesh == null || (!mf.sharedMesh.isReadable && !Application.isEditor)) continue;
            var c = mf.gameObject.AddComponent<MeshCollider>();
            c.sharedMesh = mf.sharedMesh;
            temporaryColliders.Add(c);
        }
        Physics.SyncTransforms();
    }

    // ------------------------------------------------------------------ crash sites
    string SetUpCrashSites()
    {
        if (string.IsNullOrEmpty(crashNamePrefix)) return "";
        var assets = new CrashSiteDresser.Assets
        {
            smoke = Resources.Load<Material>(ResourceFolder + "FX_Smoke"),
            fire = Resources.Load<Material>(ResourceFolder + "FX_Fire"),
            spark = Resources.Load<Material>(ResourceFolder + "FX_Spark"),
            scorch = Resources.Load<Material>(ResourceFolder + "Decal_Scorch"),
            oil = Resources.Load<Material>(ResourceFolder + "Decal_Oil"),
            skid = Resources.Load<Material>(ResourceFolder + "Decal_Skid"),
            glass = Resources.Load<Material>(ResourceFolder + "Decal_Glass"),
        };
        var settings = new CrashSiteDresser.Settings
        {
            poseCars = poseCarsAsCrashed, dentCars = dentCars, fireProbability = fireProbability,
            smokeAmount = smokeAmount, fireAmount = fireAmount, fireLight = fireLights,
        };

        var sites = new List<Transform>();
        foreach (Transform t in FindObjectsByType<Transform>(FindObjectsSortMode.None))
        {
            if (!t.name.StartsWith(crashNamePrefix, System.StringComparison.Ordinal)) continue;
            bool nested = false;
            for (Transform p = t.parent; p != null && !nested; p = p.parent)
                nested = p.name.StartsWith(crashNamePrefix, System.StringComparison.Ordinal);
            if (!nested && t.GetComponent<CrashSiteDresser>() == null) sites.Add(t);
        }
        int burning = 0;
        foreach (Transform t in sites)
        {
            var d = t.gameObject.AddComponent<CrashSiteDresser>();
            d.Build(assets, settings, Tinted);
            if (d.burning) burning++;
        }
        Physics.SyncTransforms();
        return $" {sites.Count} crash sites dressed ({burning} burning)";
    }

    // A copy of a material, darkened by tint (for burnt / dirty cars); cached so sites share them.
    Material Tinted(Material src, Color tint, float smoothness)
    {
        if (src == null) return null;
        var key = (src, tint, smoothness);
        if (tintCache.TryGetValue(key, out Material m)) return m;
        m = new Material(src) { name = src.name + " (crash)" };
        if (m.HasProperty("_BaseColor")) m.SetColor("_BaseColor", m.GetColor("_BaseColor") * tint);
        else if (m.HasProperty("_Color")) m.color *= tint;
        if (m.HasProperty("_Smoothness")) m.SetFloat("_Smoothness", smoothness);
        created.Add(m);
        tintCache[key] = m;
        return m;
    }

    // ------------------------------------------------------------------ screen cameras
    string SetUpScreenCameras()
    {
        int n = 0;
        foreach (Camera cam in FindObjectsByType<Camera>(FindObjectsSortMode.None))
        {
            if (!ViewSplit.IsPersonCamera(cam)) continue;
            UniversalAdditionalCameraData data = cam.GetUniversalAdditionalCameraData();
            if (data == null) continue;
            data.renderPostProcessing = true;
            if (data.antialiasing == AntialiasingMode.None)
            {
                data.antialiasing = AntialiasingMode.SubpixelMorphologicalAntiAliasing;
                data.antialiasingQuality = AntialiasingQuality.Medium;
            }
            n++;
        }

        // A global volume on top of the scene's: a touch more contrast and saturation, softer glow
        // for the fires. Only cameras with post-processing on use it (drone cameras have it off).
        var profile = ScriptableObject.CreateInstance<VolumeProfile>();
        profile.name = "UserView Grading";
        created.Add(profile);
        ColorAdjustments ca = profile.Add<ColorAdjustments>();
        ca.contrast.Override(12f);
        ca.saturation.Override(10f);
        Bloom bloom = profile.Add<Bloom>();
        bloom.threshold.Override(1f);
        bloom.intensity.Override(0.6f);
        bloom.scatter.Override(0.65f);
        var go = new GameObject("UserView Grading Volume");
        go.transform.SetParent(root.transform, false);
        go.layer = 0;   // cameras' volume mask defaults to Default
        var volume = go.AddComponent<Volume>();
        volume.isGlobal = true;
        volume.priority = 10f;
        volume.sharedProfile = profile;
        return $", {n} screen camera(s) with SMAA + grading";
    }
}
