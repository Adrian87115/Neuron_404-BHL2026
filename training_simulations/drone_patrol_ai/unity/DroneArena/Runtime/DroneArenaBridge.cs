// Drone Arena: a procedural obstacle map + the Python training bridge, in one component.
//
// Python (arena/run.py, flybrain/unity_bridge.py) listens on a TCP port; this component
// connects, builds the map Python sends (flat textured ground, blocks, towers, launch pad),
// spawns the drones and then answers step requests: it sweeps each drone to its new pose,
// stops it at the first collision, measures height above ground and renders each drone's
// downward camera (greyscale). Dynamics, rewards and the pilots all live in Python.
//
// Wire protocol v2 (little-endian, uint32 length + 1 type byte + payload):
//   Python -> Unity : 'C' JSON config (+ "arena" map) | 'E' JSON environment | 'S' step | 'Q' quit
//   Unity -> Python : 'I' JSON info | 'K' JSON ack | 'O' observations | 'X' error text
// See flybrain/unity_bridge.py for the exact layout. No ML-Agents needed.
//
// Command line (standalone build): -bridgePort 5150 -bridgeQuitOnDisconnect

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Net.Sockets;
using System.Text;
using UnityEngine;
using Debug = UnityEngine.Debug;

public class DroneArenaBridge : MonoBehaviour
{
    const int ProtocolVersion = 2;
    const int MOVE = 0, PLACE_AGL = 1, PLACE = 2, HOLD = 3;

    [Header("Connection")]
    public int port = 5150;
    public string host = "127.0.0.1";
    [Tooltip("Max milliseconds per rendered frame spent answering Python (higher = faster training, choppier view)")]
    public float frameBudgetMs = 60f;

    [Header("Materials (created by the Drone Arena menu; fallbacks are made at runtime)")]
    public Material groundMaterial;
    public Material buildingMaterial;
    public Material droneMaterial;

    [Header("View")]
    public bool showCameraPreview = true;
    public int followDrone = 0;

    // ------------------------------------------------------------------ JSON types
    [Serializable] class ArenaCfg
    {
        public string name = "DroneArena";
        public float[] bounds;      // x0, x1, z0, z1
        public float ground_y;
        public float[] boxes;       // flat: x, z, size_x, size_z, height
        public float[] spawn_slots; // flat: x, z
        public int texture_seed = 1;
    }

    [Serializable] class Cfg
    {
        public int protocol;
        public int n_agents = 8;
        public int width = 128;
        public int height = 96;
        public float fov_v_deg = 55.4f;
        public float collision_radius = 0.4f;
        public float dt = 0.05f;
        public bool capture;
        public int cameras = 1;              // 2 = bottom + front camera (stacked in one image)
        public float front_pitch_deg = 15f;  // front camera tilt below the horizon
        public ArenaCfg arena;
    }

    [Serializable] class EnvMsg
    {
        public float keep_clear = 15f;
        public bool set_obstacles;
        public float[] obstacles;   // flat: x, z, height, radius
        public float sun_intensity = -1f;
    }

    // ------------------------------------------------------------------ state
    TcpClient client;
    NetworkStream stream;
    bool quitOnDisconnect;
    float nextConnectTime;
    string status = "starting";

    Cfg cfg;
    ArenaCfg arena;
    Transform arenaRoot, obstacleRoot, droneRoot;
    readonly List<GameObject> obstacles = new List<GameObject>();
    Transform[] drones = new Transform[0];
    Camera[] cams = new Camera[0];        // bottom (downward) cameras
    Camera[] frontCams = new Camera[0];   // front cameras (when cameras = 2)
    int nCams = 1;
    int previewCam = 0;                   // 0 bottom, 1 front (key C)
    Vector3[] pos = new Vector3[0];
    float[] yaw = new float[0];
    RenderTexture rt;
    Texture2D readTex, previewTex;
    byte[] images = new byte[0];
    float topY = 50f;
    long steps;
    float stepsPerSecond;
    long stepsAtLastRate;
    float lastRateTime;
    Camera viewCam;
    readonly byte[] header = new byte[4];
    SimulationMode savedSimulationMode;
    bool savedAutoSync;

