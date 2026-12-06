using System.Collections.Generic;
using UnityEngine;

// Paints a ground texture for the city model, whose ground is one flat green quad without UVs.
// It casts rays down over the ground to find the buildings, then paints by distance to them:
// pavement along the walls, asphalt streets between blocks, grass in courtyards and open squares.
// The result goes on a user-only quad lying on the original ground (ViewSplit hides the original
// ground from people and this quad from drones, so the drones' ground stays the plain green one).
public static class CityGroundMap
{
    public class Settings
    {
        public float cellsPerUnit = 3f;          // ray grid (layout detail)
        public float pixelsPerUnit = 8f;         // texture detail; capped by maxTextureSize
        public int maxTextureSize = 2048;
        public float pavementWidth = 0.9f;       // m of pavement along the walls
        public float minStreetGap = 1.2f;        // narrower gaps are passages, not streets (courtyard test)
        public float squareDistance = 6.5f;      // further from any wall than this = park / square
        public float buildingMinHeight = 0.25f;  // above the ground = a building
        // Parks and squares reach the pavement of the buildings around them (open areas wider than
        // 2 x squareDistance). Off: only the middle of an open area, further than squareDistance from
        // every wall, is green (fine for a dense centre; leaves a wide asphalt ring round every park).
        public bool parksReachWalls = false;
        // Which ray hits are buildings (beyond being high enough and part of the city). Null: all of them.
        public System.Func<RaycastHit, bool> isBuilding;
    }

    // A flat rectangle in world space: corner + two edges.
    public struct Rect3
    {
        public Vector3 origin, edgeU, edgeV;
        public Vector3 At(float u, float v) => origin + edgeU * u + edgeV * v;
        public float SizeU => edgeU.magnitude;
        public float SizeV => edgeV.magnitude;
    }

    // The ground quad of a renderer, from the bounds of the submesh that uses the ground material.
    // Works without Read/Write meshes (SubMeshDescriptor.bounds). False if it is not a flat, level rectangle.
    public static bool TryFindGround(MeshRenderer renderer, int submesh, out Rect3 rect)
    {
        rect = default;
        var mf = renderer.GetComponent<MeshFilter>();
        if (mf == null || mf.sharedMesh == null || submesh >= mf.sharedMesh.subMeshCount) return false;
        Bounds b = mf.sharedMesh.GetSubMesh(submesh).bounds;
        if (b.size == Vector3.zero) return false;
        // the local axis with the smallest extent is the ground's normal
        Vector3 s = b.size;
        int flat = s.x <= s.y && s.x <= s.z ? 0 : (s.y <= s.z ? 1 : 2);
        int a1 = (flat + 1) % 3, a2 = (flat + 2) % 3;
        Vector3 c = b.center, e = b.extents;
        Vector3 du = Vector3.zero, dv = Vector3.zero;
        du[a1] = 2f * e[a1];
        dv[a2] = 2f * e[a2];
        Vector3 local0 = c;
        local0[a1] -= e[a1];
        local0[a2] -= e[a2];
        Transform t = renderer.transform;
        Vector3 o = t.TransformPoint(local0);
        Vector3 u = t.TransformPoint(local0 + du) - o;
        Vector3 v = t.TransformPoint(local0 + dv) - o;
        Vector3 n = Vector3.Cross(u, v);
        if (n.sqrMagnitude < 1e-6f || Mathf.Abs(n.normalized.y) < 0.99f) return false;   // not level
        rect = new Rect3 { origin = o, edgeU = u, edgeV = v };
        return true;
    }

