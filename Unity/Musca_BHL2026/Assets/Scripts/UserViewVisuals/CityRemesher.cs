using System.Collections.Generic;
using UnityEngine;
using UnityEngine.Rendering;

// Builds the person-view mesh of an untextured city model (see CityModel): same triangles, plus UVs,
// normals and one submesh per material.
//   * walls: facade textures in world units (one texture repeat = 4 storeys x 4 windows), starting at
//     the ground, one of three facades per building, a random sideways offset per building;
//   * roofs and roads: planar world-space UVs;
//   * trees (the cones): wrapped foliage texture, smooth shading, three tints;
//   * the ground keeps its own submesh (hidden for people when the painted ground replaces it);
//   * faces under the ground and under buildings are dropped.
// Drones keep the original mesh: ViewSplit swaps the two per camera.
public static class CityRemesher
{
    public enum Slot { FacadeCream, FacadeGrey, FacadeBrick, Roof, Road, TreeA, TreeB, TreeC, Ground }
    public const int SlotCount = 9;

    public class Settings
    {
        public float floorHeight = 0.6f;     // one storey (scene units)
        public float roofTile = 6f;          // one roof texture repeat (scene units)
        public float roadTile = 5f;
        public int treeRepeats = 2;          // foliage texture repeats around a cone
        public float creamShare = 0.4f, greyShare = 0.4f;   // the rest is brick
        public float towerFactor = 2.5f;     // buildings this many times taller than usual get the grey facade
    }

