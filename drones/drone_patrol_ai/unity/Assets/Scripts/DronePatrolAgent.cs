// Patrol drone agent for training the fly-brain controller with Unity ML-Agents.
//
// Conventions match the Python side (flybrain/envs.py, drone_ai/types.py):
//   Unity: +x = east, +z = north, +y = up. Heading = yaw from north, clockwise
//   positive (Unity's rotation about +y). Body velocity: forward, right, up.
//
// Behavior Parameters (on the same GameObject):
//   Behavior Name: DronePatrol   Vector Observation Space Size: 27   Stacked: 1
//   Actions: Continuous 4 (forward, right, up, yaw rate in [-1, 1]), Discrete 0
// Decision Requester: Decision Period 2, with Project Settings > Time > Fixed
//   Timestep 0.025  -> 20 Hz decisions (must equal BrainConfig.frame_dt = 0.05 s).
// Camera Sensor component: camera = DownCamera (child, rotation (90,0,0) so the
//   image top points at the drone's nose), Width 128, Height 96, Grayscale ON.
//
// Vector observation layout (keep in sync with UnityPatrolEnv in flybrain/envs.py):
//   [0:4] vel fwd,right,up,yawRate  [4] alt AGL  [5] alt target  [6] compass  [7] compass valid
//   [8] goal dir (world)  [9] goal dist  [10] goal valid
//   [11:15] expert action  [15:19] ego-motion target  [19:27] privileged state
// Only [0:11] reach the brain; the rest are training labels / critic inputs.

using System.Collections.Generic;
using Unity.MLAgents;
using Unity.MLAgents.Actuators;
using Unity.MLAgents.Sensors;
using UnityEngine;

[RequireComponent(typeof(Rigidbody))]
public class DronePatrolAgent : Agent
{
    [Header("Scene")]
    public Transform areaCenter;              // centre of this arena's patrol area
    public Vector2 areaSizeRange = new Vector2(50f, 120f);
    public LayerMask groundMask = ~0;
    public Light sun;                         // optional, randomised
    public Renderer ground;                   // optional, material randomised
    public Material[] groundMaterials;
    public ObstacleSpawner obstacles;         // optional

    [Header("Flight")]
    public Vector4 actionScale = new Vector4(10f, 6f, 2.5f, 60f * Mathf.Deg2Rad);
    public Vector4 responseTau = new Vector4(0.5f, 0.5f, 0.4f, 0.25f);
    public Vector2 patrolAltitudeRange = new Vector2(20f, 40f);
    public float episodeSeconds = 90f;
    public float maxWind = 2f;

    [Header("Sensor noise / domain randomisation")]
    public float velocityNoise = 0.10f, velocityBiasSigma = 0.05f, velocityScaleSigma = 0.02f;
    public float yawRateNoiseDeg = 0.5f, yawRateBiasDeg = 0.3f;
    public float compassNoiseDeg = 3f, compassDropout = 0.2f, positionNoise = 1f;

    [Header("Reward (keep in sync with REWARD in flybrain/envs.py)")]
    public float rProgress = 0.5f, rWaypoint = 2f, rAltitude = -0.02f, rSmooth = -0.05f;
    public float rCrash = -10f, rOutOfArea = -10f;
    public float rCoveragePerCell = 0f;       // optional: reward newly photographed 5 m cells
    public float acceptanceRadius = 4f;

    // expert (same law as drone_ai.control.WaypointFollower)
    const float ExpertSpeed = 6f, KPos = 0.5f, KAlt = 0.8f, KYaw = 1.5f;

    Rigidbody rb;
    readonly List<Vector3> route = new List<Vector3>();   // (north, alt, east) stored as (x=east, y=alt, z=north)
    int wp;
    float prevDist, stepTime;
    Vector4 vel;                       // true body velocity fwd,right,up,yawRate
    Vector4 prevAction;
    Vector2 velBias; float velScale, yawBias;
    Vector3 wind;
    bool compassOk;
    Rect area;
    readonly HashSet<long> covered = new HashSet<long>();