    // ------------------------------------------------------------------ lifecycle
    void Awake()
    {
        Application.runInBackground = true;
        QualitySettings.vSyncCount = 0;
        Application.targetFrameRate = -1;
        savedSimulationMode = Physics.simulationMode;     // restored in OnDestroy (project setting)
        savedAutoSync = Physics.autoSyncTransforms;
        Physics.simulationMode = SimulationMode.Script;   // only queries: no simulation needed
        Physics.autoSyncTransforms = false;

        string[] args = Environment.GetCommandLineArgs();
        for (int i = 0; i < args.Length; i++)
        {
            if (args[i] == "-bridgePort" && i + 1 < args.Length) int.TryParse(args[i + 1], out port);
            if (args[i] == "-bridgeQuitOnDisconnect") quitOnDisconnect = true;
        }
        EnsureMaterials();
        viewCam = Camera.main;
        if (viewCam == null)
        {
            var go = new GameObject("View Camera");
            viewCam = go.AddComponent<Camera>();
            go.tag = "MainCamera";
        }
        viewCam.farClipPlane = 2000f;
        viewCam.clearFlags = CameraClearFlags.SolidColor;
        viewCam.backgroundColor = new Color(0.62f, 0.72f, 0.82f);

        // a preview map so the scene is not empty before Python connects
        BuildArena(DefaultArena());
        BuildDrones(1, 128, 96, 55.4f, 2, 15f);
        status = $"waiting for Python on {host}:{port}  (run: python -m arena.run)";
        Debug.Log("[DroneArena] " + status);
    }

    void OnDestroy()
    {
        Disconnect(false);
        if (rt != null) rt.Release();
        Physics.simulationMode = savedSimulationMode;
        Physics.autoSyncTransforms = savedAutoSync;
    }

    void Update()
    {
        if (client == null)
        {
            if (Time.unscaledTime >= nextConnectTime) TryConnect();
        }
        else
        {
            ServeMessages();
        }
        UpdateView();
        if (Time.unscaledTime - lastRateTime > 1f)
        {
            stepsPerSecond = (steps - stepsAtLastRate) / (Time.unscaledTime - lastRateTime);
            stepsAtLastRate = steps;
            lastRateTime = Time.unscaledTime;
        }
    }

    // ------------------------------------------------------------------ networking
    void TryConnect()
    {
        nextConnectTime = Time.unscaledTime + 1f;
        try
        {
            var c = new TcpClient();
            var ar = c.BeginConnect(host, port, null, null);
            if (!ar.AsyncWaitHandle.WaitOne(200) || !c.Connected)
            {
                c.Close();
                return;
            }
            c.EndConnect(ar);
            c.NoDelay = true;
            c.ReceiveTimeout = 600000;
            c.SendTimeout = 600000;
            client = c;
            stream = c.GetStream();
            status = "connected to Python";
            Debug.Log("[DroneArena] connected to Python on port " + port);
        }
        catch (Exception)
        {
            // Python not listening yet: retry next second
        }
    }

    void Disconnect(bool fromRemote)
    {
        if (client != null)
        {
            try { client.Close(); } catch (Exception) { }
        }
        client = null;
        stream = null;
        if (fromRemote)
        {
            status = $"Python disconnected - waiting for Python on {host}:{port}";
            Debug.Log("[DroneArena] " + status);
            if (quitOnDisconnect)
            {
                Application.Quit();
#if UNITY_EDITOR
                UnityEditor.EditorApplication.isPlaying = false;
#endif
            }
        }
    }

