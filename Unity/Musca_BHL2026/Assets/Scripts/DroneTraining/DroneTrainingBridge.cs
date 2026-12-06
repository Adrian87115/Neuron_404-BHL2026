// Connects this scene to the Python fly-brain trainer (drones/drone_patrol_ai).
//
// Unity is the 3-D world: it renders every training drone's downward camera,
// measures height above whatever is below it (street, roof, car) and stops a
// drone at the first collision. Python owns the flight dynamics, sensor noise,
// routes, rewards and the expert (flybrain/envs.py: UnityPatrolEnv), so no
// ML-Agents package and no Behavior Parameters are needed.
//
// Usage: keep one DroneTrainingBridge in the scene (the "DroneTraining" object),
// start the trainer, e.g.
//     python -m flybrain.train vision --env unity --init checkpoints/vision_synthetic.pt
// and press Play. Python creates the drones it needs. While Python is not
// connected you can fly one drone with the keyboard to check the scene and camera.
//
// Finds: every training drone carries a Searcher, a kinematic Rigidbody and a collider.
// When it enters an EventObject's trigger volume (EventObject.OnTriggerEnter), the Searcher
// fetches the object's hdjpeg; this bridge then renders six HD views around the object
// (every 60 degrees) and sends the hdjpeg plus the six JPEGs to Python with the step reply.
// Physics runs in lockstep with Python (Physics.Simulate once per step) while connected.
//
// Photos (DroNet, AgentBackend/dronet/fleet_runner.py): 'P' + int32 agent + float32 pitch_deg asks for one colour
// photo from that drone's camera (pitch 90 = straight down, less = tilted forward). Reply 'J' + int32 agent +
// int32 len + JSON PhotoMeta + int32 len + JPEG. The meta carries the ground point at the image centre and, as
// ground truth for scoring the vision model only, the search targets inside the picture.
// Protocol: see flybrain/unity_bridge.py (keep PROTOCOL_VERSION in sync).
// Frames: +x = east, +z = north, +y = up; yaw = heading clockwise from north.
// Built player command line: -bridgePort 5150 -bridgeHost 127.0.0.1
//                            -bridgeQuitOnDisconnect -bridgeNoPreview

using System;
using System.Collections.Generic;
using System.IO;
using System.Net.Sockets;
using System.Text;
using UnityEngine;
using UnityEngine.Rendering.Universal;
#if ENABLE_INPUT_SYSTEM
using UnityEngine.InputSystem;
#endif
using Debug = UnityEngine.Debug;
using Stopwatch = System.Diagnostics.Stopwatch;

[DisallowMultipleComponent]
public class DroneTrainingBridge : MonoBehaviour
{
    public const int ProtocolVersion = 2;
    const int ModeMove = 0, ModePlaceAgl = 1, ModePlace = 2, ModeHold = 3;
    const int StateBytes = 24;   // float x, y, z, agl, int collided, int newTargets

    [Header("Connection to Python (flybrain/unity_bridge.py)")]
    public string host = "127.0.0.1";
    public int port = 5150;
    [Tooltip("Longest time per rendered frame spent answering Python (ms). Higher = faster training, less responsive Editor.")]
    public float frameBudgetMs = 50f;
    [Tooltip("Quit (or leave Play mode) when Python disconnects. Set by -bridgeQuitOnDisconnect.")]
    public bool quitOnDisconnect = false;

    [Header("World")]
    [Tooltip("Root of the environment model; looked up by name if empty. Its renderers give the area drones patrol.")]
    public Transform cityRoot;
    public string cityRootName = "narutowicza_textured";
    [Tooltip("Add MeshColliders to environment meshes without colliders (needed for height-above-ground and crash checks).")]
    public bool addMeshColliders = true;
    [Tooltip("Randomised by Python (intensity is a multiple of its value in the scene). Found automatically if empty.")]
    public Light sun;
    [Tooltip("Objects whose names start with one of these are search targets, in addition to every EventObject.")]
    public string[] targetNamePrefixes = { "CarCrash", "Human", "Banana Man", "male", "Emergency" };

    [Header("Drones")]
    [Tooltip("Layer of the drone bodies. Drone cameras and physics queries ignore it. 2 = built-in 'Ignore Raycast'.")]
    public int droneLayer = 2;
    public Color droneColor = new Color(0.95f, 0.35f, 0.1f);
    [Tooltip("Drone body model (propellers named Propeller*, spun by DronePropellers). Empty: Resources/DroneModel/drone, " +
             "else two coloured boxes.")]
    public GameObject droneModel;
    public float droneModelScale = 2f;
    [Tooltip("Render all drone cameras into one texture and read it back once per step (faster). Turn off if images look wrong.")]
    public bool atlasReadback = true;
    [Tooltip("Drone cameras show the other drones, so the brain can learn to keep clear of them.")]
    public bool dronesSeeEachOther = true;

    [Header("Launch pad (every episode starts here, on the ground)")]
    [Tooltip("Where the drones take off. If empty: the object named Spawn Point Name, else the centre of the city. " +
             "The nearest open, flat street area big enough for all drones is used.")]
    public Transform spawnPoint;
    public string spawnPointName = "Searcher";
    [Tooltip("Distance between the drones' start slots (m).")]
    public float spawnSpacing = 3f;

    [Header("Finds (EventObject -> Searcher -> Python)")]
    [Tooltip("Give every name-matched target without an EventObject one (with no hdjpeg), so drones can find it.")]
    public bool addEventObjectsToTargets = true;
    [Tooltip("Smallest distance of the six orbit renders from the object's centre (m).")]
    public float captureMinDistance = 8f;
    [Tooltip("Height angle of the orbit renders above the horizon (deg).")]
    public float captureElevationDeg = 30f;
    public float captureFieldOfView = 50f;
    [Tooltip("Vertical field of view of the drone photos requested by DroNet ('P' messages, deg).")]
    public float photoFieldOfView = 60f;
    [Tooltip("Photo and find renders: URP post-processing (the scene's Global Volume) and SMAA anti-aliasing.")]
    public bool photoPostProcessing = true;
    [Tooltip("Ground truth of a photo lists a search target only if it is at least this big in the picture (px).")]
    public float photoMinTargetPixels = 16f;
    [Tooltip("DroNet photos show the person-only visuals (smoke, fire, debris, detailed textures; see UserViewVisuals), " +
             "so the vision model judges the same scene a person would. Off: the plain world of the brain cameras.")]
    public bool photoSeesUserVisuals = true;
    [Tooltip("Let the six find renders show the person-only visuals (smoke, fire, debris, detailed textures; see UserViewVisuals). " +
             "Off: they show the same plain world as the drone cameras.")]
    public bool captureSeesUserVisuals = false;
    [Tooltip("Seconds the last find's renders stay on screen.")]
    public float showFindSeconds = 8f;

    [Header("Viewing")]
    public bool showCameraPreview = true;
    public bool followWithMainCamera = true;
    public int followAgent = 0;
    [Tooltip("Fly one drone with the keyboard while Python is not connected: W/S forward, A/D sideways, R/F up/down, Q/E yaw.")]
    public bool keyboardWhenIdle = true;

    // ------------------------------------------------------------------ state
    class Drone
    {
        public Transform t;
        public Camera cam;
        public Camera photoCam;                    // colour photo camera on a gimbal (DroNet 'P' requests)
        public int index;
        public bool collided;
        public readonly HashSet<int> seen = new HashSet<int>();
        public readonly HashSet<EventObject> found = new HashSet<EventObject>();
    }

    class Find
    {
        public int agent;
        public string meta;
        public byte[] hdjpeg;
        public List<byte[]> renders;
    }

    [Serializable]
    class FindMeta
    {
        public int agent;
        public long step;
        public string @object;
        public string hdjpeg_name;
        public float[] object_position;
        public float[] drone_position;
        public float[] angles_deg;
        public float[] distances;
        public int width, height;
    }

    [Serializable]
    class PhotoMeta
    {
        public int agent;
        public long step;
        public float[] camera_position;
        public float pitch_deg, yaw_deg, fov_v_deg;
        public int width, height;
        public bool ground_hit;
        public float[] ground_point;               // where the image centre meets the ground (x, y, z)
        public string ground_object;
        public string[] targets_in_view;           // ground truth: search targets inside the picture
        public float[] target_positions;           // x, y, z per target in targets_in_view
        public string[] targets_rejected;          // debugging: targets inside the view that did not count, and why
    }