    public override void Initialize()
    {
        rb = GetComponent<Rigidbody>();
        rb.useGravity = false;
        rb.constraints = RigidbodyConstraints.FreezeRotationX | RigidbodyConstraints.FreezeRotationZ;
        rb.interpolation = RigidbodyInterpolation.None;
        var dr = GetComponent<DecisionRequester>();
        decisionPeriod = dr != null ? dr.DecisionPeriod : 1;
    }

    int decisionPeriod = 1;

    void SetVelocity(Vector3 v)
    {
#if UNITY_6000_0_OR_NEWER
        rb.linearVelocity = v;
#else
        rb.velocity = v;
#endif
    }

    // ------------------------------------------------------------------ episode
    public override void OnEpisodeBegin()
    {
        Vector3 c = areaCenter ? areaCenter.position : Vector3.zero;
        float w = Random.Range(areaSizeRange.x, areaSizeRange.y);
        float h = Random.Range(areaSizeRange.x, areaSizeRange.y);
        area = new Rect(c.x - w / 2, c.z - h / 2, w, h);      // x = east, y = north
        float alt = Random.Range(patrolAltitudeRange.x, patrolAltitudeRange.y);
        BuildLawnmower(alt);
        wp = Random.Range(0, route.Count);

        float startAlt = Mathf.Max(5f, alt + Random.Range(-3f, 3f));
        Vector3 p = new Vector3(Random.Range(area.xMin, area.xMax), 0, Random.Range(area.yMin, area.yMax));
        p.y = GroundHeight(p) + startAlt;
        transform.SetPositionAndRotation(p, Quaternion.Euler(0, Random.Range(0f, 360f), 0));
        SetVelocity(Vector3.zero); rb.angularVelocity = Vector3.zero;
        vel = Vector4.zero; prevAction = Vector4.zero; stepTime = 0f;

        velBias = new Vector2(Gauss(velocityBiasSigma), Gauss(velocityBiasSigma));
        velScale = 1f + Gauss(velocityScaleSigma);
        yawBias = yawRateBiasDeg * Mathf.Deg2Rad * Gauss(1f);
        compassOk = Random.value > compassDropout;
        wind = new Vector3(Gauss(maxWind / 2), 0, Gauss(maxWind / 2));
        covered.Clear();

        if (sun) { sun.intensity = Random.Range(0.4f, 1.4f); sun.transform.rotation = Quaternion.Euler(Random.Range(20f, 80f), Random.Range(0f, 360f), 0); }
        if (ground && groundMaterials != null && groundMaterials.Length > 0)
            ground.sharedMaterial = groundMaterials[Random.Range(0, groundMaterials.Length)];
        if (obstacles) obstacles.Respawn(area, p);
        prevDist = HorizontalDistance(route[wp]);
    }

    void BuildLawnmower(float alt)
    {
        // lane spacing from the camera footprint: 70 deg HFOV, 30 % side overlap
        float width = 2f * alt * Mathf.Tan(35f * Mathf.Deg2Rad);
        float spacing = Mathf.Max(width * 0.7f, 1f);
        int lanes = Mathf.Max(1, Mathf.CeilToInt(area.width / spacing) + 1);
        spacing = lanes > 1 ? area.width / (lanes - 1) : 0f;
        route.Clear();
        for (int i = 0; i < lanes; i++)
        {
            float e = area.xMin + i * spacing;
            float n0 = i % 2 == 0 ? area.yMin : area.yMax, n1 = i % 2 == 0 ? area.yMax : area.yMin;
            route.Add(new Vector3(e, alt, n0));
            route.Add(new Vector3(e, alt, n1));
        }
    }