    void ServeMessages()
    {
        var sw = Stopwatch.StartNew();
        try
        {
            while (client != null && sw.Elapsed.TotalMilliseconds < frameBudgetMs)
            {
                if (!client.Client.Poll(2000, SelectMode.SelectRead)) continue;   // 2 ms
                if (client.Available == 0) { Disconnect(true); return; }        // closed
                ReadExact(header, 4);
                int length = BitConverter.ToInt32(header, 0);
                var payload = new byte[length];
                ReadExact(payload, length);
                char kind = (char)payload[0];
                try
                {
                    switch (kind)
                    {
                        case 'C': Send('I', Encoding.UTF8.GetBytes(OnConfig(Utf8(payload)))); break;
                        case 'E': Send('K', Encoding.UTF8.GetBytes(OnEnvironment(Utf8(payload)))); break;
                        case 'S': Send('O', OnStep(payload)); break;
                        case 'Q': Disconnect(true); return;
                        default: throw new Exception("unknown message type " + kind);
                    }
                }
                catch (Exception e)
                {
                    Debug.LogException(e);
                    Send('X', Encoding.UTF8.GetBytes(e.GetType().Name + ": " + e.Message));
                }
            }
        }
        catch (Exception e)
        {
            Debug.LogWarning("[DroneArena] connection lost: " + e.Message);
            Disconnect(true);
        }
    }

    static string Utf8(byte[] payload) => Encoding.UTF8.GetString(payload, 1, payload.Length - 1);

    void ReadExact(byte[] buf, int n)
    {
        int got = 0;
        while (got < n)
        {
            int k = stream.Read(buf, got, n - got);
            if (k <= 0) throw new Exception("Python closed the connection");
            got += k;
        }
    }

    void Send(char kind, byte[] body)
    {
        var msg = new byte[5 + body.Length];
        BitConverter.GetBytes(body.Length + 1).CopyTo(msg, 0);
        msg[4] = (byte)kind;
        Buffer.BlockCopy(body, 0, msg, 5, body.Length);
        stream.Write(msg, 0, msg.Length);
    }

    // ------------------------------------------------------------------ handlers
    string OnConfig(string json)
    {
        cfg = new Cfg();
        JsonUtility.FromJsonOverwrite(json, cfg);
        if (cfg.protocol != ProtocolVersion)
            throw new Exception($"protocol mismatch: Python {cfg.protocol}, Unity {ProtocolVersion}");
        BuildArena(cfg.arena != null && cfg.arena.bounds != null && cfg.arena.bounds.Length == 4 ? cfg.arena : DefaultArena());
        BuildDrones(cfg.n_agents, cfg.width, cfg.height, cfg.fov_v_deg, Mathf.Clamp(cfg.cameras, 1, 2),
                    cfg.front_pitch_deg);
        status = $"connected: {arena.name}, {cfg.n_agents} drones";
        Debug.Log($"[DroneArena] built {arena.name}: {arena.boxes.Length / 5} boxes, {cfg.n_agents} drones");

        var sb = new StringBuilder();
        sb.Append("{\"protocol\":").Append(ProtocolVersion);
        sb.Append(",\"unity_version\":\"").Append(Application.unityVersion).Append('"');
        sb.Append(",\"scene\":\"").Append(arena.name).Append('"');
        sb.Append(",\"bounds\":[").Append(F(arena.bounds[0])).Append(',').Append(F(arena.bounds[1])).Append(',')
          .Append(F(arena.bounds[2])).Append(',').Append(F(arena.bounds[3])).Append(',')
          .Append(F(arena.ground_y - 1f)).Append(',').Append(F(topY)).Append(']');
        sb.Append(",\"n_agents\":").Append(cfg.n_agents);
        sb.Append(",\"width\":").Append(cfg.width).Append(",\"height\":").Append(cfg.height);
        sb.Append(",\"n_targets\":0");
        sb.Append(",\"cameras\":").Append(nCams);
        sb.Append(",\"spawn_ground_y\":").Append(F(arena.ground_y));
        sb.Append(",\"spawn_slots\":[");
        float[] s = arena.spawn_slots ?? new float[0];
        for (int i = 0; i < s.Length; i++) { if (i > 0) sb.Append(','); sb.Append(F(s[i])); }
        sb.Append("]}");
        return sb.ToString();
    }

