using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Threading;
using UnityEngine;
using UnityEngine.Rendering;
using UnityEngine.Rendering.Universal;
using UnityEngine.SceneManagement;

// Films the drone fleet: a sequence of camera shots (ground, chase, on-board, orbit, satellite, telephoto, incident
// orbits, dolly zoom, ...) rendered in the person view (smoke, fire, detailed textures) and written as JPEG frames.
//
// Inert unless the player runs with the environment variable MUSCA_CINEMA=<output folder>. Then it:
//   * renders its own camera into a 1920x1080 texture and shows it in the window (the main camera is turned off);
//   * writes <folder>/shot_NN_<name>/f_NNNNN.jpg plus list.txt (ffmpeg concat list with real frame durations);
//   * smooths the drones' visible models between the 20 Hz Python steps (only the look; physics and cameras keep
//     the real pose);
//   * writes <folder>/DONE after the last shot.
// Optional: MUSCA_CINEMA_SHOT_S (seconds per shot, default 8), MUSCA_CINEMA_FPS (30), MUSCA_CINEMA_SIZE (1920x1080).
// MUSCA_CINEMA_CTRL=<file>: the camera is steered from outside instead of the shot plan. The file holds one command
// (re-read whenever it changes); every new command is a cut:
//   follow <n> <view>        drone n (1-based, = DroNet drone-n): chase | fpv_rear | fpv_nose | side_track | orbit |
//                            follow_top | drone_cam | auto (switches view every few seconds)
//   site <x> <z> <view>      an incident at Unity (x, z): incident_orbit | spiral_descent | incident_lowdolly |
//                            drone_pov_incident | fire_closeup | auto
//   area <x0> <z0> <x1> <z1> a box seen from above      overview   all drones from above      plan   the shot plan
[DefaultExecutionOrder(1000)]
public class CinemaDirector : MonoBehaviour
{
    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
    static void Boot()
    {
        string dir = Environment.GetEnvironmentVariable("MUSCA_CINEMA");
        if (string.IsNullOrEmpty(dir)) return;
        var go = new GameObject("CinemaDirector");
        DontDestroyOnLoad(go);
        go.AddComponent<CinemaDirector>().outDir = dir;
    }

    string outDir;
    int width = 1920, height = 1080, fps = 30;
    float shotSeconds = 8f;
    float droneScale = 1.5f;
    int passes = 2;                    // the whole plan again with other drones and sites (no take-off then)

    Camera cam;
    RenderTexture rt;
    DroneTrainingBridge bridge;
    float nextBridgeScan;
    int mask;               // physics: everything but the drones and the person-only visuals
    const int DroneLayer = 2;

    // ------------------------------------------------------------------ drones (smoothed look)
    class DroneView
    {
        public Transform root, model;
        public readonly List<(float t, Vector3 p, Quaternion r)> samples = new List<(float, Vector3, Quaternion)>();
        public Vector3 pos, vel, accel, spawn;
        public Quaternion rot = Quaternion.identity;
        public float yaw, yawRate;
        public bool init;
    }
    readonly List<DroneView> drones = new List<DroneView>();
    float nextDroneScan;
    const float Delay = 0.1f;          // show the drones this far in the past, between two Python steps

    // ------------------------------------------------------------------ incidents
    class Site { public Transform t; public Vector3 c; public float ext; public bool burning; public string kind; }
    List<Site> sites;

    // ------------------------------------------------------------------ shots
    static string[] Plan =
    {
        "takeoff_ground", "takeoff_rise", "chase", "orbit", "satellite", "fpv_rear", "ground_flyover",
        "incident_orbit", "drone_pov_incident", "crane_reveal", "telephoto", "incident_lowdolly", "side_track",
        "dolly_zoom", "rooftop_watch", "worm_eye", "spiral_descent", "fpv_nose", "two_shot", "fire_closeup",
        "people_topdown", "establishing",
    };
    int shotIndex = -1;
    string Shot => Plan[shotIndex % Plan.Length];
    float shotStart, shotDur;
    string shotDir;
    int frameNo;
    readonly StringBuilder list = new StringBuilder();
    bool started, finished;
    float startAt = -1f;

    // per-shot state
    DroneView subj, subj2;
    Site site;
    Vector3 anchor, dirA, curPos, curLook;
    float a0, roll;
    bool snap;

    // outside control (MUSCA_CINEMA_CTRL)
    string ctrlPath;
    DateTime ctrlStamp;
    long ctrlLen = -1;
    float nextCtrlPoll;
    string ctrlLine = "";
    string[] ctrlViews;          // views to cycle through (one = fixed view)
    int ctrlViewIdx;
    float ctrlViewStart;
    int ctrlCount;
    bool ctrlActive;
    Vector3 areaMin, areaMax;
    static readonly string[] FollowAuto = { "chase", "fpv_rear", "side_track", "follow_top", "orbit", "drone_cam" };
    static readonly string[] SiteAuto = { "incident_orbit", "drone_pov_incident", "incident_lowdolly", "spiral_descent" };
    const float CtrlViewSeconds = 5.5f;
    string curView = "";

    // capture
    float nextTick;
    int skipFrames;
    int pending;
    string lastFrameName;

