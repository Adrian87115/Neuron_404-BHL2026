using System.Collections.Generic;
using UnityEngine;
using UnityEngine.Rendering;

// Turns a "CarCrash" object (two clean cars + an EventObject) into a crash scene.
//
// Seen by everybody (geometry only, costs nothing to render):
//   * the cars are knocked out of line: yawed, tilted, sometimes rolled onto the side or the roof.
// Seen only by people (UserViewOnly layer / ViewSplit swaps; the drone cameras skip all of it):
//   * dented bodywork, a burnt-out car, a dirty one;
//   * smoke, fire, embers and the fire's flickering light;
//   * scorch mark, oil, skid marks, broken glass and debris on the road.
// Everything is sized from the cars' own bounds, so it fits any scale. A crash looks the same
// every run (the random choices are seeded by the object's name).
public class CrashSiteDresser : MonoBehaviour
{
    public class Assets
    {
        public Material smoke, fire, spark, scorch, oil, skid, glass;
    }

    public class Settings
    {
        public bool poseCars = true;
        public bool dentCars = true;
        public float fireProbability = 0.75f;
        public float smokeAmount = 1f;
        public float fireAmount = 1f;
        public bool fireLight = true;
    }

    // filled in by Build
    public bool burning;
    public string variant;

    readonly List<Object> owned = new List<Object>();   // runtime meshes / materials to free
    System.Random rng;

    class Car
    {
        public Transform t;
        public Renderer[] renderers;
        public Renderer main;        // the biggest renderer (the body, not a wheel)
        public Bounds bounds;        // world
        public Vector3 lengthAxis;   // world, horizontal
        public float length, width, height;
        public bool rolled;
    }

    static Mesh quadMesh;
    static Mesh[] chunkMeshes;