    string OnEnvironment(string json)
    {
        var msg = new EnvMsg();
        JsonUtility.FromJsonOverwrite(json, msg);
        // msg.sun_intensity is ignored: unlit arena, Python randomises image gain itself
        if (msg.set_obstacles)
        {
            foreach (var o in obstacles) { o.SetActive(false); Destroy(o); }
            obstacles.Clear();
            float[] ob = msg.obstacles ?? new float[0];
            Vector2 pad = PadCentre();
            for (int i = 0; i + 3 < ob.Length; i += 4)
            {
                float x = ob[i], z = ob[i + 1], h = ob[i + 2], r = ob[i + 3];
                if (Vector2.Distance(new Vector2(x, z), pad) < msg.keep_clear) continue;
                var pole = GameObject.CreatePrimitive(PrimitiveType.Cylinder);
                pole.name = "Pole";
                pole.transform.SetParent(obstacleRoot, false);
                pole.transform.localScale = new Vector3(2 * r, h / 2, 2 * r);
                pole.transform.position = new Vector3(x, arena.ground_y + h / 2, z);
                pole.GetComponent<Renderer>().sharedMaterial = TexturedMaterial(buildingMaterial, PoleTexture());
                obstacles.Add(pole);
            }
            Physics.SyncTransforms();
        }
        return "{\"obstacles\":" + obstacles.Count + "}";
    }

    byte[] OnStep(byte[] p)
    {
        if (cfg == null) throw new Exception("step before config");
        int n = BitConverter.ToInt32(p, 1);
        if (n != drones.Length) throw new Exception($"step for {n} agents, configured {drones.Length}");
        float r = cfg.collision_radius;
        var collided = new int[n];
        for (int i = 0; i < n; i++)
        {
            int o = 5 + i * 20;
            int mode = BitConverter.ToInt32(p, o);
            var target = new Vector3(BitConverter.ToSingle(p, o + 4), BitConverter.ToSingle(p, o + 8),
                                     BitConverter.ToSingle(p, o + 12));
            float yawDeg = BitConverter.ToSingle(p, o + 16);
            switch (mode)
            {
                case MOVE:
                    pos[i] = Sweep(pos[i], target, r, out bool hit);
                    collided[i] = hit ? 1 : 0;
                    break;
                case PLACE_AGL:
                    pos[i] = new Vector3(target.x, SurfaceY(target.x, target.z) + target.y, target.z);
                    break;
                case PLACE:
                    pos[i] = target;
                    break;
                case HOLD:
                    break;
                default:
                    throw new Exception("bad mode " + mode);
            }
            if (mode != HOLD) yaw[i] = yawDeg;
            drones[i].SetPositionAndRotation(pos[i], Quaternion.Euler(0f, yaw[i], 0f));
        }

        // render every drone camera and read it back as greyscale (row 0 = image top = nose)
        int w = cfg.width, h = cfg.height;
        var prev = RenderTexture.active;
        // per drone: bottom image rows 0..h-1, front image rows h..2h-1 (one (cams*h) x w image)
        for (int i = 0; i < n; i++)
        {
            for (int ci = 0; ci < nCams; ci++)
            {
                Camera cam = ci == 0 ? cams[i] : frontCams[i];
                cam.targetTexture = rt;
                cam.Render();
                RenderTexture.active = rt;
                readTex.ReadPixels(new Rect(0, 0, w, h), 0, 0, false);
                Color32[] px = readTex.GetPixels32();
                int baseIdx = (i * nCams + ci) * w * h;
                for (int y = 0; y < h; y++)
                {
                    int src = (h - 1 - y) * w, dst = baseIdx + y * w;
                    for (int x = 0; x < w; x++)
                    {
                        Color32 c = px[src + x];
                        images[dst + x] = (byte)((77 * c.r + 150 * c.g + 29 * c.b) >> 8);
                    }
                }
                if (i == Mathf.Clamp(followDrone, 0, n - 1) && ci == previewCam % nCams && showCameraPreview
                    && steps % 4 == 0)
                {
                    previewTex.SetPixels32(px);
                    previewTex.Apply(false);
                }
            }
        }
        RenderTexture.active = prev;
        steps++;

        // reply: n, image height (cams * h), w, n x state, images, 0 finds
        int imgBytes = n * nCams * w * h;
        var reply = new byte[12 + n * 24 + imgBytes + 4];
        BitConverter.GetBytes(n).CopyTo(reply, 0);
        BitConverter.GetBytes(nCams * h).CopyTo(reply, 4);
        BitConverter.GetBytes(w).CopyTo(reply, 8);
        for (int i = 0; i < n; i++)
        {
            int o = 12 + i * 24;
            BitConverter.GetBytes(pos[i].x).CopyTo(reply, o);
            BitConverter.GetBytes(pos[i].y).CopyTo(reply, o + 4);
            BitConverter.GetBytes(pos[i].z).CopyTo(reply, o + 8);
            BitConverter.GetBytes(pos[i].y - SurfaceBelow(pos[i])).CopyTo(reply, o + 12);
            BitConverter.GetBytes(collided[i]).CopyTo(reply, o + 16);
            BitConverter.GetBytes(0).CopyTo(reply, o + 20);
        }
        Buffer.BlockCopy(images, 0, reply, 12 + n * 24, imgBytes);
        BitConverter.GetBytes(0).CopyTo(reply, 12 + n * 24 + imgBytes);
        return reply;
    }