    // A user-only quad on the rectangle (lifted a few mm), with UVs 0..1 along edgeU / edgeV.
    public static GameObject CreateQuad(Rect3 r, Material material, float lift, Transform parent)
    {
        var go = new GameObject("UserView Ground");
        go.layer = ViewSplit.Layer;
        go.transform.SetParent(parent, false);
        var mesh = new Mesh { name = "UserView Ground" };
        Vector3 up = Vector3.up * lift;
        mesh.vertices = new[] { r.At(0, 0) + up, r.At(0, 1) + up, r.At(1, 1) + up, r.At(1, 0) + up };
        mesh.uv = new[] { new Vector2(0, 0), new Vector2(0, 1), new Vector2(1, 1), new Vector2(1, 0) };
        mesh.colors32 = new[] { new Color32(255, 255, 255, 255), new Color32(255, 255, 255, 255),
                                new Color32(255, 255, 255, 255), new Color32(255, 255, 255, 255) };
        Vector3 n = Vector3.Cross(r.edgeV, r.edgeU + r.edgeV);   // Unity: normal = cross(b - a, c - a) for (0,1,2)
        mesh.triangles = n.y > 0f ? new[] { 0, 1, 2, 0, 2, 3 } : new[] { 0, 2, 1, 0, 3, 2 };
        mesh.normals = new[] { Vector3.up, Vector3.up, Vector3.up, Vector3.up };
        mesh.RecalculateTangents();
        mesh.RecalculateBounds();
        go.AddComponent<MeshFilter>().sharedMesh = mesh;
        var mr = go.AddComponent<MeshRenderer>();
        mr.sharedMaterial = material;
        mr.shadowCastingMode = UnityEngine.Rendering.ShadowCastingMode.Off;
        mr.receiveShadows = true;
        return go;
    }