    [Serializable]
    class Config
    {
        public int protocol = ProtocolVersion;
        public int n_agents = 1;
        public int width = 128;
        public int height = 96;
        public float fov_v_deg = 55.4f;
        public float collision_radius = 0.4f;
        public float dt = 0.05f;                    // physics step per control step (lockstep triggers)
        public bool capture = true;                 // render + send finds
        public int capture_width = 1920;
        public int capture_height = 1080;
        public int jpeg_quality = 92;
    }

    [Serializable]
    class EnvMessage
    {
        public float keep_clear = 15f;
        public float sun_intensity = -1f;
        public float sun_pitch = 50f;
        public float sun_yaw = 0f;
        public bool set_obstacles = false;
        public float[] obstacles = new float[0];   // x, z, height, radius per obstacle
    }

    [Serializable]
    class Info
    {
        public int protocol;
        public string unity_version;
        public string scene;
        public float[] bounds;                      // xmin, xmax, zmin, zmax, ymin, ymax
        public int n_agents, width, height, n_targets;
        public float[] spawn_slots;                 // launch pad: x, z of each start slot on the ground
        public float spawn_ground_y;                // ground height of the launch pad
    }

    [Serializable]
    class Ack { public int obstacles; }

    static readonly Vector4 ActionScale = new Vector4(10f, 6f, 2.5f, 60f * Mathf.Deg2Rad);
    static readonly Vector4 ResponseTau = new Vector4(0.5f, 0.5f, 0.4f, 0.25f);

    TcpClient client, pendingClient;
    IAsyncResult pendingConnect;
    float connectDeadline, nextConnectTime;
    NetworkStream stream;
    BinaryReader reader;
    readonly MemoryStream outBuffer = new MemoryStream(1 << 20);
    BinaryWriter outWriter;

    Config cfg = new Config();
    readonly List<Drone> drones = new List<Drone>();
    RenderTexture atlas;
    Texture2D readTex, previewTex;
    Color32[] previewPixels;
    byte[] gray = new byte[0];
    int atlasCols = 1, atlasRows = 1;
    bool previewDirty;

    Bounds worldBounds;
    readonly List<Vector3> targets = new List<Vector3>();
    readonly List<Transform> targetRoots = new List<Transform>();
    readonly List<Vector2> spawnSlots = new List<Vector2>();   // x, z
    float spawnGroundY;
    Vector2 spawnCentre;
    Transform obstacleRoot;
    readonly List<GameObject> obstacles = new List<GameObject>();
    int queryMask;
    float sunIntensity0 = 1f;
    Quaternion sunRotation0 = Quaternion.identity;

    Vector4 idleVelocity;
    long stepsServed, stepsAtLastRate;
    float rateTime, stepsPerSecond;
    string status = "";

    readonly List<Find> pendingFinds = new List<Find>();
    readonly Dictionary<Texture2D, byte[]> hdjpegCache = new Dictionary<Texture2D, byte[]>();
    Camera captureCam;
    RenderTexture captureRT;
    Texture2D captureTex;
    Find lastFind;
    bool lastFindDirty;
    readonly List<Texture2D> lastFindTextures = new List<Texture2D>();
    string lastFindLabel = "";
    float lastFindTime = -100f;
    SimulationMode simulationMode0;
    bool lockstep;

    // -------------------------------------------------------------- lifecycle
    void Awake()
    {
        ParseCommandLine();
        Application.runInBackground = true;   // keep serving Python when the Editor is not focused
        outWriter = new BinaryWriter(outBuffer);
        queryMask = Physics.DefaultRaycastLayers & ~(1 << droneLayer);
    }

    void Start()
    {
        if (!sun) sun = FindSun();
        if (sun) { sunIntensity0 = sun.intensity; sunRotation0 = sun.transform.rotation; }
        obstacleRoot = new GameObject("Training Obstacles").transform;
        SetUpWorld();
    }

    void Update()
    {
        if (client == null)
        {
            TryConnect();
            if (client == null) { IdleUpdate(); return; }
        }
        ServeRequests();
        if (Time.unscaledTime - rateTime > 1f)
        {
            stepsPerSecond = (stepsServed - stepsAtLastRate) / (Time.unscaledTime - rateTime);
            stepsAtLastRate = stepsServed;
            rateTime = Time.unscaledTime;
        }
        if (client != null && drones.Count > 0)
        {
            Drone f = drones[Mathf.Clamp(followAgent, 0, drones.Count - 1)];
            status = $"Training with Python: {drones.Count} drones, {stepsServed} steps, {stepsPerSecond:0} steps/s" +
                     $" | drone {f.index}: {HeightAboveGround(f.t.position):0.0} m above ground";
        }
    }

    void LateUpdate()
    {
        if (lastFindDirty) ShowFind(lastFind);
        if (previewDirty && previewTex != null)
        {
            previewTex.SetPixels32(previewPixels);
            previewTex.Apply(false);
            previewDirty = false;
        }
        if (!followWithMainCamera || drones.Count == 0) return;
        Camera main = Camera.main;
        if (main == null) return;
        Transform d = drones[Mathf.Clamp(followAgent, 0, drones.Count - 1)].t;
        Vector3 goal = d.position - d.forward * 18f + Vector3.up * 10f;
        float k = 1f - Mathf.Exp(-4f * Time.unscaledDeltaTime);
        main.transform.position = Vector3.Lerp(main.transform.position, goal, k);
        main.transform.rotation = Quaternion.Slerp(main.transform.rotation,
            Quaternion.LookRotation(d.position - main.transform.position, Vector3.up), k);
    }

    void OnGUI()
    {
        GUI.Label(new Rect(10, 6, 900, 22), status);
        if (showCameraPreview && previewTex != null && drones.Count > 0)
        {
            GUI.DrawTexture(new Rect(10, 28, 256, 192), previewTex, ScaleMode.ScaleToFit, false);
            GUI.Label(new Rect(10, 222, 400, 22), $"drone {Mathf.Clamp(followAgent, 0, drones.Count - 1)} camera (what the brain sees)");
        }
        if (lastFindTextures.Count > 0 && Time.unscaledTime - lastFindTime < showFindSeconds)
        {
            float y = Screen.height - 130f, x = 10f;
            GUI.Label(new Rect(x, y - 22f, 900f, 22f), lastFindLabel);
            foreach (Texture2D t in lastFindTextures)
            {
                if (t == null) continue;
                float wdt = 120f * t.width / Mathf.Max(1, t.height);
                GUI.DrawTexture(new Rect(x, y, wdt, 120f), t, ScaleMode.ScaleToFit, false);
                x += wdt + 4f;
            }
        }
    }

    void OnDestroy()
    {
        CloseSocket();
        EndLockstep();
        if (atlas != null) atlas.Release();
        if (captureRT != null) captureRT.Release();
    }

    // ------------------------------------------------------------- world setup
    void ParseCommandLine()
    {
        string[] args = System.Environment.GetCommandLineArgs();
        for (int i = 0; i < args.Length; i++)
        {
            string a = args[i];
            if (a == "-bridgePort" && i + 1 < args.Length && int.TryParse(args[i + 1], out int p)) port = p;
            else if (a == "-bridgeHost" && i + 1 < args.Length) host = args[i + 1];
            else if (a == "-bridgeQuitOnDisconnect") quitOnDisconnect = true;
            else if (a == "-bridgeNoPreview") showCameraPreview = false;
        }
    }

    static Light FindSun()
    {
        if (RenderSettings.sun != null) return RenderSettings.sun;
        foreach (Light l in FindObjectsByType<Light>(FindObjectsSortMode.None))
            if (l.type == LightType.Directional) return l;
        return null;
    }