    // ------------------------------------------------------------------ physics queries
    Vector3 Sweep(Vector3 from, Vector3 to, float r, out bool hit)
    {
        hit = false;
        if (Physics.CheckSphere(from, r, ~0, QueryTriggerInteraction.Ignore)) { hit = true; return from; }
        Vector3 d = to - from;
        float dist = d.magnitude;
        if (dist < 1e-5f) return to;
        if (Physics.SphereCast(from, r, d / dist, out RaycastHit info, dist, ~0, QueryTriggerInteraction.Ignore))
        {
            hit = true;
            return from + d / dist * Mathf.Max(0f, info.distance - 0.01f);
        }
        return to;
    }

    float SurfaceY(float x, float z)
    {
        if (Physics.Raycast(new Vector3(x, topY + 100f, z), Vector3.down, out RaycastHit hit, topY + 200f,
                            ~0, QueryTriggerInteraction.Ignore))
            return hit.point.y;
        return arena.ground_y;
    }

    float SurfaceBelow(Vector3 p)
    {
        if (Physics.Raycast(p, Vector3.down, out RaycastHit hit, 2000f, ~0, QueryTriggerInteraction.Ignore))
            return hit.point.y;
        return arena.ground_y;
    }

    // ------------------------------------------------------------------ world building
    static ArenaCfg DefaultArena()
    {
        return new ArenaCfg
        {
            name = "DroneArena-preview", bounds = new[] { -100f, 100f, -100f, 100f }, ground_y = 0f,
            boxes = new[] { 20f, 30f, 6f, 6f, 35f, -30f, 10f, 14f, 10f, 6f, 50f, -50f, 5f, 7f, 40f },
            spawn_slots = new[] { -86f, -86f, -83f, -86f, -86f, -83f, -83f, -83f }, texture_seed = 1
        };
    }

    Vector2 PadCentre()
    {
        float[] s = arena.spawn_slots;
        if (s == null || s.Length < 2) return Vector2.zero;
        Vector2 c = Vector2.zero;
        for (int i = 0; i + 1 < s.Length; i += 2) c += new Vector2(s[i], s[i + 1]);
        return c / (s.Length / 2);
    }