    // Paints the map. Needs colliders on the city (DroneTrainingBridge adds them; UserViewVisuals
    // adds temporary ones otherwise). Only hits on colliders under cityRoot count as buildings.
    public static Texture2D Paint(Rect3 r, Transform cityRoot, int rayMask, Settings s)
    {
        float sizeU = r.SizeU, sizeV = r.SizeV;
        int nu = Mathf.Clamp(Mathf.CeilToInt(sizeU * s.cellsPerUnit), 8, 2048);
        int nv = Mathf.Clamp(Mathf.CeilToInt(sizeV * s.cellsPerUnit), 8, 2048);
        float groundY = r.origin.y;

        // 1. which cells are covered by buildings
        var blocked = new bool[nu * nv];
        var hits = new RaycastHit[16];
        const float above = 300f;
        for (int j = 0; j < nv; j++)
            for (int i = 0; i < nu; i++)
            {
                Vector3 p = r.At((i + 0.5f) / nu, (j + 0.5f) / nv);
                int n = Physics.RaycastNonAlloc(p + Vector3.up * above, Vector3.down, hits, above + 1f,
                                                rayMask, QueryTriggerInteraction.Ignore);
                bool b = false;
                for (int k = 0; k < n && !b; k++)
                    b = hits[k].point.y > groundY + s.buildingMinHeight && hits[k].collider.transform.IsChildOf(cityRoot)
                        && (s.isBuilding == null || s.isBuilding(hits[k]));
                blocked[j * nu + i] = b;
            }

        // 2. distance to the nearest building (two-pass chamfer), in metres
        float cell = sizeU / nu;                 // ~ sizeV / nv
        var dist = new float[nu * nv];
        const float big = 1e6f;
        for (int k = 0; k < dist.Length; k++) dist[k] = blocked[k] ? 0f : big;
        Chamfer(dist, nu, nv, cell);
        bool anyBuilding = false;
        foreach (bool b in blocked) anyBuilding |= b;
        if (!anyBuilding) for (int k = 0; k < dist.Length; k++) dist[k] = s.squareDistance * 2f;

        // 2b. parks reaching the walls: distance to the cores of the open areas (morphological opening)
        float[] toCore = null;
        if (s.parksReachWalls)
        {
            toCore = new float[nu * nv];
            for (int k = 0; k < toCore.Length; k++) toCore[k] = dist[k] > s.squareDistance ? 0f : big;
            Chamfer(toCore, nu, nv, cell);
        }
        // 3. streets: open space reachable from the edge of the map through gaps wider than minStreetGap.
        //    Open space that is not reachable is a courtyard.
        var street = new bool[nu * nv];
        var queue = new Queue<int>();
        float half = s.minStreetGap * 0.5f;
        for (int i = 0; i < nu; i++) { Seed(i); Seed((nv - 1) * nu + i); }
        for (int j = 0; j < nv; j++) { Seed(j * nu); Seed(j * nu + nu - 1); }
        while (queue.Count > 0)
        {
            int k = queue.Dequeue();
            int i = k % nu, j = k / nu;
            if (i > 0) Seed(k - 1);
            if (i < nu - 1) Seed(k + 1);
            if (j > 0) Seed(k - nu);
            if (j < nv - 1) Seed(k + nu);
        }
        void Seed(int k)
        {
            if (street[k] || dist[k] < half) return;
            street[k] = true;
            queue.Enqueue(k);
        }
        // grow the street network back to the walls (the BFS stopped half a gap short of them)
        var reach = new float[nu * nv];                        // 1 = street side, 0 = courtyard side
        for (int k = 0; k < reach.Length; k++) reach[k] = street[k] ? 1f : 0f;
        int grow = Mathf.CeilToInt(half / cell) + 1;
        for (int it = 0; it < grow; it++)
        {
            var next = (float[])reach.Clone();
            for (int j = 0; j < nv; j++)
                for (int i = 0; i < nu; i++)
                {
                    int k = j * nu + i;
                    if (next[k] > 0f || dist[k] <= 0f) continue;
                    if ((i > 0 && reach[k - 1] > 0f) || (i < nu - 1 && reach[k + 1] > 0f) ||
                        (j > 0 && reach[k - nu] > 0f) || (j < nv - 1 && reach[k + nu] > 0f)) next[k] = 1f;
                }
            reach = next;
        }

        // 4. paint
        float ppu = s.pixelsPerUnit;
        int w = Mathf.Clamp(Mathf.RoundToInt(sizeU * ppu), 64, s.maxTextureSize);
        int h = Mathf.Clamp(Mathf.RoundToInt(sizeV * ppu), 64, s.maxTextureSize);
        var px = new Color32[w * h];
        var asphalt = new Color(0.29f, 0.29f, 0.30f);
        var asphaltPatch = new Color(0.235f, 0.235f, 0.245f);
        var pavement = new Color(0.56f, 0.55f, 0.53f);
        var curb = new Color(0.68f, 0.67f, 0.65f);
        var grass = new Color(0.33f, 0.45f, 0.20f);
        var grassDry = new Color(0.47f, 0.48f, 0.27f);
        var dirt = new Color(0.45f, 0.39f, 0.29f);
        float pw = s.pavementWidth;
        float metresPerPixelU = sizeU / w, metresPerPixelV = sizeV / h;
        for (int y = 0; y < h; y++)
        {
            float fv = (y + 0.5f) / h * nv - 0.5f;
            float mv = y * metresPerPixelV;
            for (int x = 0; x < w; x++)
            {
                float fu = (x + 0.5f) / w * nu - 0.5f;
                float mu = x * metresPerPixelU;
                float d = Bilinear(dist, nu, nv, fu, fv);
                float onStreet = Bilinear(reach, nu, nv, fu, fv);
                float n1 = Mathf.PerlinNoise(mu * 0.11f + 17.3f, mv * 0.11f + 5.1f);          // ~9 m blotches
                float n2 = Mathf.PerlinNoise(mu * 0.9f + 3.7f, mv * 0.9f + 41.9f);           // ~1 m grain
                float wobble = (n2 - 0.5f) * 0.25f;

                // street side: pavement along the wall, a curb, then asphalt; big open areas are squares/parks
                Color road = Color.Lerp(asphalt, asphaltPatch, Smooth(0.55f, 0.75f, n1) * 0.8f);
                road *= 0.94f + 0.12f * n2;
                Color walk = pavement * (0.93f + 0.1f * n2);
                float e = d + wobble * 0.3f;
                Color streetCol = e < pw ? walk : road;
                float curbT = 1f - Mathf.Clamp01(Mathf.Abs(e - pw) / 0.07f);
                streetCol = Color.Lerp(streetCol, curb, curbT * 0.8f);
                float park = toCore == null
                    ? Smooth(s.squareDistance - 1f, s.squareDistance + 1f, d + (n1 - 0.5f) * 3f)
                    : (1f - Smooth(s.squareDistance - 1f, s.squareDistance + 1f, Bilinear(toCore, nu, nv, fu, fv) + (n1 - 0.5f) * 3f))
                      * Smooth(pw * 0.9f, pw * 1.3f, e);   // keep the pavement along the walls

                Color green = Color.Lerp(grass, grassDry, Smooth(0.45f, 0.8f, n1)) * (0.9f + 0.2f * n2);
                green = Color.Lerp(green, dirt, Smooth(0.7f, 0.85f, Mathf.PerlinNoise(mu * 0.35f + 9f, mv * 0.35f + 2f)) * 0.7f);
                Color courtyard = e < pw * 0.6f ? walk : green;   // narrow paved strip along courtyard walls

                Color c = Color.Lerp(courtyard, streetCol, onStreet);
                c = Color.Lerp(c, green, park * onStreet);
                c *= Mathf.Lerp(0.72f, 1f, Smooth(0f, 0.5f, d));  // contact shadow at the foot of walls
                px[y * w + x] = c;
            }
        }
        var tex = new Texture2D(w, h, TextureFormat.RGBA32, true)
        {
            name = "UserView Ground Map",
            wrapMode = TextureWrapMode.Clamp,
            filterMode = FilterMode.Trilinear,
            anisoLevel = 4,
        };
        tex.SetPixels32(px);
        tex.Apply(true, true);   // upload with mipmaps, free the CPU copy
        return tex;
    }