    void Start()
    {
        if (int.TryParse(Environment.GetEnvironmentVariable("MUSCA_CINEMA_FPS"), out int f) && f > 0) fps = f;
        if (float.TryParse(Environment.GetEnvironmentVariable("MUSCA_CINEMA_SHOT_S"), System.Globalization.NumberStyles.Float,
                           System.Globalization.CultureInfo.InvariantCulture, out float s) && s > 1f) shotSeconds = s;
        if (float.TryParse(Environment.GetEnvironmentVariable("MUSCA_CINEMA_DRONE_SCALE"), System.Globalization.NumberStyles.Float,
                           System.Globalization.CultureInfo.InvariantCulture, out float ds) && ds > 0f) droneScale = ds;
        if (int.TryParse(Environment.GetEnvironmentVariable("MUSCA_CINEMA_PASSES"), out int ps) && ps > 0) passes = ps;
        string only = Environment.GetEnvironmentVariable("MUSCA_CINEMA_SHOTS");
        if (!string.IsNullOrEmpty(only)) Plan = only.Split(',');
        string size = Environment.GetEnvironmentVariable("MUSCA_CINEMA_SIZE");
        if (!string.IsNullOrEmpty(size))
        {
            string[] wh = size.Split('x');
            if (wh.Length == 2 && int.TryParse(wh[0], out int w) && int.TryParse(wh[1], out int h)) { width = w; height = h; }
        }
        ctrlPath = Environment.GetEnvironmentVariable("MUSCA_CINEMA_CTRL");
        if (string.IsNullOrEmpty(ctrlPath)) ctrlPath = null;
        Directory.CreateDirectory(outDir);
        mask = ~((1 << DroneLayer) | ViewSplit.Mask);

        var desc = new RenderTextureDescriptor(width, height, RenderTextureFormat.ARGB32, 24) { sRGB = true };
        rt = new RenderTexture(desc) { name = "Cinema" };
        rt.Create();
        var go = new GameObject("CinemaCamera");
        DontDestroyOnLoad(go);
        cam = go.AddComponent<Camera>();
        cam.targetTexture = rt;
        cam.cullingMask = ~0;
        cam.nearClipPlane = 0.05f;
        cam.farClipPlane = 5000f;
        cam.allowHDR = true;
        cam.allowMSAA = false;
        cam.clearFlags = CameraClearFlags.Skybox;
        UniversalAdditionalCameraData data = cam.GetUniversalAdditionalCameraData();
        if (data != null)
        {
            data.renderPostProcessing = true;
            data.antialiasing = AntialiasingMode.SubpixelMorphologicalAntiAliasing;
            data.antialiasingQuality = AntialiasingQuality.High;
            data.renderShadows = true;
        }
        go.AddComponent<ViewSplitCamera>().view = ViewSplitCamera.View.Person;
        Debug.Log($"[Cinema] recording {width}x{height} @ {fps} fps, {shotSeconds} s per shot, into {outDir}");
    }

    // ------------------------------------------------------------------ main loop
    void LateUpdate()
    {
        float now = Time.realtimeSinceStartup;
        float dt = Mathf.Max(1e-3f, Time.unscaledDeltaTime);
        if (Time.unscaledTime > nextDroneScan) ScanDrones();
        UpdateDrones(now, dt);

        // the bridge would spend 50 ms per frame waiting for Python: keep the frame rate up for filming
        if (bridge == null && Time.unscaledTime > nextBridgeScan)
        {
            nextBridgeScan = Time.unscaledTime + 1f;
            bridge = FindFirstObjectByType<DroneTrainingBridge>();
        }
        if (bridge != null)
        {
            bridge.frameBudgetMs = 4f;
            bridge.followWithMainCamera = false;
        }
        Camera main = Camera.main;
        if (main != null && main != cam && !finished) main.enabled = false;

        if (finished) return;
        if (!started)
        {
            if (drones.Count == 0) { PlaceFree(dt); return; }
            if (startAt < 0f) startAt = now + 1.0f;      // let the drones settle on the pad
            if (now < startAt) { PlaceFree(dt); return; }
            started = true;
            nextTick = now;
            if (ctrlPath == null) NextShot(now);
        }
        if (ctrlPath != null)
        {
            if (now > nextCtrlPoll) PollCtrl(now);
            if (ctrlActive)
            {
                if (ctrlViews.Length > 1 && now - ctrlViewStart >= CtrlViewSeconds)
                    BeginCtrlView(now, (ctrlViewIdx + 1) % ctrlViews.Length);
                if (subj != null && subj.root == null) subj = Pick(0);
                if (subj != null || site != null || curView == "area_top" || curView == "satellite")
                    RunShot(curView, now - shotStart, dt);
                Capture(now);
                return;
            }
            if (shotIndex < 0) NextShot(now);
        }
        if (now - shotStart >= shotDur) NextShot(now);
        if (finished) return;
        RunShot(Shot, now - shotStart, dt);
        Capture(now);
    }

    void PlaceFree(float dt)
    {
        Vector3 c = bridge != null ? bridge.transform.position : Vector3.zero;
        cam.transform.SetPositionAndRotation(c + new Vector3(0, 120, -120), Quaternion.Euler(40, 0, 0));
    }