    void BuildArena(ArenaCfg a)
    {
        arena = a;
        if (arenaRoot != null) { arenaRoot.gameObject.SetActive(false); Destroy(arenaRoot.gameObject); }
        obstacles.Clear();
        arenaRoot = new GameObject("Arena (" + a.name + ")").transform;
        arenaRoot.SetParent(transform, false);
        obstacleRoot = new GameObject("Obstacles").transform;
        obstacleRoot.SetParent(arenaRoot, false);

        float x0 = a.bounds[0], x1 = a.bounds[1], z0 = a.bounds[2], z1 = a.bounds[3];
        float margin = 150f;   // ground extends past the arena so cameras never see the void
        var ground = GameObject.CreatePrimitive(PrimitiveType.Cube);
        ground.name = "Ground";
        ground.transform.SetParent(arenaRoot, false);
        float sx = x1 - x0 + 2 * margin, sz = z1 - z0 + 2 * margin;
        ground.transform.localScale = new Vector3(sx, 1f, sz);
        ground.transform.position = new Vector3((x0 + x1) / 2, a.ground_y - 0.5f, (z0 + z1) / 2);
        var gm = TexturedMaterial(groundMaterial, NoiseTexture(a.texture_seed, 512, 6f, 0.55f));
        gm.mainTextureScale = new Vector2(sx / 48f, sz / 48f);   // one texture tile = 48 m
        ground.GetComponent<Renderer>().sharedMaterial = gm;

        // launch pad marking (visual only)
        Vector2 pad = PadCentre();
        var padGo = GameObject.CreatePrimitive(PrimitiveType.Cube);
        padGo.name = "Launch Pad";
        DestroyImmediate(padGo.GetComponent<Collider>());
        padGo.transform.SetParent(arenaRoot, false);
        padGo.transform.localScale = new Vector3(13f, 0.02f, 13f);
        padGo.transform.position = new Vector3(pad.x, a.ground_y + 0.01f, pad.y);
        padGo.GetComponent<Renderer>().sharedMaterial = TexturedMaterial(groundMaterial, SolidTexture(235));

        topY = a.ground_y + 12f;
        float[] b = a.boxes ?? new float[0];
        // shades are baked into the textures so the look is the same with or without URP
        Texture2D towerTex = NoiseTexture(a.texture_seed + 100, 256, 3f, 0.22f);
        Texture2D blockTex = NoiseTexture(a.texture_seed + 200, 256, 3f, 0.78f);
        for (int i = 0; i + 4 < b.Length; i += 5)
        {
            float bx = b[i], bz = b[i + 1], bsx = b[i + 2], bsz = b[i + 3], bh = b[i + 4];
            var box = GameObject.CreatePrimitive(PrimitiveType.Cube);
            bool tower = bh > 25f;
            box.name = tower ? "Tower" : "Block";
            box.transform.SetParent(arenaRoot, false);
            box.transform.localScale = new Vector3(bsx, bh, bsz);
            box.transform.position = new Vector3(bx, a.ground_y + bh / 2, bz);
            var m = TexturedMaterial(buildingMaterial, tower ? towerTex : blockTex);
            m.mainTextureScale = new Vector2(Mathf.Max(1f, bsx / 8f), Mathf.Max(1f, bh / 8f));
            box.GetComponent<Renderer>().sharedMaterial = m;
            topY = Mathf.Max(topY, a.ground_y + bh);
        }
        Physics.SyncTransforms();
    }

    void BuildDrones(int n, int w, int h, float fovV, int ncam, float frontPitch)
    {
        nCams = ncam;
        if (droneRoot != null) Destroy(droneRoot.gameObject);
        droneRoot = new GameObject("Drones").transform;
        droneRoot.SetParent(transform, false);
        if (rt == null || rt.width != w || rt.height != h)
        {
            if (rt != null) rt.Release();
            rt = new RenderTexture(w, h, 24, RenderTextureFormat.ARGB32) { name = "DroneCam" };
            rt.Create();
            readTex = new Texture2D(w, h, TextureFormat.RGBA32, false);
            previewTex = new Texture2D(w, h, TextureFormat.RGBA32, false) { filterMode = FilterMode.Point };
        }
        images = new byte[n * nCams * w * h];
        drones = new Transform[n];
        cams = new Camera[n];
        frontCams = new Camera[nCams > 1 ? n : 0];
        pos = new Vector3[n];
        yaw = new float[n];
        float[] s = arena.spawn_slots ?? new float[0];
        for (int i = 0; i < n; i++)
        {
            var d = new GameObject("Drone " + i).transform;
            d.SetParent(droneRoot, false);
            var body = GameObject.CreatePrimitive(PrimitiveType.Cube);   // visual only, no collider:
            DestroyImmediate(body.GetComponent<Collider>());             // drone-drone spacing is checked in Python
            body.transform.SetParent(d, false);
            body.transform.localScale = new Vector3(0.7f, 0.15f, 0.7f);
            body.GetComponent<Renderer>().sharedMaterial = droneMaterial;
            var nose = GameObject.CreatePrimitive(PrimitiveType.Cube);
            DestroyImmediate(nose.GetComponent<Collider>());
            nose.transform.SetParent(d, false);
            nose.transform.localScale = new Vector3(0.15f, 0.15f, 0.5f);
            nose.transform.localPosition = new Vector3(0f, 0f, 0.5f);
            nose.GetComponent<Renderer>().sharedMaterial = droneMaterial;

            // bottom camera: looks down, image top = nose
            cams[i] = MakeCamera(d, "Bottom Camera", Vector3.zero, Quaternion.Euler(90f, 0f, 0f), fovV, w, h);
            // front camera: ahead of the nose, tilted frontPitch degrees below the horizon
            if (nCams > 1)
                frontCams[i] = MakeCamera(d, "Front Camera", new Vector3(0f, 0f, 0.8f),
                                          Quaternion.Euler(frontPitch, 0f, 0f), fovV, w, h);
            drones[i] = d;

            int k = s.Length >= 2 ? (i % (s.Length / 2)) * 2 : -1;
            pos[i] = k >= 0 ? new Vector3(s[k], arena.ground_y + 0.6f, s[k + 1]) : new Vector3(0, 20, 0);
            d.position = pos[i];
        }
    }

