// Editor helpers for the Drone Arena: one-click scene setup and a standalone training build.
//
//   Drone Arena > Open Arena Scene        creates Assets/DroneArena/DroneArena.unity (once) and opens it
//   Drone Arena > Build Training Player   builds Builds/DroneArena/ for the current platform
//
// On first import the scene is created and opened automatically, so the flow is:
// copy the DroneArena folder into Assets/, press Play, run `python -m arena.run`.

using System.IO;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.Rendering;

[InitializeOnLoad]
public static class DroneArenaSetup
{
    const string Root = "Assets/DroneArena";
    const string ScenePath = Root + "/DroneArena.unity";
    const string MatDir = Root + "/Materials";

    static DroneArenaSetup()
    {
        EditorApplication.delayCall += () =>
        {
            if (EditorApplication.isPlayingOrWillChangePlaymode || File.Exists(ScenePath)) return;
            if (SessionState.GetBool("DroneArenaAutoSetup", false)) return;
            SessionState.SetBool("DroneArenaAutoSetup", true);
            Debug.Log("[DroneArena] first import: creating " + ScenePath);
            OpenArenaScene();
        };
    }

    [MenuItem("Drone Arena/Open Arena Scene", priority = 0)]
    public static void OpenArenaScene()
    {
        if (!File.Exists(ScenePath)) CreateScene();
        if (!EditorSceneManager.SaveCurrentModifiedScenesIfUserWantsTo()) return;
        EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
        AddToBuildSettings();
        Debug.Log("[DroneArena] scene ready: press Play, then run  python -m arena.run");
    }

    [MenuItem("Drone Arena/Rebuild Arena Scene", priority = 1)]
    public static void RebuildScene()
    {
        if (!EditorSceneManager.SaveCurrentModifiedScenesIfUserWantsTo()) return;
        AssetDatabase.DeleteAsset(ScenePath);
        CreateScene();
        EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
        AddToBuildSettings();
    }

    [MenuItem("Drone Arena/Build Training Player", priority = 20)]
    public static void BuildPlayer()
    {
        if (!File.Exists(ScenePath)) CreateScene();
        AddToBuildSettings();
        PlayerSettings.runInBackground = true;
        PlayerSettings.fullScreenMode = FullScreenMode.Windowed;
        PlayerSettings.defaultScreenWidth = 960;
        PlayerSettings.defaultScreenHeight = 600;
        PlayerSettings.resizableWindow = true;
        PlayerSettings.visibleInBackground = true;

        BuildTarget target = EditorUserBuildSettings.activeBuildTarget;
        string ext = target == BuildTarget.StandaloneWindows || target == BuildTarget.StandaloneWindows64 ? ".exe"
                   : target == BuildTarget.StandaloneOSX ? ".app"
                   : target == BuildTarget.StandaloneLinux64 ? ".x86_64" : "";
        string path = "Builds/DroneArena/DroneArena" + ext;
        var report = BuildPipeline.BuildPlayer(new BuildPlayerOptions
        {
            scenes = new[] { ScenePath },
            locationPathName = path,
            target = target,
            options = BuildOptions.None,
        });
        if (report.summary.result == UnityEditor.Build.Reporting.BuildResult.Succeeded)
        {
            string full = Path.GetFullPath(path);
            if (target == BuildTarget.StandaloneOSX) full = Path.Combine(full, "Contents/MacOS/DroneArena");
            Debug.Log("[DroneArena] build ready. Train with:\n  python -m arena.run --unity-exe \"" + full + "\"");
            EditorUtility.RevealInFinder(path);
        }
        else
        {
            Debug.LogError("[DroneArena] build failed: " + report.summary.result);
        }
    }

    static void CreateScene()
    {
        var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);

        var camGo = new GameObject("Main Camera");
        camGo.tag = "MainCamera";
        var cam = camGo.AddComponent<Camera>();
        cam.clearFlags = CameraClearFlags.SolidColor;
        cam.backgroundColor = new Color(0.62f, 0.72f, 0.82f);
        cam.farClipPlane = 2000f;
        camGo.transform.position = new Vector3(-120f, 80f, -120f);
        camGo.transform.LookAt(Vector3.zero);

        var bridgeGo = new GameObject("DroneArena");
        var bridge = bridgeGo.AddComponent<DroneArenaBridge>();
        bridge.groundMaterial = MakeMaterial("Ground", Color.white);
        bridge.buildingMaterial = MakeMaterial("Building", Color.white);
        bridge.droneMaterial = MakeMaterial("Drone", new Color(1f, 0.35f, 0.1f));

        Directory.CreateDirectory(Root);
        EditorSceneManager.SaveScene(scene, ScenePath);
        AssetDatabase.Refresh();
    }

    static Material MakeMaterial(string name, Color color)
    {
        if (!AssetDatabase.IsValidFolder(MatDir)) AssetDatabase.CreateFolder(Root, "Materials");
        string path = MatDir + "/" + name + ".mat";
        var existing = AssetDatabase.LoadAssetAtPath<Material>(path);
        if (existing != null) return existing;
        Shader shader = null;
        if (GraphicsSettings.currentRenderPipeline != null) shader = Shader.Find("Universal Render Pipeline/Unlit");
        if (shader == null) shader = Shader.Find("Unlit/Texture");
        if (shader == null) shader = Shader.Find("Universal Render Pipeline/Unlit");
        if (shader == null) shader = Shader.Find("Standard");
        var m = new Material(shader) { name = name, color = color };
        AssetDatabase.CreateAsset(m, path);
        return m;
    }

    static void AddToBuildSettings()
    {
        var scenes = EditorBuildSettings.scenes;
        foreach (var s in scenes)
            if (s.path == ScenePath) return;
        var list = new System.Collections.Generic.List<EditorBuildSettingsScene>(scenes)
        {
            new EditorBuildSettingsScene(ScenePath, true)
        };
        EditorBuildSettings.scenes = list.ToArray();
    }
}