    void SetUpWorld()
    {
        if (cityRoot == null && !string.IsNullOrEmpty(cityRootName))
        {
            GameObject go = GameObject.Find(cityRootName);
            if (go != null) cityRoot = go.transform;
        }
        if (cityRoot == null)
            Debug.LogWarning($"[DroneTrainingBridge] '{cityRootName}' not found; using every renderer in the scene as the world.");

        Renderer[] renderers = cityRoot != null ? cityRoot.GetComponentsInChildren<Renderer>()
                                                : FindObjectsByType<Renderer>(FindObjectsSortMode.None);
        bool any = false;
        Bounds b = new Bounds(Vector3.zero, Vector3.zero);
        foreach (Renderer r in renderers)
        {
            if (r.gameObject.layer == droneLayer || r is ParticleSystemRenderer) continue;
            if (!any) { b = r.bounds; any = true; } else b.Encapsulate(r.bounds);
        }
        worldBounds = any ? b : new Bounds(Vector3.zero, new Vector3(200f, 20f, 200f));

        var targetRoots = CollectTargets();
        if (addEventObjectsToTargets)
        {
            int added = 0;
            foreach (Transform t in targetRoots)
                if (t.GetComponentInParent<EventObject>() == null && t.GetComponentInChildren<EventObject>() == null)
                {
                    t.gameObject.AddComponent<EventObject>();   // no hdjpeg: finds still send the renders
                    added++;
                }
            if (added > 0)
                Debug.Log($"[DroneTrainingBridge] added EventObject to {added} targets without one " +
                          "(add EventObject to their prefabs to attach an hdjpeg)");
        }
        if (addMeshColliders)
        {
            int added = 0, skipped = 0;
            MeshFilter[] filters = cityRoot != null ? cityRoot.GetComponentsInChildren<MeshFilter>()
                                                    : FindObjectsByType<MeshFilter>(FindObjectsSortMode.None);
            AddColliders(filters, ref added, ref skipped);
            foreach (Transform t in targetRoots) AddColliders(t.GetComponentsInChildren<MeshFilter>(), ref added, ref skipped);
            if (added > 0 || skipped > 0)
                Debug.Log($"[DroneTrainingBridge] added {added} MeshColliders" + (skipped > 0
                    ? $", skipped {skipped} meshes without Read/Write enabled (enable it in their import settings for builds)" : ""));
        }
        Physics.SyncTransforms();
        TrimBoundsToStreetLevel();
        Vector3 mn = worldBounds.min, mx = worldBounds.max;
        Debug.Log($"[DroneTrainingBridge] world x {mn.x:0}..{mx.x:0}, z {mn.z:0}..{mx.z:0}, y {mn.y:0.0}..{mx.y:0.0}; " +
                  $"{targets.Count} targets; waiting for Python on {host}:{port}");
    }

    void AddColliders(MeshFilter[] filters, ref int added, ref int skipped)
    {
        foreach (MeshFilter mf in filters)
        {
            if (mf == null || mf.sharedMesh == null || mf.gameObject.layer == droneLayer) continue;
            if (mf.GetComponent<Collider>() != null) continue;
            if (!Application.isEditor && !mf.sharedMesh.isReadable) { skipped++; continue; }
            mf.gameObject.AddComponent<MeshCollider>().sharedMesh = mf.sharedMesh;
            added++;
        }
    }

    List<Transform> CollectTargets()
    {
        var candidates = new HashSet<Transform>();
        foreach (EventObject e in FindObjectsByType<EventObject>(FindObjectsSortMode.None)) candidates.Add(e.transform);
        foreach (Transform t in FindObjectsByType<Transform>(FindObjectsSortMode.None))
        {
            if (t.gameObject.layer == droneLayer) continue;
            foreach (string prefix in targetNamePrefixes)
                if (!string.IsNullOrEmpty(prefix) && t.name.StartsWith(prefix, StringComparison.Ordinal)) { candidates.Add(t); break; }
        }
        var roots = new List<Transform>();
        foreach (Transform t in candidates)
        {
            bool nested = false;
            for (Transform p = t.parent; p != null && !nested; p = p.parent) nested = candidates.Contains(p);
            if (!nested) roots.Add(t);
        }
        targets.Clear();
        foreach (Transform t in roots) targets.Add(t.position);
        targetRoots.Clear();
        targetRoots.AddRange(roots);
        return roots;
    }

    // ------------------------------------------------------------- networking
    void TryConnect()
    {
        if (pendingClient == null)
        {
            if (Time.unscaledTime < nextConnectTime) return;
            nextConnectTime = Time.unscaledTime + 1f;
            try
            {
                pendingClient = new TcpClient { NoDelay = true };
                pendingConnect = pendingClient.BeginConnect(host, port, null, null);
                connectDeadline = Time.unscaledTime + 2f;
            }
            catch (Exception) { DropPending(); }
            return;
        }
        if (!pendingConnect.IsCompleted)
        {
            if (Time.unscaledTime > connectDeadline) DropPending();
            return;
        }
        try
        {
            pendingClient.EndConnect(pendingConnect);
            client = pendingClient;
            pendingClient = null;
            pendingConnect = null;
            stream = client.GetStream();
            stream.ReadTimeout = 60000;
            stream.WriteTimeout = 60000;
            reader = new BinaryReader(stream);
            DestroyDrones();
            BeginLockstep();
            QualitySettings.vSyncCount = 0;
            stepsServed = stepsAtLastRate = 0;
            Debug.Log($"[DroneTrainingBridge] connected to Python at {host}:{port}");
        }
        catch (Exception) { DropPending(); }
    }

    void DropPending()
    {
        try { pendingClient?.Close(); } catch (Exception) { }
        pendingClient = null;
        pendingConnect = null;
    }

    void ServeRequests()
    {
        var sw = Stopwatch.StartNew();
        try
        {
            while (client != null)
            {
                double leftMs = frameBudgetMs - sw.Elapsed.TotalMilliseconds;
                if (leftMs <= 0) break;
                if (!client.Client.Poll((int)Math.Min(leftMs * 1000.0, 20000.0), SelectMode.SelectRead)) continue;
                HandleMessage();   // Poll is also true when the peer closed: the read then throws
            }
        }
        catch (Exception e) when (e is IOException || e is SocketException || e is ObjectDisposedException)
        {
            Disconnect(e.Message);
        }
    }

    void HandleMessage()
    {
        uint length = reader.ReadUInt32();
        if (length == 0 || length > 256u * 1024u * 1024u) throw new IOException($"bad message length {length}");
        byte[] payload = reader.ReadBytes((int)length);
        if (payload.Length != length) throw new EndOfStreamException("connection closed mid-message");
        char kind = (char)payload[0];
        if (kind == 'Q') { Disconnect("Python closed the session"); return; }
        try
        {
            switch (kind)
            {
                case 'C': SendJson('I', Configure(Encoding.UTF8.GetString(payload, 1, payload.Length - 1))); break;
                case 'E': SendJson('K', SetEnvironment(Encoding.UTF8.GetString(payload, 1, payload.Length - 1))); break;
                case 'S': Step(payload); break;
                case 'P': Photo(payload); break;
                default: throw new InvalidDataException($"unknown message type '{kind}'");
            }
        }
        catch (Exception e) when (!(e is IOException || e is SocketException || e is ObjectDisposedException))
        {
            Debug.LogException(e);
            BeginMessage('X');
            outWriter.Write(Encoding.UTF8.GetBytes(e.GetType().Name + ": " + e.Message));
            EndMessage();
        }
    }

    void BeginMessage(char kind)
    {
        outBuffer.SetLength(0);
        outWriter.Write(0u);                // length, patched in EndMessage
        outWriter.Write((byte)kind);
    }

    void EndMessage()
    {
        outWriter.Flush();
        int total = (int)outBuffer.Length;
        outBuffer.Position = 0;
        outWriter.Write((uint)(total - 4));
        outWriter.Flush();
        stream.Write(outBuffer.GetBuffer(), 0, total);
        outBuffer.Position = total;
    }

    void SendJson(char kind, string json)
    {
        BeginMessage(kind);
        outWriter.Write(Encoding.UTF8.GetBytes(json));
        EndMessage();
    }

    void Disconnect(string reason)
    {
        Debug.Log($"[DroneTrainingBridge] disconnected: {reason}");
        CloseSocket();
        EndLockstep();
        DestroyDrones();
        ClearObstacles();
        pendingFinds.Clear();
        if (sun) { sun.intensity = sunIntensity0; sun.transform.rotation = sunRotation0; }
        nextConnectTime = Time.unscaledTime + 1f;
        if (quitOnDisconnect)
        {
#if UNITY_EDITOR
            UnityEditor.EditorApplication.isPlaying = false;
#else
            Application.Quit();
#endif
        }
    }

    void CloseSocket()
    {
        try { reader?.Close(); } catch (Exception) { }
        try { client?.Close(); } catch (Exception) { }
        DropPending();
        reader = null;
        stream = null;
        client = null;
    }