    Camera MakeCamera(Transform parent, string name, Vector3 localPos, Quaternion localRot, float fovV, int w, int h)
    {
        var camGo = new GameObject(name);
        camGo.transform.SetParent(parent, false);
        camGo.transform.localPosition = localPos;
        camGo.transform.localRotation = localRot;
        var cam = camGo.AddComponent<Camera>();
        cam.enabled = false;
        cam.fieldOfView = fovV;
        cam.nearClipPlane = 0.3f;
        cam.farClipPlane = 1000f;
        cam.clearFlags = CameraClearFlags.SolidColor;
        cam.backgroundColor = new Color(0.62f, 0.72f, 0.82f);
        cam.targetTexture = rt;
        cam.aspect = (float)w / h;
        return cam;
    }

    // ------------------------------------------------------------------ materials & textures
    static Shader UnlitShader()
    {
        Shader s = null;
        if (UnityEngine.Rendering.GraphicsSettings.currentRenderPipeline != null)
            s = Shader.Find("Universal Render Pipeline/Unlit");
        if (s == null) s = Shader.Find("Unlit/Texture");
        if (s == null) s = Shader.Find("Universal Render Pipeline/Unlit");
        if (s == null) s = Shader.Find("Standard");
        return s;
    }

    void EnsureMaterials()
    {
        if (groundMaterial == null) groundMaterial = new Material(UnlitShader()) { name = "Ground (runtime)" };
        if (buildingMaterial == null) buildingMaterial = new Material(UnlitShader()) { name = "Building (runtime)" };
        if (droneMaterial == null)
        {
            droneMaterial = new Material(UnlitShader()) { name = "Drone (runtime)" };
            droneMaterial.mainTexture = Texture2D.whiteTexture;
            droneMaterial.color = new Color(1f, 0.35f, 0.1f);
        }
    }

    static Material TexturedMaterial(Material baseMat, Texture2D tex)
    {
        var m = new Material(baseMat);
        m.mainTexture = tex;
        m.color = Color.white;
        return m;
    }

    static Texture2D SolidTexture(byte v)
    {
        var t = new Texture2D(4, 4, TextureFormat.RGBA32, false);
        var px = new Color32[16];
        for (int i = 0; i < 16; i++) px[i] = new Color32(v, v, v, 255);
        t.SetPixels32(px);
        t.Apply(false);
        return t;
    }

    Texture2D poleTex;
    Texture2D PoleTexture() => poleTex != null ? poleTex : (poleTex = NoiseTexture(7, 64, 2f, 0.3f));