    void NextShot(float now)
    {
        if (shotDir != null) File.WriteAllText(Path.Combine(shotDir, "list.txt"), list.ToString());
        list.Clear();
        lastFrameName = null;
        for (int tries = 0; tries < Plan.Length; tries++)
        {
            shotIndex++;
            if (shotIndex >= Plan.Length * passes)
            {
                finished = true;
                File.WriteAllText(Path.Combine(outDir, "DONE"), DateTime.Now.ToString("s"));
                Camera main = Camera.main;
                if (main != null) main.enabled = true;
                Debug.Log("[Cinema] all shots done");
                return;
            }
            if (shotIndex >= Plan.Length && Shot.StartsWith("takeoff")) continue;
            if (BeginShot(Shot)) break;
            Debug.Log($"[Cinema] skipping shot {Shot} (no subject)");
        }
        shotStart = now;
        shotDur = Shot == "takeoff_ground" ? shotSeconds * 1.5f : shotSeconds;
        shotDir = Path.Combine(outDir, $"shot_{shotIndex + 1:000}_{Shot}");
        Directory.CreateDirectory(shotDir);
        frameNo = 0;
        skipFrames = 2;            // the texture still holds the previous shot for a frame
        snap = true;
        roll = 0f;
        Debug.Log($"[Cinema] shot {shotIndex + 1}/{Plan.Length * passes}: {Shot}");
    }

    // ------------------------------------------------------------------ outside control
    void PollCtrl(float now)
    {
        nextCtrlPoll = now + 0.2f;
        try
        {
            var fi = new FileInfo(ctrlPath);
            if (!fi.Exists) return;
            if (fi.LastWriteTimeUtc == ctrlStamp && fi.Length == ctrlLen) return;
            ctrlStamp = fi.LastWriteTimeUtc; ctrlLen = fi.Length;
            string line = File.ReadAllText(ctrlPath).Trim();
            if (line == ctrlLine || line.Length == 0) return;
            ctrlLine = line;
            ApplyCtrl(line, now);
        }
        catch (Exception e) { Debug.LogWarning("[Cinema] control: " + e.Message); }
    }

    void ApplyCtrl(string line, float now)
    {
        string[] a = line.Split((char[])null, StringSplitOptions.RemoveEmptyEntries);
        var inv = System.Globalization.CultureInfo.InvariantCulture;
        float F(int i) => float.Parse(a[i], inv);
        subj = subj2 = null;
        site = null;
        switch (a[0])
        {
            case "follow":
            {
                int n = int.Parse(a[1]);
                subj = drones.Find(d => d.root != null && d.root.name == $"TrainingDrone {n - 1}");
                if (subj == null) { Debug.LogWarning($"[Cinema] no drone {n}"); return; }
                string v = a.Length > 2 ? a[2] : "auto";
                ctrlViews = v == "auto" ? FollowAuto : new[] { v };
                break;
            }
            case "site":
            {
                float x = F(1), z = F(2);
                if (sites == null) FindSites();
                Site best = null; float bd = 30f;
                foreach (Site st in sites)
                {
                    if (st.t == null) continue;
                    float dd = Vector2.Distance(new Vector2(st.c.x, st.c.z), new Vector2(x, z));
                    if (dd < bd) { bd = dd; best = st; }
                }
                site = best ?? new Site { c = new Vector3(x, StreetY(x, z) + 0.5f, z), ext = 4f, kind = "point" };
                string v = a.Length > 3 ? a[3] : "auto";
                ctrlViews = v == "auto" ? SiteAuto : new[] { v };
                break;
            }
            case "area":
            {
                float x0 = F(1), z0 = F(2), x1 = F(3), z1 = F(4);
                areaMin = new Vector3(Mathf.Min(x0, x1), 0, Mathf.Min(z0, z1));
                areaMax = new Vector3(Mathf.Max(x0, x1), 0, Mathf.Max(z0, z1));
                ctrlViews = new[] { "area_top" };
                break;
            }
            case "overview":
                ctrlViews = new[] { "satellite" };
                break;
            case "plan":
                ctrlActive = false;
                Debug.Log("[Cinema] control: back to the shot plan");
                return;
            default:
                Debug.LogWarning("[Cinema] unknown control: " + line);
                return;
        }
        ctrlActive = true;
        ctrlCount++;
        Debug.Log("[Cinema] control: " + line);
        BeginCtrlView(now, 0);
    }

    void BeginCtrlView(float now, int idx)
    {
        ctrlViewIdx = idx;
        curView = ctrlViews[idx];
        ctrlViewStart = now;
        a0 = UnityEngine.Random.Range(0f, 360f);
        if (site != null)
        {
            if (subj == null || subj.root == null) subj = NearestTo(site.c);
            float need = curView == "fire_closeup" ? site.ext * 1.6f + 7f : site.ext * 3f + 9f;
            dirA = OpenDir(site.c + Vector3.up * 1.2f, need);
        }
        if (curView == "area_top") anchor = (areaMin + areaMax) * 0.5f;
        if (curView == "satellite") anchor = Centroid();
        if (shotDir != null && list.Length > 0) File.WriteAllText(Path.Combine(shotDir, "list.txt"), list.ToString());
        list.Clear();
        lastFrameName = null;
        shotStart = now;
        shotDur = curView == "spiral_descent" ? CtrlViewSeconds * 1.2f : CtrlViewSeconds * 1.6f;
        shotDir = Path.Combine(outDir, $"ctrl_{ctrlCount:000}_{idx:00}_{curView}");
        Directory.CreateDirectory(shotDir);
        frameNo = 0;
        skipFrames = 1;
        snap = true;
        roll = 0f;
    }