    // ------------------------------------------------------------------ build
    public void Build(Assets a, Settings s, System.Func<Material, Color, float, Material> tinted)
    {
        rng = new System.Random(StableHash(name));
        var cars = FindCars();
        if (cars.Count == 0) return;

        float ground = GroundHeight(cars);
        if (s.poseCars) Pose(cars, ground);
        foreach (Car c in cars) Measure(c);
        Physics.SyncTransforms();

        Vector3 impact = ImpactPoint(cars);
        impact.y = ground;
        Car hit = cars[0];
        foreach (Car c in cars)
            if (Flat(c.bounds.ClosestPoint(impact) - impact).sqrMagnitude < Flat(hit.bounds.ClosestPoint(impact) - impact).sqrMagnitude) hit = c;
        float scale = 0f;
        foreach (Car c in cars) scale = Mathf.Max(scale, c.length);
        scale = Mathf.Max(scale, 0.5f);

        burning = Next01() < s.fireProbability;

        // ---- damage (people only)
        foreach (Car c in cars)
        {
            bool charred = burning && c == hit;
            Color tint = charred ? new Color(0.2f, 0.18f, 0.17f) : new Color(0.82f, 0.8f, 0.78f);
            float smooth = charred ? 0.02f : 0.25f;
            foreach (Renderer r in c.renderers)
            {
                Material[] src = r.sharedMaterials;
                var user = new Material[src.Length];
                for (int i = 0; i < src.Length; i++) user[i] = src[i] != null ? tinted(src[i], tint, smooth) : null;
                ViewSplit.RegisterMaterials(r, user);
            }
            if (s.dentCars) Dent(c, impact, scale);
        }

        // ---- decals on the road (people only)
        Transform root = new GameObject("UserView CrashFX").transform;
        root.gameObject.layer = ViewSplit.Layer;
        root.SetParent(transform, false);
        root.position = impact;

        float lift = 0.012f;
        if (burning)
            Decal(root, "Scorch", a.scorch, Flat(hit.bounds.center, ground), hit.length * 1.7f, hit.length * 1.7f, Next(0f, 360f), lift);
        Decal(root, "Oil", a.oil, impact + Jitter(scale * 0.35f), scale * Next(0.45f, 0.75f), scale * Next(0.45f, 0.75f), Next(0f, 360f), lift + 0.002f);
        Decal(root, "Glass", a.glass, impact + Jitter(scale * 0.15f), scale * 1.1f, scale * 1.1f, Next(0f, 360f), lift + 0.004f);
        foreach (Car c in cars)
        {
            if (c.rolled && Next01() < 0.5f) continue;
            Vector3 away = Flat(c.bounds.center - impact);
            if (away.sqrMagnitude < 1e-4f) away = c.lengthAxis;
            away.Normalize();
            // it came in along its length axis, from the side away from the impact
            Vector3 dir = Vector3.Dot(away, c.lengthAxis) >= 0f ? c.lengthAxis : -c.lengthAxis;
            dir = Quaternion.Euler(0f, Next(-12f, 12f), 0f) * dir;
            float len = c.length * Next(1.8f, 3.5f);
            Vector3 centre = Flat(c.bounds.center, ground) + dir * (len * 0.5f + c.length * 0.15f);
            float yaw = Mathf.Atan2(dir.x, dir.z) * Mathf.Rad2Deg;
            Decal(root, "Skid", a.skid, centre, c.width * 0.95f, len, yaw, lift + 0.001f);
        }

        // ---- debris (people only)
        int pieces = rng.Next(10, 17);
        Material debrisMat = tinted(hit.main.sharedMaterial, new Color(0.25f, 0.24f, 0.24f), 0.3f);
        for (int i = 0; i < pieces; i++)
        {
            float r = scale * Mathf.Lerp(0.25f, 1.3f, Mathf.Sqrt(Next01()));
            float ang = Next(0f, Mathf.PI * 2f);
            Vector3 size = scale * new Vector3(Next(0.03f, 0.12f), Next(0.008f, 0.03f), Next(0.03f, 0.16f));
            Vector3 p = impact + new Vector3(Mathf.Cos(ang) * r, size.y * 0.5f, Mathf.Sin(ang) * r);
            Chunk(root, debrisMat, p, size, Quaternion.Euler(Next(-12f, 12f), Next(0f, 360f), Next(-12f, 12f)), false);
        }
        // a torn-off bumper
        {
            Vector3 size = new Vector3(hit.width * 0.8f, hit.height * 0.12f, hit.length * 0.06f);
            Vector3 p = impact + Jitter(scale * 0.5f) + Vector3.up * size.y * 0.5f;
            Chunk(root, debrisMat, p, size, Quaternion.Euler(0f, Next(0f, 360f), Next(-8f, 8f)), true);
        }

        // ---- smoke, fire, light (people only)
        Vector3 hood = hit.bounds.ClosestPoint(new Vector3(impact.x, hit.bounds.center.y, impact.z));
        hood = Vector3.Lerp(hood, hit.bounds.center, 0.3f);
        hood.y = hit.bounds.center.y + hit.bounds.extents.y * 0.5f;
        if (burning)
        {
            Fire(root, a.fire, hood, scale, s.fireAmount);
            Embers(root, a.spark, hood, scale, s.fireAmount);
            Smoke(root, a.smoke, hood + Vector3.up * scale * 0.1f, scale, s.smokeAmount, dark: true);
            if (Next01() < 0.5f)   // burning fuel on the road
            {
                Vector3 pool = impact + Jitter(scale * 0.3f);
                Fire(root, a.fire, pool, scale * 0.6f, s.fireAmount * 0.6f);
            }
            if (s.fireLight) FireLight(root, hood + Vector3.up * scale * 0.25f, scale, s.fireAmount);
        }
        else
        {
            Smoke(root, a.smoke, hood, scale * 0.7f, s.smokeAmount * 0.6f, dark: false);   // steam from the radiator
        }
    }

    void OnDestroy()
    {
        foreach (Object o in owned) if (o != null) Destroy(o);
        owned.Clear();
    }