    // --------------------------------------------------------------- handlers
    string Configure(string json)
    {
        var c = new Config();
        JsonUtility.FromJsonOverwrite(json, c);
        if (c.protocol != ProtocolVersion)
            throw new InvalidDataException($"Python speaks protocol {c.protocol}, this scene {ProtocolVersion}; update the scripts");
        if (c.n_agents < 1 || c.n_agents > 256) throw new InvalidDataException($"n_agents {c.n_agents} out of range 1..256");
        if (c.width < 8 || c.height < 8 || c.width > 1024 || c.height > 1024) throw new InvalidDataException("bad image size");
        if (c.capture_width < 16 || c.capture_height < 16 || c.capture_width > 8192 || c.capture_height > 8192)
            throw new InvalidDataException("bad capture size");
        if (c.dt <= 0f || c.dt > 1f) throw new InvalidDataException("bad dt");
        cfg = c;
        DestroyDrones();
        CreateRenderTargets(c.n_agents);
        FindSpawnSlots(Mathf.Max(2 * c.n_agents, 9));
        for (int i = 0; i < c.n_agents; i++)
            PutOnPad(CreateDrone(i), i);
        Physics.SyncTransforms();
        var slots = new float[2 * spawnSlots.Count];
        for (int k = 0; k < spawnSlots.Count; k++) { slots[2 * k] = spawnSlots[k].x; slots[2 * k + 1] = spawnSlots[k].y; }
        Vector3 mn = worldBounds.min, mx = worldBounds.max;
        var info = new Info
        {
            protocol = ProtocolVersion,
            unity_version = Application.unityVersion,
            scene = gameObject.scene.name,
            bounds = new[] { mn.x, mx.x, mn.z, mx.z, mn.y, mx.y },
            n_agents = c.n_agents, width = c.width, height = c.height, n_targets = targets.Count,
            spawn_slots = slots, spawn_ground_y = spawnGroundY,
        };
        return JsonUtility.ToJson(info);
    }

    string SetEnvironment(string json)
    {
        var m = new EnvMessage();
        JsonUtility.FromJsonOverwrite(json, m);
        if (sun && m.sun_intensity >= 0f)
        {
            sun.intensity = sunIntensity0 * m.sun_intensity;
            sun.transform.rotation = Quaternion.Euler(m.sun_pitch, m.sun_yaw, 0f);
        }
        if (m.set_obstacles)
        {
            ClearObstacles();
            for (int k = 0; k + 3 < m.obstacles.Length; k += 4)
            {
                float x = m.obstacles[k], z = m.obstacles[k + 1], h = m.obstacles[k + 2], r = m.obstacles[k + 3];
                bool nearDrone = (spawnCentre - new Vector2(x, z)).magnitude < m.keep_clear + r;   // keep the pad free
                foreach (Drone d in drones)
                    nearDrone |= new Vector2(d.t.position.x - x, d.t.position.z - z).magnitude < m.keep_clear + r;
                if (nearDrone) continue;
                float baseY = GroundHeight(x, z);
                GameObject g = GameObject.CreatePrimitive(PrimitiveType.Cylinder);
                g.name = "Obstacle";
                g.transform.SetParent(obstacleRoot, false);
                g.transform.position = new Vector3(x, baseY + h / 2f, z);
                g.transform.localScale = new Vector3(2f * r, h / 2f, 2f * r);
                float shade = UnityEngine.Random.Range(0.25f, 0.75f);
                g.GetComponent<Renderer>().material.color = new Color(shade, shade, shade);
                obstacles.Add(g);
            }
            Physics.SyncTransforms();
        }
        return JsonUtility.ToJson(new Ack { obstacles = obstacles.Count });
    }

    void Step(byte[] payload)
    {
        int n;
        using (var br = new BinaryReader(new MemoryStream(payload, 1, payload.Length - 1)))
        {
            n = br.ReadInt32();
            if (n != drones.Count) throw new InvalidDataException($"step for {n} drones, but {drones.Count} exist (send config first)");
            for (int i = 0; i < n; i++)
            {
                int mode = br.ReadInt32();
                var p = new Vector3(br.ReadSingle(), br.ReadSingle(), br.ReadSingle());
                float yaw = br.ReadSingle();
                drones[i].collided = Apply(drones[i], mode, p, yaw);
            }
        }
        pendingFinds.Clear();
        if (lockstep) Physics.Simulate(cfg.dt);   // trigger callbacks (EventObject.OnTriggerEnter) run here
        int w = cfg.width, h = cfg.height;
        BeginMessage('O');
        outWriter.Write(n); outWriter.Write(h); outWriter.Write(w);
        for (int i = 0; i < n; i++)
        {
            Drone d = drones[i];
            Vector3 p = d.t.position;
            outWriter.Write(p.x); outWriter.Write(p.y); outWriter.Write(p.z);
            outWriter.Write(HeightAboveGround(p));
            outWriter.Write(d.collided ? 1 : 0);
            outWriter.Write(NewTargetsInView(d));
        }
        RenderAll();
        outWriter.Write(gray, 0, n * w * h);
        outWriter.Write(pendingFinds.Count);
        foreach (Find f in pendingFinds)
        {
            byte[] meta = Encoding.UTF8.GetBytes(f.meta);
            outWriter.Write(f.agent);
            outWriter.Write(meta.Length); outWriter.Write(meta);
            outWriter.Write(f.hdjpeg.Length); outWriter.Write(f.hdjpeg);
            outWriter.Write(f.renders.Count);
            foreach (byte[] r in f.renders) { outWriter.Write(r.Length); outWriter.Write(r); }
        }
        pendingFinds.Clear();
        EndMessage();
        stepsServed++;
    }

    // ------------------------------------------------------------ drone logic
    bool Apply(Drone d, int mode, Vector3 target, float yawDeg)
    {
        bool collided = false;
        Quaternion rot = Quaternion.Euler(0f, yawDeg, 0f);
        switch (mode)
        {
            case ModeMove:
            {
                Vector3 p0 = d.t.position, delta = target - p0, end = target;
                float dist = delta.magnitude, r = cfg.collision_radius;
                if (dist > 1e-5f && Physics.SphereCast(p0, r, delta / dist, out RaycastHit hit, dist, queryMask, QueryTriggerInteraction.Ignore))
                {
                    collided = true;
                    end = p0 + delta / dist * Mathf.Max(0f, hit.distance - 0.01f);
                }
                if (!collided && Physics.CheckSphere(end, r, queryMask, QueryTriggerInteraction.Ignore))
                {
                    collided = true;
                    end = p0;
                }
                d.t.SetPositionAndRotation(end, rot);
                break;
            }
            case ModePlaceAgl:
                d.t.SetPositionAndRotation(new Vector3(target.x, SurfaceHeight(target.x, target.z) + target.y, target.z), rot);
                d.seen.Clear();
                d.found.Clear();
                break;
            case ModePlace:
                d.t.SetPositionAndRotation(target, rot);
                d.seen.Clear();
                d.found.Clear();
                break;
            case ModeHold:
                break;
            default:
                throw new InvalidDataException($"bad mode {mode}");
        }
        return collided;
    }