    // Returns the mesh and, per submesh, which slot (material) it is.
    public static Mesh Build(CityModel.Result r, Settings s, out List<Slot> slots)
    {
        s = s ?? new Settings();
        Matrix4x4 toLocal = r.toWorld.inverse;
        Matrix4x4 normalToLocal = r.toWorld.transpose;   // n_local ~ M^T n_world
        float ground = float.IsNaN(r.groundY) ? 0f : r.groundY;
        float facadeTile = Mathf.Max(0.01f, 4f * s.floorHeight);

        // typical building height above the ground (for the tower facade)
        var tops = new List<float>();
        for (int c = 0; c < r.compKind.Length; c++)
            if (r.compKind[c] == CityModel.Kind.Building) tops.Add(r.compBounds[c].max.y - ground);
        tops.Sort();
        float typical = tops.Count > 0 ? Mathf.Max(0.01f, tops[tops.Count / 2]) : 1f;

        // per solid: slot and texture offset
        int nc = r.compKind.Length;
        var compSlot = new Slot[nc];
        var compShift = new float[nc];
        for (int c = 0; c < nc; c++)
        {
            uint h = Hash((uint)c * 2654435761u + 977u);
            float pick = (h & 0xffff) / 65535f;
            compShift[c] = ((h >> 16) & 0xff) / 255f;
            switch (r.compKind[c])
            {
                case CityModel.Kind.Tree:
                    compSlot[c] = pick < 0.4f ? Slot.TreeA : (pick < 0.75f ? Slot.TreeB : Slot.TreeC);
                    break;
                case CityModel.Kind.Building:
                    if (r.compBounds[c].max.y - ground > s.towerFactor * typical) compSlot[c] = Slot.FacadeGrey;
                    else compSlot[c] = pick < s.creamShare ? Slot.FacadeCream
                                     : (pick < s.creamShare + s.greyShare ? Slot.FacadeGrey : Slot.FacadeBrick);
                    break;
                default:
                    compSlot[c] = Slot.Road;
                    break;
            }
        }

        var pos = new List<Vector3>(r.world.Length);
        var nrm = new List<Vector3>(r.world.Length);
        var uv = new List<Vector2>(r.world.Length);
        var idx = new List<int>[SlotCount];
        for (int i = 0; i < SlotCount; i++) idx[i] = new List<int>();
        var shared = new Dictionary<long, int>(r.world.Length);
        Vector3[] srcNormals = r.mesh.normals;
        Vector2[] srcUV = r.mesh.uv;

        int Add(Vector3 world, Vector3 worldNormal, Vector2 tc)
        {
            pos.Add(toLocal.MultiplyPoint3x4(world));
            nrm.Add(normalToLocal.MultiplyVector(worldNormal).normalized);
            uv.Add(tc);
            return pos.Count - 1;
        }

        var tu = new float[3];
        for (int t = 0; t < r.TriangleCount; t++)
        {
            CityModel.Part part = r.part[t];
            if (part == CityModel.Part.Hidden) continue;
            int c = r.comp[t];
            Vector3 n = r.faceNormal[t];
            if (n == Vector3.zero) continue;
            int i0 = r.triangles[3 * t], i1 = r.triangles[3 * t + 1], i2 = r.triangles[3 * t + 2];

            if (part == CityModel.Part.Ground)
            {
                // keep as it is (local data copied), own submesh
                List<int> gl = idx[(int)Slot.Ground];
                foreach (int i in new[] { i0, i1, i2 })
                {
                    long key = ((long)i << 24) | ((long)Slot.Ground << 20) | 0xfffff;
                    if (!shared.TryGetValue(key, out int o))
                    {
                        pos.Add(toLocal.MultiplyPoint3x4(r.world[i]));
                        nrm.Add(srcNormals.Length > i ? srcNormals[i] : normalToLocal.MultiplyVector(Vector3.up).normalized);
                        uv.Add(srcUV.Length > i ? srcUV[i] : Vector2.zero);
                        o = pos.Count - 1;
                        shared.Add(key, o);
                    }
                    gl.Add(o);
                }
                continue;
            }

            // the building's facade is for its walls only; its roof faces get the roofing material
            Slot slot = part == CityModel.Part.Roof ? Slot.Roof : compSlot[c];
            List<int> list = idx[(int)slot];

            if (part == CityModel.Part.Tree)
            {
                // own vertices per triangle (the u seam and the tip need them)
                Bounds b = r.compBounds[c];
                Vector3 axis = b.center;
                float bottom = b.min.y, height = Mathf.Max(1e-4f, b.size.y);
                int tip = -1;
                Vector3 p0 = r.world[i0], p1 = r.world[i1], p2 = r.world[i2];
                Vector3[] p = { p0, p1, p2 };
                for (int k = 0; k < 3; k++)
                {
                    Vector2 d = new Vector2(p[k].x - axis.x, p[k].z - axis.z);
                    if (d.sqrMagnitude < 1e-6f * height * height) { tip = k; tu[k] = 0f; continue; }
                    tu[k] = (Mathf.Atan2(d.y, d.x) / (2f * Mathf.PI) + 0.5f + compShift[c]) * s.treeRepeats;
                }
                // unwrap across the seam
                float maxU = float.MinValue;
                for (int k = 0; k < 3; k++) if (k != tip) maxU = Mathf.Max(maxU, tu[k]);
                for (int k = 0; k < 3; k++)
                    if (k != tip && maxU - tu[k] > 0.5f * s.treeRepeats) tu[k] += s.treeRepeats;
                if (tip >= 0)
                {
                    float sum = 0f; int cnt = 0;
                    for (int k = 0; k < 3; k++) if (k != tip) { sum += tu[k]; cnt++; }
                    tu[tip] = cnt > 0 ? sum / cnt : 0f;
                }
                for (int k = 0; k < 3; k++)
                {
                    Vector3 sn = n;
                    Vector2 d = new Vector2(p[k].x - axis.x, p[k].z - axis.z);
                    if (k != tip && d.sqrMagnitude > 1e-8f)
                    {
                        d.Normalize();
                        float ny = Mathf.Clamp(n.y, -1f, 1f), nh = Mathf.Sqrt(Mathf.Max(0f, 1f - ny * ny));
                        sn = new Vector3(d.x * nh, ny, d.y * nh);
                    }
                    list.Add(Add(p[k], sn, new Vector2(tu[k], (p[k].y - bottom) / height)));
                }
                continue;
            }

            // walls, roofs, roads: vertices shared between triangles of the same face
            Vector3 tangent = Vector3.Cross(n, Vector3.up);
            bool vertical = part == CityModel.Part.Wall || part == CityModel.Part.RoadSide;
            if (vertical && tangent.sqrMagnitude < 1e-6f) vertical = false;
            if (vertical) tangent.Normalize();
            long nq = QuantizeNormal(n);
            foreach (int i in new[] { i0, i1, i2 })
            {
                long key = ((long)i << 24) | ((long)slot << 20) | nq;
                if (!shared.TryGetValue(key, out int o))
                {
                    Vector3 w = r.world[i];
                    Vector2 tc;
                    if (part == CityModel.Part.Wall && vertical)
                        tc = new Vector2(Vector3.Dot(w, tangent) / facadeTile + compShift[c], (w.y - ground) / facadeTile);
                    else if (part == CityModel.Part.Wall)   // sloping underside: project from above
                        tc = new Vector2(w.x / facadeTile, w.z / facadeTile);
                    else if (part == CityModel.Part.Roof)
                        tc = new Vector2(w.x / s.roofTile + compShift[c], w.z / s.roofTile);
                    else if (part == CityModel.Part.RoadSide && vertical)
                        tc = new Vector2(Vector3.Dot(w, tangent) / s.roadTile, w.y / s.roadTile);
                    else
                        tc = new Vector2(w.x / s.roadTile, w.z / s.roadTile);
                    o = Add(w, n, tc);
                    shared.Add(key, o);
                }
                list.Add(o);
            }
        }

        var mesh = new Mesh { name = r.mesh.name + " (person view)", indexFormat = IndexFormat.UInt32 };
        mesh.SetVertices(pos);
        mesh.SetNormals(nrm);
        mesh.SetUVs(0, uv);
        slots = new List<Slot>();
        for (int i = 0; i < SlotCount; i++) if (idx[i].Count > 0) slots.Add((Slot)i);
        mesh.subMeshCount = slots.Count;
        for (int k = 0; k < slots.Count; k++) mesh.SetTriangles(idx[(int)slots[k]], k, false);
        mesh.RecalculateBounds();
        mesh.RecalculateTangents();
        mesh.UploadMeshData(true);   // the CPU copy is not needed (colliders use the drones' mesh)
        return mesh;
    }

    // Bins of the face direction (~1.4 degrees around, finer up/down), 20 bits.
    static long QuantizeNormal(Vector3 n)
    {
        int yaw = Mathf.RoundToInt((Mathf.Atan2(n.z, n.x) / (2f * Mathf.PI) + 0.5f) * 255f) & 0xff;
        int pitch = Mathf.RoundToInt((Mathf.Clamp(n.y, -1f, 1f) * 0.5f + 0.5f) * 4095f) & 0xfff;
        return ((long)yaw << 12) | (long)pitch;
    }

    static uint Hash(uint x)
    {
        x ^= x >> 16; x *= 0x7feb352d; x ^= x >> 15; x *= 0x846ca68b; x ^= x >> 16;
        return x;
    }
}