    // ------------------------------------------------------------------ cars
    List<Car> FindCars()
    {
        var cars = new List<Car>();
        foreach (Transform child in transform)
        {
            if (child.GetComponentInChildren<EventObject>() != null) continue;
            var rs = child.GetComponentsInChildren<MeshRenderer>();
            if (rs.Length == 0) continue;
            var c = new Car { t = child, renderers = rs, main = rs[0] };
            foreach (MeshRenderer r in rs)
                if (Volume(r.bounds) > Volume(c.main.bounds)) c.main = r;
            Measure(c);
            cars.Add(c);
        }
        return cars;
    }

    static void Measure(Car c)
    {
        Bounds b = c.renderers[0].bounds;
        foreach (Renderer r in c.renderers) b.Encapsulate(r.bounds);
        c.bounds = b;
        // length axis: the longer horizontal axis of the car's own frame
        Vector3 axis = b.size.x > b.size.z ? Vector3.right : Vector3.forward;
        var mf = c.main.GetComponent<MeshFilter>();
        if (mf != null && mf.sharedMesh != null)
        {
            Vector3 wx = mf.transform.TransformVector(Vector3.right * mf.sharedMesh.bounds.size.x);
            Vector3 wz = mf.transform.TransformVector(Vector3.forward * mf.sharedMesh.bounds.size.z);
            Vector3 wy = mf.transform.TransformVector(Vector3.up * mf.sharedMesh.bounds.size.y);
            // pick the longest of the three local axes that is (mostly) horizontal
            Vector3 best = wx;
            foreach (Vector3 cand in new[] { wx, wy, wz })
                if (Flat(cand).magnitude > Flat(best).magnitude) best = cand;
            if (Flat(best).sqrMagnitude > 1e-8f) axis = Flat(best);
        }
        c.lengthAxis = axis.normalized;
        Vector3 side = Vector3.Cross(Vector3.up, c.lengthAxis);
        c.length = Mathf.Abs(Vector3.Dot(b.size, Abs(c.lengthAxis)));
        c.width = Mathf.Abs(Vector3.Dot(b.size, Abs(side)));
        c.height = b.size.y;
    }

    float GroundHeight(List<Car> cars)
    {
        float lowest = float.PositiveInfinity;
        Vector3 centre = Vector3.zero;
        foreach (Car c in cars) { lowest = Mathf.Min(lowest, c.bounds.min.y); centre += c.bounds.center; }
        centre /= cars.Count;
        // the highest surface under the site that is not part of it (the street), if there are colliders
        float best = float.NegativeInfinity;
        int mask = Physics.DefaultRaycastLayers & ~ViewSplit.Mask & ~(1 << 2);
        foreach (RaycastHit h in Physics.RaycastAll(centre + Vector3.up * 50f, Vector3.down, 100f, mask, QueryTriggerInteraction.Ignore))
            if (!h.transform.IsChildOf(transform) && h.point.y > best) best = h.point.y;
        if (!float.IsNegativeInfinity(best) && Mathf.Abs(best - lowest) < 1.5f) return best;
        return lowest;
    }

    void Pose(List<Car> cars, float ground)
    {
        int v = rng.Next(3);
        variant = v == 0 ? "side impact" : v == 1 ? "rollover" : "pile-up";
        int rolledIndex = cars.Count > 1 ? rng.Next(cars.Count) : 0;
        for (int i = 0; i < cars.Count; i++)
        {
            Car c = cars[i];
            Vector3 pivot = c.bounds.center;
            float yaw = v == 2 ? Next(-28f, 28f) : Next(-14f, 14f);
            c.t.RotateAround(pivot, Vector3.up, yaw);
            Vector3 axis = Quaternion.Euler(0f, yaw, 0f) * c.lengthAxis;
            Vector3 side = Vector3.Cross(Vector3.up, axis);
            if (v == 1 && i == rolledIndex)
            {
                float roll = Next01() < 0.4f ? 180f : (Next01() < 0.5f ? 88f : -88f);
                c.t.RotateAround(pivot, axis, roll + Next(-4f, 4f));
                c.rolled = true;
            }
            else
            {
                c.t.RotateAround(pivot, axis, Next(-4f, 4f));          // sagging, broken suspension
                c.t.RotateAround(pivot, side, Next(-3f, 3f));          // nose down / up
            }
            Measure(c);
            // back onto the road
            c.t.position += Vector3.up * (ground - c.bounds.min.y);
            Measure(c);
        }
    }

