using System.Collections.Generic;
using UnityEngine;

// Reads an untextured city model (one mesh, no UVs, e.g. from map2model) and sorts its triangles:
// buildings (walls, roofs), roads, trees and the ground.
//
// The model is a set of separate solids. Triangles are grouped into solids by shared corner positions,
// then each solid is classified:
//   * tree: a small solid with sloping faces and no walls (the model's cones);
//   * road: a solid that starts at the lowest common base level. map2model extrudes roads from a
//     lower level than buildings (Warsaw: roads from 2.6, buildings from 2.7, ground at 3.0);
//   * building: everything else.
// The ground is the submesh whose material name contains "ground".
//
// Used by Map2ModelCity (both views) and UserViewVisuals / CityRemesher (person view). The result is
// cached per mesh until Forget is called.
public static class CityModel
{
    public enum Kind : byte { Building, Road, Tree, Ground }
    public enum Part : byte { Hidden, Wall, Roof, Road, RoadSide, Tree, Ground }

    public class Settings
    {
        public float treeMaxWidth = 15f;     // scene units; wider cone-like solids are roofs, not trees
        public int treeMaxTriangles = 96;
        public bool roadsFromLowerBase = true;
        public float minLevelShare = 0.1f;   // a base level used by at least this share of solids is "common"
    }

    public sealed class Result
    {
        public Mesh mesh;
        public Matrix4x4 toWorld;            // at analysis time
        public int groundSubmesh = -1;
        public float groundY = float.NaN;    // world height of the ground (NaN: no ground submesh)
        public int[] triangles;              // mesh.triangles (all submeshes, in order)
        public int[] triSubmesh;
        public Vector3[] world;              // vertex positions in world space
        public Vector3[] faceNormal;         // per triangle, world space, unit length
        public Part[] part;                  // per triangle
        public int[] comp;                   // per triangle: solid index (-1: ground)
        public Kind[] compKind;
        public Bounds[] compBounds;          // world space
        public int buildings, roads, trees;
        public float roadLevel = float.NaN, buildingLevel = float.NaN;

        public int TriangleCount => part.Length;
    }