    // multi-octave value noise + speckles: plenty of texture at 1-10 m scale for optic flow
    static Texture2D NoiseTexture(int seed, int size, float baseFreq, float mean)
    {
        var tex = new Texture2D(size, size, TextureFormat.RGBA32, true) { wrapMode = TextureWrapMode.Repeat };
        var rng = new System.Random(seed);
        float ox = (float)rng.NextDouble() * 1000f, oy = (float)rng.NextDouble() * 1000f;
        var px = new Color32[size * size];
        for (int y = 0; y < size; y++)
        {
            for (int x = 0; x < size; x++)
            {
                float u = (float)x / size, v = (float)y / size, val = 0f, amp = 0.5f, f = baseFreq;
                for (int o = 0; o < 5; o++)
                {
                    // tileable: sample on a torus-like wrap by blending the periodic copies
                    val += amp * TileNoise(u, v, f, ox + o * 31.7f, oy + o * 17.3f);
                    amp *= 0.55f;
                    f *= 2f;
                }
                float g = Mathf.Clamp01(mean + (val - 0.5f) * 1.2f);
                byte b = (byte)(g * 255f);
                px[y * size + x] = new Color32(b, b, b, 255);
            }
        }
        for (int k = 0; k < size * size / 300; k++)   // random dark/bright patches
        {
            int cx = rng.Next(size), cy = rng.Next(size), rad = 1 + rng.Next(4);
            byte b = (byte)(rng.NextDouble() < 0.5 ? 30 : 230);
            for (int dy = -rad; dy <= rad; dy++)
                for (int dx = -rad; dx <= rad; dx++)
                    if (dx * dx + dy * dy <= rad * rad)
                        px[((cy + dy + size) % size) * size + (cx + dx + size) % size] = new Color32(b, b, b, 255);
        }
        tex.SetPixels32(px);
        tex.Apply(true);
        return tex;
    }

    static float TileNoise(float u, float v, float f, float ox, float oy)
    {
        float a = Mathf.PerlinNoise(ox + u * f, oy + v * f);
        float b = Mathf.PerlinNoise(ox + (u - 1f) * f, oy + v * f);
        float c = Mathf.PerlinNoise(ox + u * f, oy + (v - 1f) * f);
        float d = Mathf.PerlinNoise(ox + (u - 1f) * f, oy + (v - 1f) * f);
        return Mathf.Lerp(Mathf.Lerp(a, b, u), Mathf.Lerp(c, d, u), v);
    }

    static string F(float v) => v.ToString("0.###", CultureInfo.InvariantCulture);

    // ------------------------------------------------------------------ viewing
    void UpdateView()
    {
        if (viewCam == null || drones.Length == 0) return;
#if ENABLE_INPUT_SYSTEM
        var kb = UnityEngine.InputSystem.Keyboard.current;
        if (kb != null && kb.tabKey.wasPressedThisFrame) followDrone = (followDrone + 1) % drones.Length;
        if (kb != null && kb.pKey.wasPressedThisFrame) showCameraPreview = !showCameraPreview;
        if (kb != null && kb.cKey.wasPressedThisFrame) previewCam = 1 - previewCam;
#elif ENABLE_LEGACY_INPUT_MANAGER
        if (Input.GetKeyDown(KeyCode.Tab)) followDrone = (followDrone + 1) % drones.Length;
        if (Input.GetKeyDown(KeyCode.P)) showCameraPreview = !showCameraPreview;
        if (Input.GetKeyDown(KeyCode.C)) previewCam = 1 - previewCam;
#endif
        Transform d = drones[Mathf.Clamp(followDrone, 0, drones.Length - 1)];
        Vector3 back = Quaternion.Euler(0f, d.eulerAngles.y, 0f) * Vector3.back;
        Vector3 want = d.position + back * 18f + Vector3.up * 12f;
        viewCam.transform.position = Vector3.Lerp(viewCam.transform.position, want, 0.15f);
        viewCam.transform.LookAt(d.position);
    }

    void OnGUI()
    {
        var style = new GUIStyle(GUI.skin.label) { fontSize = 14 };
        style.normal.textColor = Color.black;
        GUI.Label(new Rect(10, 6, 900, 22), "Drone Arena - " + status, style);
        GUI.Label(new Rect(10, 26, 900, 22),
                  $"steps {steps}   {stepsPerSecond:0} steps/s   following drone {followDrone} (Tab)   preview (P): " +
                  (previewCam % Mathf.Max(nCams, 1) == 0 ? "bottom" : "front") + " camera (C)", style);
        if (showCameraPreview && previewTex != null && client != null)
            GUI.DrawTexture(new Rect(10, 50, previewTex.width * 2, previewTex.height * 2), previewTex);
    }
}