    // Pushes the bodywork in around the impact point, on a people-only copy of the mesh.
    void Dent(Car c, Vector3 impact, float scale)
    {
        foreach (Renderer r in c.renderers)
        {
            var mf = r.GetComponent<MeshFilter>();
            if (mf == null || mf.sharedMesh == null) continue;
            Mesh src = mf.sharedMesh;
            if (!src.isReadable && !Application.isEditor) continue;   // enable Read/Write on the car models for builds
            Mesh m = Instantiate(src);
            m.name = src.name + " (dented)";
            owned.Add(m);
            Vector3[] vs = m.vertices;
            Transform t = mf.transform;
            Vector3 centre = c.bounds.center;
            Vector3 contact = c.bounds.ClosestPoint(new Vector3(impact.x, centre.y, impact.z));
            Vector3 push = Flat(centre - contact);
            if (push.sqrMagnitude < 1e-6f) push = -c.lengthAxis;
            push.Normalize();
            float radius = Mathf.Max(c.length, c.width) * 0.45f;
            float depth = Mathf.Min(c.width, c.length) * 0.16f;
            int seed = rng.Next(1000);
            for (int i = 0; i < vs.Length; i++)
            {
                Vector3 w = t.TransformPoint(vs[i]);
                float d = Vector3.Distance(w, contact);
                if (d >= radius) continue;
                float f = 1f - d / radius;
                f *= f;
                float n = Mathf.PerlinNoise(seed + w.x * 3.1f, w.z * 3.1f + w.y * 2.3f);
                w += push * depth * f * (0.6f + 0.8f * n);
                w += Vector3.down * depth * 0.25f * f * n;
                vs[i] = t.InverseTransformPoint(w);
            }
            m.vertices = vs;
            m.RecalculateNormals();
            m.RecalculateBounds();
            ViewSplit.RegisterMesh(mf, m);
        }
    }

    static Vector3 ImpactPoint(List<Car> cars)
    {
        if (cars.Count == 1)
        {
            Car c = cars[0];
            return c.bounds.center + c.lengthAxis * c.length * 0.5f;
        }
        Car a = cars[0], b = cars[1];
        return 0.5f * (a.bounds.ClosestPoint(b.bounds.center) + b.bounds.ClosestPoint(a.bounds.center));
    }

    // ------------------------------------------------------------------ props
    GameObject UserObject(Transform parent, string objName, Vector3 position)
    {
        var go = new GameObject(objName);
        go.layer = ViewSplit.Layer;
        go.transform.SetParent(parent, false);
        go.transform.position = position;
        return go;
    }

    void Decal(Transform parent, string objName, Material mat, Vector3 centre, float width, float length, float yaw, float lift)
    {
        if (mat == null) return;
        var go = UserObject(parent, objName, new Vector3(centre.x, centre.y + lift, centre.z));
        go.transform.rotation = Quaternion.Euler(0f, yaw, 0f);
        go.transform.localScale = new Vector3(width, 1f, length);
        go.AddComponent<MeshFilter>().sharedMesh = QuadMesh();
        var mr = go.AddComponent<MeshRenderer>();
        mr.sharedMaterial = mat;
        mr.shadowCastingMode = ShadowCastingMode.Off;
        mr.receiveShadows = false;
    }