    // ------------------------------------------------------------ launch pad
    void FindSpawnSlots(int k)
    {
        // Start slots on open, flat ground: spawnSlots (x, z), spawnSpacing apart, nearest the spawn point.
        spawnSlots.Clear();
        Transform sp = spawnPoint;
        if (sp == null && !string.IsNullOrEmpty(spawnPointName))
        {
            GameObject go = GameObject.Find(spawnPointName);
            if (go != null && go.layer != droneLayer) sp = go.transform;
        }
        Vector3 mn = worldBounds.min, mx = worldBounds.max;
        Vector2 hint = sp != null ? new Vector2(sp.position.x, sp.position.z) : new Vector2(worldBounds.center.x, worldBounds.center.z);
        float r = cfg != null ? cfg.collision_radius : 0.4f;

        // street level: a low percentile of the surface heights over the city
        var heights = new List<float>();
        for (int a = 0; a < 24; a++)
            for (int b = 0; b < 24; b++)
                heights.Add(SurfaceHeight(Mathf.Lerp(mn.x, mx.x, (a + 0.5f) / 24f), Mathf.Lerp(mn.z, mx.z, (b + 0.5f) / 24f)));
        heights.Sort();
        float street = heights[heights.Count / 10];

        // keep out of the targets' detection columns, so a start is never a find
        var keepOut = new List<Vector3>();   // x, z, radius
        foreach (EventObject e in FindObjectsByType<EventObject>(FindObjectsSortMode.None))
            if (e.DetectionRadius > 0f)
                keepOut.Add(new Vector3(e.transform.position.x, e.transform.position.z, e.DetectionRadius + 1f));

        var centres = new List<Vector2>();
        float inset = Mathf.Min(10f, 0.25f * worldBounds.size.x, 0.25f * worldBounds.size.z);
        for (float x = mn.x + inset; x <= mx.x - inset; x += 4f)
            for (float z = mn.z + inset; z <= mx.z - inset; z += 4f)
                centres.Add(new Vector2(x, z));
        centres.Sort((p, q) => (p - hint).sqrMagnitude.CompareTo((q - hint).sqrMagnitude));
        if (sp != null) centres.Insert(0, hint);

        int m = Mathf.CeilToInt(Mathf.Sqrt(k)) + 2;
        var offsets = new List<Vector2>();
        for (int a = -m; a <= m; a++)
            for (int b = -m; b <= m; b++)
                offsets.Add(new Vector2(a, b) * spawnSpacing);
        offsets.Sort((p, q) =>
        {
            int c = p.sqrMagnitude.CompareTo(q.sqrMagnitude);
            return c != 0 ? c : (p.x != q.x ? p.x.CompareTo(q.x) : p.y.CompareTo(q.y));
        });

        var best = new List<Vector2>();
        float bestY = street;
        Vector2 bestCentre = hint;
        int tried = 0;
        foreach (Vector2 c in centres)
        {
            if (++tried > 600) break;
            float hc = SurfaceHeight(c.x, c.y);
            if (hc > street + 0.5f) continue;                      // a roof, a car, a tree
            bool inColumn = false;
            foreach (Vector3 ko in keepOut)
                inColumn |= (new Vector2(ko.x, ko.y) - c).magnitude < ko.z;
            if (inColumn) continue;
            var slots = new List<Vector2>();
            foreach (Vector2 o in offsets)
            {
                Vector2 s = c + o;
                if (s.x < mn.x + 2f || s.x > mx.x - 2f || s.y < mn.z + 2f || s.y > mx.z - 2f) continue;
                float h = SurfaceHeight(s.x, s.y);                 // the top surface: open sky above
                if (Mathf.Abs(h - hc) > 0.3f) continue;            // same level as the pad centre
                bool blocked = false;
                foreach (Vector3 ko in keepOut)
                    blocked |= (new Vector2(ko.x, ko.y) - s).magnitude < ko.z;
                // nothing within ~1.2 m between 0.4 m and 2.8 m above the ground (cars, poles, walls)
                blocked = blocked || Physics.CheckSphere(new Vector3(s.x, h + 1.6f, s.y), r + 0.8f, queryMask, QueryTriggerInteraction.Ignore);
                if (blocked) continue;
                slots.Add(s);
                if (slots.Count == k) break;
            }
            if (slots.Count > best.Count) { best = slots; bestY = hc; bestCentre = c; }
            if (best.Count == k) break;
        }
        if (best.Count == 0)
        {
            Debug.LogWarning("[DroneTrainingBridge] no open, flat ground found for the launch pad; starting at the spawn point");
            for (int i = 0; i < k; i++) best.Add(hint + offsets[i]);
            bestY = SurfaceHeight(hint.x, hint.y);
        }
        else if (best.Count < k)
            Debug.LogWarning($"[DroneTrainingBridge] launch pad has only {best.Count} of {k} free slots; lower spawnSpacing or move spawnPoint");
        spawnSlots.AddRange(best);
        spawnGroundY = bestY;
        spawnCentre = bestCentre;
        Debug.Log($"[DroneTrainingBridge] launch pad at ({bestCentre.x:0.0}, {bestY:0.00}, {bestCentre.y:0.0}) " +
                  $"with {best.Count} slots, {spawnSpacing:0.#} m apart" + (sp != null ? $", near '{sp.name}'" : ""));
    }

    void PutOnPad(Drone d, int i)
    {
        Vector2 s = spawnSlots[i % spawnSlots.Count];
        float r = cfg != null ? cfg.collision_radius : 0.4f;
        d.t.position = new Vector3(s.x, SurfaceHeight(s.x, s.y) + r + 0.15f, s.y);
        d.t.rotation = Quaternion.identity;
    }

    // City models often stand on a plinth or a lower margin (map2model's print base, the rim around the Łódź
    // model). Patrols over it drop to their height above that low ground and then fly into the plate's edge, so the
    // reported world shrinks, side by side, to where the ground is at street level (the commonest height near the
    // middle). Each side moves inwards in 2 m steps while more than a third of its line is clearly lower.
    void TrimBoundsToStreetLevel()
    {
        Vector3 mn = worldBounds.min, mx = worldBounds.max;
        var mid = new List<float>();
        for (int i = 1; i < 10; i++)
        for (int j = 1; j < 10; j++)
            mid.Add(SurfaceHeight(Mathf.Lerp(mn.x, mx.x, 0.25f + 0.05f * i), Mathf.Lerp(mn.z, mx.z, 0.25f + 0.05f * j)));
        mid.Sort();
        float level = mid[mid.Count / 4];                   // street level: the lower quarter (roofs are higher)
        const float Low = 1.5f, Step = 2f;
        const int Samples = 40;
        bool LowLine(bool alongX, float at, float from, float to)
        {
            int low = 0;
            for (int k = 0; k < Samples; k++)
            {
                float u = Mathf.Lerp(from, to, (k + 0.5f) / Samples);
                float h = alongX ? SurfaceHeight(u, at) : SurfaceHeight(at, u);
                if (h < level - Low) low++;
            }
            return low * 3 > Samples;
        }
        float x0 = mn.x, x1 = mx.x, z0 = mn.z, z1 = mx.z;
        float maxX = 0.25f * (x1 - x0), maxZ = 0.25f * (z1 - z0);
        while (x0 - mn.x < maxX && LowLine(false, x0, z0, z1)) x0 += Step;
        while (mx.x - x1 < maxX && LowLine(false, x1, z0, z1)) x1 -= Step;
        while (z0 - mn.z < maxZ && LowLine(true, z0, x0, x1)) z0 += Step;
        while (mx.z - z1 < maxZ && LowLine(true, z1, x0, x1)) z1 -= Step;
        if (x0 == mn.x && x1 == mx.x && z0 == mn.z && z1 == mx.z) return;
        worldBounds.SetMinMax(new Vector3(x0, mn.y, z0), new Vector3(x1, mx.y, z1));
        Debug.Log($"[DroneTrainingBridge] street level y {level:0.0}: world trimmed by x {x0 - mn.x:0}/{mx.x - x1:0} m, " +
                  $"z {z0 - mn.z:0}/{mx.z - z1:0} m (low ground around the city)");
    }

    float SurfaceHeight(float x, float z)
    {
        var from = new Vector3(x, worldBounds.max.y + 200f, z);
        return Physics.Raycast(from, Vector3.down, out RaycastHit hit, worldBounds.size.y + 2000f, queryMask, QueryTriggerInteraction.Ignore)
            ? hit.point.y : worldBounds.min.y;
    }

    float GroundHeight(float x, float z)
    {
        // lowest surface under (x, z): obstacles stand on the street, not on roofs
        var from = new Vector3(x, worldBounds.max.y + 200f, z);
        RaycastHit[] hits = Physics.RaycastAll(from, Vector3.down, worldBounds.size.y + 2000f, queryMask, QueryTriggerInteraction.Ignore);
        float y = float.PositiveInfinity;
        foreach (RaycastHit hit in hits) y = Mathf.Min(y, hit.point.y);
        return float.IsInfinity(y) ? worldBounds.min.y : y;
    }

    float HeightAboveGround(Vector3 p)
    {
        return Physics.Raycast(p, Vector3.down, out RaycastHit hit, 5000f, queryMask, QueryTriggerInteraction.Ignore)
            ? hit.distance : p.y - worldBounds.min.y;
    }

    int NewTargetsInView(Drone d)
    {
        int found = 0;
        for (int j = 0; j < targets.Count; j++)
        {
            if (d.seen.Contains(j)) continue;
            Vector3 v = d.cam.WorldToViewportPoint(targets[j]);
            if (v.z > 0f && v.x >= 0f && v.x <= 1f && v.y >= 0f && v.y <= 1f) { d.seen.Add(j); found++; }
        }
        return found;
    }

    // -------------------------------------------------------------- rendering
    void CreateRenderTargets(int n)
    {
        int w = cfg.width, h = cfg.height;
        atlasCols = atlasReadback ? Mathf.CeilToInt(Mathf.Sqrt(n)) : 1;
        atlasRows = atlasReadback ? Mathf.CeilToInt(n / (float)atlasCols) : 1;
        if (atlas != null) { atlas.Release(); Destroy(atlas); }
        atlas = new RenderTexture(atlasCols * w, atlasRows * h, 24, RenderTextureFormat.ARGB32, RenderTextureReadWrite.sRGB)
        {
            antiAliasing = 1,
            name = "DroneCameraAtlas",
        };
        atlas.Create();
        if (readTex != null) Destroy(readTex);
        readTex = new Texture2D(atlas.width, atlas.height, TextureFormat.RGBA32, false);
        if (previewTex != null) Destroy(previewTex);
        previewTex = new Texture2D(w, h, TextureFormat.RGBA32, false) { filterMode = FilterMode.Point };
        previewPixels = new Color32[w * h];
        gray = new byte[n * w * h];
    }

