using UnityEngine;

// Geometry fix-ups for city models made with map2model (a 3D-print map generator). Unlike the rest
// of UserViewVisuals this changes the scene for EVERY camera, the drones' included.
//
// map2model raises every road as a slab as tall as the buildings (on a print, the roads must stand
// out). In a flight scene that turns each main road into a wall, so flattenRoads lowers the road slabs
// onto the ground. It only moves vertices; triangle count, materials and render cost stay the same.
//
// Runs in Awake, before DroneTrainingBridge adds its colliders in Start, so physics, the drones'
// height-above-ground and the crash checks all see the flat roads. Needs Read/Write on the model.
[DefaultExecutionOrder(-500)]
[DisallowMultipleComponent]
public class Map2ModelCity : MonoBehaviour
{
    [Tooltip("Root of the city model; looked up by name if empty.")]
    public Transform cityRoot;
    public string cityRootName = "warszawa";
    [Tooltip("Lower the raised road slabs onto the ground (drones see this too).")]
    public bool flattenRoads = true;
    [Tooltip("Road surface height above the ground after flattening (scene units).")]
    public float roadLift = 0.05f;
    [Tooltip("Cone-shaped solids no wider than this (scene units) are trees, not roads or buildings.")]
    public float treeMaxWidth = 15f;

    void Awake()
    {
        if (cityRoot == null && !string.IsNullOrEmpty(cityRootName))
        {
            GameObject go = GameObject.Find(cityRootName);
            if (go != null) cityRoot = go.transform;
        }
        if (cityRoot == null)
        {
            Debug.LogWarning($"[Map2ModelCity] city '{cityRootName}' not found.");
            return;
        }
        var watch = System.Diagnostics.Stopwatch.StartNew();
        var settings = new CityModel.Settings { treeMaxWidth = treeMaxWidth };
        foreach (MeshFilter mf in cityRoot.GetComponentsInChildren<MeshFilter>())
        {
            Mesh mesh = mf.sharedMesh;
            if (!CityModel.IsUntextured(mesh)) continue;
            if (!mesh.isReadable)
            {
                Debug.LogWarning($"[Map2ModelCity] '{mesh.name}' is not readable; enable Read/Write in its import settings.");
                continue;
            }
            CityModel.Result r = CityModel.Get(mesh) ?? CityModel.Analyse(mf, settings);
            if (r == null) continue;
            string msg = $"[Map2ModelCity] '{mesh.name}': {r.buildings} buildings, {r.roads} road pieces, {r.trees} trees";
            if (flattenRoads && r.roads > 0 && !float.IsNaN(r.groundY))
            {
                Mesh flat = Flatten(mf, r);
                msg += $"; roads flattened (both views) in {watch.ElapsedMilliseconds} ms";
                mf.sharedMesh = flat;
                foreach (MeshCollider mc in mf.GetComponents<MeshCollider>())
                    if (mc.sharedMesh == mesh) mc.sharedMesh = flat;
            }
            Debug.Log(msg);
        }
    }

    // A copy of the mesh with the road vertices above the ground moved down to ground + roadLift.
    Mesh Flatten(MeshFilter mf, CityModel.Result r)
    {
        Mesh src = r.mesh;
        Mesh flat = Instantiate(src);
        flat.name = src.name + " (flat roads)";
        Vector3[] v = flat.vertices;
        Matrix4x4 toLocal = r.toWorld.inverse;
        float target = r.groundY + roadLift;
        var moved = new bool[v.Length];
        for (int t = 0; t < r.TriangleCount; t++)
        {
            int c = r.comp[t];
            if (c < 0 || r.compKind[c] != CityModel.Kind.Road) continue;
            for (int k = 0; k < 3; k++)
            {
                int i = r.triangles[3 * t + k];
                if (moved[i]) continue;
                moved[i] = true;
                Vector3 w = r.world[i];
                if (w.y <= target) continue;
                w.y = target;
                r.world[i] = w;
                v[i] = toLocal.MultiplyPoint3x4(w);
            }
        }
        flat.vertices = v;
        flat.RecalculateBounds();
        for (int c = 0; c < r.compBounds.Length; c++)
            if (r.compKind[c] == CityModel.Kind.Road)
            {
                Bounds b = r.compBounds[c];
                Vector3 max = b.max;
                max.y = Mathf.Min(max.y, target);
                b.SetMinMax(b.min, max);
                r.compBounds[c] = b;
            }
        // the analysis stays valid for the new mesh (same triangles, updated positions)
        CityModel.Forget(src);
        r.mesh = flat;
        CityModel.Remember(flat, r);
        return flat;
    }
}