    void Chunk(Transform parent, Material mat, Vector3 position, Vector3 size, Quaternion rotation, bool castShadows)
    {
        var go = UserObject(parent, "Debris", position);
        go.transform.rotation = rotation;
        go.transform.localScale = size;
        go.AddComponent<MeshFilter>().sharedMesh = ChunkMeshes()[rng.Next(ChunkMeshes().Length)];
        var mr = go.AddComponent<MeshRenderer>();
        mr.sharedMaterial = mat;
        mr.shadowCastingMode = castShadows ? ShadowCastingMode.On : ShadowCastingMode.Off;
    }

    ParticleSystem Particles(Transform parent, string objName, Vector3 position, Material mat, int maxParticles)
    {
        var go = UserObject(parent, objName, position);
        var ps = go.AddComponent<ParticleSystem>();
        ps.Stop(true, ParticleSystemStopBehavior.StopEmittingAndClear);
        var main = ps.main;
        main.loop = true;
        main.prewarm = true;
        main.playOnAwake = true;
        main.duration = 5f;
        main.simulationSpace = ParticleSystemSimulationSpace.World;
        main.scalingMode = ParticleSystemScalingMode.Shape;
        main.cullingMode = ParticleSystemCullingMode.Automatic;
        main.maxParticles = maxParticles;
        main.startSpeed = 0f;
        var shape = ps.shape;
        shape.enabled = true;
        shape.shapeType = ParticleSystemShapeType.Cone;
        shape.rotation = new Vector3(-90f, 0f, 0f);   // cone opens upwards
        var pr = go.GetComponent<ParticleSystemRenderer>();
        pr.sharedMaterial = mat;
        pr.renderMode = ParticleSystemRenderMode.Billboard;
        pr.shadowCastingMode = ShadowCastingMode.Off;
        pr.receiveShadows = false;
        pr.maxParticleSize = 0.8f;
        pr.minParticleSize = 0f;
        return ps;
    }

    static void Flipbook(ParticleSystem ps)
    {
        var tsa = ps.textureSheetAnimation;
        tsa.enabled = true;
        tsa.mode = ParticleSystemAnimationMode.Grid;
        tsa.numTilesX = 2;
        tsa.numTilesY = 2;
        tsa.animation = ParticleSystemAnimationType.WholeSheet;
        tsa.frameOverTime = new ParticleSystem.MinMaxCurve(0f, 0.999f);   // one random tile per particle
        tsa.cycleCount = 1;
    }