    // ------------------------------------------------------------- observations
    public override void CollectObservations(VectorSensor sensor)
    {
        float heading = Heading();
        float agl = AltitudeAGL();
        Vector3 target = route[wp];
        // goal as seen from a noisy position estimate (like the EKF would give)
        float en = transform.position.z + Gauss(positionNoise), ee = transform.position.x + Gauss(positionNoise);

        // [0:4] reported velocities with bias / scale error / noise
        sensor.AddObservation(vel.x * velScale + velBias.x + Gauss(velocityNoise));
        sensor.AddObservation(vel.y * velScale + velBias.y + Gauss(velocityNoise));
        sensor.AddObservation(vel.z + Gauss(velocityNoise / 2));
        sensor.AddObservation(vel.w + yawBias + Gauss(yawRateNoiseDeg * Mathf.Deg2Rad));
        sensor.AddObservation(agl + Gauss(0.1f));                                    // [4]
        sensor.AddObservation(target.y);                                             // [5]
        sensor.AddObservation(Wrap(heading + Gauss(compassNoiseDeg * Mathf.Deg2Rad))); // [6]
        sensor.AddObservation(compassOk ? 1f : 0f);                                  // [7]
        sensor.AddObservation(Mathf.Atan2(target.x - ee, target.z - en));            // [8]
        sensor.AddObservation(Mathf.Sqrt(Sq(target.x - ee) + Sq(target.z - en)));   // [9]
        sensor.AddObservation(1f);                                                   // [10]

        Vector4 expert = ExpertAction(heading, agl, target);                         // [11:15]
        sensor.AddObservation(expert.x); sensor.AddObservation(expert.y);
        sensor.AddObservation(expert.z); sensor.AddObservation(expert.w);

        float hh = Mathf.Max(agl, 2f);                                               // [15:19]
        sensor.AddObservation(vel.x / hh); sensor.AddObservation(vel.y / hh);
        sensor.AddObservation(vel.z / hh); sensor.AddObservation(vel.w);

        sensor.AddObservation(Mathf.Sin(heading)); sensor.AddObservation(Mathf.Cos(heading)); // [19:27]
        sensor.AddObservation((target.z - transform.position.z) / 50f);
        sensor.AddObservation((target.x - transform.position.x) / 50f);
        sensor.AddObservation((target.y - agl) / 10f);
        sensor.AddObservation(vel.x / 10f); sensor.AddObservation(vel.y / 10f); sensor.AddObservation(vel.z / 10f);
    }

    Vector4 ExpertAction(float heading, float agl, Vector3 target)
    {
        float dn = target.z - transform.position.z, de = target.x - transform.position.x;
        float dist = Mathf.Sqrt(dn * dn + de * de);
        float v = Mathf.Min(ExpertSpeed, KPos * dist);
        float vn = dist > 1e-6f ? dn / dist * v : 0f, ve = dist > 1e-6f ? de / dist * v : 0f;
        float c = Mathf.Cos(heading), s = Mathf.Sin(heading);
        float fwd = vn * c + ve * s, right = -vn * s + ve * c;
        float yaw = 0f;
        if (dist > acceptanceRadius)
            yaw = Mathf.Clamp(KYaw * Wrap(Mathf.Atan2(de, dn) - heading), -actionScale.w, actionScale.w);
        float up = Mathf.Clamp(KAlt * (target.y - agl), -actionScale.z, actionScale.z);
        return new Vector4(Mathf.Clamp(fwd / actionScale.x, -1, 1), Mathf.Clamp(right / actionScale.y, -1, 1),
                           Mathf.Clamp(up / actionScale.z, -1, 1), Mathf.Clamp(yaw / actionScale.w, -1, 1));
    }

