using System;
using System.Collections.Generic;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using Object = UnityEngine.Object;
using Random = System.Random;

// Fills the city with more to find and more to be fooled by, for DroNet's vision model:
//   * crash sites built from the Awbmecreations car pack ("CarCrash (N)": UserViewVisuals dresses them with smoke,
//     fire and dents, DroneTrainingBridge makes them search targets);
//   * people lying on the ground ("Human (N)", search targets);
//   * look-alikes that are NOT incidents: parked cars along the kerbs and people standing ("Parked Car (N)",
//     "Pedestrian (N)"; no target name prefix, so they never count as ground truth).
// Everything goes under one root object; running again replaces it. Placement is seeded, so it is repeatable:
// open ground only (rays cast down on the city with temporary mesh colliders), away from walls, from the
// existing targets and from the drones' spawn point.
//
// The city is the one UserViewVisuals dresses (its City Root / City Root Name). A city with a Map2ModelCity
// (map2model export, e.g. Warszawa) has its raised road slabs lowered first, as at Play, for the measuring
// only; crash sites then go on the road surfaces where there are any.
//
// Editor: Tools > Drone Training > Dress Scene (then save the scene).
// Batch:  Unity -batchmode -quit -projectPath . -executeMethod SceneDressing.DressSceneBatch
//           [-dressScene Assets/Scenes/Warszawa.unity] [-dressCounts crashes,lying,parked,standing] [-dressSeed 2026]
public static class SceneDressing
{
    const string ScenePath = "Assets/Scenes/SampleScene.unity";
    const string RootName = "Scene Dressing (generated)";
    const string CityName = "narutowicza_textured";
    const string SpawnName = "Searcher";
    const string CarDir = "Assets/Awbmecreations/Mobile Optimize-Free Low Poly Cars/Prefabs/";
    const string PersonPath = "Assets/Plugins/Banana Yellow Games/Characters/Banana Man/Banana Man.fbx";
    static readonly string[] CrashCars = { "Classic Car_9", "Hatchback Car_15", "N_Muscle Car_10", "N Van_10", "Pick Up_11", "Police Car N_4", "Sport Car_39" };
    static readonly string[] ParkedCarModels = { "Classic Car_9", "Hatchback Car_15", "N_Muscle Car_10", "N Van_10", "Pick Up_11", "Sport Car_39" };
    static readonly string[] TargetPrefixes = { "CarCrash", "Human", "Banana Man", "male", "Emergency" };

    public static int Seed = 2026;
    public static int CrashSites = 6, LyingPeople = 5, ParkedCars = 14, Pedestrians = 4;

    const float Cell = 1f;            // ray grid (m)
    const float Inset = 10f;          // keep this far inside the city's bounds (m)
    const float TargetGap = 16f;      // between search targets: more than DroNet's merge radius (15 m)
    const float SpawnGap = 22f;       // from the launch point
    const float DecoyGap = 10f;       // look-alikes from search targets
    const float CarLength = 4.4f, VanLength = 5.0f;

    [MenuItem("Tools/Drone Training/Dress Scene (crashes, people, parked cars)")]
    static void Menu()
    {
        var scene = EditorSceneManager.GetActiveScene();
        string report = Dress();
        EditorSceneManager.MarkSceneDirty(scene);
        Debug.Log(report);
        EditorUtility.DisplayDialog("Dress Scene", report + "\n\nSave the scene to keep it.", "OK");
    }

    [MenuItem("Tools/Drone Training/Remove Scene Dressing")]
    static void RemoveMenu()
    {
        GameObject old = GameObject.Find(RootName);
        if (old != null) { Undo.DestroyObjectImmediate(old); EditorSceneManager.MarkSceneDirty(EditorSceneManager.GetActiveScene()); }
    }

    public static void DressSceneBatch()
    {
        string path = Arg("-dressScene") ?? ScenePath;
        string counts = Arg("-dressCounts");
        if (counts != null)
        {
            int[] c = Array.ConvertAll(counts.Split(','), int.Parse);
            CrashSites = c[0]; LyingPeople = c[1]; ParkedCars = c[2]; Pedestrians = c[3];
        }
        if (Arg("-dressSeed") is string seed) Seed = int.Parse(seed);
        var scene = EditorSceneManager.OpenScene(path, OpenSceneMode.Single);
        Debug.Log($"[SceneDressing] {path}: " + Dress());
        if (!EditorSceneManager.SaveScene(scene)) { Debug.LogError("[SceneDressing] could not save " + path); EditorApplication.Exit(1); }
    }