    // ------------------------------------------------------------------ capture
    void Capture(float now)
    {
        if (now < nextTick) return;
        int due = 0;
        while (nextTick <= now) { nextTick += 1f / fps; due++; }
        if (skipFrames > 0) { skipFrames--; return; }
        if (pending > 16)            // the disk cannot keep up: stretch the last frame instead
        {
            if (lastFrameName != null) list.Append($"file '{lastFrameName}'\nduration {due / (float)fps:0.#####}\n");
            return;
        }
        string name = $"f_{frameNo++:00000}.jpg";
        string path = Path.Combine(shotDir, name);
        list.Append($"file '{name}'\nduration {due / (float)fps:0.#####}\n");
        lastFrameName = name;
        Interlocked.Increment(ref pending);
        var fmt = rt.graphicsFormat;
        int w = rt.width, h = rt.height;
        AsyncGPUReadback.Request(rt, 0, req =>
        {
            if (req.hasError) { Interlocked.Decrement(ref pending); return; }
            byte[] raw = req.GetData<byte>().ToArray();
            ThreadPool.QueueUserWorkItem(_ =>
            {
                try { File.WriteAllBytes(path, ImageConversion.EncodeArrayToJPG(raw, fmt, (uint)w, (uint)h, 0, 92)); }
                catch (Exception e) { Debug.LogWarning("[Cinema] " + e.Message); }
                finally { Interlocked.Decrement(ref pending); }
            });
        });
    }

    void OnGUI()
    {
        if (rt == null || finished) return;
        GUI.depth = 100;
        GUI.DrawTexture(new Rect(0, 0, Screen.width, Screen.height), rt, ScaleMode.ScaleToFit, false);
        if (ctrlActive)
            GUI.Label(new Rect(10, Screen.height - 24, 600, 22), $"REC {ctrlLine} [{curView}]");
        else if (shotIndex >= 0)
            GUI.Label(new Rect(10, Screen.height - 24, 600, 22), $"REC shot {shotIndex + 1}/{Plan.Length * passes} {Shot}");
    }

    void OnDestroy()
    {
        if (shotDir != null && list.Length > 0) File.WriteAllText(Path.Combine(shotDir, "list.txt"), list.ToString());
        if (rt != null) rt.Release();
    }

    // ------------------------------------------------------------------ drones
    void ScanDrones()
    {
        nextDroneScan = Time.unscaledTime + 0.5f;
        drones.RemoveAll(d => d.root == null);
        foreach (GameObject g in SceneManager.GetActiveScene().GetRootGameObjects())
        {
            if (!g.name.StartsWith("TrainingDrone") || !g.activeInHierarchy) continue;
            if (drones.Exists(d => d.root == g.transform)) continue;
            var v = new DroneView { root = g.transform, model = g.transform.Find("Model") };
            if (v.model != null) v.model.localScale *= droneScale;     // easier to see on film; the look only
            v.pos = v.spawn = g.transform.position;
            v.rot = g.transform.rotation;
            drones.Add(v);
        }
        drones.Sort((a, b) => string.CompareOrdinal(a.root.name, b.root.name));
    }

    void UpdateDrones(float now, float dt)
    {
        foreach (DroneView d in drones)
        {
            if (d.root == null) continue;
            Vector3 p = d.root.position;
            Quaternion r = d.root.rotation;
            var s = d.samples;
            if (s.Count == 0 || (s[s.Count - 1].p - p).sqrMagnitude > 1e-8f || Quaternion.Angle(s[s.Count - 1].r, r) > 0.01f)
            {
                if (s.Count > 0 && (s[s.Count - 1].p - p).magnitude > 30f) s.Clear();     // teleported (respawn)
                if (s.Count > 0 && now - s[s.Count - 1].t > 0.2f)                         // was still: restart from here
                    s.Add((now - 0.05f, s[s.Count - 1].p, s[s.Count - 1].r));
                s.Add((now, p, r));
                if (s.Count > 8) s.RemoveAt(0);
            }
            float td = now - Delay;
            Vector3 vp = s[s.Count - 1].p;
            Quaternion vr = s[s.Count - 1].r;
            for (int i = s.Count - 2; i >= 0; i--)
            {
                if (s[i].t <= td)
                {
                    float a = Mathf.Clamp01((td - s[i].t) / Mathf.Max(1e-4f, s[i + 1].t - s[i].t));
                    vp = Vector3.Lerp(s[i].p, s[i + 1].p, a);
                    vr = Quaternion.Slerp(s[i].r, s[i + 1].r, a);
                    break;
                }
                if (i == 0) { vp = s[0].p; vr = s[0].r; }
            }
            if (!d.init) { d.pos = vp; d.init = true; }
            Vector3 v = (vp - d.pos) / dt;
            float k = 1f - Mathf.Exp(-dt * 4f);
            Vector3 nv = Vector3.Lerp(d.vel, v, k);
            d.accel = Vector3.Lerp(d.accel, (nv - d.vel) / dt, k);
            d.vel = nv;
            float yaw = vr.eulerAngles.y;
            d.yawRate = Mathf.Lerp(d.yawRate, Mathf.DeltaAngle(d.yaw, yaw) / dt, k);
            d.yaw = yaw;
            d.pos = vp;
            d.rot = vr;
            if (d.model != null) d.model.SetPositionAndRotation(vp, vr);
        }
    }

    float Agl(Vector3 p) => p.y - GroundY(p.x, p.z);

    List<DroneView> Flying()
    {
        var l = drones.FindAll(d => d.root != null && Agl(d.pos) > 3f);
        return l.Count > 0 ? l : drones.FindAll(d => d.root != null);
    }