    void Smoke(Transform parent, Material mat, Vector3 at, float s, float amount, bool dark)
    {
        if (mat == null || amount <= 0f) return;
        var ps = Particles(parent, dark ? "Smoke" : "Steam", at, mat, Mathf.CeilToInt(90 * Mathf.Max(1f, amount)));
        var main = ps.main;
        main.startLifetime = new ParticleSystem.MinMaxCurve(dark ? 6f : 3.5f, dark ? 9f : 5f);
        main.startSize = new ParticleSystem.MinMaxCurve(0.35f * s, 0.6f * s);
        main.startRotation = new ParticleSystem.MinMaxCurve(0f, Mathf.PI * 2f);
        Color c0 = dark ? new Color(0.16f, 0.15f, 0.15f, 1f) : new Color(0.75f, 0.75f, 0.76f, 1f);
        Color c1 = dark ? new Color(0.28f, 0.27f, 0.27f, 1f) : new Color(0.9f, 0.9f, 0.92f, 1f);
        main.startColor = new ParticleSystem.MinMaxGradient(c0, c1);
        var em = ps.emission;
        em.rateOverTime = (dark ? 9f : 6f) * amount;
        var shape = ps.shape;
        shape.angle = 12f;
        shape.radius = 0.12f * s;
        var vel = ps.velocityOverLifetime;   // all three axes in the same curve mode (Unity requires it)
        vel.enabled = true;
        vel.space = ParticleSystemSimulationSpace.World;
        float windX = Next(-0.3f, 0.3f) * s, windZ = Next(-0.3f, 0.3f) * s;
        vel.x = new ParticleSystem.MinMaxCurve(windX * 0.5f, windX * 1.5f);
        vel.y = new ParticleSystem.MinMaxCurve(0.35f * s, 0.6f * s);
        vel.z = new ParticleSystem.MinMaxCurve(windZ * 0.5f, windZ * 1.5f);
        var size = ps.sizeOverLifetime;
        size.enabled = true;
        size.size = new ParticleSystem.MinMaxCurve(dark ? 3.6f : 2.6f, new AnimationCurve(new Keyframe(0f, 0.25f), new Keyframe(1f, 1f)));
        var col = ps.colorOverLifetime;
        col.enabled = true;
        var g = new Gradient();
        g.SetKeys(
            new[] { new GradientColorKey(Color.white, 0f), new GradientColorKey(dark ? new Color(0.8f, 0.8f, 0.8f) : Color.white, 1f) },
            new[] { new GradientAlphaKey(0f, 0f), new GradientAlphaKey(dark ? 0.75f : 0.45f, 0.08f),
                    new GradientAlphaKey(dark ? 0.45f : 0.2f, 0.55f), new GradientAlphaKey(0f, 1f) });
        col.color = new ParticleSystem.MinMaxGradient(g);
        var rot = ps.rotationOverLifetime;
        rot.enabled = true;
        rot.z = new ParticleSystem.MinMaxCurve(-0.35f, 0.35f);
        var noise = ps.noise;
        noise.enabled = true;
        noise.quality = ParticleSystemNoiseQuality.Low;
        noise.strength = 0.25f * s;
        noise.frequency = 0.4f / Mathf.Max(0.1f, s);
        noise.scrollSpeed = 0.2f;
        Flipbook(ps);
        ps.GetComponent<ParticleSystemRenderer>().sortingFudge = 10f;   // behind the flames
        ps.Play();
    }

    void Fire(Transform parent, Material mat, Vector3 at, float s, float amount)
    {
        if (mat == null || amount <= 0f) return;
        var ps = Particles(parent, "Fire", at, mat, Mathf.CeilToInt(60 * Mathf.Max(1f, amount)));
        var main = ps.main;
        main.startLifetime = new ParticleSystem.MinMaxCurve(0.55f, 1.0f);
        main.startSize = new ParticleSystem.MinMaxCurve(0.25f * s, 0.5f * s);
        main.startRotation = new ParticleSystem.MinMaxCurve(-0.2f, 0.2f);
        main.startColor = new ParticleSystem.MinMaxGradient(new Color(1f, 0.95f, 0.85f), new Color(1f, 0.8f, 0.6f));
        var em = ps.emission;
        em.rateOverTime = 34f * amount;
        var shape = ps.shape;
        shape.angle = 8f;
        shape.radius = 0.18f * s;
        var vel = ps.velocityOverLifetime;
        vel.enabled = true;
        vel.space = ParticleSystemSimulationSpace.World;
        vel.x = new ParticleSystem.MinMaxCurve(-0.05f * s, 0.05f * s);
        vel.y = new ParticleSystem.MinMaxCurve(0.35f * s, 0.7f * s);
        vel.z = new ParticleSystem.MinMaxCurve(-0.05f * s, 0.05f * s);
        var size = ps.sizeOverLifetime;
        size.enabled = true;
        size.size = new ParticleSystem.MinMaxCurve(1f, new AnimationCurve(new Keyframe(0f, 0.6f), new Keyframe(0.25f, 1f), new Keyframe(1f, 0.25f)));
        var col = ps.colorOverLifetime;
        col.enabled = true;
        var g = new Gradient();
        g.SetKeys(
            new[] { new GradientColorKey(new Color(1f, 0.95f, 0.8f), 0f), new GradientColorKey(new Color(1f, 0.55f, 0.15f), 0.45f),
                    new GradientColorKey(new Color(0.6f, 0.12f, 0.04f), 1f) },
            new[] { new GradientAlphaKey(0f, 0f), new GradientAlphaKey(1f, 0.12f), new GradientAlphaKey(0.7f, 0.6f), new GradientAlphaKey(0f, 1f) });
        col.color = new ParticleSystem.MinMaxGradient(g);
        var noise = ps.noise;
        noise.enabled = true;
        noise.quality = ParticleSystemNoiseQuality.Low;
        noise.strength = 0.12f * s;
        noise.frequency = 1.5f / Mathf.Max(0.1f, s);
        noise.scrollSpeed = 1f;
        Flipbook(ps);
        var pr = ps.GetComponent<ParticleSystemRenderer>();
        pr.renderMode = ParticleSystemRenderMode.VerticalBillboard;   // flames stay upright
        pr.sortingFudge = -10f;
        ps.Play();
    }