    Drone CreateDrone(int index)
    {
        var root = new GameObject($"TrainingDrone {index}");
        root.layer = droneLayer;
        if (!AddModel(root.transform))
        {
            AddPart(root.transform, PrimitiveType.Cube, Vector3.zero, new Vector3(0.8f, 0.18f, 0.8f), droneColor);
            AddPart(root.transform, PrimitiveType.Cube, new Vector3(0f, 0f, 0.5f), new Vector3(0.2f, 0.12f, 0.35f), Color.white);  // nose
        }

        var camGo = new GameObject("DownCamera");
        camGo.layer = droneLayer;
        camGo.transform.SetParent(root.transform, false);
        camGo.transform.localPosition = new Vector3(0f, -0.15f, 0f);
        camGo.transform.localRotation = Quaternion.Euler(90f, 0f, 0f);   // looks down, image top = nose
        Camera cam = camGo.AddComponent<Camera>();
        cam.enabled = false;                                              // rendered on demand
        cam.fieldOfView = cfg.fov_v_deg;                                  // vertical, = BrainConfig.crop_fov_deg
        cam.nearClipPlane = 0.3f;
        cam.farClipPlane = 3000f;
        // the camera hangs below the body, so it never sees its own drone, only the others
        // (and never the person-only visuals: smoke, fire, debris, detailed ground; see ViewSplit)
        cam.cullingMask = ViewSplit.WithoutUserVisuals(dronesSeeEachOther ? ~0 : ~(1 << droneLayer));
        camGo.AddComponent<ViewSplitCamera>().view = ViewSplitCamera.View.Machine;
        cam.allowMSAA = false;
        cam.allowHDR = false;
        cam.targetTexture = atlas;
        int cell = atlasReadback ? index : 0;
        cam.rect = new Rect((cell % atlasCols) / (float)atlasCols, (cell / atlasCols) / (float)atlasRows,
                            1f / atlasCols, 1f / atlasRows);
        cam.aspect = cfg.width / (float)cfg.height;

        // Photo camera: full colour, HDR, post-processing and anti-aliasing, on a gimbal below the body (pitch set per
        // photo). Rendered on demand into the capture texture, never into the training atlas.
        var photoGo = new GameObject("PhotoCamera");
        photoGo.layer = droneLayer;
        photoGo.transform.SetParent(root.transform, false);
        photoGo.transform.localPosition = new Vector3(0f, -0.3f, 0.2f);
        photoGo.transform.localRotation = Quaternion.Euler(60f, 0f, 0f);
        Camera photoCam = photoGo.AddComponent<Camera>();
        photoCam.enabled = false;
        photoCam.fieldOfView = photoFieldOfView;
        photoCam.nearClipPlane = 0.2f;
        photoCam.farClipPlane = 3000f;
        photoCam.cullingMask = ~(1 << droneLayer);                       // no drone bodies in the photos
        photoGo.AddComponent<ViewSplitCamera>();
        SetUpPhotoCamera(photoCam);

        // Searcher + kinematic body + collider: lets EventObject triggers find this drone.
        // Layer droneLayer keeps the collider out of the bridge's own raycasts and sweeps.
        var body = root.AddComponent<SphereCollider>();
        body.radius = cfg.collision_radius;
        var rb = root.AddComponent<Rigidbody>();
        rb.isKinematic = true;
        rb.useGravity = false;
        Searcher searcher = root.AddComponent<Searcher>();
        searcher.logFetches = false;

        var d = new Drone { t = root.transform, cam = cam, photoCam = photoCam, index = index };
        searcher.OnEventObjectEntered += (eventObj, tex) => OnFound(d, eventObj, tex);
        drones.Add(d);
        return d;
    }

    // The drone model (nose = +z), on the drone layer, without colliders, with lit materials in the model's colours.
    bool AddModel(Transform parent)
    {
        GameObject model = droneModel != null ? droneModel : Resources.Load<GameObject>("DroneModel/drone");
        if (model == null) return false;
        GameObject g = Instantiate(model, parent, false);
        g.name = "Model";
        g.transform.localPosition = Vector3.zero;
        g.transform.localRotation = Quaternion.identity;
        g.transform.localScale = Vector3.one * droneModelScale;
        Shader lit = Shader.Find("Universal Render Pipeline/Lit");
        foreach (Transform t in g.GetComponentsInChildren<Transform>(true)) t.gameObject.layer = droneLayer;
        foreach (Collider c in g.GetComponentsInChildren<Collider>(true)) Destroy(c);
        foreach (Renderer r in g.GetComponentsInChildren<Renderer>(true))
        {
            r.shadowCastingMode = UnityEngine.Rendering.ShadowCastingMode.On;
            if (lit == null) continue;
            Material[] mats = r.sharedMaterials;
            for (int i = 0; i < mats.Length; i++)
            {
                Color col = mats[i] != null && mats[i].HasProperty("_BaseColor") ? mats[i].GetColor("_BaseColor")
                          : mats[i] != null && mats[i].HasProperty("_Color") ? mats[i].GetColor("_Color") : Color.grey;
                mats[i] = new Material(lit) { color = col };
                mats[i].SetFloat("_Smoothness", 0.35f);
            }
            r.sharedMaterials = mats;
        }
        g.AddComponent<DronePropellers>();
        return true;
    }

    void AddPart(Transform parent, PrimitiveType type, Vector3 pos, Vector3 scale, Color color)
    {
        GameObject g = GameObject.CreatePrimitive(type);
        g.layer = droneLayer;
        Collider c = g.GetComponent<Collider>();
        if (c != null) { c.enabled = false; Destroy(c); }
        g.transform.SetParent(parent, false);
        g.transform.localPosition = pos;
        g.transform.localScale = scale;
        g.GetComponent<Renderer>().material.color = color;
    }

    void RenderAll()
    {
        int n = drones.Count, w = cfg.width, h = cfg.height;
        int perPass = atlasCols * atlasRows;
        RenderTexture previous = RenderTexture.active;
        for (int start = 0; start < n; start += perPass)
        {
            int count = Math.Min(perPass, n - start);
            for (int k = 0; k < count; k++)
            {
                Camera cam = drones[start + k].cam;
                cam.targetTexture = atlas;
                cam.Render();
            }
            RenderTexture.active = atlas;
            readTex.ReadPixels(new Rect(0, 0, atlas.width, atlas.height), 0, 0, false);
            RenderTexture.active = previous;
            var px = readTex.GetPixelData<Color32>(0);
            int texW = atlas.width;
            for (int k = 0; k < count; k++)
            {
                int cell = atlasReadback ? start + k : 0;
                int cx = (cell % atlasCols) * w, cy = (cell / atlasCols) * h;
                int dst = (start + k) * w * h;
                bool preview = showCameraPreview && start + k == Mathf.Clamp(followAgent, 0, n - 1);
                for (int row = 0; row < h; row++)          // row 0 = top of the picture
                {
                    int src = (cy + h - 1 - row) * texW + cx;   // texture rows run bottom-up
                    int o = dst + row * w;
                    for (int col = 0; col < w; col++)
                    {
                        Color32 c = px[src + col];
                        byte g = (byte)((77 * c.r + 150 * c.g + 29 * c.b) >> 8);
                        gray[o + col] = g;
                        if (preview) previewPixels[(h - 1 - row) * w + col] = new Color32(g, g, g, 255);
                    }
                }
                if (preview) previewDirty = true;
            }
        }
    }

    void DestroyDrones()
    {
        foreach (Drone d in drones)
        {
            if (d.t == null) continue;
            d.t.gameObject.SetActive(false);   // out of the physics scene now (no stray triggers); Destroy at frame end
            Destroy(d.t.gameObject);
        }
        drones.Clear();
    }

    void ClearObstacles()
    {
        foreach (GameObject g in obstacles)
        {
            if (g == null) continue;
            g.SetActive(false);        // leaves the physics scene now; Destroy happens at frame end
            Destroy(g);
        }
        obstacles.Clear();
    }

    // ------------------------------------------------------------------- finds
    void BeginLockstep()
    {
        if (lockstep) return;
        simulationMode0 = Physics.simulationMode;
        Physics.simulationMode = SimulationMode.Script;   // physics advances once per Python step
        lockstep = true;
    }

    void EndLockstep()
    {
        if (!lockstep) return;
        Physics.simulationMode = simulationMode0;
        lockstep = false;
    }