    DroneView Pick(int salt, Func<DroneView, float> score = null)
    {
        var l = Flying();
        if (l.Count == 0) return null;
        if (score == null) return l[(salt + shotIndex) % l.Count];
        DroneView best = null;
        float bs = float.NegativeInfinity;
        foreach (DroneView d in l) { float sc = score(d); if (sc > bs) { bs = sc; best = d; } }
        return best;
    }

    Vector3 Centroid()
    {
        var l = Flying();
        if (l.Count == 0) return Vector3.zero;
        Vector3 c = Vector3.zero;
        foreach (DroneView d in l) c += d.pos;
        return c / l.Count;
    }

    Vector3 Heading(DroneView d)
    {
        Vector3 v = d.vel; v.y = 0;
        if (v.magnitude > 0.7f) return v.normalized;
        Vector3 f = d.rot * Vector3.forward; f.y = 0;
        return f.sqrMagnitude > 1e-4f ? f.normalized : Vector3.forward;
    }

    // ------------------------------------------------------------------ world
    float GroundY(float x, float z)
    {
        return Physics.Raycast(new Vector3(x, 3000f, z), Vector3.down, out RaycastHit h, 6000f, mask, QueryTriggerInteraction.Ignore)
            ? h.point.y : 0f;
    }

    // Lowest hit below (x, z): the street, not a roof.
    float StreetY(float x, float z)
    {
        RaycastHit[] hits = Physics.RaycastAll(new Vector3(x, 3000f, z), Vector3.down, 6000f, mask, QueryTriggerInteraction.Ignore);
        float y = float.PositiveInfinity;
        foreach (RaycastHit h in hits) y = Mathf.Min(y, h.point.y);
        return float.IsInfinity(y) ? 0f : y;
    }

    // Pull a camera in front of whatever stands between it and its subject.
    Vector3 Clear(Vector3 subject, Vector3 want)
    {
        Vector3 d = want - subject;
        float len = d.magnitude;
        if (len < 0.01f) return want;
        return Physics.SphereCast(subject, 0.4f, d / len, out RaycastHit h, len, mask, QueryTriggerInteraction.Ignore)
            ? subject + d / len * Mathf.Max(0.5f, h.distance - 0.3f) : want;
    }

    void FindSites()
    {
        sites = new List<Site>();
        var seen = new HashSet<Transform>();
        foreach (Transform t in FindObjectsByType<Transform>())
        {
            string n = t.name;
            string kind = n.StartsWith("CarCrash") ? "crash" : n.StartsWith("Emergency") ? "emergency"
                        : n.StartsWith("Human") || n.StartsWith("Banana Man") || n.StartsWith("male") ? "person" : null;
            if (kind == null || seen.Contains(t)) continue;
            if (t.parent != null && (t.parent.name.StartsWith("CarCrash") || t.parent.name.StartsWith("Human"))) continue;
            seen.Add(t);
            Bounds b = new Bounds(t.position, Vector3.zero);
            bool any = false;
            foreach (Renderer r in t.GetComponentsInChildren<Renderer>())
            {
                if (r is ParticleSystemRenderer) continue;
                if (!any) { b = r.bounds; any = true; } else b.Encapsulate(r.bounds);
            }
            var dresser = t.GetComponent<CrashSiteDresser>();
            sites.Add(new Site { t = t, c = b.center, ext = Mathf.Clamp(b.extents.magnitude, 1f, 15f),
                                 burning = dresser != null && dresser.burning, kind = kind });
        }
        Debug.Log($"[Cinema] {sites.Count} incident sites ({sites.FindAll(s => s.burning).Count} burning)");
    }

    // The best site of a kind: burning first, then the one with a drone nearest to it; `skip` = how many to skip.
    Site PickSite(string kind, int skip)
    {
        if (sites == null || sites.Count == 0) FindSites();
        var l = sites.FindAll(s => s.t != null && (kind == null || s.kind == kind));
        if (l.Count == 0) return null;
        l.Sort((a, b) => Score(b).CompareTo(Score(a)));
        return l[Mathf.Min(skip, l.Count - 1) % l.Count];
    }

    float Score(Site s)
    {
        float near = float.PositiveInfinity;
        foreach (DroneView d in drones) if (d.root != null) near = Mathf.Min(near, Vector2.Distance(new Vector2(d.pos.x, d.pos.z), new Vector2(s.c.x, s.c.z)));
        return (s.burning ? 1000f : 0f) - Mathf.Min(near, 999f);
    }

    DroneView NearestTo(Vector3 p)
    {
        DroneView best = null;
        float bd = float.PositiveInfinity;
        foreach (DroneView d in drones)
        {
            if (d.root == null) continue;
            float dd = (d.pos - p).sqrMagnitude;
            if (dd < bd) { bd = dd; best = d; }
        }
        return best;
    }

    // ------------------------------------------------------------------ camera
    void Place(Vector3 pos, Vector3 look, float fov, float dt, float smooth = 0f, float rollDeg = 0f, Vector3? upHint = null)
    {
        if (snap) { curPos = pos; curLook = look; snap = false; }
        else if (smooth > 0f)
        {
            float k = 1f - Mathf.Exp(-dt / smooth);
            curPos = Vector3.Lerp(curPos, pos, k);
            curLook = Vector3.Lerp(curLook, look, k);
        }
        else { curPos = pos; curLook = look; }
        Vector3 dir = curLook - curPos;
        if (dir.sqrMagnitude < 1e-6f) dir = Vector3.forward;
        Vector3 up = Mathf.Abs(dir.normalized.y) > 0.98f ? (upHint ?? Vector3.forward) : Vector3.up;
        cam.transform.SetPositionAndRotation(curPos, Quaternion.LookRotation(dir, up) * Quaternion.Euler(0f, 0f, rollDeg));
        cam.fieldOfView = fov;
    }