    static string Arg(string name)
    {
        string[] args = Environment.GetCommandLineArgs();
        for (int i = 0; i < args.Length - 1; i++) if (args[i] == name) return args[i + 1];
        return null;
    }

    static GameObject FindCity()
    {
        var uvv = Object.FindAnyObjectByType<UserViewVisuals>();
        if (uvv != null && uvv.cityRoot != null) return uvv.cityRoot.gameObject;
        GameObject go = GameObject.Find(uvv != null && !string.IsNullOrEmpty(uvv.cityRootName) ? uvv.cityRootName : CityName);
        return go != null ? go : GameObject.Find(CityName);
    }

    // ------------------------------------------------------------------ main
    static string Dress()
    {
        GameObject old = GameObject.Find(RootName);
        if (old != null) Object.DestroyImmediate(old);

        GameObject city = FindCity();
        if (city == null) throw new InvalidOperationException("no city model in the scene (UserViewVisuals > City Root Name)");
        var log = new StringBuilder($"city '{city.name}'; ");

        // The person-only visuals (smoke, fire, textures) are built at Play by this object.
        if (Object.FindAnyObjectByType<UserViewVisuals>() == null)
        {
            new GameObject("UserViewVisuals").AddComponent<UserViewVisuals>();
            log.Append("added UserViewVisuals; ");
        }

        // map2model cities: lower the road slabs as Map2ModelCity does at Play; put the meshes back afterwards
        var savedMeshes = new List<(MeshFilter, Mesh)>();
        foreach (MeshFilter mf in city.GetComponentsInChildren<MeshFilter>()) savedMeshes.Add((mf, mf.sharedMesh));
        var m2m = Object.FindAnyObjectByType<Map2ModelCity>();
        if (m2m != null && m2m.enabled && m2m.flattenRoads)
        {
            typeof(Map2ModelCity).GetMethod("Awake", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic)
                ?.Invoke(m2m, null);
            log.Append("roads flattened for measuring; ");
        }

        var tempColliders = new List<MeshCollider>();
        foreach (MeshFilter mf in city.GetComponentsInChildren<MeshFilter>())
        {
            if (mf.sharedMesh == null || mf.GetComponent<Collider>() != null) continue;
            var mc = mf.gameObject.AddComponent<MeshCollider>();
            mc.sharedMesh = mf.sharedMesh;
            tempColliders.Add(mc);
        }
        Physics.SyncTransforms();
        try
        {
            var map = new GroundMap(WorldBounds(city), city.transform);
            log.Append(map.Describe());
            var root = new GameObject(RootName);
            Undo.RegisterCreatedObjectUndo(root, "Dress Scene");
            new Placer(map, root.transform, new Random(Seed), log).Run();
            return log.ToString();
        }
        finally
        {
            foreach (MeshCollider mc in tempColliders) Object.DestroyImmediate(mc);
            foreach (var (mf, mesh) in savedMeshes)
                if (mf.sharedMesh != mesh)
                {
                    Mesh temp = mf.sharedMesh;
                    mf.sharedMesh = mesh;
                    CityModel.Forget(temp);
                    if (temp != null && !EditorUtility.IsPersistent(temp)) Object.DestroyImmediate(temp);
                }
            Physics.SyncTransforms();
        }
    }

    static Bounds WorldBounds(GameObject go)
    {
        bool any = false;
        var b = new Bounds(go.transform.position, Vector3.zero);
        foreach (Renderer r in go.GetComponentsInChildren<Renderer>())
        {
            if (!r.enabled || r is ParticleSystemRenderer) continue;
            if (!any) { b = r.bounds; any = true; } else b.Encapsulate(r.bounds);
        }
        return b;
    }

    // ------------------------------------------------------------------ where the open ground is
    sealed class GroundMap
    {
        public readonly Bounds bounds;
        public readonly int nx, nz;
        public readonly float[] height, wallDist;
        public readonly bool[] open, road;
        public readonly float ground;

        public readonly Transform cityRoot;