    void OnFound(Drone d, EventObject eventObj, Texture2D tex)
    {
        if (eventObj == null || !drones.Contains(d) || !d.found.Add(eventObj)) return;   // once per episode
        bool connected = client != null;
        if (connected && !cfg.capture) return;
        Find f = Capture(d, eventObj, tex);
        if (connected) pendingFinds.Add(f);
        else Debug.Log($"[DroneTrainingBridge] drone {d.index} found {eventObj.name} " +
                       $"(hdjpeg {(tex != null ? tex.name : "none")}, {f.renders.Count} renders; sent to Python when connected)");
        if (showCameraPreview && (!connected || d.index == Mathf.Clamp(followAgent, 0, drones.Count - 1) || lastFind == null))
        {
            lastFind = f;
            lastFindDirty = true;
        }
    }

    Find Capture(Drone d, EventObject eventObj, Texture2D tex)
    {
        Bounds b = ObjectBounds(eventObj);
        Vector3 c = b.center;
        float radius = Mathf.Max(captureMinDistance, b.extents.magnitude * 2.5f);
        float e = captureElevationDeg * Mathf.Deg2Rad;
        EnsureCaptureCamera();

        var renders = new List<byte[]>();
        var angles = new float[6];
        var distances = new float[6];
        for (int k = 0; k < 6; k++)
        {
            float a = k * 60f;                       // bearing of the camera from the object, clockwise from north
            float ar = a * Mathf.Deg2Rad;
            var dir = new Vector3(Mathf.Sin(ar) * Mathf.Cos(e), Mathf.Sin(e), Mathf.Cos(ar) * Mathf.Cos(e));
            float dist = radius;
            if (Physics.Raycast(c, dir, out RaycastHit hit, radius, queryMask, QueryTriggerInteraction.Ignore))
                dist = Mathf.Max(1.5f, hit.distance - 0.5f);    // move in front of walls in the way
            Vector3 pos = c + dir * dist;
            captureCam.transform.SetPositionAndRotation(pos, Quaternion.LookRotation(c - pos, Vector3.up));
            renders.Add(RenderJpeg());
            angles[k] = a;
            distances[k] = dist;
        }

        Vector3 op = eventObj.transform.position, dp = d.t.position;
        var meta = new FindMeta
        {
            agent = d.index,
            step = stepsServed,
            @object = eventObj.name,
            hdjpeg_name = tex != null ? tex.name : "",
            object_position = new[] { op.x, op.y, op.z },
            drone_position = new[] { dp.x, dp.y, dp.z },
            angles_deg = angles,
            distances = distances,
            width = cfg.capture_width,
            height = cfg.capture_height,
        };
        return new Find { agent = d.index, meta = JsonUtility.ToJson(meta), hdjpeg = HdJpegBytes(tex), renders = renders };
    }

    // One colour photo from a drone's camera for DroNet's vision model ('P' -> 'J').
    void Photo(byte[] payload)
    {
        int agent;
        float pitch;
        using (var br = new BinaryReader(new MemoryStream(payload, 1, payload.Length - 1)))
        {
            agent = br.ReadInt32();
            pitch = br.ReadSingle();
        }
        if (agent < 0 || agent >= drones.Count) throw new InvalidDataException($"photo from drone {agent}, but {drones.Count} exist");
        Drone d = drones[agent];
        EnsureCaptureCamera();                                     // the capture render texture
        Camera cam = d.photoCam;
        cam.fieldOfView = photoFieldOfView;
        cam.cullingMask = photoSeesUserVisuals ? ~(1 << droneLayer) : ViewSplit.WithoutUserVisuals(~(1 << droneLayer));
        cam.GetComponent<ViewSplitCamera>().view = photoSeesUserVisuals ? ViewSplitCamera.View.Person : ViewSplitCamera.View.Machine;
        cam.transform.localRotation = Quaternion.Euler(Mathf.Clamp(pitch, 5f, 90f), 0f, 0f);   // gimbal
        float yaw = d.t.eulerAngles.y;
        Vector3 pos = cam.transform.position;
        Quaternion rot = cam.transform.rotation;
        byte[] jpg = RenderJpeg(cam);

        var meta = new PhotoMeta
        {
            agent = agent, step = stepsServed, camera_position = new[] { pos.x, pos.y, pos.z },
            pitch_deg = pitch, yaw_deg = yaw, fov_v_deg = photoFieldOfView,
            width = cfg.capture_width, height = cfg.capture_height,
        };
        if (Physics.Raycast(pos, rot * Vector3.forward, out RaycastHit hit, 3000f, queryMask, QueryTriggerInteraction.Ignore))
        {
            meta.ground_hit = true;
            meta.ground_point = new[] { hit.point.x, hit.point.y, hit.point.z };
            meta.ground_object = hit.collider.name;
        }
        Plane[] planes = GeometryUtility.CalculateFrustumPlanes(cam);
        var names = new List<string>();
        var positions = new List<float>();
        var rejected = new List<string>();
        var parts = new List<Renderer>();
        foreach (Transform t in targetRoots)
        {
            if (t == null) continue;
            Vector3 c = t.position;
            // the target's own visible parts: not particles, not the person-only crash dressing (decals, skid marks,
            // debris on the UserViewOnly layer), which would stretch the box far beyond the cars
            parts.Clear();
            foreach (Renderer r in t.GetComponentsInChildren<Renderer>())
                if (r.enabled && !(r is ParticleSystemRenderer) && r.gameObject.layer != ViewSplit.Layer) parts.Add(r);
            if (parts.Count == 0) continue;                                     // invisible markers do not count
            Bounds b = parts[0].bounds;
            foreach (Renderer r in parts) b.Encapsulate(r.bounds);
            if (!GeometryUtility.TestPlanesAABB(planes, b)) continue;
            float px = ScreenSize(cam, b);
            if (px < photoMinTargetPixels) { rejected.Add($"{t.name}: {px:0} px"); continue; }   // too small to recognise
            // visible, not hidden behind a building: a ray from the camera reaches one of its biggest parts first
            parts.Sort((r1, r2) => r2.bounds.size.sqrMagnitude.CompareTo(r1.bounds.size.sqrMagnitude));
            bool seen = false;
            string blocker = null;
            for (int k = 0; k < parts.Count && k < 8 && !seen; k++)
            {
                Bounds pb = parts[k].bounds;
                Vector3 dir = pb.center - pos;
                if (!Physics.Raycast(pos, dir.normalized, out RaycastHit h2, dir.magnitude, queryMask, QueryTriggerInteraction.Ignore)
                    || h2.transform.IsChildOf(t) || b.Contains(h2.point) || (h2.point - pb.center).sqrMagnitude < 0.25f)
                    seen = true;
                else if (blocker == null)
                    blocker = $"{h2.collider.name} at {h2.distance:0.0} of {dir.magnitude:0.0} m";
            }
            if (!seen)
            {
                rejected.Add($"{t.name}: hidden by {blocker}, box {b.size.x:0.0}x{b.size.y:0.0}x{b.size.z:0.0}");
                continue;
            }
            names.Add(t.name);
            positions.Add(c.x); positions.Add(c.y); positions.Add(c.z);
        }
        meta.targets_in_view = names.ToArray();
        meta.target_positions = positions.ToArray();
        meta.targets_rejected = rejected.ToArray();

        byte[] metaBytes = Encoding.UTF8.GetBytes(JsonUtility.ToJson(meta));
        BeginMessage('J');
        outWriter.Write(agent);
        outWriter.Write(metaBytes.Length); outWriter.Write(metaBytes);
        outWriter.Write(jpg.Length); outWriter.Write(jpg);
        EndMessage();
    }

    // Larger side of the box's outline in the capture image (pixels).
    float ScreenSize(Camera cam, Bounds b)
    {
        Vector3 mn = b.min, mx = b.max;
        float x0 = float.MaxValue, y0 = float.MaxValue, x1 = float.MinValue, y1 = float.MinValue;
        for (int k = 0; k < 8; k++)
        {
            var corner = new Vector3((k & 1) == 0 ? mn.x : mx.x, (k & 2) == 0 ? mn.y : mx.y, (k & 4) == 0 ? mn.z : mx.z);
            Vector3 v = cam.WorldToViewportPoint(corner);
            if (v.z <= 0f) continue;
            x0 = Mathf.Min(x0, v.x); x1 = Mathf.Max(x1, v.x); y0 = Mathf.Min(y0, v.y); y1 = Mathf.Max(y1, v.y);
        }
        if (x1 < x0) return 0f;
        x0 = Mathf.Clamp01(x0); x1 = Mathf.Clamp01(x1); y0 = Mathf.Clamp01(y0); y1 = Mathf.Clamp01(y1);
        return Mathf.Max((x1 - x0) * captureRT.width, (y1 - y0) * captureRT.height);
    }

