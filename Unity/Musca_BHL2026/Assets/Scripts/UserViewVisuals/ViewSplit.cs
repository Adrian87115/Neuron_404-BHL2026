using System.Collections.Generic;
using UnityEngine;
using UnityEngine.Rendering;

// Two looks for one scene: the person watching gets the nice one, machine vision the cheap one.
//
// Just before URP renders a camera (beginCameraRendering, before culling) this decides who is looking:
//   * a person: the Scene view, or a Game camera that draws to the screen (no targetTexture);
//   * a machine: every camera that renders into a texture (the drone cameras, the find captures).
// A ViewSplitCamera component on a camera overrides the guess.
//
// Machine cameras never draw the "UserViewOnly" layer (smoke, fire, debris, decals, the detailed
// ground) and get the original materials, meshes and no extra lights, so what the drones see and
// what they cost to render stay exactly as before. The swap only happens when the kind of camera
// changes, i.e. about twice per frame, not once per drone.
public static class ViewSplit
{
    public const string LayerName = "UserViewOnly";
    const int FallbackLayer = 6;   // the slot ProjectSettings/TagManager gives "UserViewOnly"

    static int layer = -1;
    public static int Layer
    {
        get
        {
            if (layer < 0)
            {
                layer = LayerMask.NameToLayer(LayerName);
                if (layer < 0) layer = FallbackLayer;
            }
            return layer;
        }
    }

    public static int Mask => 1 << Layer;

    // A culling mask that leaves out everything only people should see.
    public static int WithoutUserVisuals(int cullingMask) => cullingMask & ~Mask;

    enum Look { Unknown, User, Machine }

    sealed class MaterialSwap { public Renderer renderer; public Material[] user, machine; }
    sealed class MeshSwap { public MeshFilter filter; public Mesh user, machine; }

    static readonly List<MaterialSwap> materialSwaps = new List<MaterialSwap>();
    static readonly List<MeshSwap> meshSwaps = new List<MeshSwap>();
    static readonly List<Behaviour> userOnly = new List<Behaviour>();
    static Look current = Look.Unknown;
    static bool hooked;

    // How often the look changed (for the curious: about 2 per frame while drones render).
    public static long Switches { get; private set; }

    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.SubsystemRegistration)]
    static void ResetStatics()   // also correct with "Enter Play Mode Options" (no domain reload)
    {
        if (hooked) RenderPipelineManager.beginCameraRendering -= OnBeginCameraRendering;
        hooked = false;
        materialSwaps.Clear();
        meshSwaps.Clear();
        userOnly.Clear();
        current = Look.Unknown;
        layer = -1;
        Switches = 0;
    }

    static void Hook()
    {
        if (hooked) return;
        RenderPipelineManager.beginCameraRendering += OnBeginCameraRendering;
        hooked = true;
    }

    // ------------------------------------------------------------------ registration
    // People see userMaterials on this renderer; machine cameras its current materials.
    public static void RegisterMaterials(Renderer renderer, Material[] userMaterials)
    {
        if (renderer == null || userMaterials == null) return;
        Hook();
        Unregister(renderer);
        var s = new MaterialSwap { renderer = renderer, user = userMaterials, machine = renderer.sharedMaterials };
        materialSwaps.Add(s);
        if (current == Look.User) renderer.sharedMaterials = s.user;
    }

    // People see userMesh in this filter; machine cameras its current mesh. Colliders are not touched.
    public static void RegisterMesh(MeshFilter filter, Mesh userMesh)
    {
        if (filter == null || userMesh == null) return;
        Hook();
        Unregister(filter);
        var s = new MeshSwap { filter = filter, user = userMesh, machine = filter.sharedMesh };
        meshSwaps.Add(s);
        if (current == Look.User) filter.sharedMesh = s.user;
    }

    // Enabled only while a person's camera renders (e.g. the flickering light of a fire).
    public static void RegisterUserOnly(Behaviour behaviour)
    {
        if (behaviour == null) return;
        Hook();
        if (!userOnly.Contains(behaviour)) userOnly.Add(behaviour);
        behaviour.enabled = current == Look.User;
    }

    // Puts the machine look back on one object and forgets it.
    public static void Unregister(Object o)
    {
        for (int i = materialSwaps.Count - 1; i >= 0; i--)
            if (materialSwaps[i].renderer == o)
            {
                if (materialSwaps[i].renderer != null) materialSwaps[i].renderer.sharedMaterials = materialSwaps[i].machine;
                materialSwaps.RemoveAt(i);
            }
        for (int i = meshSwaps.Count - 1; i >= 0; i--)
            if (meshSwaps[i].filter == o)
            {
                if (meshSwaps[i].filter != null) meshSwaps[i].filter.sharedMesh = meshSwaps[i].machine;
                meshSwaps.RemoveAt(i);
            }
        userOnly.Remove(o as Behaviour);
    }

    // Puts the machine look back everywhere and forgets everything.
    public static void Clear()
    {
        Apply(Look.Machine);
        materialSwaps.Clear();
        meshSwaps.Clear();
        userOnly.Clear();
        current = Look.Unknown;
    }

    // ------------------------------------------------------------------ per camera
    public static bool IsPersonCamera(Camera cam)
    {
        if (cam == null) return false;
        if (cam.TryGetComponent(out ViewSplitCamera tag)) return tag.view == ViewSplitCamera.View.Person;
        if (cam.cameraType == CameraType.SceneView) return true;
        if (cam.cameraType != CameraType.Game) return false;   // previews, reflection probes
        return cam.targetTexture == null;                      // draws to the screen
    }

    static void OnBeginCameraRendering(ScriptableRenderContext context, Camera cam)
    {
        bool person = IsPersonCamera(cam);
        if (!person) cam.cullingMask = WithoutUserVisuals(cam.cullingMask);
        Apply(person ? Look.User : Look.Machine);
    }

    static void Apply(Look look)
    {
        if (look == current) return;
        bool user = look == Look.User;
        for (int i = materialSwaps.Count - 1; i >= 0; i--)
        {
            MaterialSwap s = materialSwaps[i];
            if (s.renderer == null) { materialSwaps.RemoveAt(i); continue; }
            s.renderer.sharedMaterials = user ? s.user : s.machine;
        }
        for (int i = meshSwaps.Count - 1; i >= 0; i--)
        {
            MeshSwap s = meshSwaps[i];
            if (s.filter == null) { meshSwaps.RemoveAt(i); continue; }
            s.filter.sharedMesh = user ? s.user : s.machine;
        }
        for (int i = userOnly.Count - 1; i >= 0; i--)
        {
            if (userOnly[i] == null) { userOnly.RemoveAt(i); continue; }
            userOnly[i].enabled = user;
        }
        current = look;
        Switches++;
    }
}