        public GroundMap(Bounds b, Transform city)
        {
            bounds = b;
            cityRoot = city.root;
            nx = Mathf.CeilToInt(b.size.x / Cell);
            nz = Mathf.CeilToInt(b.size.z / Cell);
            height = new float[nx * nz];
            open = new bool[nx * nz];
            road = new bool[nx * nz];
            var hit = new bool[nx * nz];
            var flatUp = new bool[nx * nz];
            var hs = new List<float>();
            for (int z = 0; z < nz; z++)
            for (int x = 0; x < nx; x++)
            {
                int i = z * nx + x;
                Vector3 p = Center(x, z);
                if (Physics.Raycast(new Vector3(p.x, b.max.y + 50f, p.z), Vector3.down, out RaycastHit h, b.size.y + 100f,
                                    Physics.DefaultRaycastLayers, QueryTriggerInteraction.Ignore))
                {
                    hit[i] = true;
                    height[i] = h.point.y;
                    flatUp[i] = h.normal.y > 0.97f && h.transform.IsChildOf(city);
                    road[i] = IsRoad(h);
                    hs.Add(h.point.y);
                }
            }
            ground = Mode(hs, b.min.y);                                 // the streets' level: the commonest height
            var wall = new bool[nx * nz];
            for (int i = 0; i < wall.Length; i++)
            {
                wall[i] = !hit[i] || height[i] > ground + 0.6f;         // walls, kerbs, objects (and holes)
                open[i] = hit[i] && flatUp[i] && Mathf.Abs(height[i] - ground) < 0.4f;
            }
            wallDist = Chamfer(wall);
        }

        // The lowest height (0.25 m bins) that at least 15% of the rays hit: the streets, not a low rim around the
        // model and not the roofs (in a dense city the roofs may cover more than the streets).
        static float Mode(List<float> hs, float fallback)
        {
            if (hs.Count == 0) return fallback;
            var bins = new SortedDictionary<int, int>();
            foreach (float h in hs) { int k = Mathf.RoundToInt(h * 4f); bins[k] = bins.TryGetValue(k, out int n) ? n + 1 : 1; }
            int best = 0, count = -1;
            foreach (var kv in bins)
            {
                if (kv.Value >= 0.15f * hs.Count) return kv.Key / 4f;
                if (kv.Value > count) { best = kv.Key; count = kv.Value; }
            }
            return best / 4f;
        }

        // A road surface of an analysed map2model city (CityModel), not just open ground.
        static bool IsRoad(RaycastHit h)
        {
            if (!(h.collider is MeshCollider mc)) return false;
            CityModel.Result r = CityModel.Get(mc.sharedMesh);
            return r != null && h.triangleIndex >= 0 && h.triangleIndex < r.part.Length && r.part[h.triangleIndex] == CityModel.Part.Road;
        }

        public bool Road(Vector3 p) => Cell2(p, out int x, out int z) && road[z * nx + x];

        public Vector3 Center(int x, int z) => new Vector3(bounds.min.x + (x + 0.5f) * Cell, 0f, bounds.min.z + (z + 0.5f) * Cell);

        public bool Cell2(Vector3 p, out int x, out int z)
        {
            x = Mathf.FloorToInt((p.x - bounds.min.x) / Cell);
            z = Mathf.FloorToInt((p.z - bounds.min.z) / Cell);
            return x >= 0 && z >= 0 && x < nx && z < nz;
        }

        // Every cell within radius is open ground at the same level (no kerb, car, bench or wall).
        public bool Flat(Vector3 p, float radius, out float y)
        {
            y = 0f;
            if (!Cell2(p, out int cx, out int cz) || !open[cz * nx + cx]) return false;
            y = height[cz * nx + cx];
            int r = Mathf.CeilToInt(radius / Cell);
            for (int dz = -r; dz <= r; dz++)
            for (int dx = -r; dx <= r; dx++)
            {
                if ((dx * dx + dz * dz) * Cell * Cell > radius * radius) continue;
                int x = cx + dx, z = cz + dz;
                if (x < 0 || z < 0 || x >= nx || z >= nz) return false;
                int i = z * nx + x;
                if (!open[i] || Mathf.Abs(height[i] - y) > 0.25f) return false;
            }
            return true;
        }

        public float WallDist(Vector3 p) => Cell2(p, out int x, out int z) ? wallDist[z * nx + x] : 0f;