    // ------------------------------------------------------------------ actions
    public override void OnActionReceived(ActionBuffers actions)
    {
        var a = actions.ContinuousActions;
        Vector4 act = new Vector4(Mathf.Clamp(a[0], -1, 1), Mathf.Clamp(a[1], -1, 1),
                                  Mathf.Clamp(a[2], -1, 1), Mathf.Clamp(a[3], -1, 1));
        float smooth = (act - prevAction).sqrMagnitude;
        prevAction = act;
        setpoint = Vector4.Scale(act, actionScale);

        // ---- reward (same terms as PySimPatrolEnv.step)
        float r = 0f;
        float dist = HorizontalDistance(route[wp]);
        r += rProgress * (prevDist - dist);
        if (dist < acceptanceRadius)
        {
            r += rWaypoint;
            wp = (wp + 1) % route.Count;
            dist = HorizontalDistance(route[wp]);
        }
        prevDist = dist;
        r += rAltitude * Mathf.Abs(route[wp].y - AltitudeAGL());
        r += rSmooth * smooth;
        if (rCoveragePerCell > 0f && covered.Add(CellKey(transform.position))) r += rCoveragePerCell;
        AddReward(r);

        Vector3 p = transform.position;
        if (AltitudeAGL() < 2f) { AddReward(rCrash); EndEpisode(); return; }
        if (p.x < area.xMin - 40 || p.x > area.xMax + 40 || p.z < area.yMin - 40 || p.z > area.yMax + 40)
        { AddReward(rOutOfArea); EndEpisode(); return; }
        stepTime += Time.fixedDeltaTime * decisionPeriod;
        if (stepTime >= episodeSeconds) EndEpisode();
    }

    Vector4 setpoint;

    void FixedUpdate()
    {
        // first-order flight-controller model (same as sim/simulator.py), plus wind disturbance
        float dt = Time.fixedDeltaTime;
        for (int i = 0; i < 4; i++)
            vel[i] += (setpoint[i] - vel[i]) * (1f - Mathf.Exp(-dt / responseTau[i]));
        Vector3 world = transform.forward * vel.x + transform.right * vel.y + Vector3.up * vel.z;
        SetVelocity(world + wind * 0.2f);      // velocity loop rejects most of the wind
        rb.angularVelocity = new Vector3(0f, vel.w, 0f);
    }

    void OnCollisionEnter(Collision _)
    {
        AddReward(rCrash);
        EndEpisode();
    }

    public override void Heuristic(in ActionBuffers actionsOut)
    {
        // keyboard: W/S forward, A/D strafe, R/F up/down, Q/E yaw
        var a = actionsOut.ContinuousActions;
        a[0] = Input.GetAxis("Vertical");
        a[1] = Input.GetAxis("Horizontal");
        a[2] = (Input.GetKey(KeyCode.R) ? 1f : 0f) - (Input.GetKey(KeyCode.F) ? 1f : 0f);
        a[3] = (Input.GetKey(KeyCode.E) ? 1f : 0f) - (Input.GetKey(KeyCode.Q) ? 1f : 0f);
    }

    // ------------------------------------------------------------------ helpers
    float Heading() => Wrap(transform.eulerAngles.y * Mathf.Deg2Rad);

    float AltitudeAGL()
    {
        Vector3 o = transform.position + Vector3.down * 0.3f;
        return Physics.Raycast(o, Vector3.down, out RaycastHit hit, 500f, groundMask) ? hit.distance + 0.3f : 500f;
    }

    float GroundHeight(Vector3 p)
    {
        return Physics.Raycast(p + Vector3.up * 1000f, Vector3.down, out RaycastHit hit, 2000f, groundMask) ? hit.point.y : 0f;
    }

    float HorizontalDistance(Vector3 t) => Mathf.Sqrt(Sq(t.x - transform.position.x) + Sq(t.z - transform.position.z));
    long CellKey(Vector3 p) => ((long)Mathf.FloorToInt(p.x / 5f) << 32) ^ (uint)Mathf.FloorToInt(p.z / 5f);
    static float Sq(float x) => x * x;
    static float Wrap(float a) { a = Mathf.Repeat(a + Mathf.PI, 2f * Mathf.PI) - Mathf.PI; return a; }
    static float Gauss(float sigma)
    {
        float u1 = 1f - Random.value, u2 = Random.value;
        return sigma * Mathf.Sqrt(-2f * Mathf.Log(u1)) * Mathf.Cos(2f * Mathf.PI * u2);
    }
}