    // Two-pass chamfer distance transform in place: 0 at the seeds, big elsewhere -> distance (m).
    static void Chamfer(float[] dist, int nu, int nv, float cell)
    {
        float d1 = cell, d2 = cell * 1.41421356f;
        for (int j = 0; j < nv; j++)
            for (int i = 0; i < nu; i++)
            {
                int k = j * nu + i;
                float d = dist[k];
                if (i > 0) d = Mathf.Min(d, dist[k - 1] + d1);
                if (j > 0)
                {
                    d = Mathf.Min(d, dist[k - nu] + d1);
                    if (i > 0) d = Mathf.Min(d, dist[k - nu - 1] + d2);
                    if (i < nu - 1) d = Mathf.Min(d, dist[k - nu + 1] + d2);
                }
                dist[k] = d;
            }
        for (int j = nv - 1; j >= 0; j--)
            for (int i = nu - 1; i >= 0; i--)
            {
                int k = j * nu + i;
                float d = dist[k];
                if (i < nu - 1) d = Mathf.Min(d, dist[k + 1] + d1);
                if (j < nv - 1)
                {
                    d = Mathf.Min(d, dist[k + nu] + d1);
                    if (i < nu - 1) d = Mathf.Min(d, dist[k + nu + 1] + d2);
                    if (i > 0) d = Mathf.Min(d, dist[k + nu - 1] + d2);
                }
                dist[k] = d;
            }
    }

    static float Smooth(float e0, float e1, float x)
    {
        float t = Mathf.Clamp01((x - e0) / (e1 - e0));
        return t * t * (3f - 2f * t);
    }

    static float Bilinear(float[] a, int nu, int nv, float fu, float fv)
    {
        fu = Mathf.Clamp(fu, 0f, nu - 1.001f);
        fv = Mathf.Clamp(fv, 0f, nv - 1.001f);
        int i = (int)fu, j = (int)fv;
        float tu = fu - i, tv = fv - j;
        int k = j * nu + i;
        int i1 = Mathf.Min(i + 1, nu - 1) - i, j1 = Mathf.Min(j + 1, nv - 1) == j ? 0 : nu;
        float a0 = Mathf.Lerp(a[k], a[k + i1], tu);
        float a1 = Mathf.Lerp(a[k + j1], a[k + j1 + i1], tu);
        return Mathf.Lerp(a0, a1, tv);
    }
}