        // Direction along the nearest wall (the kerb), from the gradient of the wall distance.
        public float KerbYaw(Vector3 p)
        {
            if (!Cell2(p, out int x, out int z)) return 0f;
            float D(int ax, int az) => wallDist[Mathf.Clamp(az, 0, nz - 1) * nx + Mathf.Clamp(ax, 0, nx - 1)];
            float gx = D(x + 2, z) - D(x - 2, z), gz = D(x, z + 2) - D(x, z - 2);
            if (Mathf.Abs(gx) + Mathf.Abs(gz) < 1e-3f) return 0f;
            return Mathf.Atan2(gx, gz) * Mathf.Rad2Deg + 90f;            // perpendicular to the way away from the wall
        }

        float[] Chamfer(bool[] wall)
        {
            const float Big = 1e6f, D1 = Cell, D2 = Cell * 1.41421f;
            var d = new float[wall.Length];
            for (int i = 0; i < d.Length; i++) d[i] = wall[i] ? 0f : Big;
            for (int z = 0; z < nz; z++)
            for (int x = 0; x < nx; x++)
            {
                int i = z * nx + x;
                if (x > 0) d[i] = Mathf.Min(d[i], d[i - 1] + D1);
                if (z > 0) d[i] = Mathf.Min(d[i], d[i - nx] + D1);
                if (x > 0 && z > 0) d[i] = Mathf.Min(d[i], d[i - nx - 1] + D2);
                if (x < nx - 1 && z > 0) d[i] = Mathf.Min(d[i], d[i - nx + 1] + D2);
            }
            for (int z = nz - 1; z >= 0; z--)
            for (int x = nx - 1; x >= 0; x--)
            {
                int i = z * nx + x;
                if (x < nx - 1) d[i] = Mathf.Min(d[i], d[i + 1] + D1);
                if (z < nz - 1) d[i] = Mathf.Min(d[i], d[i + nx] + D1);
                if (x < nx - 1 && z < nz - 1) d[i] = Mathf.Min(d[i], d[i + nx + 1] + D2);
                if (x > 0 && z < nz - 1) d[i] = Mathf.Min(d[i], d[i + nx - 1] + D2);
            }
            return d;
        }

        public string Describe()
        {
            int o = 0, rd = 0;
            for (int i = 0; i < open.Length; i++) { if (open[i]) o++; if (open[i] && road[i]) rd++; }
            return $"city {bounds.size.x:F0}x{bounds.size.z:F0} m, ground y={ground:F2}, open ground {o * Cell * Cell:F0} m2 ({rd * Cell * Cell:F0} m2 road); ";
        }
    }

    // ------------------------------------------------------------------ what goes where
    sealed class Placer
    {
        readonly GroundMap map;
        readonly Transform root;
        readonly Random rng;
        readonly StringBuilder log;
        readonly List<Vector3> targets = new List<Vector3>();     // existing and new search targets
        readonly List<Vector3> things = new List<Vector3>();      // everything else that takes room
        readonly List<float> thingRadius = new List<float>();
        readonly Dictionary<string, int> nextIndex = new Dictionary<string, int>();
        Vector3 spawn;
        bool hasSpawn;
        List<Vector3> cells;

        public Placer(GroundMap map, Transform root, Random rng, StringBuilder log)
        {
            this.map = map; this.root = root; this.rng = rng; this.log = log;
        }

        public void Run()
        {
            CollectScene();
            var all = new List<Vector3>();
            Bounds b = map.bounds;
            for (int z = 0; z < map.nz; z++)
            for (int x = 0; x < map.nx; x++)
            {
                Vector3 p = map.Center(x, z);
                if (p.x < b.min.x + Inset || p.x > b.max.x - Inset || p.z < b.min.z + Inset || p.z > b.max.z - Inset) continue;
                if (map.open[z * map.nx + x]) all.Add(p);
            }
            for (int i = all.Count - 1; i > 0; i--) { int j = rng.Next(i + 1); (all[i], all[j]) = (all[j], all[i]); }
            cells = all;

            // crash sites on the roads first (if the model has any), then anywhere open
            int crashes = Place(CrashSites, 4.5f, 0f, 16f, TargetGap, true, CrashSite, onRoad: true);
            crashes += Place(CrashSites - crashes, 4.5f, 0f, 16f, TargetGap, true, CrashSite);
            int lying = Place(LyingPeople, 1.5f, 2f, 99f, TargetGap, true, LyingPerson);
            int parked = Place(ParkedCars, 3f, 2.5f, 9f, DecoyGap, false, ParkedCar);
            int standing = Place(Pedestrians, 1f, 1.5f, 99f, DecoyGap * 0.8f, false, Pedestrian);
            log.Append($"placed {crashes} crash sites, {lying} people lying, {parked} parked cars, {standing} pedestrians (seed {Seed})");
        }

