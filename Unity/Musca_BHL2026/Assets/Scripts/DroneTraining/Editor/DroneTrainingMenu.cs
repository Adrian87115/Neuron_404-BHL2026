// Editor helpers for the Python training bridge: Tools > Drone Training.
using UnityEditor;
using UnityEditor.Build.Reporting;
using UnityEditor.SceneManagement;
using UnityEngine;

static class DroneTrainingMenu
{
    [MenuItem("Tools/Drone Training/Add Training Bridge To Open Scene")]
    static void AddBridge()
    {
        DroneTrainingBridge existing = Object.FindFirstObjectByType<DroneTrainingBridge>();
        if (existing != null)
        {
            Selection.activeGameObject = existing.gameObject;
            Debug.Log("[DroneTraining] this scene already has a DroneTrainingBridge (selected).");
            return;
        }
        var go = new GameObject("DroneTraining");
        go.AddComponent<DroneTrainingBridge>();
        Undo.RegisterCreatedObjectUndo(go, "Add Drone Training Bridge");
        Selection.activeGameObject = go;
        EditorSceneManager.MarkSceneDirty(go.scene);
        PlayerSettings.runInBackground = true;
    }

    [MenuItem("Tools/Drone Training/Build Training Player (current platform)")]
    static void BuildPlayer()
    {
        BuildTarget target = EditorUserBuildSettings.activeBuildTarget;
        string ext;
        switch (target)
        {
            case BuildTarget.StandaloneWindows:
            case BuildTarget.StandaloneWindows64: ext = ".exe"; break;
            case BuildTarget.StandaloneLinux64: ext = ".x86_64"; break;
            case BuildTarget.StandaloneOSX: ext = ".app"; break;
            default:
                Debug.LogError($"[DroneTraining] switch File > Build Profiles to Windows, Linux or macOS first (active: {target}).");
                return;
        }
        string scene = EditorSceneManager.GetActiveScene().path;
        if (string.IsNullOrEmpty(scene))
        {
            Debug.LogError("[DroneTraining] save the scene first.");
            return;
        }
        PlayerSettings.runInBackground = true;
        var options = new BuildPlayerOptions
        {
            scenes = new[] { scene },
            locationPathName = "Builds/MuscaTraining/MuscaTraining" + ext,
            target = target,
            options = BuildOptions.None,
        };
        BuildReport report = BuildPipeline.BuildPlayer(options);
        if (report.summary.result == BuildResult.Succeeded)
            Debug.Log($"[DroneTraining] built {options.locationPathName}. Train with: " +
                      $"python -m flybrain.train vision --env unity --unity-exe <path to {options.locationPathName}>");
        else
            Debug.LogError($"[DroneTraining] build failed: {report.summary.result}");
    }

    // Command line (no Editor window), used to build the player DroNet starts by itself (config.toml unity_exe):
    //   Unity -batchmode -quit -projectPath Unity/Musca_BHL2026 -executeMethod DroneTrainingMenu.BuildLinuxPlayerBatch
    // Another scene into its own folder:
    //   ... -buildScene Assets/Scenes/Warszawa.unity -buildOut Builds/MuscaWarszawa/MuscaTraining.x86_64
    public static void BuildLinuxPlayerBatch()
    {
        PlayerSettings.runInBackground = true;
        var options = new BuildPlayerOptions
        {
            scenes = new[] { Arg("-buildScene") ?? "Assets/Scenes/SampleScene.unity" },
            locationPathName = Arg("-buildOut") ?? "Builds/MuscaTraining/MuscaTraining.x86_64",
            target = BuildTarget.StandaloneLinux64,
            options = BuildOptions.None,
        };
        BuildReport report = BuildPipeline.BuildPlayer(options);
        Debug.Log($"[DroneTraining] batch build {report.summary.result}: {options.scenes[0]} -> {options.locationPathName}");
        if (report.summary.result != BuildResult.Succeeded) EditorApplication.Exit(1);
    }

    static string Arg(string name)
    {
        string[] args = System.Environment.GetCommandLineArgs();
        for (int i = 0; i < args.Length - 1; i++) if (args[i] == name) return args[i + 1];
        return null;
    }
}