    static Bounds ObjectBounds(EventObject eventObj)
    {
        bool any = false;
        var b = new Bounds(eventObj.transform.position, Vector3.one * 2f);
        foreach (Renderer r in eventObj.GetComponentsInChildren<Renderer>())
        {
            if (r is ParticleSystemRenderer) continue;
            if (!any) { b = r.bounds; any = true; } else b.Encapsulate(r.bounds);
        }
        return b;
    }

    void EnsureCaptureCamera()
    {
        int w = cfg.capture_width, h = cfg.capture_height;
        if (captureCam == null)
        {
            var go = new GameObject("FindCaptureCamera");
            go.layer = droneLayer;
            captureCam = go.AddComponent<Camera>();
            captureCam.enabled = false;
            captureCam.nearClipPlane = 0.1f;
            captureCam.farClipPlane = 3000f;
            SetUpPhotoCamera(captureCam);
        }
        captureCam.fieldOfView = captureFieldOfView;
        captureCam.cullingMask = captureSeesUserVisuals ? ~(1 << droneLayer) : ViewSplit.WithoutUserVisuals(~(1 << droneLayer));
        if (!captureCam.TryGetComponent(out ViewSplitCamera split)) split = captureCam.gameObject.AddComponent<ViewSplitCamera>();
        split.view = captureSeesUserVisuals ? ViewSplitCamera.View.Person : ViewSplitCamera.View.Machine;
        if (captureRT == null || captureRT.width != w || captureRT.height != h)
        {
            if (captureRT != null) { captureRT.Release(); Destroy(captureRT); }
            if (captureTex != null) Destroy(captureTex);
            captureRT = new RenderTexture(w, h, 24, RenderTextureFormat.ARGB32, RenderTextureReadWrite.sRGB) { name = "FindCapture" };
            captureRT.Create();
            captureTex = new Texture2D(w, h, TextureFormat.RGB24, false);
        }
        captureCam.targetTexture = captureRT;
        captureCam.aspect = w / (float)h;
    }

    void SetUpPhotoCamera(Camera c)
    {
        c.allowHDR = true;
        c.allowMSAA = false;
        c.clearFlags = CameraClearFlags.Skybox;
        UniversalAdditionalCameraData data = c.GetUniversalAdditionalCameraData();
        if (data != null)
        {
            data.renderPostProcessing = photoPostProcessing;
            data.antialiasing = AntialiasingMode.SubpixelMorphologicalAntiAliasing;
            data.antialiasingQuality = AntialiasingQuality.High;
            data.renderShadows = true;
            data.requiresDepthTexture = true;
        }
    }

    byte[] RenderJpeg() => RenderJpeg(captureCam);

    byte[] RenderJpeg(Camera cam)
    {
        RenderTexture target = cam.targetTexture;
        cam.targetTexture = captureRT;
        cam.aspect = captureRT.width / (float)captureRT.height;
        cam.Render();
        cam.targetTexture = target;
        RenderTexture previous = RenderTexture.active;
        RenderTexture.active = captureRT;
        captureTex.ReadPixels(new Rect(0, 0, captureRT.width, captureRT.height), 0, 0, false);
        RenderTexture.active = previous;
        return captureTex.EncodeToJPG(Mathf.Clamp(cfg.jpeg_quality, 1, 100));
    }

    // The EventObject's hdjpeg as JPEG bytes: the original file in the Editor if it is a JPEG,
    // otherwise a GPU copy re-encoded at quality 95 (works for any texture, readable or not).
    byte[] HdJpegBytes(Texture2D tex)
    {
        if (tex == null) return new byte[0];
        if (hdjpegCache.TryGetValue(tex, out byte[] cached)) return cached;
        byte[] bytes = null;
#if UNITY_EDITOR
        string path = UnityEditor.AssetDatabase.GetAssetPath(tex);
        string ext = string.IsNullOrEmpty(path) ? "" : Path.GetExtension(path).ToLowerInvariant();
        if ((ext == ".jpg" || ext == ".jpeg") && File.Exists(path)) bytes = File.ReadAllBytes(path);
#endif
        if (bytes == null)
        {
            RenderTexture rt = RenderTexture.GetTemporary(tex.width, tex.height, 0, RenderTextureFormat.ARGB32, RenderTextureReadWrite.sRGB);
            Graphics.Blit(tex, rt);
            RenderTexture previous = RenderTexture.active;
            RenderTexture.active = rt;
            var copy = new Texture2D(tex.width, tex.height, TextureFormat.RGB24, false);
            copy.ReadPixels(new Rect(0, 0, tex.width, tex.height), 0, 0, false);
            RenderTexture.active = previous;
            RenderTexture.ReleaseTemporary(rt);
            bytes = copy.EncodeToJPG(95);
            Destroy(copy);
        }
        hdjpegCache[tex] = bytes;
        return bytes;
    }

    void ShowFind(Find f)
    {
        lastFindDirty = false;
        foreach (Texture2D t in lastFindTextures) if (t != null) Destroy(t);
        lastFindTextures.Clear();
        if (f == null) return;
        var all = new List<byte[]>();
        if (f.hdjpeg.Length > 0) all.Add(f.hdjpeg);
        all.AddRange(f.renders);
        foreach (byte[] jpg in all)
        {
            var t = new Texture2D(2, 2, TextureFormat.RGB24, false);
            if (t.LoadImage(jpg)) lastFindTextures.Add(t); else Destroy(t);
        }
        var meta = new FindMeta();
        JsonUtility.FromJsonOverwrite(f.meta, meta);
        lastFindLabel = $"drone {f.agent} found {meta.@object}: " +
                        (f.hdjpeg.Length > 0 ? $"hdjpeg '{meta.hdjpeg_name}' + " : "no hdjpeg attached, ") +
                        "renders every 60 deg";
        lastFindTime = Time.unscaledTime;
    }

    // ------------------------------------------------------- keyboard (idle)
    void IdleUpdate()
    {
        status = $"Waiting for Python on {host}:{port} (python -m flybrain.train ... --env unity)";
        if (!keyboardWhenIdle) return;
        if (drones.Count == 0)
        {
            cfg = new Config();
            CreateRenderTargets(1);
            FindSpawnSlots(9);
            PutOnPad(CreateDrone(0), 0);
            idleVelocity = Vector4.zero;
        }
        Drone d = drones[0];
        float dt = Mathf.Min(Time.unscaledDeltaTime, 0.1f);
        Vector4 sp = Vector4.Scale(ReadKeyboard(), ActionScale);
        for (int i = 0; i < 4; i++)
            idleVelocity[i] += (sp[i] - idleVelocity[i]) * (1f - Mathf.Exp(-dt / ResponseTau[i]));
        Vector3 v = d.t.forward * idleVelocity.x + d.t.right * idleVelocity.y + Vector3.up * idleVelocity.z;
        float yaw = d.t.eulerAngles.y + idleVelocity.w * Mathf.Rad2Deg * dt;
        if (Apply(d, ModeMove, d.t.position + v * dt, yaw)) idleVelocity = Vector4.zero;
        RenderAll();
        status += $" | keyboard: W/S A/D R/F Q/E | height above ground {HeightAboveGround(d.t.position):0.0} m";
    }

    static Vector4 ReadKeyboard()
    {
#if ENABLE_INPUT_SYSTEM
        Keyboard k = Keyboard.current;
        if (k == null) return Vector4.zero;
        return new Vector4(Axis(k.wKey.isPressed || k.upArrowKey.isPressed, k.sKey.isPressed || k.downArrowKey.isPressed),
                           Axis(k.dKey.isPressed || k.rightArrowKey.isPressed, k.aKey.isPressed || k.leftArrowKey.isPressed),
                           Axis(k.rKey.isPressed, k.fKey.isPressed),
                           Axis(k.eKey.isPressed, k.qKey.isPressed));
#elif ENABLE_LEGACY_INPUT_MANAGER
        return new Vector4(Axis(Input.GetKey(KeyCode.W), Input.GetKey(KeyCode.S)), Axis(Input.GetKey(KeyCode.D), Input.GetKey(KeyCode.A)),
                           Axis(Input.GetKey(KeyCode.R), Input.GetKey(KeyCode.F)), Axis(Input.GetKey(KeyCode.E), Input.GetKey(KeyCode.Q)));
#else
        return Vector4.zero;
#endif
    }

    static float Axis(bool positive, bool negative) => (positive ? 1f : 0f) - (negative ? 1f : 0f);
}