        void CollectScene()
        {
            foreach (Transform t in Object.FindObjectsByType<Transform>())
            {
                foreach (string prefix in TargetPrefixes)
                    if (t.name.StartsWith(prefix, StringComparison.Ordinal))
                    {
                        targets.Add(t.position);
                        Count(t.name, prefix);
                        break;
                    }
                foreach (string prefix in new[] { "Parked Car", "Pedestrian" }) Count(t.name, prefix);
                if (!hasSpawn && t.name == SpawnName) { spawn = t.position; hasSpawn = true; }
            }
            // anything else standing in the city (cubes, markers, older dressing): keep clear of its footprint
            foreach (GameObject go in EditorSceneManager.GetActiveScene().GetRootGameObjects())
            {
                if (go.transform == map.cityRoot || go.transform == root || go.GetComponent<Camera>() != null || go.GetComponent<Light>() != null) continue;
                foreach (Renderer r in go.GetComponentsInChildren<Renderer>())
                {
                    if (!r.enabled) continue;
                    things.Add(r.bounds.center);
                    thingRadius.Add(Mathf.Max(r.bounds.extents.x, r.bounds.extents.z));
                }
            }
        }

        void Count(string name, string prefix)
        {
            if (!name.StartsWith(prefix, StringComparison.Ordinal)) return;
            int n = 1;
            int open = name.LastIndexOf('('), close = name.LastIndexOf(')');
            if (open > 0 && close > open && int.TryParse(name.Substring(open + 1, close - open - 1), out int k)) n = k;
            nextIndex[prefix] = Math.Max(nextIndex.TryGetValue(prefix, out int m) ? m : 1, n + 1);
        }

        string NextName(string prefix)
        {
            int n = nextIndex.TryGetValue(prefix, out int m) ? m : 1;
            nextIndex[prefix] = n + 1;
            return $"{prefix} ({n})";
        }

        // Picks up to count spots in the shuffled open ground and builds one thing on each.
        int Place(int count, float radius, float minWall, float maxWall, float targetGap, bool isTarget, Func<Vector3, float, bool> build,
                  bool onRoad = false)
        {
            int placed = 0;
            foreach (Vector3 c in cells)
            {
                if (placed >= count) break;
                if (onRoad && !map.Road(c)) continue;
                float wd = map.WallDist(c);
                if (!onRoad && (wd < minWall || wd > maxWall)) continue;
                if (hasSpawn && Flat2(c, spawn) < SpawnGap) continue;
                if (Near(targets, c, targetGap)) continue;
                bool blocked = false;
                for (int i = 0; i < things.Count && !blocked; i++) blocked = Flat2(c, things[i]) < radius + thingRadius[i] + 2f;
                if (blocked) continue;
                if (!map.Flat(c, radius, out float y)) continue;
                if (!build(new Vector3(c.x, y, c.z), radius)) continue;
                if (isTarget) targets.Add(c);
                things.Add(c);
                thingRadius.Add(radius);
                placed++;
            }
            if (placed < count && !onRoad) Debug.LogWarning($"[SceneDressing] room for only {placed} of {count} (radius {radius} m)");
            return placed;
        }

        static float Flat2(Vector3 a, Vector3 b) => new Vector2(a.x - b.x, a.z - b.z).magnitude;
        static bool Near(List<Vector3> ps, Vector3 c, float d)
        {
            foreach (Vector3 p in ps) if (Flat2(p, c) < d) return true;
            return false;
        }

        float Range(float a, float b) => a + (float)rng.NextDouble() * (b - a);
        T Pick<T>(IList<T> xs) => xs[rng.Next(xs.Count)];