    static readonly Dictionary<Mesh, Result> cache = new Dictionary<Mesh, Result>();

    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.SubsystemRegistration)]
    static void ResetStatics() => cache.Clear();

    public static Result Get(Mesh mesh) => mesh != null && cache.TryGetValue(mesh, out Result r) ? r : null;

    public static void Remember(Mesh mesh, Result r) { if (mesh != null && r != null) cache[mesh] = r; }

    public static void Forget(Mesh mesh) { if (mesh != null) cache.Remove(mesh); }

    // True if the mesh has no UVs, so the texture-swap upgrade cannot work on it and it needs CityRemesher.
    public static bool IsUntextured(Mesh mesh) =>
        mesh != null && !mesh.HasVertexAttribute(UnityEngine.Rendering.VertexAttribute.TexCoord0);

    // For CityGroundMap: does this ray hit count as a building? Trees and roads of an analysed model do not.
    public static bool IsBuildingHit(RaycastHit hit)
    {
        if (!(hit.collider is MeshCollider mc)) return true;
        Result r = Get(mc.sharedMesh);
        if (r == null || hit.triangleIndex < 0 || hit.triangleIndex >= r.part.Length) return true;
        Part p = r.part[hit.triangleIndex];
        return p == Part.Wall || p == Part.Roof;
    }

    public static Result Analyse(MeshFilter filter, Settings s)
    {
        Mesh mesh = filter != null ? filter.sharedMesh : null;
        if (mesh == null || !mesh.isReadable) return null;
        s = s ?? new Settings();
        var r = new Result { mesh = mesh, toWorld = filter.transform.localToWorldMatrix };

        // ground submesh by material name
        var renderer = filter.GetComponent<Renderer>();
        Material[] mats = renderer != null ? renderer.sharedMaterials : new Material[0];
        for (int i = 0; i < mesh.subMeshCount && i < mats.Length; i++)
            if (mats[i] != null && mats[i].name.ToLowerInvariant().Contains("ground")) { r.groundSubmesh = i; break; }

        Vector3[] local = mesh.vertices;
        r.world = new Vector3[local.Length];
        for (int i = 0; i < local.Length; i++) r.world[i] = r.toWorld.MultiplyPoint3x4(local[i]);

        var tris = new List<int>(mesh.triangles.Length);
        var triSub = new List<int>(mesh.triangles.Length / 3);
        for (int sm = 0; sm < mesh.subMeshCount; sm++)
        {
            int[] t = mesh.GetTriangles(sm);
            tris.AddRange(t);
            for (int k = 0; k < t.Length / 3; k++) triSub.Add(sm);
        }
        r.triangles = tris.ToArray();
        r.triSubmesh = triSub.ToArray();
        int nt = r.triSubmesh.Length;

        r.faceNormal = new Vector3[nt];
        for (int t = 0; t < nt; t++)
        {
            Vector3 a = r.world[r.triangles[3 * t]], b = r.world[r.triangles[3 * t + 1]], c = r.world[r.triangles[3 * t + 2]];
            Vector3 n = Vector3.Cross(b - a, c - a);
            float m = n.magnitude;
            r.faceNormal[t] = m > 1e-12f ? n / m : Vector3.zero;
        }

        // ground height: top of the ground submesh
        if (r.groundSubmesh >= 0)
        {
            float gy = float.NegativeInfinity;
            for (int t = 0; t < nt; t++)
                if (r.triSubmesh[t] == r.groundSubmesh)
                    for (int k = 0; k < 3; k++) gy = Mathf.Max(gy, r.world[r.triangles[3 * t + k]].y);
            if (!float.IsInfinity(gy)) r.groundY = gy;
        }

        // solids: union-find over corner positions
        var weld = new Dictionary<Vector3, int>(local.Length);
        var vid = new int[local.Length];
        for (int i = 0; i < local.Length; i++)
        {
            if (!weld.TryGetValue(local[i], out int w)) { w = weld.Count; weld.Add(local[i], w); }
            vid[i] = w;
        }
        var parent = new int[weld.Count];
        for (int i = 0; i < parent.Length; i++) parent[i] = i;
        int Find(int x)
        {
            while (parent[x] != x) { parent[x] = parent[parent[x]]; x = parent[x]; }
            return x;
        }
        for (int t = 0; t < nt; t++)
        {
            if (r.triSubmesh[t] == r.groundSubmesh) continue;
            int a = Find(vid[r.triangles[3 * t]]);
            for (int k = 1; k < 3; k++)
            {
                int b = Find(vid[r.triangles[3 * t + k]]);
                if (a != b) parent[b] = a;
            }
        }
        var rootToComp = new Dictionary<int, int>();
        r.comp = new int[nt];
        for (int t = 0; t < nt; t++)
        {
            if (r.triSubmesh[t] == r.groundSubmesh) { r.comp[t] = -1; continue; }
            int root = Find(vid[r.triangles[3 * t]]);
            if (!rootToComp.TryGetValue(root, out int c)) { c = rootToComp.Count; rootToComp.Add(root, c); }
            r.comp[t] = c;
        }
        int nc = rootToComp.Count;

        // per solid: bounds, face types
        var bounds = new Bounds[nc];
        var has = new bool[nc];
        var count = new int[nc];
        var vertical = new bool[nc];
        var slopedUp = new bool[nc];
        for (int t = 0; t < nt; t++)
        {
            int c = r.comp[t];
            if (c < 0) continue;
            count[c]++;
            for (int k = 0; k < 3; k++)
            {
                Vector3 p = r.world[r.triangles[3 * t + k]];
                if (!has[c]) { bounds[c] = new Bounds(p, Vector3.zero); has[c] = true; }
                else bounds[c].Encapsulate(p);
            }
            float ny = r.faceNormal[t].y;
            if (Mathf.Abs(ny) < 0.2f) vertical[c] = true;
            else if (ny > 0.2f && ny < 0.97f) slopedUp[c] = true;
        }
        r.compBounds = bounds;
        r.compKind = new Kind[nc];

        // trees
        for (int c = 0; c < nc; c++)
        {
            Vector3 sz = bounds[c].size;
            if (!vertical[c] && slopedUp[c] && count[c] <= s.treeMaxTriangles && Mathf.Max(sz.x, sz.z) <= s.treeMaxWidth)
                r.compKind[c] = Kind.Tree;
        }

        // roads: the lowest of the common base levels, if there are at least two
        if (s.roadsFromLowerBase && nc > 0)
        {
            var bottoms = new List<float>(nc);
            for (int c = 0; c < nc; c++) if (r.compKind[c] != Kind.Tree) bottoms.Add(bounds[c].min.y);
            bottoms.Sort();
            float span = 0f;
            for (int c = 0; c < nc; c++) span = Mathf.Max(span, Mathf.Max(bounds[c].size.x, bounds[c].size.z));
            float tol = Mathf.Max(1e-4f, 2e-5f * (bottoms.Count > 0 ? Mathf.Abs(bottoms[bottoms.Count - 1] - bottoms[0]) + span : 1f));
            var levels = new List<(float y, int n)>();
            int i0 = 0;
            for (int i = 1; i <= bottoms.Count; i++)
                if (i == bottoms.Count || bottoms[i] - bottoms[i - 1] > tol)
                {
                    levels.Add((bottoms[(i0 + i - 1) / 2], i - i0));
                    i0 = i;
                }
            var common = levels.FindAll(l => l.n >= s.minLevelShare * bottoms.Count);
            if (common.Count >= 2)
            {
                r.roadLevel = common[0].y;
                r.buildingLevel = common[1].y;
                float half = Mathf.Max(tol, 0.25f * (common[1].y - common[0].y));
                for (int c = 0; c < nc; c++)
                    if (r.compKind[c] == Kind.Building && !slopedUp[c] && Mathf.Abs(bounds[c].min.y - r.roadLevel) <= half)
                        r.compKind[c] = Kind.Road;
            }
        }
        for (int c = 0; c < nc; c++)
        {
            if (r.compKind[c] == Kind.Tree) r.trees++;
            else if (r.compKind[c] == Kind.Road) r.roads++;
            else r.buildings++;
        }

        // per triangle
        r.part = new Part[nt];
        bool hasGround = !float.IsNaN(r.groundY);
        for (int t = 0; t < nt; t++)
        {
            int c = r.comp[t];
            float ny = r.faceNormal[t].y;
            if (c < 0) { r.part[t] = Part.Ground; continue; }
            float top = Mathf.Max(r.world[r.triangles[3 * t]].y, Mathf.Max(r.world[r.triangles[3 * t + 1]].y, r.world[r.triangles[3 * t + 2]].y));
            bool buried = hasGround && top <= r.groundY + 1e-3f;
            switch (r.compKind[c])
            {
                case Kind.Tree:
                    r.part[t] = ny < -0.3f || buried ? Part.Hidden : Part.Tree;
                    break;
                case Kind.Road:
                    r.part[t] = ny > 0.9f ? Part.Road : (ny < -0.3f || buried ? Part.Hidden : Part.RoadSide);
                    break;
                default:
                    if (buried) r.part[t] = Part.Hidden;
                    else if (ny > 0.2f) r.part[t] = Part.Roof;
                    else if (ny < -0.5f && hasGround && top <= r.groundY + 0.05f) r.part[t] = Part.Hidden;
                    else r.part[t] = Part.Wall;
                    break;
            }
        }
        Remember(mesh, r);
        return r;
    }
}