    float Bank(DroneView d, float dt, float gain)
    {
        Vector3 right = d.rot * Vector3.right;
        float lat = Vector3.Dot(d.accel, right);
        float want = Mathf.Clamp(-lat * 2.5f * gain - d.yawRate * 0.12f * gain, -25f, 25f);
        roll = Mathf.Lerp(roll, want, 1f - Mathf.Exp(-dt * 3f));
        return roll;
    }

    static float Ease(float x) { x = Mathf.Clamp01(x); return x * x * (3f - 2f * x); }

    static Vector3 Flat(float deg) => new Vector3(Mathf.Sin(deg * Mathf.Deg2Rad), 0f, Mathf.Cos(deg * Mathf.Deg2Rad));

    // ------------------------------------------------------------------ shots
    bool BeginShot(string name)
    {
        subj = subj2 = null;
        site = null;
        a0 = UnityEngine.Random.Range(0f, 360f);
        switch (name)
        {
            case "takeoff_ground":
            case "takeoff_rise":
            {
                anchor = Vector3.zero;
                foreach (DroneView d in drones) anchor += d.spawn;
                anchor /= Mathf.Max(1, drones.Count);
                anchor.y = StreetY(anchor.x, anchor.z);
                // look across the pad from its most open side
                float best = -1f;
                for (int k = 0; k < 8; k++)
                {
                    Vector3 dir = Flat(k * 45f);
                    Vector3 from = anchor + Vector3.up * 1.2f;
                    float free = Physics.Raycast(from, dir, out RaycastHit h, 25f, mask, QueryTriggerInteraction.Ignore) ? h.distance : 25f;
                    if (free > best) { best = free; dirA = dir; }
                }
                return drones.Count > 0;
            }
            case "chase": case "orbit": case "fpv_rear": case "side_track": case "fpv_nose": case "telephoto":
            case "rooftop_watch":
                subj = Pick(name.Length, d => d.vel.magnitude + UnityEngine.Random.value);
                if (subj == null) return false;
                if (name == "rooftop_watch") anchor = HighPoint(subj.pos, 110f);
                if (name == "telephoto")
                    for (int k = 0; k < 16; k++)
                    {
                        Vector3 cp = subj.pos + Flat(a0 + k * 22.5f) * 220f + Vector3.up * 25f;
                        if (!Physics.Linecast(subj.pos, cp, mask, QueryTriggerInteraction.Ignore)) { a0 += k * 22.5f; break; }
                    }
                return true;
            case "ground_flyover":
            {
                subj = Pick(3, d => d.vel.magnitude);
                if (subj == null) return false;
                Vector3 ahead = subj.pos + new Vector3(subj.vel.x, 0, subj.vel.z) * 3.5f;
                Vector3 side = Vector3.Cross(Vector3.up, Heading(subj)) * 3f;
                anchor = new Vector3(ahead.x + side.x, 0, ahead.z + side.z);
                anchor.y = GroundY(anchor.x, anchor.z) + 1.6f;
                return true;
            }
            case "worm_eye":
            {
                subj = Pick(5, d => d.vel.magnitude);
                if (subj == null) return false;
                Vector3 ahead = subj.pos + new Vector3(subj.vel.x, 0, subj.vel.z) * 2.5f;
                anchor = new Vector3(ahead.x, 0, ahead.z);
                anchor.y = GroundY(anchor.x, anchor.z) + 0.4f;
                return true;
            }
            case "satellite": case "crane_reveal": case "establishing":
                subj = Pick(1);
                if (subj == null) return false;
                anchor = Centroid();
                return true;
            case "two_shot":
            {
                var l = Flying();
                if (l.Count < 2) return false;
                float bd = float.PositiveInfinity;
                for (int i = 0; i < l.Count; i++)
                    for (int j = i + 1; j < l.Count; j++)
                    {
                        float dd = (l[i].pos - l[j].pos).magnitude;
                        if (dd < bd) { bd = dd; subj = l[i]; subj2 = l[j]; }
                    }
                return subj != null && bd < 60f;
            }
            case "incident_orbit": case "dolly_zoom": case "spiral_descent": case "fire_closeup":
            case "incident_lowdolly": case "drone_pov_incident":
            {
                int skip = (name == "incident_lowdolly" ? 1 : name == "spiral_descent" ? 2 : 0) + 3 * (shotIndex / Plan.Length);
                site = PickSite("crash", skip) ?? PickSite(null, 0);
                if (site == null) return false;
                subj = NearestTo(site.c);
                if (name == "drone_pov_incident" && subj == null) return false;
                float need = name == "dolly_zoom" ? 40f : name == "fire_closeup" ? site.ext * 1.6f + 7f : site.ext * 3f + 9f;
                dirA = OpenDir(site.c + Vector3.up * (name == "dolly_zoom" ? 4f : 1.2f), need);
                return true;
            }
            case "people_topdown":
                site = PickSite("person", shotIndex / Plan.Length);
                return site != null;
        }
        return false;
    }