        // --- crash: one car, or two where the second hit the first one's side
        bool CrashSite(Vector3 p, float radius)
        {
            var site = new GameObject(NextName("CarCrash")).transform;
            site.SetParent(root, false);
            site.position = p;
            float yaw = Range(0f, 360f);
            string a = Pick(CrashCars);
            GameObject carA = Car(a, site, p, yaw, a == "N Van_10" ? VanLength : CarLength, out float widthA);
            if (rng.NextDouble() < 0.7)
            {
                string bName = Pick(CrashCars);
                float lengthB = bName == "N Van_10" ? VanLength : CarLength;
                Quaternion q = Quaternion.Euler(0f, yaw, 0f);
                float side = rng.NextDouble() < 0.5 ? -1f : 1f;
                Vector3 at = p + q * new Vector3(side * (widthA / 2f + lengthB / 2f - 0.5f), 0f, Range(-1.2f, 1.2f));
                Car(bName, site, at, yaw + side * 90f + Range(-30f, 30f), lengthB, out _);
            }
            // the site's position is what the ground truth reports: put it at the middle of the wreck
            Vector3 mid = WorldBounds(site.gameObject).center;
            var kids = new List<(Transform, Vector3)>();
            foreach (Transform k in site) kids.Add((k, k.position));
            site.position = new Vector3(mid.x, p.y, mid.z);
            foreach (var (k, pos) in kids) k.position = pos;
            return carA != null;
        }

        bool ParkedCar(Vector3 p, float radius)
        {
            string model = Pick(ParkedCarModels);
            float yaw = map.KerbYaw(p) + (rng.NextDouble() < 0.5 ? 0f : 180f) + Range(-4f, 4f);
            var parent = new GameObject(NextName("Parked Car")).transform;
            parent.SetParent(root, false);
            parent.position = p;
            Car(model, parent, p, yaw, model == "N Van_10" ? VanLength : CarLength, out _);
            return true;
        }

        bool LyingPerson(Vector3 p, float radius)
        {
            GameObject go = Person(NextName("Human"), p, Quaternion.Euler(90f, Range(0f, 360f), 0f), 0.03f);
            return go != null;
        }

        bool Pedestrian(Vector3 p, float radius)
        {
            GameObject go = Person(NextName("Pedestrian"), p, Quaternion.Euler(0f, Range(0f, 360f), 0f), 0f);
            return go != null;
        }

        // A car from the pack, scaled to a real length, its long side along yaw, wheels on the ground at p.
        GameObject Car(string model, Transform parent, Vector3 p, float yaw, float length, out float width)
        {
            var prefab = AssetDatabase.LoadAssetAtPath<GameObject>(CarDir + model + ".prefab");
            if (prefab == null) throw new InvalidOperationException("missing car prefab " + model);
            var go = (GameObject)PrefabUtility.InstantiatePrefab(prefab, parent);
            go.transform.SetPositionAndRotation(Vector3.zero, Quaternion.identity);
            Bounds b = WorldBounds(go);
            bool alongX = b.size.x > b.size.z;
            float s = length / Mathf.Max(b.size.x, b.size.z, 0.01f);
            width = Mathf.Min(b.size.x, b.size.z) * s;
            go.transform.localScale *= s;
            go.transform.rotation = Quaternion.Euler(0f, yaw + (alongX ? 90f : 0f), 0f);
            float y = GroundAt(p);
            go.transform.position = new Vector3(p.x, y, p.z);
            b = WorldBounds(go);
            go.transform.position += new Vector3(p.x - b.center.x, y - b.min.y, p.z - b.center.z);
            return go;
        }

        GameObject Person(string name, Vector3 p, Quaternion rot, float lift)
        {
            var prefab = AssetDatabase.LoadAssetAtPath<GameObject>(PersonPath);
            if (prefab == null) throw new InvalidOperationException("missing " + PersonPath);
            var go = (GameObject)PrefabUtility.InstantiatePrefab(prefab, root);
            go.name = name;
            go.transform.SetPositionAndRotation(p, rot);
            Bounds b = WorldBounds(go);
            go.transform.position += new Vector3(p.x - b.center.x, p.y + lift - b.min.y, p.z - b.center.z);
            return go;
        }

        float GroundAt(Vector3 p) => map.Cell2(p, out int x, out int z) ? map.height[z * map.nx + x] : p.y;
    }
}