    void Embers(Transform parent, Material mat, Vector3 at, float s, float amount)
    {
        if (mat == null || amount <= 0f) return;
        var ps = Particles(parent, "Embers", at, mat, 25);
        var main = ps.main;
        main.startLifetime = new ParticleSystem.MinMaxCurve(1.0f, 2.2f);
        main.startSize = new ParticleSystem.MinMaxCurve(0.02f * s, 0.045f * s);
        main.startColor = new ParticleSystem.MinMaxGradient(new Color(1f, 0.7f, 0.3f), new Color(1f, 0.45f, 0.1f));
        var em = ps.emission;
        em.rateOverTime = 7f * amount;
        var shape = ps.shape;
        shape.angle = 20f;
        shape.radius = 0.2f * s;
        var vel = ps.velocityOverLifetime;
        vel.enabled = true;
        vel.space = ParticleSystemSimulationSpace.World;
        vel.x = new ParticleSystem.MinMaxCurve(-0.15f * s, 0.15f * s);
        vel.y = new ParticleSystem.MinMaxCurve(0.6f * s, 1.3f * s);
        vel.z = new ParticleSystem.MinMaxCurve(-0.15f * s, 0.15f * s);
        var col = ps.colorOverLifetime;
        col.enabled = true;
        var g = new Gradient();
        g.SetKeys(new[] { new GradientColorKey(Color.white, 0f), new GradientColorKey(new Color(1f, 0.3f, 0.1f), 1f) },
                  new[] { new GradientAlphaKey(1f, 0f), new GradientAlphaKey(1f, 0.6f), new GradientAlphaKey(0f, 1f) });
        col.color = new ParticleSystem.MinMaxGradient(g);
        var noise = ps.noise;
        noise.enabled = true;
        noise.quality = ParticleSystemNoiseQuality.Low;
        noise.strength = 0.4f * s;
        noise.frequency = 1f / Mathf.Max(0.1f, s);
        ps.Play();
    }

    void FireLight(Transform parent, Vector3 at, float s, float amount)
    {
        var go = UserObject(parent, "Fire Light", at);
        var l = go.AddComponent<Light>();
        l.type = LightType.Point;
        l.color = new Color(1f, 0.55f, 0.22f);
        l.shadows = LightShadows.None;
        l.renderMode = LightRenderMode.ForcePixel;
        var f = go.AddComponent<FireFlicker>();
        f.baseRange = 3.5f * s;
        f.baseIntensity = 2.5f * Mathf.Clamp(amount, 0.2f, 2f);
        l.range = f.baseRange;
        l.intensity = f.baseIntensity;
        ViewSplit.RegisterUserOnly(l);   // drone cameras render without it
    }