    // The horizontal direction from p with the longest free view (at least `need` metres if there is one).
    Vector3 OpenDir(Vector3 p, float need)
    {
        Vector3 best = Flat(a0);
        float bf = -1f;
        for (int k = 0; k < 24; k++)
        {
            Vector3 d = Flat(a0 + k * 15f);
            float free = Physics.SphereCast(p, 0.5f, d, out RaycastHit h, need + 20f, mask, QueryTriggerInteraction.Ignore) ? h.distance : need + 20f;
            if (free >= need + 20f) return d;
            if (free > bf) { bf = free; best = d; }
        }
        return best;
    }

    // The highest roof near a point: a building-top camera position.
    Vector3 HighPoint(Vector3 around, float radius)
    {
        Vector3 best = around + Vector3.up * 30f;
        float by = float.NegativeInfinity;
        for (float x = -radius; x <= radius; x += 12f)
            for (float z = -radius; z <= radius; z += 12f)
            {
                float y = GroundY(around.x + x, around.z + z);
                float dist = new Vector2(x, z).magnitude;
                if (dist > radius || dist < 30f) continue;
                if (y > by) { by = y; best = new Vector3(around.x + x, y, around.z + z); }
            }
        return best + Vector3.up * 2.5f;
    }

    void RunShot(string name, float t, float dt)
    {
        float u = t / shotDur;
        if (subj != null && subj.root == null) subj = Pick(0);
        switch (name)
        {
            case "takeoff_ground":
            {
                float dist = Mathf.Lerp(10f, 6.5f, Ease(u));
                Vector3 pos = anchor + dirA * dist + Vector3.up * 0.8f;
                Vector3 c = Vector3.zero; int n = 0;
                foreach (DroneView d in drones) if (d.root != null && (d.pos - anchor).magnitude < 60f) { c += d.pos; n++; }
                Vector3 look = n > 0 ? c / n : anchor + Vector3.up * 2f;
                Place(pos, look + Vector3.up * 0.3f, 48f, dt, 0.5f);
                break;
            }
            case "takeoff_rise":
            {
                Vector3 c = Centroid();
                float y = Mathf.Max(anchor.y + 4f, c.y + 2f) + t * 1.2f;
                Vector3 pos = new Vector3(anchor.x, y, anchor.z) + dirA * 9f + Vector3.Cross(Vector3.up, dirA) * 5f;
                Place(pos, c, 60f, dt, 0.6f);
                break;
            }
            case "chase":
            {
                Vector3 f = Heading(subj);
                Vector3 want = Clear(subj.pos, subj.pos - f * 5f + Vector3.up * 1.8f);
                Place(want, subj.pos + f * 5f, 58f, dt, 0.3f, Bank(subj, dt, 1f));
                break;
            }
            case "orbit":
            {
                float ang = a0 + t * 38f;
                Vector3 want = Clear(subj.pos, subj.pos + Flat(ang) * 6f + Vector3.up * (1.2f + Mathf.Sin(u * Mathf.PI) * 2f));
                Place(want, subj.pos, 50f, dt, 0.1f);
                break;
            }
            case "satellite":
            {
                anchor = Vector3.Lerp(anchor, Centroid(), 1f - Mathf.Exp(-dt * 0.5f));
                float h = Mathf.Lerp(170f, 120f, Ease(u));
                Vector3 pos = anchor + Vector3.up * h;
                Place(pos, anchor, Mathf.Lerp(40f, 30f, u), dt, 0f, 0f, Flat(a0 + t * 6f));
                break;
            }
            case "fpv_rear":
            {
                Vector3 pos = subj.pos + subj.rot * new Vector3(0f, 1.0f, -2.6f);
                Vector3 look = subj.pos + subj.rot * new Vector3(0f, -0.2f, 7f);
                Place(pos, look, 78f, dt, 0.06f, Bank(subj, dt, 1.2f));
                break;
            }
            case "fpv_nose":
            {
                Vector3 pos = subj.pos + subj.rot * new Vector3(0f, -0.05f, 0.9f);
                Vector3 look = pos + subj.rot * new Vector3(0f, -0.45f, 1f);
                Place(pos, look, 88f, dt, 0.04f, Bank(subj, dt, 1.5f));
                break;
            }
            case "ground_flyover":
                Place(anchor, subj.pos, 58f, dt, 0.15f);
                break;
            case "worm_eye":
            {
                Vector3 toward = subj.pos - anchor; toward.y = 0;
                Vector3 look = anchor + Vector3.up * 10f + toward * 0.25f;
                Place(anchor, look, 85f, dt, 0.3f, 0f, Flat(a0 + t * 10f));
                break;
            }
            case "crane_reveal":
            {
                float e = Ease(u);
                Vector3 c = Centroid();
                Vector3 ground = new Vector3(anchor.x, 0f, anchor.z) + Flat(a0) * 25f;
                ground.y = GroundY(ground.x, ground.z);
                Vector3 pos = ground + Vector3.up * Mathf.Lerp(2f, 75f, e) + Flat(a0) * (e * 30f);
                Vector3 look = Vector3.Lerp(new Vector3(anchor.x, ground.y + 3f, anchor.z), c, e);
                Place(pos, look, Mathf.Lerp(55f, 65f, e), dt, 0.3f);
                break;
            }
            case "telephoto":
            {
                Vector3 back = Flat(a0);
                Vector3 pos = subj.pos + back * 220f + Vector3.up * 25f;
                pos.y = Mathf.Max(GroundY(pos.x, pos.z) + 8f, pos.y);
                Place(pos, subj.pos, 3.2f, dt, 0.2f);
                break;
            }
            case "side_track":
            {
                Vector3 f = Heading(subj);
                Vector3 side = Vector3.Cross(Vector3.up, f);
                Vector3 want = Clear(subj.pos, subj.pos + side * 11f + Vector3.up * 1.5f);
                Place(want, subj.pos + f * 1f, 45f, dt, 0.15f);
                break;
            }
            case "rooftop_watch":
                Place(anchor, subj.pos, 20f, dt, 0.25f);
                break;
            case "two_shot":
            {
                if (subj2 == null || subj2.root == null || subj.root == null) { Place(curPos, curLook, 50f, dt); break; }
                Vector3 mid = (subj.pos + subj2.pos) * 0.5f;
                Vector3 ab = subj2.pos - subj.pos; ab.y = 0;
                Vector3 perp = Vector3.Cross(Vector3.up, ab.sqrMagnitude > 0.01f ? ab.normalized : Vector3.forward);
                float d = ab.magnitude * 0.6f + 4f;
                Place(Clear(mid, mid + perp * d + Vector3.up * 3f), mid, 50f, dt, 0.5f);
                break;
            }
            case "incident_orbit":
            {
                float r = Mathf.Max(14f, site.ext * 4f);
                Vector3 pos = site.c + Flat(a0 + t * 11f) * r + Vector3.up * 7f;
                Place(pos, site.c + Vector3.up * 1f, 45f, dt, 0.1f);
                break;
            }
            case "incident_lowdolly":
            {
                Vector3 side = Vector3.Cross(Vector3.up, dirA);
                float r = site.ext * 3f + 5f;
                Vector3 pos = site.c + dirA * r + side * Mathf.Lerp(-7f, 7f, u);
                pos.y = StreetY(pos.x, pos.z) + 0.6f;
                Vector3 look = site.c + Vector3.up * 0.8f;
                if (subj != null && subj.root != null && (subj.pos - site.c).magnitude < 120f)
                    look = Vector3.Lerp(look, subj.pos, Ease(u * 1.5f - 0.5f));
                Place(pos, look, 40f, dt, 0.25f);
                break;
            }
            case "dolly_zoom":
            {
                float f = Mathf.Lerp(65f, 18f, Ease(u));
                float d = 10f * Mathf.Tan(32.5f * Mathf.Deg2Rad) / Mathf.Tan(f * 0.5f * Mathf.Deg2Rad);
                Vector3 pos = site.c + dirA * d + Vector3.up * (2f + d * 0.12f);
                Place(pos, site.c + Vector3.up * 0.8f, f, dt);
                break;
            }
            case "spiral_descent":
            {
                float e = Ease(u);
                Vector3 pos = site.c + Flat(a0 + t * 28f) * Mathf.Lerp(45f, 12f, e) + Vector3.up * Mathf.Lerp(80f, 9f, e);
                Place(pos, site.c + Vector3.up * 1f, 50f, dt, 0.05f);
                break;
            }
            case "fire_closeup":
            {
                float r = site.ext * 1.6f + 3f;
                Vector3 pos = site.c + dirA * Mathf.Lerp(r + 3f, r, Ease(u));
                pos.y = StreetY(pos.x, pos.z) + 0.5f;
                Vector3 look = site.c + Vector3.up * Mathf.Lerp(0.5f, 6f, Ease(u));     // tilt up through the smoke
                Place(pos, look, 55f, dt, 0.3f);
                break;
            }
            case "drone_pov_incident":
            {
                if (subj == null || subj.root == null) subj = NearestTo(site.c);
                if (subj == null) break;
                Vector3 pos = subj.pos + Vector3.down * 0.6f;
                Place(pos, site.c, Mathf.Lerp(45f, 18f, Ease(u)), dt, 0.15f);
                break;
            }
            case "people_topdown":
            {
                Vector3 pos = site.c + Vector3.up * Mathf.Lerp(30f, 9f, Ease(u));
                Place(pos, site.c, 45f, dt, 0f, 0f, Flat(a0 + t * 12f));
                break;
            }
            case "follow_top":
            {
                Vector3 f = Heading(subj);
                Vector3 pos = subj.pos + Vector3.up * 28f - f * 6f;
                Place(pos, subj.pos + f * 2f, 50f, dt, 0.35f, 0f, f);
                break;
            }
            case "drone_cam":
            {
                // the drone's photo camera: under the body, tilted forward and down
                Vector3 f = Heading(subj);
                Vector3 pos = subj.pos + Vector3.down * 0.5f + f * 0.3f;
                Place(pos, pos + f * 1f + Vector3.down * 3.2f, 62f, dt, 0.1f, Bank(subj, dt, 0.6f));
                break;
            }
            case "area_top":
            {
                Vector3 c = anchor;
                float ext = Mathf.Max(areaMax.x - areaMin.x, areaMax.z - areaMin.z);
                float y = Mathf.Max(GroundY(c.x, c.z), 0f) + ext * 0.9f + 25f;
                Vector3 pos = c + Vector3.up * y + Flat(a0 + t * 3f) * ext * 0.35f;
                Place(pos, c, 55f, dt, 0.4f);
                break;
            }
            case "establishing":
            {
                Vector3 c = Centroid();
                Vector3 pos = c + Flat(a0 + t * 4f) * 260f;
                pos.y = c.y + 110f;
                Place(pos, c, 48f, dt, 0.5f);
                break;
            }
        }
    }
}