    // ------------------------------------------------------------------ meshes
    static Mesh QuadMesh()
    {
        if (quadMesh != null) return quadMesh;
        quadMesh = new Mesh { name = "UserView Decal Quad" };
        quadMesh.vertices = new[] { new Vector3(-0.5f, 0f, -0.5f), new Vector3(-0.5f, 0f, 0.5f), new Vector3(0.5f, 0f, 0.5f), new Vector3(0.5f, 0f, -0.5f) };
        quadMesh.uv = new[] { new Vector2(0f, 0f), new Vector2(0f, 1f), new Vector2(1f, 1f), new Vector2(1f, 0f) };
        var white = new Color32(255, 255, 255, 255);
        quadMesh.colors32 = new[] { white, white, white, white };   // the particle shaders multiply by vertex colour
        quadMesh.normals = new[] { Vector3.up, Vector3.up, Vector3.up, Vector3.up };
        quadMesh.triangles = new[] { 0, 1, 2, 0, 2, 3 };              // faces up
        quadMesh.RecalculateBounds();
        return quadMesh;
    }

    // Three irregular little boxes (unit size) for debris.
    static Mesh[] ChunkMeshes()
    {
        if (chunkMeshes != null) return chunkMeshes;
        var g = new System.Random(4242);
        chunkMeshes = new Mesh[3];
        for (int m = 0; m < chunkMeshes.Length; m++)
        {
            var corners = new Vector3[8];
            for (int i = 0; i < 8; i++)
                corners[i] = new Vector3((i & 1) == 0 ? -0.5f : 0.5f, (i & 2) == 0 ? -0.5f : 0.5f, (i & 4) == 0 ? -0.5f : 0.5f)
                             + 0.18f * new Vector3((float)g.NextDouble() - 0.5f, (float)g.NextDouble() - 0.5f, (float)g.NextDouble() - 0.5f);
            int[][] faces = { new[] { 0, 2, 3, 1 }, new[] { 4, 5, 7, 6 }, new[] { 0, 1, 5, 4 }, new[] { 2, 6, 7, 3 }, new[] { 0, 4, 6, 2 }, new[] { 1, 3, 7, 5 } };
            var verts = new List<Vector3>();
            var tris = new List<int>();
            foreach (int[] f in faces)
            {
                int b = verts.Count;
                foreach (int k in f) verts.Add(corners[k]);
                AddOutwardTriangle(verts, tris, b, b + 1, b + 2);
                AddOutwardTriangle(verts, tris, b, b + 2, b + 3);
            }
            var mesh = new Mesh { name = "UserView Debris " + m };
            mesh.SetVertices(verts);
            mesh.SetTriangles(tris, 0);
            mesh.RecalculateNormals();
            mesh.RecalculateBounds();
            chunkMeshes[m] = mesh;
        }
        return chunkMeshes;
    }

    static void AddOutwardTriangle(List<Vector3> v, List<int> tris, int a, int b, int c)
    {
        Vector3 n = Vector3.Cross(v[b] - v[a], v[c] - v[a]);
        Vector3 centroid = (v[a] + v[b] + v[c]) / 3f;   // the box is centred on the origin
        if (Vector3.Dot(n, centroid) >= 0f) { tris.Add(a); tris.Add(b); tris.Add(c); }
        else { tris.Add(a); tris.Add(c); tris.Add(b); }
    }

    // ------------------------------------------------------------------ small helpers
    float Next01() => (float)rng.NextDouble();
    float Next(float a, float b) => Mathf.Lerp(a, b, Next01());
    Vector3 Jitter(float r) { float a = Next(0f, Mathf.PI * 2f), d = r * Mathf.Sqrt(Next01()); return new Vector3(Mathf.Cos(a) * d, 0f, Mathf.Sin(a) * d); }
    static Vector3 Flat(Vector3 v) => new Vector3(v.x, 0f, v.z);
    static Vector3 Flat(Vector3 v, float y) => new Vector3(v.x, y, v.z);
    static float Volume(Bounds b) => b.size.x * b.size.y * b.size.z;
    static Vector3 Abs(Vector3 v) => new Vector3(Mathf.Abs(v.x), Mathf.Abs(v.y), Mathf.Abs(v.z));

    static int StableHash(string s)   // string.GetHashCode is not stable between runs
    {
        unchecked
        {
            int h = (int)2166136261;
            foreach (char ch in s) h = (h ^ ch) * 16777619;
            return h & 0x7fffffff;
        }
    }
}
